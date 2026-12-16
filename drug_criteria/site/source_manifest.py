import json
import re
from hashlib import sha256
from html import unescape
from urllib.parse import parse_qsl, urlsplit

from collections import Counter, defaultdict

from drug_criteria.contracts.criterion_codes import criterion_citations, published_citations
from drug_criteria.contracts.criteria_constants import MAX_BODY_CHARS
from drug_criteria.contracts.criterion_text import criterion_text
from drug_criteria.contracts.site_series import BOOK_PAGE_OFFSETS, HIRA_BOOK_URLS, SERIES_FIELDS
from drug_criteria.contracts.onc_titles import ONC_SECTION_ALIASES
from drug_criteria.contracts.public_search import ALIAS_ITEMS, SEEG_ITEM, TAVI_ITEMS, TAVI_NEW, TAVI_OLD, WART_ITEM, reviewed_claims, verified_cell
from drug_criteria.contracts.stage4b import CLASS_PATTERN, FEE_LOOKUP, MATERIAL_SOURCE, OPERATIONS, RIGHTS, class_root, exact_key
from drug_criteria.infra.common import is_official_https_url


MANIFEST_PATH = "coverage/stage5-sources.json"
HIRA_LINK_SERIES = {"hira_onc": "hira-oncology", "hira_guideline": "hira-guideline"}
SOURCE_POLICY = {
    "version": 2,
    "mohw_benefit": {
        "reuse": "저작권법 제7조제2호",
        "roles": {"title": ["lexical", "result_label"], "assignment": ["exact_route"],
                  "proof": ["date_state", "result_label"], "body": ["lexical", "snippet", "download"],
                  "claim": ["typed_evidence"]},
    },
    "mohw_drug": {"reuse": "저작권법 제7조제2호", "roles": {
        "title": ["lexical", "result_label", "term_posting", "passage"],
        "heading": ["lexical", "snippet", "term_posting", "passage"],
        "body": ["lexical", "snippet", "download", "vocabulary", "term_posting", "passage"],
        "proof": ["date_state", "result_label"], "alias": ["lexical", "result_label", "term_posting"],
    }},
    "mohw_notice": {"reuse": "저작권법 제7조제2호", "roles": {
        "title": ["lexical", "result_label"], "body": ["lexical", "snippet", "download"],
        "table": ["snippet", "download"],
    }},
    "reviewed_qa": {"reuse": "검토된 공개 질의응답", "roles": {
        "title": ["lexical", "result_label"], "body": ["lexical", "snippet", "download"],
        "table": ["snippet", "download"], "attribution": ["result_label", "download"],
    }},
    "mohw_relation": {"reuse": "저작권법 제7조제2호", "roles": {
        "endpoint": ["relation"], "attributes": ["relation"], "locator": ["relation"], "quote": ["relation"],
        "interval": ["relation"], "candidate": ["relation"],
    }},
    "hira_relation": {"reuse": "공식 출처 링크", "roles": {
        "endpoint": ["relation"], "locator": ["relation"], "interval": ["relation"], "candidate": ["relation"],
    }},
    "hira_faq": {"reuse": "공식 출처 링크", "roles": {"title": ["result_label"], "link": ["result_label"]}},
    "hira_drug": {"reuse": "검토된 약제 기준 스냅샷", "roles": {
        "title": ["lexical", "result_label", "term_posting", "passage"],
        "heading": ["lexical", "snippet", "term_posting", "passage"],
        "body": ["lexical", "snippet", "download", "vocabulary", "term_posting", "passage"],
        "alias": ["lexical", "result_label", "term_posting"],
    }},
    "hira_onc": {"reuse": "공식 출처 링크", "roles": {"title": ["lexical", "result_label"], "link": ["result_label"],
                                                  "alias": ["lexical", "result_label"]}},
    "hira_guideline": {"reuse": "공식 출처 링크", "roles": {"title": ["lexical", "result_label"], "link": ["result_label"]}},
    "3074384": {"reuse": "제3자 권리 포함", "roles": {"code": ["exact_route"], "name": ["exact_route", "browse"],
                                               "link": ["result_label"]}},
    "15021028": {"reuse": "제3자 권리 포함", "roles": {"code": ["exact_route"], "link": ["result_label"]}},
    "15074794": {"reuse": "제3자 권리 포함", "roles": {}},
}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def content_hash(value):
    return sha256(encoded(value)).hexdigest()


