import argparse
import json
import re
import sys
import unicodedata
import webbrowser
from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from drug_criteria.contracts.hira_products import PRODUCT_CARD_PREVIEW, product_route
from drug_criteria.contracts.coverage_dates import member_state, parse_date, stands_on, state_label
from drug_criteria.contracts.everyday_names import everyday_names
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.stage4b import dated_path
from drug_criteria.contracts.site_series import (
    attachment_label, book_page_label, notice_heading, notice_history_lines, notice_member, notice_on_day,
    series_evidence, series_name, stay_line,
)
from drug_criteria.search.local import (
    SIMILAR_NOTE, TIER_LABELS, TITLE_WORDS, CriterionGroup, benefit_candidates, near_candidates, offered_words, search_words, text_candidates, title_candidates, checked_lookup, collapse_search_whitespace, date_label, group_documents, lookup_candidates, matches,
    named_in_force, rank_criteria, rank_published, role_rank, search_phrase, stands,
)
from drug_criteria.contracts.criterion_codes import code_key, criterion_code_postings
from drug_criteria.search.drug_targets import TARGET_CODES, TARGET_INDEX, TARGET_LINK, code_shard, resolve_targets
from drug_criteria.search.finder import find
from drug_criteria.search.products import coded_names, price_groups, product_groups, product_results
from drug_criteria.search.mfds_indexes import published_permits
from drug_criteria.search.stage4b import material_context, resolve_published, scope_status
from drug_criteria.search.query_shape import (beside_cancer, brand_query, cancer_part, compact_name, criteria_phrase, criterion_facets, facet_matches, finder_phrase, parse_query, procedure_name,
                                              product_dose_matches, product_name_matches, product_query, product_query_key, title_names_brand, typed_name, with_ingredients, writes_name)
from drug_criteria.site.presentation.search_report import action_label, build_html_report, product_facts, revision_date, revision_header, stage4b_target_lines
from drug_criteria.site.urls import criterion_path
from drug_criteria.storage import search_records
from drug_criteria.storage.search_records import LookupProblem, SearchFallback


_WARNINGS = {
    SearchFallback.DATABASE_UNREADABLE: "경고: 검색 DB를 읽을 수 없어 게시 색인을 사용합니다.",
    SearchFallback.INDEX_UNPAIRED: (
        "경고: 게시 색인과 검색 DB의 일치를 확인할 수 없어 제품명 별칭과 추가 기준 이력을 검색에 포함하지 않습니다. "
        "`python build_site.py`를 실행하세요."
    ),
    SearchFallback.INGEST_REQUIRED: (
        "경고: 게시 색인과 검색 DB의 일치를 확인할 수 없어 제품명 별칭과 추가 기준 이력을 검색에 포함하지 않습니다. "
        "`python ingest.py` 실행 후 `python build_site.py`를 실행하세요."
    ),
}


_LOOKUP_WARNINGS = {
    LookupProblem.CHECKSUM: "경고: 유사 기준 자료의 체크섬이 게시 페이지와 달라 유사 기준을 표시하지 않습니다.",
    LookupProblem.UNREADABLE: "경고: 유사 기준 자료를 읽을 수 없어 유사 기준을 표시하지 않습니다.",
}


def published_lookup(site: Path | None, index_hashes: dict[str, str] | None) -> dict | None:
    value, problem = search_records.read_published_lookup(site)
    if problem is not None:
        print(_LOOKUP_WARNINGS[problem], file=sys.stderr)
        return None
    if value is None:
        return None
    try:
        lookup = checked_lookup(value)
    except ValueError:
        print("경고: 유사 기준 자료 형식을 확인할 수 없어 유사 기준을 표시하지 않습니다.", file=sys.stderr)
        return None
    if index_hashes is None or lookup["index_sha256"] != index_hashes.get("search-index.json"):
        print("경고: 유사 기준 자료가 검색에 사용한 색인과 같은 빌드가 아니어서 유사 기준을 표시하지 않습니다.",
              file=sys.stderr)
        return None
    return lookup


def published_targets(site: Path | None, phrase: str) -> list[dict]:
    shard = code_shard(code_key(phrase))
    index, shards, problem = search_records.read_published_targets(
        site, TARGET_INDEX, f"{TARGET_CODES}/{shard}.json" if shard else "", shard)
    if problem is not None:
        print("경고: 약제 대상 자료를 확인할 수 없습니다.", file=sys.stderr)
    root = site if site is not None else search_records.PUBLIC
    return [{**target, "path": str(root / target["path"])} for target in resolve_targets(index, shards, phrase)]


def care_member(record):
    return notice_member(record) if record.get("series") == "hira_onc" else record.get("coverageMember")


def care_state(record, day):
    member = care_member(record)
    return member_state(member, day) if member and day else "해당일 확인 불가"


def standing_state(record, state, day):
    """After the last check a criterion counts by what was known then. The page reads it the same way."""
    member = care_member(record)
    return "시행 중" if member and day and stands_on(member, day) else state


def group_summary(group, badge=False):
    if not group.match_type:
        return ""
    summary = group.match_type
    heading = group.records[0]
    matched = group.matched or heading
    if matched is not heading:
        member = matched.get("coverageMember", {})
        start = member.get("valid_from") or matched["effective_date"]
        end = member.get("valid_to") or matched.get("valid_to")
        when = ([f"{date_label(start)} 시행"] if start else []) + [f"{date_label(end)} 종료" if end else matched["care_state"]]
        order = (matched["effective_date"] > heading["effective_date"]) - (matched["effective_date"] < heading["effective_date"])
        summary = f"입력한 말은 {('다른', '이후', '이전')[order]} 개정에 나옵니다 ({', '.join(when)})"
    # A title match, whole or word by word, is visible in the title itself, and the cancer beside it; the browser card leaves them out too.
    if (badge and group.tier != "related") or summary in ("제목 문구 일치", "암종 일치", TITLE_WORDS):
        summary = ""
    return summary


def carried_action(path, context):
    if not path:
        return None
    link = urlsplit(path)
    params = dict(parse_qsl(link.query, keep_blank_values=True))
    for name, value in context.items():
        if name == "date" or name not in params:
            params[name] = value
    return urlunsplit(link._replace(query=urlencode(params)))


