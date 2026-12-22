import re
from collections import defaultdict
from functools import cache
from hashlib import sha256
from urllib.parse import parse_qs, unquote, urlsplit

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.contracts.stage4b import (
    FEE_LOOKUP, FEE_STATISTICS, MANIFEST_PATH, MATERIAL_LOOKUP, MATERIAL_SOURCE, OPERATIONS, compact, decode_exact_rows, decode_material_history, material_locator, name_key,
)
from drug_criteria.infra.common import validate_credential_urls
from drug_criteria.storage.search_records import read_published_stage4b
from drug_criteria.storage.stage4b import read_asset
from drug_criteria.verify.site_links import scan_page


PAGES = {"material", "material-class", "procedure", "selective-material"}
OFFICIAL_HOSTS = {"apis.data.go.kr", "www.data.go.kr", "www.law.go.kr", "law.go.kr",
                  "www.mohw.go.kr", "biz.hira.or.kr"}
RESTRICTED_FIELDS = {"korNm", "payTpNm", "nomNm", "mxUnprc", "mdivCd", "mdivCdNm", "unit",
                     "impEntpNm", "mnfEntpNm", "ldgrpCd", "ldgrpCdNm", "ldivCd", "ldivCdNm"}


def route_error(path):
    return ValueError(f"치료재료·행위 대상의 링크 또는 출처를 확인할 수 없습니다 ({path}).")


@cache
def official(path):
    validate_credential_urls(path, direct=True)
    parts = urlsplit(path)
    if parts.scheme != "https" or parts.netloc not in OFFICIAL_HOSTS:
        raise route_error(parts.hostname)


def interval(start, end):
    if parse_date(start) >= parse_date(end):
        raise route_error(MANIFEST_PATH)


def locator(value):
    notice, attachment, checksum, table, line, column, url = value
    if (not isinstance(notice, str) or not re.fullmatch(r"[0-9]{4}-[0-9]+", notice)
            or type(attachment) is not int or attachment < 0
            or not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum)
            or table is None or type(line) is not int or line < 1):
        raise route_error(MANIFEST_PATH)
    official(url)


def field_locators(fields):
    for field, (_, source) in fields.items():
        if not isinstance(field, str) or field in RESTRICTED_FIELDS:
            raise route_error(MANIFEST_PATH)
        locator(source)


def detail_payload(manifest, kind, value, selective_rows=()):
    if kind == "material-history":
        item = decode_material_history(value, manifest["material_sources"])
        def ref(index):
            if type(index) is not int or not 0 <= index < len(item["locations"]):
                raise route_error(kind)
            locator(item["locations"][index])

        for start, end, _, fields, proof in item["history"]:
            interval(start, end)
            ref(proof)
            for _, index in fields.values():
                ref(index)
        for start, end, fields, links in item["events"]:
            if end:
                interval(start, end)
            else:
                parse_date(start)
            for _, index in [*fields.values(), *links]:
                ref(index)
    elif kind == "class-members":
        for start, end, state, code, name, source, _ in value:
            interval(start, end)
            if state not in {"active", "suspended"} or not code or not name:
                raise route_error(kind)
            locator(material_locator(manifest["material_sources"], source))
    elif kind == "selective":
        if not isinstance(value, list) or not value:
            raise route_error(kind)
        groups = []
        last_end = {}
        for scope, start, end, fields in sorted(value, key=lambda group: group[1:3]):
            interval(start, end)
            if not isinstance(scope, str) or not isinstance(fields, dict) or "printed_code" not in fields:
                raise route_error(kind)
            field_locators(fields)
            material = fields.get("code_name", [None])[0]
            if material is not None and not isinstance(material, str):
                raise route_error(kind)
            identity = (scope, material)
            if identity in last_end and last_end[identity] > start:
                raise route_error(kind)
            last_end[identity] = end
            printed_code, evidence = fields["printed_code"]
            groups.append((start, end, printed_code, evidence))
        for code, spans in selective_rows:
            proven = [(start, end, code, evidence) for start, end, _, evidence in spans]
            if sorted(groups, key=compact) != sorted(proven, key=compact):
                raise route_error(kind)
    elif kind == "procedure-statistics":
        for code, classification, chapter, name, line in value:
            if (not re.fullmatch(r"[A-Z0-9]{5}", code) or not classification or not chapter
                    or not name or type(line) is not int or line < 1):
                raise route_error(kind)


