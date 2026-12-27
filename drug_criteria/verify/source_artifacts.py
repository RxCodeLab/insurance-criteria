import binascii
import re
from base64 import b64decode
from datetime import date
from hashlib import sha256
from pathlib import Path

from drug_criteria.contracts.hira_products import insurance_code, product_route
from drug_criteria.contracts.source_authorization import require_product_permit_grant, valid_reviewed_claim


PINNED_FAMILIES = frozenset({
    "annex-pages", "criterion-pages", "coverage-json", "coverage-page", "catalog", "changes", "home", "crawler",
    "static", "exact-shells", "exact-scripts", "mfds-index", "reviewed-claims-script",
})
RECEIPT_IDENTIFIER = re.compile(rb"(?<![a-z0-9])[a-f0-9]{64}(?![a-z0-9])", re.I)
ENCODED_RUN = re.compile(rb"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{96,}")
DICTIONARY_FIELDS = ("entp_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "withdrawn")
MFDS_FIELDS = {"build", "content_group", "detail_version", "item_name", "item_seq", "revision_count", *DICTIONARY_FIELDS}
RESPONSE_FIELDS = frozenset({"response_feed_runs", "response_index_sha256", "response_origins_sha256", "response_spec"})


def audit_copy(raw, identifiers):
    signatures = (
        (b'"policy_sha256"', b'"criteria_sha256"', b'"receipts"'),
        (b'"audit_sha256"', b'"tree_sha256"', b'"code_sha256"'),
        (b'"field_bindings"', b'"pinned_artifacts"'),
        (b'"search-index.json"', b'"documents-index.json"', b'"criterion-search"'),
    )
    return (any(match[0].lower() in identifiers for match in RECEIPT_IDENTIFIER.finditer(raw))
            or any(all(key in raw for key in signature) for signature in signatures))


def verify_public_payload(path, raw, identifiers):
    if audit_copy(raw, identifiers):
        raise ValueError("비공개 출처 감사 자료가 게시 트리에 있습니다.")
    if Path(path).suffix not in {".html", ".json", ".js", ".txt", ".xml"}:
        return
    for match in ENCODED_RUN.finditer(raw):
        run = match[0]
        if len(run) >= 4096:
            if (path == "index.html" and raw[:match.start()].endswith(b'<meta name="document-grams" content="')
                    and re.fullmatch(rb"[A-Za-z0-9+/]{7776}", run)
                    and raw[match.end():match.end() + 2] == b'">'):
                continue
            raise ValueError("게시 파일에 인가되지 않은 긴 인코딩 자료가 있습니다.")
        if not run.startswith((b"7b", b"7B", b"5b", b"5B", b"ey", b"W3", b"Wy")):
            continue
        try:
            decoded = (binascii.unhexlify(run) if re.fullmatch(rb"[a-fA-F0-9]+", run)
                       else b64decode(run + b"=" * (-len(run) % 4), altchars=b"-_", validate=True))
        except (ValueError, binascii.Error):
            continue
        if audit_copy(decoded, identifiers):
            raise ValueError("인코딩한 비공개 출처 감사 자료가 게시 트리에 있습니다.")


def array(value, predicate):
    return isinstance(value, list) and all(predicate(item) for item in value)


def string(value):
    return isinstance(value, str)


def natural(value):
    return type(value) is int and value >= 0


def strings(value, size):
    return isinstance(value, list) and len(value) == size and all(map(string, value))


def mapping(value, predicate):
    return isinstance(value, dict) and all(predicate(item) for item in value.values())


def digest(value):
    return string(value) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def route_digest(value):
    return string(value) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def product_link(value):
    return (isinstance(value, list) and len(value) in (3, 4) and all(map(string, value[:2] + value[3:]))
            and array(value[2], string))


def product_query(value):
    return (isinstance(value, list) and len(value) == 7 and value[4] in (0, 1) and all(map(string, (*value[:3], value[5])))
            and (not value[2] or digest(value[2])) and array(value[3], string) and array(value[6], string))


def valid_product_index(path, data, raw):
    if path == "search-products.json":
        return data.keys() == {"routes", "version"} and data["version"] == 2 and mapping(data["routes"], route_digest)
    family = path.split("/")[1]
    fields = {"rows", "links", "criteria"} | ({"queries"} if family == "names" else set())
    return (data.keys() - {"permits"} == fields and array(data["rows"], lambda row: strings(row, 12))
            and mapping(data["criteria"], lambda row: strings(row, 2)) and mapping(data["links"], product_link)
            and ("permits" not in data or (bool(data["permits"]) and mapping(data["permits"], permit_seq)))
            and (family != "names" or mapping(data["queries"], product_query))
            and (family != "groups" or sha256(raw).hexdigest() == Path(path).stem))


def permit_seq(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{9}", value))


def authorized_product_permits(authority):
    require_product_permit_grant()
    fields = ("edi", "maker", "name_core", "moieties", "route", "form", "strengths")
    approved = {}
    for code, link in authority.items():
        if (not insurance_code(code) or link["insurance_code"] != code or link["record"] != "permit_link"
                or link["status"] != "exact" or link["reasons"] != [] or not permit_seq(link["item_seq"])):
            raise ValueError("약가기준 품목의 허가 연결이 정확 연결 인가와 일치하지 않습니다.")
        checks = link["compatibility"]
        if (tuple(check["field"] for check in checks) != fields or any(check["state"] != "agree" for check in checks)
                or checks[0]["product_value"] != code or code not in checks[0]["other_value"]
                or any(not check["other_value"] or check["product_value"] != check["other_value"] for check in checks[1:-1])
                or link["permit_route"] != checks[4]["other_value"]
                or not link["strength_basis"]
                or any(entry["basis"] not in {"base", "salt"} for entry in link["strength_basis"])):
            raise ValueError("약가기준 품목의 허가 연결 근거가 인가와 일치하지 않습니다.")
        approved[code] = link["item_seq"]
    return approved


def verify_product_routes(routes, shards):
    """Every listed file is published with the listed content, and every name and code is in the file a search opens for it,
    with the products it names."""
    named = {route: checksum for route, (checksum, _, _) in shards.items() if not route.startswith("groups/")}
    groups = {query[2] for _, queries, _ in shards.values() for query in queries.values() if query[2]}
    if (routes.keys() != named.keys() or any(not named[route].startswith(pin) for route, pin in routes.items())
            or any(f"groups/{group}" not in shards for group in groups)
            or any(product_route(name) != route for route, (_, queries, _) in shards.items() for name in queries)
            or any(route not in {product_route("", code.lower()) for code in codes} for route, (_, _, products) in shards.items()
                   if route.startswith("codes/") for codes in products.items())
            or any(route and shards.get(route, (None, None, {}))[2].get(code) != ingredient for _, _, products in shards.values()
                   for code, ingredient in products.items() for route in (product_route("", code.lower()), product_route("", ingredient.lower())))
            or any(not set(query[3]) <= products.keys() | (shards[f"groups/{query[2]}"][2].keys() if query[2] else set())
                   for _, queries, products in shards.values() for query in queries.values())):
        raise ValueError("약가기준 검색 파일 목록이 게시한 파일과 일치하지 않습니다.")


def verify_product_permits(data, approved):
    allowed = {row[0]: approved[row[0]] for row in data.get("rows", ()) if row[0] in approved}
    if data.get("permits", {}) != allowed:
        raise ValueError("약가기준 품목의 허가 주소가 정확 연결 인가와 일치하지 않습니다.")
    return allowed


def valid_mfds_index(path, data):
    if path.startswith("mfds/grams/"):
        return data.keys() == {"build", "grams"} and string(data["build"]) and mapping(data["grams"], lambda slots: array(slots, natural))
    shared = data.get("item_seq")
    if not array(shared, natural) or not string(data.get("build")):
        return False
    block = path.startswith("mfds/blocks/")
    if data.keys() != MFDS_FIELDS | ({"row"} if block else {"dicts"}):
        return False
    numeric = {"content_group", "item_seq", "revision_count"} | ({"row"} if block else set(DICTIONARY_FIELDS))
    if not block and (not mapping(data["dicts"], lambda values: array(values, string))
                      or data["dicts"].keys() != set(DICTIONARY_FIELDS)):
        return False
    return all(array(data[field], natural if field in numeric else string) and len(data[field]) == len(shared)
               for field in data.keys() - {"build", "dicts"})


def known_records(items, keys):
    return array(items, lambda item: isinstance(item, dict) and item.keys() <= keys)


def coordinates(values):
    return array(values, natural) and len(values) == 2


def coverage_locator(locator):
    """Both columns of a comparison table, one row of the whole rule, rows of an annex table, the place of a part of an annex,
    or the number of an instruction.
    title_side says that the earlier column holds the title."""
    if not isinstance(locator, dict):
        return False
    if locator.keys() == {"instruction"}:
        return natural(locator["instruction"])
    if locator.keys() == {"occurrence"}:
        return natural(locator["occurrence"])
    if locator.keys() == {"rows", "table"}:
        return natural(locator["table"]) and array(locator["rows"], natural) and bool(locator["rows"])
    if "table" in locator:
        locator = {"new": locator}
    if locator.get("title_side", "old") != "old":
        return False
    locator = {side: region for side, region in locator.items() if side != "title_side"}
    if locator.keys() - {"comparison", "new", "old"}:
        return False
    return all(isinstance(region, dict) and region.keys() - {"detail_rows"} == {"cells", "rows", "table"}
               and coordinates(region.get("detail_rows", [0, 0]))
               and array(region["cells"], coordinates) and coordinates(region["rows"]) and natural(region["table"])
               for region in locator.values())


RESPONSE_FEED_NAMES = {"mohw_drug", "mohw_benefit", "hira_drug", "hira_onc", "hira_guideline", "mfds"}
RESPONSE_FEED_FIELDS = {"feed", "scope", "first_covered", "verified_through", "last_success", "holes", "historical",
                        "observed_days", "ledger_missing", "unplaced"}


def calendar_day(value):
    if not string(value) or re.fullmatch(r"[0-9]{8}", value) is None:
        return False
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError:
        return False
    return True


def response_feed(name, window):
    if (name not in RESPONSE_FEED_NAMES or not isinstance(window, dict) or window.keys() - RESPONSE_FEED_FIELDS
            or window.get("feed") != name):
        return False
    first, last = window.get("first_covered"), window.get("verified_through")
    holes, observed = window.get("holes"), window.get("observed_days", [])
    if not (calendar_day(first) and calendar_day(last) and first <= last and array(observed, calendar_day)
            and known_records(holes, {"from", "until"})):
        return False
    return (window.get("historical") in ("verified", "unknown") and string(window.get("scope", ""))
            and window.get("ledger_missing", True) is True
            and (window.get("unplaced") is None or type(window["unplaced"]) is int and window["unplaced"] >= 0)
            and ("last_success" not in window or calendar_day(window["last_success"]) and last <= window["last_success"])
            and all(calendar_day(hole.get("from")) and calendar_day(hole.get("until"))
                    and first <= hole["from"] <= hole["until"] <= last for hole in holes)
            and all(first <= day <= last for day in observed)
            and (window["historical"] == "verified" or bool(observed)))


def valid_coverage(data):
    members = {"item_id", "kind", "known_from", "notice_number", "official_url", "proof", "revision_id",
               "unverified_from", "valid_from", "valid_to", "successor", "predecessor"}
    sources = {"baseline_date", "collect_mode", "december_checked", "december_codes", "dependencies",
               "document_types", "domains", "edition", "edition_sha256", "edition_url", "feeds",
               "historical_windows", "history", "id", "label", "ledger_count", "ledger_unit", "official_url",
               "phase", "publish_mode", "published_count", "published_unit", "publisher", "reference_history",
               "regime", "reuse_basis", "scope_label", "status"}
    fields = {
        "benefit_members": members | {"conflicts", "domain", "moved_to", "page_path", "path_display", "title_display"},
        "date_members": members | {"action", "attachment_ordinal", "changed_by", "earlier_unknown", "ledger_revision_id", "partial", "supersedes"},
        "sources": sources,
    }
    response = RESPONSE_FIELDS
    if data.keys() - fields.keys() - response - {"as_of", "build_id", "response_feeds", "reviewed_claims", "schema_version"}:
        return False
    if data.keys() & response and not (
            data.keys() >= response | {"response_feeds"} and isinstance(data["response_spec"], dict)
            and all(isinstance(data[key], str) and re.fullmatch(r"[a-f0-9]{64}", data[key])
                    for key in ("response_index_sha256", "response_origins_sha256"))
            and isinstance(data["response_feed_runs"], list) and all(
                isinstance(run, list) and len(run) == 2 and all(type(value) is int for value in run)
                and run[0] >= -1 and run[1] > 0 for run in data["response_feed_runs"])):
        return False
    feeds = data.get("response_feeds", {})
    if not isinstance(feeds, dict) or not all(response_feed(name, window) for name, window in feeds.items()):
        return False
    if not all(known_records(data.get(key, []), allowed) for key, allowed in fields.items()):
        return False
    if any(not known_records(source.get("feeds", []), {"id", "label", "official_url", "role"})
           for source in data.get("sources", [])):
        return False
    revision = {"domain", "effective", "item_id", "page_path", "revision_id", "title_display"}
    for family in ("benefit_members", "date_members"):
        for member in data.get(family, []):
            proof = member.get("proof", [])
            if "changed_by" in member and not (member["changed_by"] and known_records(
                    member["changed_by"], {"effective", "notice_number", "official_url"})):
                return False
            anchors = [member[key] for key in ("predecessor", "successor") if key in member]
            if "moved_to" in member:
                if not array(member["moved_to"], lambda link: isinstance(link, dict)) or not member["moved_to"]:
                    return False
                anchors += member["moved_to"]
            if (not known_records(anchors, revision)
                    or not known_records(proof, {"attachment_ordinal", "attachment_sha256", "checked_through", "locator"})
                    or any(not coverage_locator(item.get("locator", {})) for item in proof)):
                return False
    return mapping(data.get("reviewed_claims", {}),
                   lambda claims: array(claims, valid_reviewed_claim))


def verify_pinned_format(path, family, raw, read_json):
    if family in {"criterion-pages", "annex-pages"}:
        markup = raw.lower()
        if (not markup.lstrip().startswith(b"<!doctype html>")
                or any(tag not in markup for tag in (b"<html", b"<head", b"<title>", b"<body", b"</html>"))):
            raise ValueError("기준 게시 페이지의 문서 형식이 올바르지 않습니다.")
    elif family in {"product-index", "mfds-index", "coverage-json"}:
        data = read_json(raw)
        if not isinstance(data, dict):
            valid = False
        elif family == "product-index":
            valid = valid_product_index(path, data, raw)
        elif family == "mfds-index":
            valid = valid_mfds_index(path, data)
        else:
            valid = valid_coverage(data)
        if not valid:
            label = "약가기준 검색 품목 그룹의 형식" if family == "product-index" else "고정 게시 자료의 형식"
            raise ValueError(f"{label}이 인가된 구조와 일치하지 않습니다.")
        return data