def rendered_group(group, phrase, context):
    def member(record):
        coverage = record.get("coverageMember", {})
        state = record.get("care_state", "해당일 확인 불가")
        notice = notice_member(record) if record.get("series") == "hira_onc" else None
        step = notice_on_day(notice.get("steps"), context.get("date")) if notice else None
        notice_url = step["url"] if step else record.get("notice_url")
        url = (notice_url if record.get("hira_url") else record.get("source_url")) or (
            record.get("source_url") or record.get("hira_url")) or (
            "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" + quote(str(record["sequence"]), safe=""))
        return {"id": record["sequence"], "target": record["key"], "state": state,
                "effective": record["effective_date"], "title": record["title"], "url": url,
                "path": criterion_path(record), "link_only": bool(record.get("link_only")),
                "notice": record.get("notice_number"), "proof": (notice or coverage).get("proof", []),
                "booklet_url": record.get("hira_url") if record.get("book_pages") else None,
                "notice_period": {
                    **{key: notice.get(key) or "" for key in ("kind", "valid_from", "valid_to")},
                    "earlier_unknown": bool(notice.get("earlier_unknown")),
                    "intervals": notice.get("intervals") or [],
                } if notice else None,
                "claims": coverage.get("claims", []) if state == "시행 중" else [],
                **({"claims_state": "unavailable"}
                   if state == "시행 중" and coverage.get("claims_state") == "unavailable" else {}),
                "facets": criterion_facets(record)}

    heading = group.records[0]
    representative = group.representative or heading
    matched = group.matched or heading
    badge = matched is heading and (group.tier in TIER_LABELS or group.tier == "related" or
            group.match_type in {"본문에서 코드 언급", "기준명·코드 근거 연결", "본문 문구 일치"})
    return {"tier": group.tier, "representative": member(representative), "heading_badge": badge,
            "match": TIER_LABELS.get(group.tier, group.match_type), "matched": member(group.matched or group.records[0]),
            "members": [member(record) for record in group.records], "summary": group_summary(group, badge),
            "path": carried_action(criterion_path(heading), context)}


def exact_code_rows(rows):
    marked = [row for row in rows if row.get("assignment_key") or row.get("exact_code")]
    return ([row for row in marked if row["namespace"] != "criterion"],
            bool(marked and marked[0]["namespace"] != "criterion"))


def filtered_routes(rows, filters, in_force):
    return [row for row in rows if filters.get("area", row["area"]) == row["area"]
            and not (filters.get("cancer") or filters.get("line"))
            and (not in_force or row["state"] == "시행 중" or row.get("current_notice"))
            and (not filters.get("type") or row["namespace"] == "criterion" and filters["type"] in {
                "급여기준 (전체)", "급여기준 · 보건복지부 보험급여 고시"})]


def visible_routes(rows, groups, filters, in_force):
    ranked = {record["sequence"].rsplit(":", 1)[-1] for group in groups for record in group.records}
    rows = filtered_routes(rows, filters, in_force)
    exact, exact_leads = exact_code_rows(rows)
    sections = {"sec-stage4b-exact": exact}
    for area, section in (("치료재료", "sec-stage4b-material"), ("행위", "sec-stage4b-procedure"),
                          ("산정특례", "sec-stage4b-special")):
        sections[section] = [row for row in rows if row["area"] == area
                             and row["namespace"] != "fee_lookup" and row not in exact
                             and not (row["namespace"] == "criterion" and row.get("member_id") in ranked)]
    order = (["sec-stage4b-exact"] if exact_leads else []) + (["sec-criteria"] if groups else [])
    order.extend(section for section, records in sections.items() if records and section not in order)
    return [row for records in sections.values() for row in records], order


def result_route(row):
    path = row.get("path")
    if not path:
        first_field = next((row.get("fields", {})[field][1] for field in (
            "code_name", "copay_rate", "registration_period", "target", "listed_codes") if field in row.get("fields", {})), None)
        path = first_field[6] if first_field else row.get("source") or row.get("official_url")
    return {**row, "path": path}


def result_layout(stage_sections, groups, price_lead, price_other, price_archive, price_brand, paired_price,
                  permits, permit_summary, documents, targets, scope, alternates, empty_criteria):
    prefix = ["sec-stage4b-exact"] if stage_sections[:1] == ["sec-stage4b-exact"] else []
    direct = sum(group.tier != "semantic" for group in groups)
    similar = bool(len(groups) - direct)
    other_exact = ["sec-stage4b-exact"] if not prefix and "sec-stage4b-exact" in stage_sections else []
    stage = [section for section in stage_sections if section not in {"sec-criteria", "sec-stage4b-exact"}]
    drug_target = ["sec-targets"] if targets else []
    prices = ["sec-hira-products"] if price_lead or price_archive else []
    mfds = ["sec-mfds"] if permits else []
    notices = ["sec-docs"] if documents else []
    other_prices = ["sec-hira-other"] if price_other or price_brand and price_archive else []
    product_sections = prices + (mfds + other_prices if paired_price else other_prices + mfds)
    sections = (prefix + (["sec-criteria"] if groups or empty_criteria else []) + other_exact +
                (["sec-stage4b-scope"] if scope else []) + drug_target + stage + product_sections + notices +
                (["sec-stage4b-alternates"] if alternates else []))
    section_jumps = {name: [name] for name in prefix + other_exact + drug_target + stage + prices + notices}
    if direct:
        section_jumps["sec-criteria"] = ["sec-criteria"]
    if similar:
        section_jumps.setdefault("sec-criteria", []).append("similar-criteria" if 0 < direct < 50 else "sec-criteria")
    if not direct:
        for name, price_groups in (("sec-hira-products", price_lead), ("sec-hira-other", price_other)):
            if any(row.get("criterion_path") for _, rows in price_groups for row in rows[:3]):
                section_jumps.setdefault(name, []).append("product-criterion")
                break
    if mfds:
        section_jumps["sec-mfds"] = ["mfds-product" if permit_summary else "sec-mfds"]
    jumps = dict.fromkeys(jump for section in sections for jump in section_jumps.get(section, ()))
    return sections, ["#" + jump for jump in jumps]