def proof_cell(member, proof):
    checksum = proof.get("attachment_sha256") or ""
    ordinal = proof.get("attachment_ordinal")
    locator = proof.get("locator")
    if not re.fullmatch(r"[a-f0-9]{64}", checksum) or type(ordinal) is not int or ordinal <= 0 or not locator:
        return None
    return {"member": member["revision_id"], "attachment_sha256": checksum,
            "attachment": ordinal, "locator": locator, "checked_through": proof["checked_through"]}


def permit_assignment(member):
    return member["kind"] == "operative" and any(proof_cell(member, proof) for proof in member["proof"])


LAW_PATH = re.compile(r"/(?:LSW/)?admRul(?:Ls)?InfoP\.do")
HIRA_BOOK = re.compile(r"/ebooksc/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.pdf")
HIRA_NOTICE = re.compile(r"/(?:bbsDummy\.do|rc/drug/insuadtcrtr/bbsView\.do)")
LOCATOR_NUMBERS = {"table", "page", "row", "instruction", "child", "cell", "control", "paragraph", "outer_row", "section",
                   "column", "last_page", "slot", "occurrence"}
LOCATOR_LISTS = {"cells", "rows", "container", "continuations"}
LOCATOR_OBJECTS = {"comparison", "new", "old"}
LOCATOR_ARTIFACT = re.compile(r"(?:onc|guideline)/(?:attachments/[0-9]+-[0-9]+\.bin|[A-Za-z0-9_-]+\.pdf)")


def official_receipt_url(source, url, member=None):
    if source in {"3074384", "15021028"}:
        return url == (MATERIAL_SOURCE if source == "3074384" else FEE_LOOKUP)
    address = urlsplit(url)
    path = address.path
    try:
        pairs = parse_qsl(address.query, strict_parsing=True, keep_blank_values=True)
    except ValueError:
        return False
    query = dict(pairs)
    if len(query) != len(pairs):
        return False

    def numeric(*fields):
        return all(re.fullmatch(r"[0-9]+", query.get(field, "")) for field in fields)

    if source.startswith("mohw_"):
        return (is_official_https_url(url, "law.go.kr") and LAW_PATH.fullmatch(path)
                and query.keys() == {"admRulSeq"} and numeric("admRulSeq") and not address.fragment)
    if source == "reviewed_qa" and is_official_https_url(url, "mohw.go.kr"):
        return (path == "/board.es" and not address.fragment
                and query.keys() == {"mid", "bid", "act", "list_no"}
                and (query["mid"], query["bid"], query["act"]) == ("a10409020000", "0026", "view")
                and numeric("list_no"))
    if not is_official_https_url(url, "hira.or.kr"):
        return False
    if source == "hira_drug":
        return (path == "/rc/insu/insuadtcrtr/InsuAdtCrtrPopup.do" and not address.fragment
                and query.keys() == {"mtgHmeDd", "mtgMtrRegSno", "sno"}
                and len(query["mtgHmeDd"]) == 8 and numeric("mtgHmeDd", "mtgMtrRegSno", "sno"))
    if HIRA_BOOK.fullmatch(path) and source in {"hira_onc", "hira_guideline", "hira_relation"}:
        return not query and bool(re.fullmatch(r"page=[1-9][0-9]*", address.fragment))
    if address.fragment or not numeric("brdBltNo") or query.get("brdScnBltNo") != "4":
        return False
    if source == "hira_guideline":
        return (path == "/rc/drug/insuadtcrtr/bbsView.do"
                and query.keys() == {"pgmid", "brdScnBltNo", "brdBltNo", "isPopupYn"}
                and (query["pgmid"], query["isPopupYn"]) == ("HIRAA030069000410", "Y"))
    if path != "/bbsDummy.do" or query.keys() != {"pgmid", "brdScnBltNo", "brdBltNo"}:
        return False
    if source == "hira_faq":
        return query["pgmid"] == "HIRAA030023080000" and member == content_hash(["hira_faq", query["brdBltNo"]])
    return source in {"hira_onc", "hira_relation", "reviewed_qa"} and query["pgmid"] == "HIRAA030023010000"


