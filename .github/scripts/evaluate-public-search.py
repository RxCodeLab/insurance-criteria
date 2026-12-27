import argparse
import gzip
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from jsonschema import Draft202012Validator

from drug_criteria.search.permit_crosswalk import replay_product_permits
from drug_criteria.contracts.coverage_dates import member_state, parse_date
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.source_authorization import SOURCE_POLICY, content_hash
from drug_criteria.search.evaluation import inventory_digest, release_inventory
from drug_criteria.search.indexes import document_grams
from drug_criteria.search.query_shape import parse_query
from drug_criteria.search.stage4b import material_browse_receipt
from drug_criteria.site.source_manifest import official_receipt_url
from drug_criteria.verify.source_release import tree_files, tree_identity, verified_release


ORACLE = Path("eval/public_search_v2.jsonl")
SCHEMA = ORACLE.with_suffix(".schema.json")
SCOPE = Path("eval/public_search_v2_scope.json")
# The compressed size of what a first visit downloads. A phone shows the first result after the home page and a few
# small files, and the other two follow. Raise a limit only with a measured first-result time under one second.
TRANSFER_LIMITS = {"index.html": 110_000, "search-index.json": 1_900_000, "search-lookup.json": 400_000}
# GitHub Pages takes a site of up to 1 GB. Before raising this, look for text that every page repeats.
SITE_LIMIT = 700_000_000
PINS = {
    ORACLE: "7acdfc8ce45eb060fa39abc7e1f4377de2c5ddb026542872e8557227c66495ae",
    SCHEMA: "76a4cba15565faced190294c7cf36046e58c2c2baaf8de1c4a8d08bb25ad373e",
    SCOPE: "9b49f6f14026f827f755d0152cce52502316db02b7025d31b16ddac3ce29d6ae",
}
HARD_GATES = ("code_priority", "wrong_applicable_edition", "unsupported_merge", "wrong_missing_status")


def checksum(data):
    return sha256(data).hexdigest()


def read_oracle():
    pinned = {}
    for path, expected in PINS.items():
        data = path.read_bytes()
        if checksum(data) != expected:
            raise ValueError("검색 평가 입력의 검토 지문이 다릅니다.")
        pinned[path] = data
    scope = json.loads(pinned[SCOPE])
    v1 = [json.loads(line) for line in Path("eval/queries_v1.jsonl").read_bytes().splitlines()]
    if (inventory_digest(v1) != scope["diagnostic_sha256"]
            or checksum(Path("eval/semantic_regression_v1.jsonl").read_bytes()) != scope["semantic_diagnostic"]["sha256"]
            or content_hash(SOURCE_POLICY) != scope["source_policy_sha256"]):
        raise ValueError("검색 평가의 기존 진단 질의 지문이 다릅니다.")
    inventory = release_inventory(v1)
    if not inventory["schema_valid"] or not all(result for key, result in inventory["checks"].items()
                                               if key != "mandatory_cases"):
        raise ValueError("기존 평가 질의의 분할 또는 범위가 다릅니다.")
    schema = Draft202012Validator(json.loads(pinned[SCHEMA]))
    labels = [json.loads(line) for line in pinned[ORACLE].splitlines()]
    for label in labels:
        schema.validate(label)
        parse_date(label["care_date"])
        if parse_query(label["query"])["query"] != label["normalized_input"]:
            raise ValueError("질의의 정규화 방식이 검토 입력과 다릅니다.")
    ids = [label["id"] for label in labels]
    if len(ids) != len(set(ids)) or not {f"A{number:03}" for number in range(1, 141)} <= set(ids):
        raise ValueError("검색 평가 질의 목록이 완전하지 않습니다.")
    keys = defaultdict(set)
    for label in labels:
        split = keys[label["split"]]
        split.add(("query", label["normalized_input"]))
        split.update(("target", row["target"]) for row in label["discovery"])
        split.update(("target", row["target"]) for row in label["forbidden"])
        for assertion in label["assertions"]:
            split.add(("target", assertion["target_id"]))
            if "assignment_key" in assertion:
                split.add(("assignment", tuple(assertion["assignment_key"])))
            if "source" in assertion:
                split.update(("attachment", proof["attachment_sha256"])
                             for proof in assertion["source"]["proof"] if proof.get("attachment_sha256"))
    if keys["tuning"] & keys["locked_regression"]:
        raise ValueError("평가 질의의 정규화 질의·대상·출처가 양쪽 분할에 겹칩니다.")
    return labels