def render_response_details(response, trusted, permits=()):
    from drug_criteria.contracts.ontology_checks import ranking_spec

    spec = ranking_spec()
    editions = {(row["series"], row["item_id"], row["revision_id"]): row for row in trusted["inventory"]}
    lines = [spec["labels"]["states"][response["state"]]]
    for answer in response["answers"]:
        criterion = answer["criterion"]
        row = editions[(criterion["series"], criterion["item_id"], answer["revision_id"])]
        ledger = row["ledger"]
        code = answer["proof"]["matched_on"].get("code")
        title = " ".join(row.get("title", criterion["item_id"]).split())
        label = next(tier["label"] for tier in spec["tiers"] if tier["id"] == answer["tier"])
        lines.append(" · ".join(filter(None, (code, title, label, answer["label"]))))
        if ledger.get("valid_from"):
            marker = "종료일" if ledger.get("status") == "deleted" else "시행일"
            lines.append(f"  {marker} {date_label(ledger['valid_from'])}")
            if ledger.get("status") == "deleted":
                earlier = [edition["ledger"]["valid_from"] for (series, item, _), edition in editions.items()
                           if (series, item) == (criterion["series"], criterion["item_id"])
                           and edition["ledger"].get("valid_to") == ledger["valid_from"]
                           and edition["ledger"].get("valid_from")]
                if earlier:
                    lines.append(f"  이전 판 시행일 {date_label(max(earlier))}")
        if ledger.get("valid_to"):
            lines.append(f"  시행 종료 {date_label(ledger['valid_to'])}")
    if permits:
        lines.append("식약처 허가사항")
        for item, observed, url in permits:
            observation = f" · 확인일 {date_label(observed)}" if observed else " · 확인일 알 수 없음"
            lines.append(f"  {item}{observation} · {url}")
    return "\n".join(lines)


def response_permits(phrase, permits, products, crosswalk):
    from drug_criteria.contracts.mfds_permits import permit_detail_url

    query, dose = product_query(phrase)
    exact = {}
    for code, product in products.items():
        name = product["name"]
        if code_key(phrase) != code and not (product_name_matches(name, query) and (
                not dose or product_dose_matches(name, dose))):
            continue
        _, link = crosswalk.product(code)
        if link["status"] == "exact":
            for match in link["links"]:
                item = match["item_seq"]
                exact[item] = match["observations"]["permit_on"]
    rows = {item: (item, exact.get(item), url) for item, _, url in permits}
    return [(item, observed, rows.get(item, (None, None, permit_detail_url(item)))[2])
            for item, observed in exact.items()] + [row for item, row in rows.items() if item not in exact]


def response_relations(data, rows):
    from drug_criteria.l1.drug_evidence import publication_drug_rows
    from drug_criteria.verify.relation_publication import (
        MANIFEST, RelationPublicationError, canonical_digest, input_digests, load_publication, pinned_failures, read_jsonl,
    )

    folder = data / "relations"
    if not (folder / MANIFEST).is_file():
        return {}, set(), rows
    claims = json.loads((data / "coverage" / "ledger_successions.json").read_bytes())
    policy = data / "coverage" / "relation_failures.json"
    drug = publication_drug_rows(data, claims)
    manifest = json.loads((folder / MANIFEST).read_bytes())
    try:
        released, _ = load_publication(folder, input_digests(data, drug, policy), pinned_failures(policy))
    except RelationPublicationError as error:
        print(f"경고: {error}", file=sys.stderr)
        return {}, set(), rows
    verified = {row["id"] for row in released if row["status"] == "confirmed"}
    raw = read_jsonl(folder / "relations.jsonl")
    if canonical_digest(raw) != manifest["relations_sha256"]:
        raise ValueError("관계 계층 파일이 매니페스트와 다릅니다.")
    ledger = [row for row in rows if row["series"] != "mohw_drug"] + drug
    return {row["id"]: row for row in raw if row["id"] in verified}, verified, ledger


def read_reviewed_hira(data):
    from drug_criteria.storage.hira_snapshot import digest, read_snapshot
    from drug_criteria.verify.hira_snapshot import validate_reviewed_membership

    try:
        records = read_snapshot(data)
    except FileNotFoundError:
        return None
    if records is None:
        return None
    rows, manifest = records
    ids = sorted(row["popup_id"] for row in rows)
    if (not rows or manifest["schema_version"] != 2 or manifest["record_count"] != len(rows)
            or len(set(ids)) != len(rows) or ids != manifest["included_ids"]
            or manifest["records_sha256"] != digest(rows)):
        raise ValueError("검토된 HIRA 스냅샷의 목록이나 원문이 매니페스트와 다릅니다.")
    validate_reviewed_membership(rows, manifest)
    return rows, manifest


def response_facets(row):
    from drug_criteria.contracts.coverage_display import benefit_path

    series, path = row["series"], row.get("path", ())
    return criterion_facets({
        "series": series, "class_header": " › ".join(path),
        "hira_url": row["source"].get("url") if series == "hira_drug" else None,
        "series_label": "보험급여" if series == "mohw_benefit" else None,
        "coverageMember": {"domain": benefit_path(series, path)[0]} if series == "mohw_benefit" else {},
    })


@dataclass(frozen=True)
class PublishedDatedInputs:
    coverage: dict
    members: dict
    lookup: dict
    criteria: list[dict]
    origins: list[dict | None]


def published_dated_inputs(site) -> PublishedDatedInputs | None:
    from drug_criteria.contracts.source_authorization import (
        RESPONSE_DEFAULT_META, RESPONSE_ORIGINS_PATH, response_feed_runs, response_page_spec,
    )

    try:
        home = (site / "index.html").read_text(encoding="utf-8")
    except OSError:
        return None
    if RESPONSE_DEFAULT_META not in home:
        return None
    try:
        coverage, members = search_records.read_published_coverage(site)
        if "response_feeds" not in coverage:
            raise ValueError
        index = (site / "search-index.json").read_bytes()
        index_digest = sha256(index).hexdigest()
        lookup = published_lookup(site, {"search-index.json": index_digest})
        if lookup is None:
            raise ValueError
        origins = (site / RESPONSE_ORIGINS_PATH).read_bytes()
    except (OSError, KeyError, TypeError, ValueError):
        raise ValueError("진료일 검색의 수록 범위·색인 자료를 확인할 수 없어 결과를 표시하지 않습니다.") from None
    criteria = json.loads(index)
    if sha256(origins).hexdigest() != coverage.get("response_origins_sha256"):
        raise ValueError("진료일 검색 판본 출처의 지문이 일치하지 않습니다.")
    origins = json.loads(origins)
    if not isinstance(criteria, list) or not isinstance(origins, list) or len(criteria) != len(origins):
        raise ValueError("진료일 검색의 판본 목록이 색인과 일치하지 않습니다.")
    if coverage.get("response_index_sha256") != index_digest:
        raise ValueError("진료일 검색의 수록 범위·색인 자료를 확인할 수 없어 결과를 표시하지 않습니다.")
    from drug_criteria.contracts.ontology_checks import ranking_spec

    spec = ranking_spec()
    if coverage.get("response_spec") != response_page_spec(spec):
        raise ValueError("게시된 진료일 검색 규칙이 현재 실행기의 규칙과 일치하지 않습니다.")
    if coverage.get("response_feed_runs") != response_feed_runs(origins, spec["filters"]["criterion_feeds"]):
        raise ValueError("진료일 검색 판본의 기준 자료 구분이 판본 출처와 일치하지 않습니다.")
    return PublishedDatedInputs(coverage, members, lookup, criteria, origins)