def typed_locator(locator):
    if type(locator) is int and locator >= 0:
        return locator
    if isinstance(locator, str) and locator:
        return {"identifier_sha256": content_hash(locator)}
    if isinstance(locator, (tuple, list)):
        return [typed_locator(value) for value in locator]
    if isinstance(locator, dict):
        projected = {}
        for key, value in locator.items():
            if key in LOCATOR_NUMBERS and type(value) is int and value >= 0:
                projected[key] = value
            elif key in LOCATOR_LISTS and isinstance(value, list):
                projected[key] = typed_locator(value)
            elif key in LOCATOR_OBJECTS and isinstance(value, dict):
                projected[key] = typed_locator(value)
            elif key == "artifact" and isinstance(value, str) and (value in HIRA_BOOK_URLS or LOCATOR_ARTIFACT.fullmatch(value)):
                projected[key] = value
            elif key == "block" and isinstance(value, str) and value:
                projected["block_sha256"] = content_hash(value)
            elif key == "kind" and value in {"tableCell"}:
                projected[key] = value
            else:
                raise ValueError("게시 출처 위치에 허용되지 않은 필드가 있습니다.")
        return projected
    raise ValueError("게시 출처 위치 형식이 올바르지 않습니다.")


def source_receipt(series, artifact, edition, locator, member, role, url, value, state):
    rule = SOURCE_POLICY[series]
    grants = rule["roles"].get(role)
    address = urlsplit(url)
    if (not grants or not re.fullmatch(r"[a-f0-9]{64}", artifact) or not locator
            or not official_receipt_url(series, url, member)):
        raise ValueError("검색 자료의 게시 출처 또는 필드 사용 범위를 확인할 수 없습니다.")
    field = {"publisher": (value.get("publisher") if role == "attribution" else
                           "보건복지부" if series.startswith("mohw_") or address.hostname == "www.mohw.go.kr"
                           else "건강보험심사평가원"),
             "source": series, "edition": edition, "artifact_sha256": artifact, "locator": typed_locator(locator),
             "member": member, "role": role, "url": url, "attribution": edition,
             "reuse": rule["reuse"], "necessary": True,
             "date_proof": state, "reviewed_id": member, "publication_scope": "검색 공개판",
             "allowed_artifacts": grants, "field_sha256": content_hash(value)}
    return content_hash(field), field


def verify_book_fields(row):
    aliases = ONC_SECTION_ALIASES.get(row["title"], "") if row["series"] == "hira_onc" else ""
    if (not row.get("link_only") or row.get("body") or row.get("table_views")
            or row.get("aliases", "") != aliases or not row.get("source_url") or not row.get("title")
            or set(row.get("cited_codes", ())) - set(criterion_citations(row["title"], "", row["notice_number"]))):
        raise ValueError("심평원 링크 자료에 게시 권한이 없는 검색 필드가 있습니다.")
    return aliases


def provider_receipts(stage, save):
    material, fee = stage.material_receipt, stage.fee_receipt
    if (material.get("official_lookup") != MATERIAL_SOURCE or material.get("provider_fields") != ["mcatCd", "itmNm"]
            or fee.get("official_lookup") != FEE_LOOKUP or fee.get("provider_fields") != ["mdfeeCd"]):
        raise ValueError("관측 자료의 게시 필드 또는 출처가 일치하지 않습니다.")
    sources = [("3074384", stage.observed_materials, material["projection"]["sha256"], material["fetched_on_kst"],
                MATERIAL_SOURCE), *(("15021028", rows, artifact, edition, FEE_LOOKUP)
                                    for rows, artifact, edition in stage.fee_sources)]
    observed_fee = set()
    for series, rows, artifact, edition, url in sources:
        names = series == "3074384"
        if any(len(row) != 2 or not all(isinstance(field, str) and field.strip() for field in row)
               or (not names and row[0] not in OPERATIONS) for row in rows):
            raise ValueError("관측 자료에서 승인되지 않은 필드가 발견되었습니다.")
        if not names:
            observed_fee.update(map(tuple, rows))
        size = 1000
        for offset in range(0, len(rows), size):
            batch = rows[offset:offset + size]
            locator = [offset + 1, offset + len(batch)]
            values = {"code": [row[0] if names else row for row in batch], "link": url}
            if names:
                values["name"] = [row[1] for row in batch]
            for role, value in values.items():
                save(series, artifact, edition, locator, [series, *locator], role, url, value, None)
    if observed_fee != set(map(tuple, stage.fee_rows)):
        raise ValueError("수가 코드 게시 자료와 승인된 원천 자료의 합집합이 일치하지 않습니다.")