def check_details(root, manifest, references, selective_rows):
    for (path, digest), selectors in sorted(references.items()):
        value = read_asset(root, [path, digest])
        kind = path.split("/")[1]
        if kind not in {"material-history", "class-members", "selective", "procedure-statistics"}:
            raise route_error(path)
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise route_error(path)
        if selectors == {None}:
            detail_payload(manifest, kind, value, selective_rows.get((path, digest, None), ()))
            continue
        if not isinstance(value, dict) or set(value) != selectors:
            raise route_error(path)
        for selector in selectors:
            detail_payload(manifest, kind, value[selector], selective_rows.get((path, digest, selector), ()))


def check_browse(root, manifest, material):
    if set(manifest["browse"]) != {"all", "dated"}:
        raise route_error(MANIFEST_PATH)
    for mode, index in manifest["browse"].items():
        page_ref, page_digest = index["pages"]
        if page_ref != f"targets/browse-pages/{page_digest}.json":
            raise route_error(page_ref)
        pages = read_asset(root, index["pages"])
        expected = defaultdict(set)
        order = None
        for slot, checksum in enumerate(pages):
            path = f"targets/browse-rows/{checksum}.json"
            page = read_asset(root, [path, checksum])
            if not 0 < len(page) <= 192:
                raise route_error(path)
            for code, name, runs in page:
                if code not in material[mode] or not isinstance(name, str) or not name:
                    raise route_error(path)
                key = name_key(name)
                if order is not None and order > (key, code):
                    raise route_error(path)
                order = (key, code)
                for start, end, state in runs:
                    interval(start, end)
                    if (state not in {"active", "suspended", "fields", "ended"}
                            or mode == "dated" and state == "ended"):
                        raise route_error(path)
                if mode == "dated" and not runs:
                    raise route_error(path)
                for length in range(1, 4):
                    for offset in range(max(0, len(key) - length + 1)):
                        expected[key[offset:offset + length]].add(slot)
        if pages:
            expected[""] = set(range(len(pages)))
        seen = set()
        for prefix, reference in index["grams"].items():
            if reference[0] != f"targets/browse-directory/{reference[1]}.json":
                raise route_error(reference[0])
            for gram, slots in read_asset(root, reference).items():
                bucket = sha256(gram.encode()).digest()[0] % 64
                if (gram in seen or prefix != f"{bucket:02x}" or gram not in expected
                        or slots != sorted(expected[gram])):
                    raise route_error(reference[0])
                seen.add(gram)
        if seen != set(expected):
            raise route_error(page_ref)