def dated_lane(published_inputs, day, filters=None):
    from drug_criteria.search.response import published_dated_states, published_response_inputs

    rows, feeds = published_response_inputs(published_inputs.criteria, published_inputs.coverage, published_inputs.origins)
    request = {"date": day, "filters": {"series": list(search_records.RESPONSE_CRITERION_FEEDS)}}

    def allowed(record):
        facets = criterion_facets(record)
        return all(facet_matches(facets, key, value) or key == "type" and value == "급여기준 (전체)"
                   for key, value in filters.items())
    return published_dated_states(request, rows, feeds, allowed if filters else None)




def criteria_state(groups, empty):
    if groups:
        return {"state": "answered", "uncovered_feeds": empty["uncovered_feeds"]}
    return {key: empty[key] for key in ("state", "reason", "uncovered_feeds") if key in empty}


def stop_without_validator(parser, error):
    if error.name != "jsonschema":
        raise error
    parser.exit(2, "오류: 진료일 응답에 필요한 jsonschema 패키지가 설치되어 있지 않습니다.\n")


def run_dated_response(args, phrase, *, published_inputs=None):
    from drug_criteria.contracts.coverage_dates import today_kst
    from drug_criteria.contracts.source_authorization import content_hash
    from drug_criteria.search.permit_crosswalk import ProductCrosswalk
    from drug_criteria.search.response import assemble_response, criterion_evidence, published_response_inputs
    from drug_criteria.storage.product_identity import read_permit_link_inputs

    site = args.site or search_records.PUBLIC
    data = args.response_data or DATA
    coverage = published_inputs.coverage if published_inputs else search_records.read_published_coverage(site)[0]
    parsed = parse_query(phrase, args.date or "")
    day = parsed["day"] or (search_records.published_request_day(site, today_kst()) if published_inputs
                            else coverage.get("as_of") or today_kst())
    if published_inputs:
        lookup = published_inputs.lookup
        rows, feeds = published_response_inputs(published_inputs.criteria, coverage, published_inputs.origins)
        relations, verified = {}, ()
    else:
        try:
            reviewed = read_reviewed_hira(data)
        except (KeyError, TypeError, ValueError) as error:
            print(f"경고: 검토된 HIRA 스냅샷을 확인할 수 없습니다. {error}", file=sys.stderr)
            reviewed = None
        rows, feeds = search_records.read_response_inputs(data, coverage, reviewed_hira=reviewed)
        relations, verified, rows = response_relations(data, rows)
        published = search_records.read_published_indexes(site)
        lookup = published_lookup(site, published[1]) if published else None
    candidates = lookup_candidates(lookup, parsed["literal"])
    series = tuple(dict.fromkeys(args.response_series or search_records.RESPONSE_CRITERION_FEEDS))
    query = parsed["literal"] if published_inputs or parsed["inline"] or parsed["filters"] else phrase
    facets = {**{key: getattr(args, key) for key in ("area", "type", "cancer", "line") if getattr(args, key)},
              **parsed["filters"]}
    request = {"query": query, "date": day,
               "filters": {"series": list(series), "state": ["시행 중"] if args.in_force else [], **facets},
               "mode": "lexical_only", "build": coverage.get("build_id") or content_hash(feeds),
               "session": "cli", "generation": 1}
    dated_facets = {row["revision_id"]: (criterion_facets(row["published_record"])
                    if "published_record" in row else response_facets(row)) for row in rows} if facets else {}
    trusted = criterion_evidence(request, rows, feeds, relations=relations, verified=verified,
                                 lexical_rank=candidates.semantic, facets=dated_facets)
    response = assemble_response(request, trusted, relations=relations, verified=verified)
    print(json.dumps(response, ensure_ascii=False))
    if args.response_details:
        permits, _, _, _ = published_permits(site / "mfds/search-index.json", parsed["query"], {})
        if permits and (data / "hira_products.manifest.json").is_file():
            products, evidence, observations, rules = read_permit_link_inputs(data)
            crosswalk = ProductCrosswalk(products, evidence, observations, rules)
            permits = response_permits(parsed["query"], permits, products, crosswalk)
            if "mfds" not in feeds or feeds["mfds"].get("ledger_missing"):
                permits = [(item, None, url) for item, _, url in permits]
        else:
            permits = [(item, None, url) for item, _, url in permits]
        print(render_response_details(response, trusted, permits), file=sys.stderr)


class SearchArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "오류: 명령줄 인수가 올바르지 않습니다. 사용법은 `python search.py --help`로 확인하세요.\n")


class KoreanHelpFormatter(argparse.HelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, "사용법: ")