def artifact_scope(path):
    if (path in {"search-index.json", "documents-index.json", "search-lookup.json", "index.html",
                 "search-products.json"} or path.startswith(("criteria/", "annex/", "changes/", "search-products/", "mfds/"))):
        return "search"
    if path.startswith("coverage/"):
        return "coverage"
    if path.startswith("targets/"):
        return "targets"
    return None


def derivative(path, checksum, authority):
    kind = artifact_scope(path)
    return {"purpose": kind, "transform": f"{kind}-v1", "input_receipts_sha256": authority, "sha256": checksum}


def verify_search_projection(documents, names, headings, rows, *, criteria=None, source_documents=None,
                             paths=None, drug_editions=(), product_codes=(), presentation=None):
    expected = Counter()
    authorized = []
    for document in documents:
        version = document["version"]
        sequence = version["행정규칙일련번호"]
        attachments = {attachment["ordinal"]: attachment for attachment in document["attachments"]}
        for raw in document["entries"]:
            attachment = attachments[raw["attachment_ordinal"]]
            entry = criterion_text(raw, attachment)
            key, class_no = entry["block_identity"], entry["class_no"]
            text = entry.get("source_body", entry["body"])
            body = text[:MAX_BODY_CHARS] if class_no else text
            heading = entry["class_header"]
            if heading.strip() == f"[{class_no}]":
                heading = headings.get(class_no, heading)
            alias = entry.get("aliases")
            if not alias and class_no and (name := names.get(key)):
                alias = "\n".join((name["ingredient"], ", ".join(brand for brand, _ in name["brands"][:3]))).strip()
            fields = {"key": key, "title": entry["title"], "class_header": heading, "body": body,
                      "aliases": alias or "", "class_no": class_no, "sequence": sequence,
                      "source_sha256": attachment["sha256"], "ordinal": attachment["ordinal"], "series": entry.get("series")}
            expected[content_hash(fields)] += 1
            public = {"title": entry["title"], "body": body, "notice_number": version["발령번호"],
                      "effective_date": version["시행일자"], "sequence": sequence,
                      **(presentation(entry, body) if presentation else {})}
            if class_no:
                public.update(key=key, class_header=heading, class_no=class_no, action=entry["action"],
                              source_name=attachment["original_name"],
                              **{field: entry[field] for field in SERIES_FIELDS if field in entry})
                if (key, sequence) in drug_editions:
                    public["coverage_ordinal"] = attachment["ordinal"]
                if key in (paths or {}):
                    public["page_path"] = paths[key]
                if "hira_url" in attachment:
                    public["hira_url"] = attachment["hira_url"]
                if alias:
                    public["aliases"] = alias
                if codes := published_citations(criterion_citations(entry["title"], text, version["발령번호"]), product_codes):
                    public["cited_codes"] = codes
            else:
                public.update(ordinal=attachment["ordinal"], role=attachment["role"], **attachment.get("qa_source", {}))
                if attachment.get("qa_source", {}).get("has_source_figure"):
                    public["source_url"] = attachment["source_url"]
            if len(body) < len(text):
                public["truncated"] = True
            authorized.append((bool(class_no), public, attachment["sha256"], key))
    keys = ("key", "title", "class_header", "body", "aliases", "class_no", "sequence", "source_sha256", "ordinal", "series")
    actual = Counter(content_hash({key: row.get(key, "" if key == "aliases" else None) for key in keys}) for row in rows)
    if expected != actual:
        raise ValueError("검색 색인의 필드가 검토한 원본 자료와 일치하지 않습니다.")
    result = {}
    for path, raw, classed in (("search-index.json", criteria, True), ("documents-index.json", source_documents, False)):
        if raw is None:
            continue
        projections = [(value, source, key) for flag, value, source, key in authorized if flag == classed]
        if Counter(content_hash(value) for value, _, _ in projections) != Counter(map(content_hash, json.loads(raw))):
            raise ValueError("공개 검색 필드가 검토한 원본 투영과 일치하지 않습니다.")
        result[path] = sorted(([source, key, {field: content_hash(value) for field, value in row.items()}]
                                  for row, source, key in projections), key=encoded)
    return result