def site_identity(site, files):
    identity = tree_identity(files)
    sizes = {name: len(gzip.compress((site / name).read_bytes(), 9, mtime=0)) for name in TRANSFER_LIMITS}
    over = [f"{name} {size:,}/{TRANSFER_LIMITS[name]:,}" for name, size in sizes.items() if size > TRANSFER_LIMITS[name]]
    print("압축 전송량", ", ".join(f"{name} {size:,}" for name, size in sizes.items()),
          f"· 사이트 전체 {identity['raw_bytes']:,}/{SITE_LIMIT:,}")
    if identity["raw_bytes"] > SITE_LIMIT or over:
        raise ValueError(f"게시 자료가 용량 한도를 넘습니다: {', '.join(over) or format(identity['raw_bytes'], ',')}")
    return {**identity, "lookup_gzip_bytes": sizes["search-lookup.json"]}


def read_sources(site, audit_dir, files, *, data_root=DATA):
    coverage_bytes = (site / "coverage/phase1.json").read_bytes()
    coverage = json.loads(coverage_bytes)
    home = (site / "index.html").read_text()
    if f'data-sha256="{checksum(coverage_bytes)}"' not in home:
        raise ValueError("검색 페이지와 수록 범위 지문이 다릅니다.")
    grams = document_grams((site / "documents-index.json").read_bytes())
    if f'<meta name="document-grams" content="{grams}">' not in home:
        raise ValueError("검색 페이지의 관련 문서 조회 범위가 문서 색인과 다릅니다.")
    proof = verified_release(site, audit_dir, files=files, data_root=data_root, permit_replay=replay_product_permits)
    return coverage, content_hash(proof)