def main() -> None:
    prog = f"python -m {__spec__.name}" if __name__ == "__main__" and __spec__ else Path(sys.argv[0]).name
    parser = SearchArgumentParser(prog=prog, description="급여기준 변경 이력을 검색합니다.",
                                  add_help=False, formatter_class=KoreanHelpFormatter)
    parser.add_argument_group("위치 인수").add_argument(
        "terms", metavar="검색어", nargs="*", help="검색할 기준명·성분명·제품명 또는 문구")
    options = parser.add_argument_group("선택 인수")
    options.add_argument("-h", "--help", action="help", help="도움말을 표시하고 종료")
    options.add_argument("--no-open", action="store_true", help="HTML 보고서를 브라우저에서 열지 않음")
    options.add_argument("--site", type=Path, help="검색할 로컬 게시 빌드 경로")
    options.add_argument("--date", metavar="YYYYMMDD", help="대상 자료의 진료일")
    options.add_argument("--material-mode", choices=("dated", "all"), default="", help="치료재료 품명 검색 범위")
    options.add_argument("--material-page", type=int, help="치료재료 품명 색인의 페이지 번호 (0부터)")
    for facet, label in (("area", "대상 영역"), ("type", "자료 종류"), ("cancer", "암종"), ("line", "치료차수")):
        options.add_argument("--" + facet, help=label)
    options.add_argument("--in-force", action="store_true", help="진료일에 시행 중인 급여기준 (마지막 확인일 뒤의 진료일은 그때까지 확인한 이력으로 판단)")
    options.add_argument("--labels", action="store_true", help="약제 기준에 연결된 식약처 허가사항과 확인일 표시")
    options.add_argument("--json", action="store_true", help="검색 결과를 JSON으로 출력")
    options.add_argument("--response", action="store_true", help="진료일과 근거를 검증한 기준 응답을 JSON으로 출력")
    options.add_argument("--response-data", type=Path, help="진료일 응답에 사용할 원장 및 수집 기록 경로")
    options.add_argument("--response-series", action="append", choices=search_records.RESPONSE_CRITERION_FEEDS,
                         help="진료일 응답에 포함할 기준 계열")
    options.add_argument("--response-details", action="store_true", help="진료일 기준과 허가 조회를 표준 오류에 표시")
    args = parser.parse_args()
    if args.material_page is not None and args.material_page < 0:
        parser.error("--material-page")
    if args.date:
        try:
            parse_date(args.date)
        except ValueError as error:
            parser.exit(2, f"오류: {error}\n")
    terms = [collapse_search_whitespace(" ".join(args.terms))]
    if not search_phrase(terms):
        parser.exit(2, "오류: 검색어가 필요합니다.\n")
    published_inputs = None
    if not (args.response and args.response_data is not None):
        try:
            published_inputs = published_dated_inputs(args.site or search_records.PUBLIC)
        except ModuleNotFoundError as error:
            stop_without_validator(parser, error)
        except (OSError, ValueError) as error:
            parser.exit(2, f"오류: {error}\n")
    if args.response:
        try:
            run_dated_response(args, terms[0], published_inputs=published_inputs)
        except ModuleNotFoundError as error:
            stop_without_validator(parser, error)
        except (OSError, ValueError) as error:
            parser.exit(2, f"오류: {error}\n")
        return
    try:
        if args.site or published_inputs:
            published = search_records.read_published_indexes(
                args.site or search_records.PUBLIC, coverage=published_inputs.coverage if published_inputs else None)
            if published is None:
                raise RuntimeError("지정한 경로의 게시 색인을 읽을 수 없습니다.")
            source, everything = "게시 색인", published[0]
            index_hashes = published[1]
        else:
            snapshot = search_records.search_records()
            source = "게시 색인" if snapshot.published else "SQLite 검색 DB"
            if snapshot.fallback is not None:
                print(_WARNINGS[snapshot.fallback], file=sys.stderr)
            everything = snapshot.records
            index_hashes = snapshot.index_hashes
    except RuntimeError as exc:
        parser.exit(2, f"오류: {exc}\n")
    lookup = published_inputs.lookup if published_inputs else published_lookup(args.site, index_hashes)
    phrase = search_phrase(terms)
    parsed = parse_query(phrase, args.date or "")
    target_root = args.site or search_records.PUBLIC
    try:
        phrase, target_day, stage4b_targets = resolve_published(target_root, phrase, args.date or "", lookup=lookup)
        terms = [phrase]
    except (OSError, ValueError, KeyError, TypeError):
        target_day, stage4b_targets = "", []
        print("경고: 치료재료·행위 대상 자료를 확인할 수 없습니다.", file=sys.stderr)
    try:
        if published_inputs:
            coverage, members = published_inputs.coverage, published_inputs.members
        else:
            coverage, members = search_records.read_published_coverage(target_root)
    except (OSError, ValueError, KeyError, TypeError):
        if args.json:
            parser.exit(2, "오류: 수록 범위 자료를 확인할 수 없습니다.\n")
        coverage, members = {}, {}
        print("경고: 수록 범위 자료를 확인할 수 없습니다.", file=sys.stderr)
    target_day = target_day or parsed["day"] or coverage.get("as_of", "")
    dated_states, empty = {}, None
    filters = {**{key: getattr(args, key) for key in ("area", "type", "cancer", "line") if getattr(args, key)},
               **parsed["filters"]}
    if published_inputs:
        criteria = published_inputs.criteria
        if index_hashes.get("search-index.json") != published_inputs.lookup["index_sha256"]:
            parser.exit(2, "오류: 진료일 검색 색인이 판본 출처와 일치하지 않습니다.\n")
        try:
            states, empty = dated_lane(published_inputs, target_day, filters)
        except (KeyError, TypeError, ValueError) as error:
            parser.exit(2, f"오류: 진료일 검색 상태를 확인할 수 없습니다. {error}\n")
        dated_states = {id(raw): states[position] for position, raw in enumerate(everything[:len(criteria)])
                        if position in states}
        uncovered = "해당일 확인 불가"
    material = material_context(target_root, phrase, target_day, args.material_mode, args.material_page)
    scope = scope_status(phrase, target_day, coverage.get("sources", []), stage4b_targets) if target_day else None
    # A cancer type or line typed in the query is a filter, not part of the product's name.
    named = parsed["literal"] if parsed["filters"] else phrase
    key, _ = product_query(named)
    products_index, product_problem = search_records.read_published_products(
        args.site, key=key, route=product_route(key, code_key(named)), exact_key=compact_name(named))
    if product_problem is not None or (products_index is not None and (
            not isinstance(products_index, dict) or products_index.get("version") != 1)):
        print("경고: 약가기준 품목 자료를 확인할 수 없습니다.", file=sys.stderr)
        products_index = None
    aliases = products_index["aliases"] if products_index else {}
    drugs = {}
    if products_index is None and product_problem is None:
        for word in beside_cancer(parsed["literal"]):
            shard, _ = search_records.read_published_products(
                args.site, key=product_query(word)[0], route=product_route(product_query(word)[0]), exact_key=compact_name(word))
            if ingredient := shard and not shard.get("ordinary") and shard["aliases"].get(product_query(word)[0]):
                drugs[word] = ingredient
    posted_codes = criterion_code_postings(everything)
    # A criterion that prints the code itself is found by the code.
    typed_code = code_key(parsed["literal"])
    names = {**(coded_names(products_index) if typed_code and not posted_codes.get(typed_code)
                and not (lookup or {}).get("codes", {}).get(typed_code) else {}), **aliases}
    pair = None if aliases.get(product_query(parsed["literal"])[0]) else procedure_name(parsed["literal"], lookup)
    procedure = {"english": pair[0], "korean": pair[1]} if pair else None
    effective = with_ingredients(parsed["literal"], drugs) if drugs else criteria_phrase(parsed["literal"], names, lookup)
    brand = brand_query(products_index, named)
    typed = typed_name(parsed["literal"], aliases, lookup)
    # A criterion for the drug itself writes the name that was typed, and may not say the ingredient: 갑상선암 타이로젠.
    spoken = " ".join(drugs) or typed
    by_key: dict[str, list[dict]] = {}
    records = []
    for raw in everything:
        if not raw.get("role"):
            record = search_records.coverage_record(raw, members) if coverage else raw
            if published_inputs:
                state, label, applies = dated_states.get(id(raw), (uncovered, uncovered, False))
                standing = "시행 중" if applies else state
                rank = care_state(record, target_day) if standing == uncovered else standing
                record = {**record, "care_state": state, "care_label": label, "standing": standing, "rank_state": rank}
            elif coverage:
                state = care_state(record, target_day)
                record = {**record, "care_state": state, "standing": standing_state(record, state, target_day)}
            by_key.setdefault(record["key"], []).append(record)
            if matches(record, effective) or brand and title_names_brand(record["title"], brand[0]) or writes_name(record, typed):
                records.append(record)
    # Documents match only the typed spacing, so a joined word is looked for joined as well.
    joined = [parsed["literal"]] if compact_name(parsed["literal"]) == compact_name(effective) else []
    documents = [record for record in everything if record.get("role") and any(matches(record, words) for words in (effective, *joined))]
    oncology = bool(filters.get("cancer") or filters.get("line"))

    def permitted(facets):
        return not args.in_force and all(facet_matches(facets, key, value) for key, value in filters.items())
    assignments = {row["item_id"]: row["member_id"] for row in stage4b_targets
                   if row["namespace"] == "criterion" and "assignment_key" in row}
    navigational = {row["item_id"]: row["member_id"] for row in stage4b_targets if row["namespace"] == "criterion"}
    code = code_key(effective)
    candidates = lookup_candidates(lookup, effective, posted_codes.get(code, ()), spoken)
    if published_inputs and not (records or brand or assignments or navigational):
        candidates = benefit_candidates(lookup, effective, candidates, (row for editions in by_key.values() for row in editions))
    records_of = lambda key: by_key.get(key, [])

    def qualifies(record):
        if args.in_force and not stands(record):
            return False
        facets = criterion_facets(record)
        return all(facet_matches(facets, key, value) or key == "type" and value == "급여기준 (전체)"
                   for key, value in filters.items())

    finder_keys, finder_files = search_records.read_published_finder(target_root)
    # Under a filter a criterion that writes the words is the answer.
    if finder_files:
        shown = {row["key"] for editions in by_key.values() for row in editions if qualifies(row)} if filters else set()
        found = [] if filters and any(map(qualifies, records)) else find(
            finder_phrase(phrase), finder_files, passes=lambda position: not filters or finder_keys[position] in shown)
        candidates = replace(candidates, found=tuple(finder_keys[position] for position in found))
    if coverage and target_day and not (brand or assignments or navigational or any(
            qualifies(record) and named_in_force(record, effective) for record in records)):
        silent = lookup if not any(map(qualifies, records)) else None
        shown = [row for editions in by_key.values() for row in editions if qualifies(row)]
        phrases = [effective, *filter(None, [parsed["literal"] if drugs else typed])]
        if silent and candidates.found:
            candidates = near_candidates(silent, candidates.found, phrases, candidates, shown)
        else:
            candidates = text_candidates(silent, phrases, title_candidates(silent, effective, candidates, shown), shown)
    if coverage and target_day:
        criterion_groups = rank_published(records, effective, candidates, records_of, brand=brand,
                                          assignments=assignments, qualifies=qualifies, code=code, navigational=navigational, typed=typed)
    else:
        criterion_groups = rank_criteria(records, effective, candidates, records_of, brand=brand)
    all_products = product_results(products_index, phrase) if not oncology else []

    def found_permits():
        if (oncology or not permitted({'area': '약제', 'type': '식약처 허가 품목'})
                or re.fullmatch(r'[가-힣]\d{1,4}(?:[가-힣0-9-]|\([가-힣0-9]+\))*', parsed['literal'])):
            return [], [], False, set()
        return published_permits(target_root / 'mfds/search-index.json', phrase, aliases)

    def typed_word(typed, word):
        typed = unicodedata.normalize("NFKC", typed)
        at = typed.lower().find(word)
        return word if at < 0 else typed[at:at + len(word)]

    def count_word(word):
        products, _ = search_records.read_published_products(
            args.site, key=product_query(word)[0], route=product_route(product_query(word)[0]), exact_key=compact_name(word))
        word_aliases = products["aliases"] if products else {}
        term, word_typed = criteria_phrase(parse_query(word)["literal"], word_aliases, lookup), typed_name(word, word_aliases, lookup)
        word_brand = brand_query(products, word)
        related = lookup_candidates(lookup, term).relations
        return word, len({key for key, editions in by_key.items() for record in editions if qualifies(record)
                          and (key in related or matches(record, term) or writes_name(record, word_typed)
                               or word_brand and title_names_brand(record["title"], word_brand[0]))})

    words = [] if stage4b_targets or all_products or any(group.tier != "semantic" for group in criterion_groups) else (
        [(typed_word(" ".join(args.terms), word), count) for word, count in
         offered_words([count_word(word) for word in search_words(lookup, effective)], len(by_key))])
    if words and found_permits()[0]:
        words = []
    products = all_products if permitted({"area": "약제", "type": "약가기준 품목"}) else []
    documents = documents if not oncology and permitted({"type": "관련 고시문 및 첨부자료"}) else []
    document_groups = group_documents(documents)
    show_targets = filters.get('area', '약제') == '약제' and not oncology
    drug_targets = published_targets(args.site, phrase) if show_targets else []
    requested, dose = product_query(phrase)
    if show_targets and not drug_targets and not code_key(phrase) and all_products:
        for row in product_groups(all_products)[0][1][:24]:
            drug_targets = published_targets(args.site, row['insurance_code'])
            if drug_targets:
                name = row["name"]
                matched = product_name_matches(name, requested) and (not dose or product_dose_matches(name, dose))
                reason = f"품목 일치: {name.split('_(', 1)[0]}" if matched else ""
                drug_targets = [{**target, "reason": reason} for target in drug_targets]
                break
    try:
        labels = search_records.published_labels(args.site or search_records.PUBLIC, criterion_groups, target_day or "") if args.labels else {}
    except (OSError, ValueError):
        parser.exit(2, "오류: 게시된 허가사항을 확인할 수 없습니다.\n")
    if args.json:
        displayed_query = (parsed["literal"] if parsed["filters"] and parsed["literal"] else
                           parsed["query"] if parsed["inline"] else " ".join(args.terms).strip())
        action_context = {"date": target_day, "q": displayed_query, **filters}
        if args.material_mode:
            action_context["mode"] = args.material_mode
        if args.in_force:
            action_context["in_force"] = "1"
        permits, permit_strengths, permit_summary, permit_brands = found_permits()
        routes, sections = visible_routes(stage4b_targets, criterion_groups, filters, args.in_force)
        can_browse = material is not None and not args.in_force and not any(filters.get(key) for key in ("type", "cancer", "line"))
        scope = scope if can_browse else None
        alternate_links = []
        if can_browse:
            if ((not scope or scope["source_id"] != "38049") and filters.get("area", "치료재료") == "치료재료"
                    and not any(row["namespace"] == "3074384" or row["namespace"] == "28658" and row.get("scope") == "item"
                                for row in routes)):
                params = {"q": phrase}
                if args.material_mode:
                    params["mode"] = args.material_mode
                alternate_links.append(dated_path("targets/material.html?" + urlencode(params), target_day))
            alternate_links.extend(row["path"] for row in stage4b_targets if row["namespace"] == "fee_lookup"
                                   and filters.get("area", row["area"]) == row["area"])
        named_codes = products_index["names"].get(product_query_key(phrase, aliases), ()) if products_index else ()
        price_lead, price_other, price_archive, price_brand = price_groups(products, named_codes, phrase)
        sections, jumps = result_layout(sections, criterion_groups, price_lead, price_other, price_archive, price_brand,
                                        price_brand in permit_brands, permits, permit_summary, documents, drug_targets,
                                        scope, alternate_links, bool(permits) and not filters)
        print(json.dumps({**({"permit_labels": labels} if args.labels else {}), "procedure_name": procedure, "build_id": coverage.get("build_id"), "query": parsed, "date": target_day,
                          "groups": [rendered_group(group, phrase, action_context) for group in criterion_groups], "material": material,
                          "routes": [result_route(row) for row in routes], "navigation_routes": stage4b_targets, "drug_targets": drug_targets,
                          "products": products, "permits": sorted(permits), "permit_strengths": permit_strengths,
                          "drug_target_actions": [[row["id"], carried_action(
                              Path(row["path"]).relative_to(target_root).as_posix(), action_context)] for row in drug_targets],
                          "hira_products": [[row["insurance_code"], bool(dose and product_dose_matches(row["name"], dose)),
                                             row.get("criterion_path")] for _, group in price_lead + price_other + price_archive for row in group],
                          "scope": scope, "filters": filters, "complete": True,
                          **({"criteria_state": criteria_state(criterion_groups, empty)} if empty is not None else {}),
                         "section_order": sections, "words": words, "jumps": jumps, "alternate_links": alternate_links, "documents": [[str(row["sequence"]), row["role"], row["ordinal"], " ".join(row["title"].split()),
                              group[0].get("source_page") if str(group[0]["sequence"]).startswith("mohw-") and group[0].get("source_page")
                              else "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" + quote(str(group[0]["sequence"]), safe="")]
                            for group in document_groups for row in group]},
                         ensure_ascii=False))
        return
    direct = [group for group in criterion_groups if group.tier != "semantic"]
    similar = len(criterion_groups) - len(direct)
    criteria = [record for group in direct for record in group.records]
    print(f"검색 출처: {source}")
    if target_day:
        print(f"진료일: {date_label(target_day)}")
    stage4b_targets = filtered_routes(stage4b_targets, filters, args.in_force)
    exact_routes, exact_leads = exact_code_rows(stage4b_targets)
    leading_routes = exact_routes if exact_leads else []
    for target in leading_routes:
        print_stage4b_target(target_root, target)
    count_label = "수록 이력" if any(record.get("book_pages") for record in criteria) else "개정 이력"
    similar_label = f" · 유사 기준 {similar}개" if similar else ""
    print(f"검색어: {terms} — 급여기준 {len(direct)}개 · {count_label} {len(criteria)}건{similar_label} · "
          f"관련 문서 {len(documents)}건" + (f" · 약가기준 품목 {len(products)}개" if products else ""))
    if words:
        print("낱말로 찾기: " + ", ".join(f"{word} {count:,}개" for word, count in words))
    if pair:
        print(f"고시 영문 행위명: {pair[0]} → {pair[1]}")
    elif coded := not aliases and names.get(product_query(parsed["literal"])[0]):
        print(f"‘{parsed['literal']}’ → 성분명 ‘{coded}’")
    elif not aliases.get(product_query(parsed["literal"])[0]):
        for word, ingredient in drugs.items():
            if word != ingredient:
                print(f"‘{word}’ → 성분명 ‘{ingredient}’")
        for word, official in everyday_names(parsed["literal"]):
            print(f"‘{word}’ → 고시 용어 ‘{official}’")
        if part := cancer_part(parsed["literal"]):
            print(f"공고에는 {part[1]} 구분이 없어 {part[0]} 기준을 모두 보입니다.")
    if empty is not None and not criterion_groups:
        from drug_criteria.search.response import empty_state_line
        print(f"\n{empty_state_line(empty, published_inputs.coverage['response_feeds'])}")
    for position, group in enumerate(criterion_groups):
        items = group.records
        newest = items[0]
        label = f" · {TIER_LABELS[group.tier]}" if group.tier in TIER_LABELS else ""
        if group.tier == "semantic" and position == len(direct):
            print(f"\n{SIMILAR_NOTE}")
        print(f"\n== {newest['title'][:80]}{label}")
        if bundle := labels.get(newest["key"]):
            print("  식약처 허가사항", bundle.get("label", ""), bundle.get("target", ""))
            for item in bundle["items"]:
                print(item["name"], permit_detail_url(item["item_seq"]))
                for title, field in (("효능·효과", "efficacy"), ("용법·용량", "usage")):
                    if revision := item[field]:
                        print(title, "식약처 공개 자료", revision[0][:10], "확인")
                        print(revision[1])
                    else:
                        print(title, "선택한 진료일까지 확인한 자료가 없습니다.")
        if group.match_type:
            if summary := group_summary(group):
                print(f"  {summary}")
        if newest.get("series_label"):
            print(f"  {series_name(newest['series_label'])}")
        for record in items:
            label = action_label(record["action"])
            if "care_state" in record:
                print(f"  진료일 상태 · {record.get('care_label') or record['care_state']}")
                if record["care_state"] == "시행 중":
                    if record.get("coverageMember", {}).get("claims_state") == "unavailable":
                        print("      검토한 산정 근거를 불러오지 못했습니다.")
                    print_reviewed_claims(record.get("coverageMember", {}).get("claims", []))
            if record.get("series"):
                facts = [revision_date(record), notice_heading(record), *series_evidence(record, date_label)]
                if record.get("notice_url"):
                    facts.append(record["notice_url"])
                if record.get("book_pages"):
                    facts.extend((book_page_label(record), record["source_url"]))
                elif not record.get("notice_url"):
                    facts.append(label)
                    if record.get("attachment_name"):
                        facts.append(attachment_label(record))
                print("  " + " · ".join(filter(None, facts)))
                for line in notice_history_lines(record, date_label):
                    print("    " + line)
                for article in record.get("addendum", ()):
                    print("    부칙 " + article)
            else:
                print(f"  {revision_header(record['effective_date'], record['notice_number'])} · {label}")
                if record.get("stay"):
                    print("  " + stay_line(record["stay"], date_label))
    for target in drug_targets:
        reason = f" · {target['reason']}" if target["reason"] else ""
        print(f"약제 정보: {target['label']} ({target['level']}){reason}")
        print(f"  {target['label']} {TARGET_LINK}: {target['path']}")
    for target in stage4b_targets:
        if target not in leading_routes:
            print_stage4b_target(target_root, target)
    if scope:
        print(f"수록 범위 · {scope['state']} · {scope['url']}")
    if material and not any(row["namespace"] == "3074384" or row["namespace"] == "28658"
                            and row.get("scope") == "item" for row in stage4b_targets):
        params = {"q": phrase}
        if material["chosen"]:
            params["mode"] = material["chosen"]
        browse = "targets/material.html?" + urlencode(params)
        source_mode = "날짜별" if material["mode"] == "dated" else "전체 품목명"
        print(f"치료재료 품명에서 검색 ({source_mode}) → {target_root / dated_path(browse, target_day)}")
    if material:
        for row in material["rows"]:
            print(f"  {row['code']} · {row['name']} · {row['state']}")
    grouped_products = product_groups(products)
    print_products(grouped_products)
    if documents:
        print(f"\n관련 고시문 및 첨부자료 {len(documents)}건")
        for items in document_groups:
            head = items[0]
            roles = " ".join(action_label(role) for role in sorted({record["role"] for record in items}, key=role_rank))
            print(f"\n  {revision_header(head['effective_date'], head['notice_number'])} · {roles}")
            for record in items:
                print(f"    [{action_label(record['role'])}] {record.get('source_name') or record['title']}")

    out = DATA / f"report_{re.sub(r'[^A-Za-z0-9가-힣]+', '_', '_'.join(terms))[:50]}.html"
    try:
        latest = search_records.latest_notice()
        restored = search_records.restore_truncated_bodies([*documents, *(record for group in criterion_groups
                                                                           for record in group.records)])
        report_groups, position = [], len(documents)
        for group in criterion_groups:
            report_groups.append(CriterionGroup(group.tier, restored[position:position + len(group.records)]))
            position += len(group.records)
        out.write_text(build_html_report(terms, restored[:len(documents)], latest, criterion_groups=report_groups,
                                         products=grouped_products, lead_products=False,
                                         stage4b_targets=stage4b_targets,
                                         stage4b_site_url=target_root.resolve().as_uri()), encoding="utf-8")
    except OSError:
        parser.exit(2, f"오류: HTML 보고서를 저장할 수 없습니다: {out}\n")
    print(f"\nHTML 보고서: {out}")
    if not args.no_open:
        try:
            webbrowser.open(out.as_uri())
        except Exception:
            pass