def approved_assignments(coverage, relations):
    authorized = {}
    members = {member["revision_id"]: member for member in coverage["benefit_members"]}
    for row in relations or ():
        subject, target = row["subject"], row["target"]
        code = target["id"]
        if (subject.get("series") == "mohw_benefit" and target.get("type") == "procedure_code"
                and row["kind"] == "applies_to" and row["status"] == "confirmed" and subject["id"] in members
                and CLASS_PATTERN.fullmatch(code) and (row["method"] == "title_code" or
                    subject.get("item_id") == "mohw_benefit:86a46d2b60af8092bfc736dd" and code == "자473가(1)(다)")):
            member = members[subject["id"]]
            if permit_assignment(member):
                authorized[exact_key(code), member["revision_id"]] = member
    child = members.get(TAVI_NEW)
    if child and child.get("valid_from") == "20260706" and verified_cell(child, TAVI_NEW) and permit_assignment(child):
        authorized["자658주1", TAVI_NEW] = child
    authorized.pop(("자658주1", TAVI_OLD), None)
    return authorized


def expected_criterion_routes(members, relations, issued):
    direct = defaultdict(set)
    for relation in relations or ():
        subject, target = relation["subject"], relation["target"]
        code = target["id"]
        if (subject.get("series") == "mohw_benefit" and target.get("type") == "procedure_code"
                and relation["kind"] == "applies_to" and relation["status"] == "confirmed"
                and CLASS_PATTERN.fullmatch(code)
                and (relation["method"] == "title_code" or (subject.get("item_id"), code) == (SEEG_ITEM, "자473가(1)(다)"))):
            direct[subject["id"]].add(code)
    expected = defaultdict(list)
    for member in members:
        revision, item = member["revision_id"], member["item_id"]
        codes = direct[revision].copy()
        if revision == TAVI_NEW and member["valid_from"] == "20260706" and verified_cell(member, TAVI_NEW):
            codes.add("자658주1")
        keys = {alias for alias, target in ALIAS_ITEMS.items() if target == item}
        if item == WART_ITEM:
            keys.add("사마귀제거술")
        if item in TAVI_ITEMS:
            keys.add("TAVI")
            if codes.intersection({"자658주", "자658주1"}):
                keys.add("자658")
        if revision == TAVI_OLD and "자658주" in codes:
            keys.add("자658주1")
        if "Detachable coil" in member["title_display"]:
            keys.add("Detachable coil")
        keys.update(class_root(code) for code in codes - {"자658주", "자658주1", "자658주2"})
        for key in {exact_key(code) for code in keys | codes}:
            expected[key, item].append({**member, **({"issued_code": key} if (key, revision) in issued else {})})
    return {key: {"namespace": "criterion", "area": members[0]["domain"], "item_id": key[1], "revisions": members}
            for key, members in expected.items()}