def browse_rendering(receipt, day):
    rows = []
    for code, name, state, proof, last in receipt["rows"]:
        status = state
        if last:
            year, month, date = last[0][:4], last[0][4:6], last[0][6:]
            status += f" · {year}-{month}-{date}까지 {last[1]} 확인"
        rows.append([code, name, state, proof, last, f"{name} · {code}", status,
                     f"material.html?code={code}&date={day}"])
    return {**receipt, "rows": rows, "displays": max(1, (len(rows) + 31) // 32)}


def cli_response(site, label):
    command = [sys.executable, "-m", "drug_criteria.cli.search", "--site", str(site), "--no-open", "--json",
               "--date", label["care_date"]]
    if label["material_mode"] != "auto":
        command.extend(["--material-mode", label["material_mode"]])
    for facet, value in label["filters"].items():
        command.extend(["--" + facet, value])
    result = subprocess.run([*command, "--", label["query"]], capture_output=True, check=True, timeout=30)
    surface = json.loads(result.stdout)
    if label['id'] == 'A133':
        surface['material_browse'] = [browse_rendering(material_browse_receipt(site, 'catheter', day, mode), day)
                                      for day, mode in [('20210115', 'dated'), ('20261211', 'all')]]
    return surface


def cli_responses(site, labels, workers):
    """Keep subprocess timeouts and oracle order, bounding buffered responses."""
    if workers == 1:
        for label in labels:
            yield cli_response(site, label)
        return
    pending = deque()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for label in labels:
            pending.append(pool.submit(cli_response, site, label))
            if len(pending) == workers:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()


def edition(member):
    return str(member.get("id") or member.get("member_id") or "").rsplit(":", 1)[-1]


def all_members(surface):
    return [member for group in surface["groups"] for member in group["members"]]


def same_source(actual, expected):
    ref = [(row.get("attachment_sha256"), row.get("attachment_ordinal"), row.get("locator"))
           for row in expected["proof"]]
    return (actual["url"] == expected["url"] and actual.get("notice") == expected["notice"]
            and actual.get("effective") == (expected["effective"] or "")
            and ref == [(row.get("attachment_sha256"), row.get("attachment_ordinal"), row.get("locator"))
                        for row in actual.get("proof", [])])


def oncology_link_state(member, day, unknown):
    if member.get("booklet_url") and member["url"] == member["booklet_url"]:
        return not member["proof"] and not member.get("notice_period") and member["state"] == unknown
    if not member["url"] or urlsplit(member["url"]).path != "/bbsDummy.do" or not official_receipt_url(
            "hira_onc", member["url"]):
        return False
    period = member.get("notice_period")
    if not period:
        return not member["proof"] and member["state"] == unknown
    evidence = member["proof"]
    if period["kind"] not in {"operative", "deletion"} or (period["kind"] == "operative" and not evidence):
        return False
    return member["state"] == member_state(
        {**period, "valid_to": period["valid_to"] or None, "proof": evidence, "unverified_from": None}, day)


def compare_booklet_links(assertion, surface, day):
    members = [group["representative"] for group in surface["groups"]
               if group["representative"]["target"].startswith(assertion["target_id"] + ":")]
    actual = [member for member in members if member.get("booklet_url")]
    expected = {row["id"]: row for row in [*assertion["links"], *assertion["notice_only"]]}
    if (len(actual) != assertion["exact_count"] or len(members) - len(actual) != assertion["notice_only_count"]
            or len(members) != len(expected) or {member["target"] for member in members} != expected.keys()
            or not actual or actual[0]["target"] not in assertion["top_relevance"]
            or Counter(member["state"] for member in actual) != assertion["states"]):
        return False
    unknown = "해당일 확인 불가"
    for member in members:
        row = expected[member["target"]]
        period = row["notice_period"]
        if (not member["link_only"] or member["title"] != row["title"] or edition(member) != row["revision"]
                or member.get("booklet_url") != row["source"] or member["url"] != row["official_url"]
                or member.get("notice_period") != period or not oncology_link_state(member, day, unknown)):
            return False
        proof = [{"checked_through": row["checked_through"]}] if row["checked_through"] else []
        reviewed_state = member_state({**period, "valid_to": period["valid_to"] or None,
                                       "unverified_from": None, "proof": proof}, day) if period else unknown
        if member["state"] != reviewed_state:
            return False
    return True


def compare(assertion, surface, label, coverage):
    def matches(member):
        return (member["target"] == assertion["target_id"] and
                (assertion["public_member_id"] is None or edition(member) == assertion["public_member_id"])
                and member["state"] == assertion["expected_state"])

    members = all_members(surface)
    kind = assertion["kind"]
    if kind == "member":
        if assertion["required_lead"]:
            members = [surface["groups"][0]["representative"]] if surface["groups"] else []
        return any(matches(member) and same_source(member, assertion["source"]) for member in members)
    if kind == "forbidden_applicable":
        return not any(map(matches, members))
    if kind == "typed_claim":
        for member in filter(matches, members):
            for claim in member["claims"]:
                locator = claim["source"]
                if (claim["kind"], claim["value"], claim["unit"], claim["scope"], [*locator[:2], *locator[3:5]]) == (
                        assertion["claim_kind"], assertion["value"], assertion["unit"], assertion["scope"], assertion["locator"]):
                    return True
        return False
    if kind == "status":
        return surface.get("scope") == {
            "dependency": assertion["target_id"], "state": assertion["expected_state"],
            "source_id": assertion["source_id"], "url": assertion["url"],
        }
    if kind == "assignment":
        for route in surface.get("routes", []):
            proof = route.get("evidence") or route.get("proof") or route.get("last")
            if (route["namespace"] == assertion["assignment_key"][1] and route["label"] == assertion["target_id"]
                    and route["state"] == assertion["expected_state"] and proof and proof[2][:5] == assertion["source_locator"]
                    and (route.get("assignment_key") == assertion["assignment_key"] if assertion["active"]
                         else route.get("assignment_key") is None)):
                return True
        return False
    if kind == "route":
        routes = surface["routes"]
        position = assertion["position"]
        candidates = routes if position is None else routes[position:position + 1]
        expected = assertion["route"]
        winners = [route for route in candidates if canonical_route(route) == expected]
        return len(winners) == 1 and sum(route["namespace"] == expected["namespace"] and
            route["label"] == expected["label"] and route["state"] != expected["state"] for route in routes) == 0
    if kind == "rank":
        groups = [group["representative"] for group in surface["groups"]]
        sequence = [member["target"] for member in groups]
        for target, reviewed_id, state in assertion["leaders"]:
            if target not in sequence:
                return False
            position = sequence.index(target)
            if ((edition(groups[position]), groups[position]["state"]) != (reviewed_id, state)
                    or assertion["ordered_before"] not in sequence
                    or position >= sequence.index(assertion["ordered_before"])):
                return False
        return True
    if kind == "separate":
        found = []
        for target, reviewed_id in assertion["groups"]:
            positions = [index for index, group in enumerate(surface["groups"])
                         if group["representative"]["target"] == target
                         and any(member["target"] == target and edition(member) == reviewed_id for member in group["members"])]
            if len(positions) != 1:
                return False
            found.extend(positions)
        return len(set(found)) == len(found)
    if kind == "historical_match":
        return any(matches(group["representative"]) and edition(group["matched"]) == assertion["matched_id"]
                   and group["matched"]["state"] == assertion["matched_state"]
                   and group.get("heading_badge") is False and "이전 개정에 나옵니다" in group.get("summary", "")
                   and "종료" in group["summary"] for group in surface["groups"])
    if kind == "no_composite":
        if assertion.get("no_numeric"):
            scope_text = re.sub(r"^20[0-9]{2}년 환산지수는 이 사이트에 미수록\b", "", surface.get("scope_text", ""), count=1)
            scope_text = scope_text.replace("건강보험요양급여비용의 내역(38049) 원문", "", 1)
            if re.search(r"\d", scope_text):
                return False
            return not any(route["namespace"] in {"38049", "fee_lookup"} for route in surface["routes"]) and not any(
                claim["kind"] == "conversion_factor" for member in members for claim in member["claims"])
        if label["id"] == "A103" and not ({("36368", "V193"), ("43592", "250650"), ("43592", "250651")} <=
                                           {(row["namespace"], row["label"]) for row in surface["routes"]}):
            return False
        return all(not ({"child_service", "cancer_registration"} <= {claim["scope"] for claim in member["claims"]})
                   and not any(claim["kind"] == "combined_copay" for claim in member["claims"]) for member in members)
    if kind == "first_section":
        return surface.get("section_order", [])[:1] == [assertion["section"]]
    if kind == "link_set":
        return compare_booklet_links(assertion, surface, label["care_date"])
    if kind == "navigation":
        navigation = surface.get("navigation")
        if navigation:
            return (navigation["hash"] == assertion["fragment"] and navigation["anchor"]
                    and navigation["after_state"] == "시행 중"
                    and (not assertion["keep_date"] or navigation["date"] == label["care_date"]))
        # Editions of one criterion share a page, so the lead result itself reaches the other edition.
        lead = surface["groups"][0] if surface["groups"] else {"members": [], "path": ""}
        if (any(member_identity(row, assertion["target_id"], assertion["public_member_id"]) for row in lead["members"])
                and (not assertion["keep_date"] or "date=" + label["care_date"] in urlsplit(lead["path"]).query)):
            return True
        return any(urlsplit(link).fragment == assertion["fragment"].removeprefix("#")
                   and (not assertion["keep_date"] or "date=" + label["care_date"] in urlsplit(link).query)
                   for route in surface.get("navigation_routes", surface["routes"]) for key in ("successor", "predecessor")
                   if (link := route.get(key)))
    raise ValueError("평가 어댑터가 필수 단언 유형을 지원하지 않습니다.")


def canonical_route(route):
    return {**{key: route.get(key) for key in ("namespace", "label", "state", "assignment_key")},
            "evidence": route.get("evidence") or route.get("proof") or route.get("last") or
            next(iter(route.get("spans", [])), None)}


def route_destination(path):
    if not path:
        return None
    link = urlsplit(path)
    return (link.scheme, link.netloc, unquote(link.path), sorted(parse_qsl(link.query)), unquote(link.fragment))


def comparable(surface):
    def member(row):
        return {key: row.get(key) for key in ("target", "id", "state", "effective", "title", "url", "notice",
                                             "link_only", "proof", "claims", "booklet_url", "notice_period")}
    return (surface["date"], surface.get("scope"), surface["filters"], surface["complete"], surface["hira_products"], surface["permits"], surface["permit_strengths"],
            surface.get("material_browse"), surface["section_order"],
            [(identity, route_destination(path)) for identity, path in surface["drug_target_actions"]],
            [route_destination(path) for path in surface["jumps"]],
            [route_destination(path) for path in surface["alternate_links"]],
            [(canonical_route(row), row.get("item_id"), row.get("member_id"), route_destination(row.get("path")))
             for row in surface["routes"]], surface["documents"], [
        (route_destination(group["path"]), group["tier"], group["match"], group["heading_badge"], " ".join(group.get("summary", "").split())
         if group["tier"] != "semantic" else "", group["representative"]["id"], group["matched"]["id"],
         [member(row) for row in group["members"]])
        for group in surface["groups"]
    ])


def member_identity(member, target, reviewed_id=None):
    return (member["target"] == target or member["target"].partition(":")[2] == target) and (
        reviewed_id is None or edition(member) == reviewed_id)


def checks_for(label):
    yield "care_date", "date", None
    yield "unsupported_merge", "identity", None
    for index, forbidden in enumerate(label["forbidden"]):
        yield "wrong_applicable_edition", f"forbidden/{index}", forbidden
    for index, assertion in enumerate(label["assertions"]):
        yield assertion["gate"], f"assertion/{index}", assertion
    if label["id"] in {"A031", "A032", "A140"}:
        yield "code_priority", "lead", None
    if label["id"] in {"A031", "A032", "A034", "A136", "A137", "A140"}:
        for index, discovery in enumerate(label["discovery"]):
            if discovery["projection"] == "P":
                yield "coverage", f"discovery/{index}", discovery


def inventory(labels, cli_only=False):
    return [[label["id"], adapter, gate, check_id] for label in labels
            for adapter in (("cli",) if cli_only else ("cli", "browser", "both"))
            for gate, check_id, _ in ((("entry_point_parity", "parity", None),) if adapter == "both" else
                (("adapter", "receipt", None), *checks_for(label)))]


def check_surface(surface, label, coverage, check_id, witness):
    if check_id == "date":
        return surface["date"] == label["care_date"]
    if check_id == "identity":
        return all(member["target"] == group["representative"]["target"]
                   for group in surface["groups"] for member in group["members"])
    if check_id == "lead":
        return (bool(surface["groups"]) and surface["groups"][0]["tier"] == "exact_code"
                and surface.get("section_order", [])[:1] == ["sec-criteria"])
    if check_id.startswith("assertion/"):
        return compare(witness, surface, label, coverage)
    members = all_members(surface)
    if check_id.startswith("forbidden/"):
        if witness["surface"] != "applicable_results":
            raise ValueError("지원하지 않는 금지 결과 범위입니다.")
        return not any(member_identity(row, witness["target"], witness["member"])
                       and row["state"] == "시행 중" for row in members)
    return any(member_identity(row, witness["target"], witness["member"]) for row in members)


def public_edition_rank(surface, projection):
    for rank, group in enumerate(surface["groups"], 1):
        if any(member_identity(row, projection["target"], projection["member"]) for row in group["members"]):
            return rank
    return None


def evaluate(site, browser, labels, coverage, *, cli_only=False, cli_workers=1):
    opportunities, failures = Counter(), Counter()
    discovery, discovered = Counter(), Counter()
    encountered, problems = [], []
    edition_ranks = defaultdict(list)

    def check(ok, gate, label, adapter, check_id):
        opportunities[gate] += 1
        entry = [label, adapter, gate, check_id]
        encountered.append(entry)
        if not ok:
            failures[gate] += 1
            problems.append(entry)

    if not cli_only and set(browser) != {label["id"] for label in labels}:
        raise ValueError("브라우저 평가 행 목록이 다릅니다.")
    for label, local in zip(labels, cli_responses(site, labels, cli_workers), strict=True):
        identifier = label["id"]
        views = {"cli": local} if cli_only else {"cli": local, "browser": browser[identifier]}
        valid = {}
        for adapter, surface in views.items():
            valid[adapter] = bool(surface and surface.get("build_id") == coverage["build_id"] and not surface.get("error"))
            check(valid[adapter], "adapter", identifier, adapter, "receipt")
            for gate, check_id, witness in checks_for(label):
                check(valid[adapter] and check_surface(surface, label, coverage, check_id, witness),
                      gate, identifier, adapter, check_id)
            for projection in label["discovery"]:
                cell = adapter, label["area"], label["intent"], projection["projection"]
                discovery[cell] += 1
                if projection["projection"] == "P":
                    rank = public_edition_rank(surface, projection) if valid[adapter] else None
                    edition_ranks[adapter].append(rank)
                    found = rank is not None
                else:
                    found = valid[adapter] and any(member_identity(row, projection["target"]) for row in all_members(surface))
                if found:
                    discovered[cell] += 1
        if not cli_only:
            check(all(valid.values()) and (identifier != 'A133' or all(view.get('material_browse') for view in views.values()))
                  and comparable(views["browser"]) == comparable(local),
                  "entry_point_parity", identifier, "both", "parity")
    expected = inventory(labels, cli_only)
    if encountered != expected:
        raise ValueError("평가 단언 목록이 다릅니다.")
    gates = {name: {"opportunities": opportunities[name], "failures": failures[name]}
             for name in sorted(set(opportunities) | set(HARD_GATES))}
    success = not failures and all(opportunities[name] for name in HARD_GATES)
    return {"success": success, "mode": "cli-only" if cli_only else "paired", "gates": gates, "problems": problems,
            "inventory": expected, "fixture_count": len(labels),
            "public_editions": {
                adapter: {"total": len(ranks), "first": ranks.count(1), "missing": ranks.count(None),
                          "top_five": sum(rank is not None and rank <= 5 for rank in ranks)}
                for adapter, ranks in edition_ranks.items()},
            "discovery": [[*cell, discovered[cell], discovery[cell]] for cell in sorted(discovery)]}


def verify_verdict(receipt, labels, binding):
    expected = inventory(labels)
    counts = Counter(entry[2] for entry in expected)
    gates = {name: {"opportunities": count, "failures": 0} for name, count in counts.items()}
    return (receipt.get("binding") == binding and receipt.get("success") is True
            and receipt.get("mode") == "paired" and receipt.get("fixture_count") == len(labels)
            and receipt.get("inventory") == expected and receipt.get("gates") == gates
            and receipt.get("problems") == [] and all(counts[name] for name in HARD_GATES))


def implementation_identity():
    files = [Path(__file__), Path(".github/scripts/public-search-browser.cjs"),
             *sorted(Path("drug_criteria").rglob("*.py"))]
    return content_hash([(str(path), checksum(path.read_bytes())) for path in files])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--audit-dir", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--browser", type=Path)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--cli-only", action="store_true")
    parser.add_argument("--cli-workers", type=int, choices=range(1, 5), default=1)
    args = parser.parse_args()
    files = tree_files(args.site)
    identity = site_identity(args.site, files)
    coverage, release_digest = read_sources(args.site, args.audit_dir, files, data_root=args.data_dir)
    binding = {**identity, "build_id": coverage["build_id"], "oracle_sha256": PINS[ORACLE],
               "source_release_sha256": release_digest,
               "browser_adapter_sha256": checksum(Path("eval/public_search_browser.js").read_bytes()),
               "implementation_sha256": implementation_identity()}
    labels = read_oracle()
    if args.verify:
        receipt = json.loads(args.receipt.read_bytes())
        return 0 if verify_verdict(receipt, labels, binding) else 1
    if args.cli_only == bool(args.browser):
        parser.error("--cli-only 또는 --browser 중 하나가 필요합니다.")
    result = evaluate(args.site, {} if args.cli_only else json.loads(args.browser.read_bytes()), labels, coverage,
                      cli_only=args.cli_only, cli_workers=args.cli_workers)
    args.receipt.write_text(json.dumps({"binding": binding, **result}, ensure_ascii=False, indent=2) + "\n")
    summary = {"gates": result["gates"], "success": result["success"]}
    if result.get("public_editions"):
        summary["public_editions"] = result["public_editions"]
    if not result["success"]:
        summary["problems"] = result["problems"]
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print(f"게시 평가를 완료할 수 없습니다 ({type(error).__name__}).", file=sys.stderr)
        raise SystemExit(2) from None