def check_stage4b_links(root, files):
    if MANIFEST_PATH not in files:
        return 0
    manifest, error = read_published_stage4b(root, MANIFEST_PATH)
    if error or not manifest:
        raise route_error(MANIFEST_PATH)
    if (manifest["material_lookup"], manifest["fee_lookup"], manifest["material"]["official_lookup"]) != (
            MATERIAL_LOOKUP, FEE_LOOKUP, MATERIAL_SOURCE):
        raise route_error(MANIFEST_PATH)
    home = re.search(r'id="care-date-control" data-collected="([0-9]*)"', (root / "index.html").read_text(encoding="utf-8"))
    if home and home[1] != manifest["collected"]:
        raise ValueError(f"검색 첫 화면과 명령줄 검색의 기본 진료일이 다릅니다 ({home[1]}, {manifest['collected']}).")

    @cache
    def anchors(path):
        if path not in files:
            raise route_error(path)
        return scan_page((root / path).read_text(encoding="utf-8"))[1]

    def criterion_route(path, fragment):
        if (not path.startswith("criteria/") or len(path.split("/")) != 2
                or not re.fullmatch(r"revision-[a-f0-9]{16}", fragment)
                or fragment not in anchors(unquote(path))):
            raise route_error(path)

    for page in PAGES:
        path = f"targets/{page}.html"
        if "stage4b-content" not in anchors(path):
            raise route_error(path)
    expected = set(read_asset(root, manifest["criterion_routes"]))
    for reference in expected:
        path, separator, fragment = reference.partition("#")
        if not separator:
            raise route_error(path)
        criterion_route(path, fragment)
    seen = set()
    details = defaultdict(set)
    selective_rows = defaultdict(list)
    material = {"all": set(), "dated": set()}
    checked = 0
    exact = manifest["exact"].values()
    if manifest["version"] == 1:
        exact = (leaf for directory in exact for leaf in read_asset(root, directory)["leaves"].values())
    for reference in exact:
        for packed in read_asset(root, reference).values():
            for row in decode_exact_rows(packed, manifest):
                if RESTRICTED_FIELDS & row.keys():
                    raise route_error(MANIFEST_PATH)
                checked += 1
                for source in {row.get("source"), row.get("official_url")} - {None}:
                    official(source)
                for start, end, _, evidence in row.get("spans", ()):
                    interval(start, end)
                    locator(evidence)
                for day, end, _, evidence in row.get("events", ()):
                    if end is not None:
                        raise route_error(MANIFEST_PATH)
                    parse_date(day)
                    locator(evidence)
                if "scoped_fields" in row:
                    field_locators(row["scoped_fields"])
                if row["namespace"] == "3074384":
                    material["all"].add(row["code"])
                    if row["locator"] != [manifest["material"]["endpoint"], row["code"]]:
                        raise route_error(MANIFEST_PATH)
                    official(row["locator"][0])
                if row["namespace"] == "28658" and row["scope"] == "item":
                    material["dated"].add(row["code"])
                if row["namespace"] == "criterion":
                    for revision in row["revisions"]:
                        path = revision["page_path"]
                        fragment = "revision-" + revision["revision_id"]
                        seen.add(path + "#" + fragment)
                        official(revision["official_url"])
                        for lineage in ("predecessor", "successor"):
                            if lineage in revision:
                                move = revision[lineage]
                                path, _, fragment = move["page_path"].partition("#")
                                criterion_route(path, fragment)
                    continue
                path = row.get("path")
                detail = row.get("detail")
                required_page = None
                if row["namespace"] == "28658":
                    required_page = {"item": "material", "class": "material-class"}.get(row.get("scope"))
                    if required_page is None:
                        raise route_error(MANIFEST_PATH)
                elif row["namespace"] == "43592":
                    required_page = "selective-material"
                if required_page and (not path or not isinstance(detail, list) or not detail):
                    raise route_error(MANIFEST_PATH)
                if not path:
                    continue
                if row["namespace"] == "15021028":
                    if path != FEE_LOOKUP or row["label"] != row["label"].upper():
                        raise route_error(MANIFEST_PATH)
                    official(row["locator"][0])
                    continue
                if row["namespace"] == "15077713" and row["source"] != FEE_STATISTICS:
                    raise route_error(MANIFEST_PATH)
                parts = urlsplit(path)
                params = parse_qs(parts.query)
                page = parts.path.removeprefix("targets/").removesuffix(".html")
                if (parts.scheme or parts.netloc or parts.fragment or page not in PAGES or parts.path not in files
                        or required_page and page != required_page
                        or set(params) != ({"code", "operation"} if page == "procedure" else {"code"})
                        or any(len(values) != 1 for values in params.values())
                        or page == "procedure" and params["operation"] != [row.get("operation")]
                        or row.get("namespace") in {"15077713", "36723"} and params["code"] != [row["label"]]):
                    raise route_error(path)
                if row.get("operation") and row["operation"] not in OPERATIONS:
                    raise route_error(path)
                if detail:
                    kind = {"material": "material-history", "material-class": "class-members",
                            "selective-material": "selective", "procedure": "procedure-statistics"}[page]
                    references = detail if kind == "class-members" and manifest["version"] == 2 else [(detail, None, None)]
                    for reference, start, end in references:
                        asset, digest, *selectors = reference
                        if asset != f"targets/{kind}/{digest}.json" or asset not in files:
                            raise route_error(path)
                        if kind == "class-members" and manifest["version"] == 2:
                            interval(start, end)
                            code, = params["code"]
                            if len(selectors) != 1 or not re.fullmatch(re.escape(code) + r"/[0-9]+", selectors[0]):
                                raise route_error(path)
                        elif (selectors not in ([], params["code"])
                              or kind == "material-history" and not selectors and manifest["version"] == 2):
                            raise route_error(path)
                        selector = selectors[0] if selectors else None
                        details[(asset, digest)].add(selector)
                        if kind == "selective":
                            selective_rows[(asset, digest, selector)].append((params["code"][0], row["spans"]))
    if seen != expected:
        raise route_error(MANIFEST_PATH)
    if manifest["version"] == 2:
        check_details(root, manifest, details, selective_rows)
        check_browse(root, manifest, material)
    else:
        selective_refs = {key: selectors for key, selectors in details.items() if key[0].startswith("targets/selective/")}
        check_details(root, manifest, selective_refs, selective_rows)
    return checked