def print_reviewed_claims(claims):
    def sentence_key(row):
        return (row.get("group", ""), row["label"], row["source"], row.get("related_source"),
                None if "item" in row else row["scope"])

    heading = ""
    for (group_title, label, citation, related, _), rows in groupby(claims, key=sentence_key):
        if group_title and group_title != heading:
            print(f"    {group_title}")
        heading = group_title
        notice, attachment, _, table, row, url = citation
        statement = "\n    ".join(label.splitlines())
        print(f"    {statement}")
        for claim in rows:
            if item := claim.get("item"):
                print(f"      - {item}")
        print(f"      제{notice}호 · 첨부 {attachment} · 표 {table} · 행 {row} · {url}")
        if related:
            related_notice, related_attachment, _, related_table, related_row, related_url = related
            print(f"      참조 조항 · 제{related_notice}호 · 첨부 {related_attachment} · "
                  f"표 {related_table} · 행 {related_row} · {related_url}")


def print_stage4b_target(root, target):
    heading, lines = stage4b_target_lines(target)
    print(heading)
    for label, address in lines:
        location = address if address.startswith("https://") else root / address
        print(f"  {label} · {location}")


def print_products(groups: list[tuple[str, list[dict]]]) -> None:
    for ingredient, products in groups:
        if len(products) == 1:
            heading = f"{products[0]['name']} · {products[0]['insurance_code']}"
        else:
            label = products[0]["ingredient_name"] or ingredient.partition(":")[2] or ingredient
            heading = f"{label} · {len(products):,}개 품목"
        print(f"\n== {heading} · 약가기준")
        for product in products[:PRODUCT_CARD_PREVIEW]:
            print(f"  {product['name']} · " + " · ".join(product_facts(product)))
            if product.get("criterion_title"):
                print(f"  급여기준 {product['criterion_title']} · {product['criterion_path']}")


if __name__ == "__main__":
    sys.argv[0] = "python -m drug_criteria.cli.search"
    main()