def verify_exact_projection(rows, coverage, relations, data):
    authorized = approved_assignments(coverage, relations)
    expected_criteria = expected_criterion_routes(coverage["benefit_members"], relations, authorized)
    fees = Counter()
    endpoints = {row["scope"]: row["endpoint"] for row in data.fee_receipt["operations"]}
    materials = Counter()
    for code, packed in rows.items():
        for row in packed:
            if isinstance(row, list):
                if row[0] == "a":
                    if len(row) != 3 or exact_key(row[1]) != code:
                        raise ValueError("치료재료 관측판의 게시 필드가 다릅니다.")
                    materials[row[1], row[2]] += 1
                elif row[0] not in {"m", "c"} or len(row) != 6:
                    raise ValueError("치료재료 정확 조회 행 형식이 다릅니다.")
                continue
            namespace = row["namespace"]
            if namespace == "criterion":
                expected = expected_criteria.pop((code, row.get("item_id")), None)
                if row != expected:
                    raise ValueError("정확 조회 기준의 필드 또는 조회 키가 검토한 원장과 다릅니다.")
            elif namespace == "3074384":
                raise ValueError("치료재료 관측판의 게시 필드가 다릅니다.")
            elif namespace == "15021028":
                operation, label = row["operation"], row["label"]
                if (operation not in endpoints or exact_key(label) != code or row != {
                    "namespace": "15021028", "operation": operation, "label": label, "area": "행위",
                    "path": FEE_LOOKUP, "source": FEE_LOOKUP, "state": "수가 코드 관측",
                    "locator": [endpoints[operation]], "observed": data.fee_receipt["fetched_on_kst"], "rights": RIGHTS,
                }):
                    raise ValueError("수가 코드 관측의 게시 필드가 다릅니다.")
                fees[operation, label] += 1
            elif namespace == "15074794":
                raise ValueError("공개 허용 범위 밖의 공급자 필드입니다.")
    if expected_criteria:
        raise ValueError("정확 조회 코드가 검토한 발급 코드와 일치하지 않습니다.")
    if materials != Counter(map(tuple, data.observed_materials)) or fees != Counter(map(tuple, data.fee_rows)):
        raise ValueError("정확 조회 관측판이 승인된 원천 행과 일치하지 않습니다.")
    return authorized


def verify_relation_book(view, locator):
    address = view.get("url", "")
    approved = HIRA_BOOK_URLS.get(locator.get("artifact")) if isinstance(locator, dict) else None
    if not approved and not HIRA_BOOK.fullmatch(urlsplit(address).path):
        return
    page = locator.get("page") if isinstance(locator, dict) else None
    if not approved or type(page) is not int or page < 1 or view.get("page") != page or address != f"{approved}#page={page}":
        raise ValueError("심평원 관계 링크가 검토한 책자와 PDF 쪽에 일치하지 않습니다.")



def verify_relation_evidence(row):
    certified = []
    for view, _, locator in row.get("source_cells", ()):
        verify_relation_book(view, locator)
        if HIRA_BOOK.fullmatch(urlsplit(view.get("url", "")).path):
            certified.append(content_hash(view))
    displayed = [content_hash(view) for view in row.get("evidence", ())
                 if HIRA_BOOK.fullmatch(urlsplit(view.get("url", "")).path)]
    if Counter(displayed) != Counter(certified):
        raise ValueError("대상 페이지의 심평원 관계 근거가 검토한 책자와 PDF 쪽에 일치하지 않습니다.")

def relation_receipts(relations, save):
    for row in relations:
        verify_relation_evidence(row)
        for view, checksum, locator in row["source_cells"]:
            if not view.get("url") or not checksum or not locator:
                continue
            series = "mohw_relation" if view.get("publisher") == "보건복지부" else "hira_relation"
            if series == "hira_relation" and ("quote" in view or row["attributes"]):
                raise ValueError("심평원 링크 근거에 게시 권한이 없는 관계 필드가 있습니다.")
            fields = {"locator": view, "interval": row["interval"],
                      "endpoint": [row["subject"], row["target"]]}
            if row["status"] == "candidate":
                fields["candidate"] = row["method"]
            if "quote" in view:
                fields["quote"] = view["quote"]
            if row["attributes"]:
                fields["attributes"] = row["attributes"]
            for role, value in fields.items():
                save(series, checksum, view.get("notice_no") or view.get("revision_id"), locator,
                     [row["id"], view["role"]], role, view["url"], value, row["interval"])


def verify_target_relations(targets, relations, routing):
    canonical, classes = routing["canonical"], routing.get("classes", {})
    allowed = {}
    for row in relations:
        verify_relation_evidence(row)
        endpoint = row["target"]
        code = endpoint["id"]
        identifiers = (classes.get(code) or (canonical.get(code, code),)) \
            if endpoint["type"] in {"ingredient", "ingredient_combination"} else (code,)
        allowed[row["id"]] = {content_hash({**row, "target": {**endpoint, "id": identifier}})
                              for identifier in identifiers}
    for target in targets.values():
        for lane in ("applies", "regimens", "related", "candidates"):
            for row in target[lane]:
                if content_hash(row) not in allowed.get(row["id"], ()):
                    raise ValueError("대상 페이지의 관계 끝점 또는 근거가 검토한 관계와 일치하지 않습니다.")


