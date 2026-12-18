import binascii
import re
from base64 import b64decode
from hashlib import sha256
from pathlib import Path


from drug_criteria.contracts.source_authorization import REVIEWED_CLAIM_FIELDS


PINNED_FAMILIES = frozenset({
    "annex-pages", "criterion-pages", "coverage-json", "coverage-page", "changes", "home", "crawler",
    "static", "exact-shells", "exact-scripts", "mfds-index", "product-index", "reviewed-claims-script",
})
RECEIPT_IDENTIFIER = re.compile(rb"(?<![a-z0-9])[a-f0-9]{64}(?![a-z0-9])", re.I)
ENCODED_RUN = re.compile(rb"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{96,}")
DICTIONARY_FIELDS = ("entp_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "withdrawn")
MFDS_FIELDS = {"build", "content_group", "detail_version", "item_name", "item_seq", "revision_count", *DICTIONARY_FIELDS}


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


def product_link(value):
    return (isinstance(value, list) and len(value) in (3, 4) and all(map(string, value[:2] + value[3:]))
            and array(value[2], string))


def product_query(value):
    return (isinstance(value, list) and len(value) == 4 and all(map(string, value[:3]))
            and (not value[2] or digest(value[2])) and array(value[3], string))


def valid_product_index(path, data, raw):
    if path == "search-products.json":
        return data.keys() == {"routes", "version"} and data["version"] == 2 and mapping(data["routes"], digest)
    family = path.split("/")[1]
    fields = {"rows", "links", "criteria"} | ({"queries"} if family == "names" else set())
    return (data.keys() == fields and array(data["rows"], lambda row: strings(row, 12))
            and mapping(data["criteria"], lambda row: strings(row, 2)) and mapping(data["links"], product_link)
            and (family != "names" or mapping(data["queries"], product_query))
            and (family != "groups" or sha256(raw).hexdigest() == Path(path).stem))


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
    if not isinstance(locator, dict) or locator.keys() - {"comparison", "new", "old"}:
        return False
    return all(isinstance(region, dict) and region.keys() == {"cells", "rows", "table"}
               and array(region["cells"], coordinates) and coordinates(region["rows"]) and natural(region["table"])
               for region in locator.values())


def valid_reviewed_claim(claim):
    if not isinstance(claim, dict) or claim.keys() != REVIEWED_CLAIM_FIELDS:
        return False
    value, source = claim["value"], claim["source"]
    return (all(string(claim[key]) and claim[key] for key in ("kind", "scope", "label"))
            and (claim["unit"] is None or string(claim["unit"]))
            and (value is None or natural(value) or array(value, string))
            and isinstance(source, list) and len(source) == 6
            and string(source[0]) and re.fullmatch(r"[0-9]{4}-[0-9]+", source[0])
            and natural(source[1]) and source[1] > 0 and digest(source[2])
            and natural(source[3]) and natural(source[4])
            and string(source[5]) and re.fullmatch(r"https://www\.law\.go\.kr/admRulInfoP\.do\?admRulSeq=[0-9]+", source[5]))


def valid_coverage(data):
    members = {"item_id", "kind", "known_from", "notice_number", "official_url", "proof", "revision_id",
               "unverified_from", "valid_from", "valid_to", "successor", "predecessor"}
    sources = {"baseline_date", "collect_mode", "december_checked", "december_codes", "dependencies",
               "document_types", "domains", "edition", "edition_sha256", "edition_url", "feeds",
               "historical_windows", "history", "id", "label", "ledger_count", "ledger_unit", "official_url",
               "phase", "publish_mode", "published_count", "published_unit", "publisher", "reference_history",
               "regime", "reuse_basis", "scope_label", "status"}
    fields = {
        "benefit_members": members | {"conflicts", "domain", "page_path", "path_display", "title_display"},
        "date_members": members | {"action", "attachment_ordinal", "earlier_unknown", "ledger_revision_id", "partial", "supersedes"},
        "sources": sources,
    }
    if data.keys() - fields.keys() - {"as_of", "build_id", "reviewed_claims", "schema_version"}:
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
            anchors = [member[key] for key in ("predecessor", "successor") if key in member]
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