def manifest(coverage, criteria_bytes, *, index=(), stage=None, faq=(), relations=(), field_bindings=None):
    receipts = {}

    def save(*args):
        identifier, receipt = source_receipt(*args)
        receipts[identifier] = receipt

    for member in coverage["benefit_members"]:
        for proof in member["proof"]:
            cell = proof_cell(member, proof)
            if cell is None:
                continue
            for role, value in (("title", member["title_display"]), ("proof", cell)):
                identifier, receipt = source_receipt(
                    "mohw_benefit", cell["attachment_sha256"], member["notice_number"],
                    [cell["attachment"], cell["locator"]], cell["member"], role,
                    member["official_url"], value, cell["checked_through"])
                receipts[identifier] = receipt
    sources = {source["id"]: source for source in coverage["sources"]}
    hira_index = {(row["series"], row["key"], row["sequence"]): row for row in index
                  if row.get("series") in HIRA_LINK_SERIES}
    for row in json.loads(criteria_bytes):
        series = row.get("series")
        if series not in HIRA_LINK_SERIES:
            continue
        aliases = verify_book_fields(row)
        edition = sources[HIRA_LINK_SERIES[series]]
        locator = row.get("book_pages")
        if locator and row["source_url"].partition("#")[0] == edition["edition_url"]:
            if urlsplit(row["source_url"]).fragment != f"page={locator[0] + BOOK_PAGE_OFFSETS[series]}":
                raise ValueError("심평원 책자 링크가 검토한 페이지와 일치하지 않습니다.")
            artifact, edition_name = edition["edition_sha256"], edition["edition"]
        else:
            proof = hira_index.get((series, row["key"], row["sequence"]))
            if (not proof or proof.get("source_url") != row["source_url"] or proof["title"] != row["title"]
                    or not row["notice_number"]):
                raise ValueError("심평원 링크 공고의 원본과 검색 투영이 일치하지 않습니다.")
            artifact, edition_name = proof["source_sha256"], row["notice_number"]
            locator = [proof["ordinal"], row["key"]]
        fields = [("title", row["title"]), ("link", row["source_url"])]
        if aliases:
            fields.append(("alias", aliases))
        for role, value in fields:
            save(series, artifact, edition_name, locator, [row["key"], row["sequence"]],
                 role, row["source_url"], value, None)
    for row in index:
        series = row.get("series")
        if series in HIRA_LINK_SERIES:
            continue
        if not row["class_no"]:
            reviewed = bool(row.get("publisher"))
            series = "reviewed_qa" if reviewed else "mohw_notice"
            url = row.get("source_page") or (
                "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" + str(row["sequence"]))
            locator = [row.get("source_ordinal") or row["ordinal"], row["key"]]
            fields = {"title": row["title"], "body": row["body"]}
            if row.get("table_views"):
                fields["table"] = row["table_views"]
            if reviewed:
                fields["attribution"] = {"publisher": "보건복지부" if row["publisher"] == "mohw.go.kr"
                                         else "건강보험심사평가원", "attribution": row.get("attribution", "")}
            for role, value in fields.items():
                save(series, row["source_sha256"], row["notice_number"] or str(row["sequence"]), locator,
                     [row["key"], row["sequence"]], role, url, value, None)
            continue
        if not series:
            series = "hira_drug" if row.get("hira_url") else "mohw_drug"
        roles = SOURCE_POLICY[series]["roles"]
        url = row.get("source_url") or row.get("hira_url") or (
            "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" + str(row["sequence"]))
        for role, field in (("title", "title"), ("heading", "class_header"), ("body", "body"), ("alias", "aliases")):
            if role in roles and row.get(field):
                save(series, row["source_sha256"], row["notice_number"] or str(row["sequence"]),
                     [row["ordinal"], row.get("source_locator") or row["key"]], [row["key"], row["sequence"]],
                     role, url, row[field], None)
    for member in coverage.get("date_members", ()):
        for proof in member["proof"]:
            if cell := proof_cell(member, proof):
                save("mohw_drug", cell["attachment_sha256"], member["notice_number"],
                     [cell["attachment"], cell["locator"]], cell["member"], "proof",
                     member["official_url"], cell, cell["checked_through"])
    if stage is not None:
        provider_receipts(stage, save)
    claims = reviewed_claims(coverage)
    if claims != coverage.get("reviewed_claims", {}):
        raise ValueError("구조화한 청구 근거가 검토한 셀과 일치하지 않습니다.")
    for member, rows in claims.items():
        for row in rows:
            edition, attachment, checksum, table, number, url = row["source"]
            save("mohw_benefit", checksum, edition, [attachment, table, number], member,
                 "claim", url, row, None)
    for (code, revision), member in approved_assignments(coverage, relations).items():
        for proof in member["proof"]:
            if cell := proof_cell(member, proof):
                value = {"code": code, "effective": [member["valid_from"], member["valid_to"]],
                         "unverified_from": member["unverified_from"], "locator": cell["locator"]}
                save("mohw_benefit", cell["attachment_sha256"], member["notice_number"],
                     [cell["attachment"], cell["locator"]], revision, "assignment", member["official_url"],
                     value, cell["checked_through"])
    relation_receipts(relations, save)
    for row in faq:
        member = content_hash(["hira_faq", str(row["id"])])
        for role in ("title", "link"):
            save("hira_faq", row["detail_sha256"], row["posted"], [member, role], member,
                 role, row["url"], row["url"] if role == "link" else row[role], None)
    return encoded({"version": 2, "build_id": coverage["build_id"], "policy_sha256": content_hash(SOURCE_POLICY),
                    "criteria_sha256": sha256(criteria_bytes).hexdigest(), "receipts": receipts,
                    "field_bindings": field_bindings or {}})


def target_heading_receipt(page, approved_label):
    match = re.search(r"<main><h1>([^<>]*)</h1>", page)
    if not match or unescape(match[1]) != approved_label:
        raise ValueError("약제 대상 페이지 제목에 검토한 원천 식별이 없습니다.")
    return content_hash(["target-label", approved_label])


def derivative_groups(value):
    groups = {}
    for name, purposes in {
        "search": {"lexical", "snippet", "download", "term_posting", "result_label"},
        "coverage": {"date_state", "result_label", "typed_evidence"},
        "targets": {"exact_route", "browse", "date_state", "result_label", "typed_evidence", "relation"},
    }.items():
        groups[name] = sorted(identifier for identifier, row in value["receipts"].items()
                              if purposes.intersection(row["allowed_artifacts"]))
    return groups


def bind_artifacts(source, paths, stage4b_fields=None, target_headings=None):
    value = json.loads(source)
    groups = derivative_groups(value)
    digests = {key: content_hash(rows) for key, rows in groups.items()}
    value["input_receipt_groups"] = groups
    if stage4b_fields:
        value["stage4b_fields"] = stage4b_fields
    if target_headings:
        value["target_heading_receipts"] = target_headings
    value["derivatives"] = {path: derivative(path, checksum, digests[kind])
                            for path, checksum in paths.items() if (kind := artifact_scope(path))}
    return encoded(value)


def validate_artifacts(value, approved):
    groups = derivative_groups(value)
    digests = {key: content_hash(rows) for key, rows in groups.items()}
    expected = {path: derivative(path, checksum, digests[kind]) for path, checksum in approved.items()
                if path != MANIFEST_PATH and (kind := artifact_scope(path))}
    field_sets = value.get("stage4b_fields", {})
    scoped = {path for path in expected if path.startswith(("targets/exact/", "targets/browse-rows/"))}
    if scoped and "build_id" in value and (field_sets.keys() != scoped or any(
        section.get("output_sha256") != approved[path] or not section.get("fields")
        or any(not re.fullmatch(r"[a-f0-9]{64}", checksum) for checksum in section["fields"].values())
        for path, section in field_sets.items()
    )):
        raise ValueError("정확 조회 또는 품명 조각의 필드 영수증이 누락되었습니다.")
    headings = {path for path in expected if path.startswith('targets/drug/') and path.endswith('.html')}
    if value.get('stage4b_fields') and headings and value.get('target_heading_receipts', {}).keys() != headings:
        raise ValueError('약제 대상 제목 영수증이 누락되었습니다.')
    if value.get("input_receipt_groups") != groups or value.get("derivatives") != expected:
        raise ValueError("게시 파일의 원천 필드와 산출물 영수증이 일치하지 않습니다.")
