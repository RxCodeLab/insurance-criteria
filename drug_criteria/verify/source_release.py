import gzip
import io
import json
import math
import re
from collections import Counter, defaultdict
from urllib.parse import unquote, urlsplit
from hashlib import sha256
from pathlib import Path

from drug_criteria.contracts.procedure_names import SOURCE as PROCEDURE_SOURCE, lookup_procedure_names
from drug_criteria.contracts import source_authorization as policy
from drug_criteria.contracts.criterion_codes import criterion_citations, insurance_code
from drug_criteria.contracts.lookup_scoring import COMMIT, FILE_HASHES, LOOKUP_VERSION, MODEL, SCORING, WEIGHTS, unpack_targets
from drug_criteria.contracts.lookup_text import POSTINGS
from drug_criteria.contracts.mfds_permits import cancelled_permit, permit_detail_url
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.source_authorization import (
    AUDIT_NAME, BOOK_SEARCH_FIELDS, HIRA_BOOK, HIRA_LINK_SERIES, LEGACY_AUDIT_PATH, MANIFEST_PATH, RELEASE_NAME,
    MFDS_PUBLIC_ITEM_FIELDS, MFDS_PUBLIC_REVISION_FIELDS, RELEASE_POINTER, RESPONSE_DEFAULT_META, RESPONSE_ORIGINS_PATH,
    SEARCH_FIELDS, SEARCH_PROOF_FIELDS,
    SEARCH_SOURCES, SOURCE_POLICY, artifact_grant, content_hash, encoded, field_policy_digest,
    require_booklet_fields, require_source_role,
)
from drug_criteria.contracts.reviewed_branch_records import (
    attested_members, load_reviewed_branch_records, normalized_claim_label, reviewed_claims_pin,
    reviewed_heading, review_error, source_text, validate_claim_inventory,
)
from drug_criteria.contracts.onc_titles import ONC_SECTION_ALIASES
from drug_criteria.contracts.site_series import BOOK_PAGE_OFFSETS
from drug_criteria.infra.common import file_sha256, validate_credential_urls
from drug_criteria.storage.product_identity import read_permit_link_inputs
from drug_criteria.verify.source_artifacts import (
    PINNED_FAMILIES, authorized_product_permits, valid_reviewed_claim, verify_pinned_format, verify_product_permits, verify_product_routes,
    verify_public_payload,
)
from drug_criteria.verify.source_lookup import verified_lookup_metadata, verify_permit_aliases
from drug_criteria.verify.source_shards import verify_shards
from drug_criteria.verify.source_slices import verify_search_slices
from drug_criteria.verify.source_targets import verify_target_routes, verify_targets


FIELD_DECODERS = {
    "search": "search",
    "search-slices": "search-slices",
    "lookup": "lookup",
    "response-origins": "lookup",
    "source-editions": "source-editions",
    "release-pointer": "release-pointer",
    "reviewed-claims": "reviewed-claims",
    "exact": "exact",
    "exact-shards": "exact",
    "target-routes": "target-routes",
    "target-page": "target-page",
    "permit-labels": "permit-labels",
    "mfds-items": "mfds-items",
    "product-index": "product-index",
}


def verify_decoder_policy():
    fields = {item.family: item.decoder for item in policy.ARTIFACT_GRANTS
              if item.grant in {"fields", "fields-and-pin"}}
    families = {item.family for item in policy.ARTIFACT_GRANTS}
    pinned = {item.family for item in policy.ARTIFACT_GRANTS if item.grant == "pinned"}
    if (fields != FIELD_DECODERS or pinned != PINNED_FAMILIES or len(families) != len(policy.ARTIFACT_GRANTS)
            or any(not item.owner or item.grant not in {"fields", "fields-and-pin", "pinned"}
                   or (item.grant == "pinned" and item.decoder) for item in policy.ARTIFACT_GRANTS)):
        raise ValueError("게시 필드 계열의 검증 디코더 정책이 일치하지 않습니다.")


def read_json(raw):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("공개 JSON에 중복 필드가 있습니다.")
        return value

    def invalid_number(_value):
        raise ValueError("공개 JSON에 유한하지 않은 값이 있습니다.")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_number)


def tree_files(site):
    if site.is_symlink() or not site.is_dir():
        raise ValueError("게시 경로를 확인할 수 없습니다.")
    files = {}
    for path in sorted(site.rglob("*"), key=lambda item: item.relative_to(site).as_posix().encode()):
        relative = path.relative_to(site)
        if (path.is_symlink() or not (path.is_file() or path.is_dir())
                or any(part.startswith(".") for part in relative.parts)):
            raise ValueError("게시 파일 목록에 허용되지 않은 경로가 있습니다.")
        if path.is_file():
            files[relative.as_posix()] = (file_sha256(path), path.stat().st_size)
    return files


def tree_identity(files):
    digest = sha256()
    for path, (checksum, _) in sorted(files.items(), key=lambda entry: entry[0].encode()):
        digest.update(f"{checksum}  {path}\n".encode())
    return {"tree_sha256": digest.hexdigest(), "files": len(files),
            "raw_bytes": sum(size for _, size in files.values())}


def code_identity():
    root = Path(__file__).resolve().parents[2]
    source_suffixes = {".py", ".json", ".html", ".js", ".css", ".txt"}
    package = root / "drug_criteria"
    files = [*sorted(path for path in package.rglob("*") if path.is_file() and path.suffix in source_suffixes),
             root / ".github/workflows/update.yml", root / ".github/scripts/evaluate-public-search.py",
             root / ".github/scripts/audit-public-search-cache.py", root / ".github/scripts/audit-publication-inputs.py"]
    return content_hash([(path.relative_to(root).as_posix(), file_sha256(path)) for path in files])


def check_detached_path(site, audit_dir):
    public, detached = site.resolve(), audit_dir.resolve()
    if audit_dir.is_symlink() or detached.is_relative_to(public):
        raise ValueError("출처 영수증은 게시 디렉터리 밖에 있어야 합니다.")


def source_release(site, audit, *, files=None, data_root=DATA, permit_replay=None):
    try:
        return verify_source_release(site, audit, files=files, data_root=data_root, permit_replay=permit_replay)
    except (AttributeError, IndexError, KeyError, OSError, TypeError):
        raise ValueError("게시 트리 또는 출처 감사 목록의 구조를 해석할 수 없습니다.") from None


def verify_coverage_response(site, coverage, has_lookup, criteria_sha256):
    fields = policy.RESPONSE_COVERAGE_FIELDS
    if not coverage.keys() & fields:
        return
    contracts = Path(__file__).parents[1] / "contracts"
    spec = policy.response_page_spec(read_json((contracts / policy.COVERAGE_CONTRACT_FIELDS["response_spec"]).read_bytes()))
    raw = (site / RESPONSE_ORIGINS_PATH).read_bytes() if has_lookup else None
    origins = read_json(raw) if raw is not None else None
    if (not coverage.keys() >= fields or origins is None or encoded(coverage["response_spec"]) != encoded(spec)
            or coverage["response_index_sha256"] != criteria_sha256
            or coverage["response_origins_sha256"] != sha256(raw).hexdigest()
            or coverage["response_feed_runs"] != policy.response_feed_runs(origins, spec["filters"]["criterion_feeds"])):
        raise ValueError("수록 범위의 진료일 검색 자료가 인가 목록과 일치하지 않습니다.")


def verify_response_default(site, files, coverage, has_lookup):
    home = (site / "index.html").read_text(encoding="utf-8") if "index.html" in files else ""
    count = home.count(RESPONSE_DEFAULT_META)
    if count > 1 or home.count('<meta name="search-response"') != count:
        raise ValueError("홈의 진료일 검색 기본값 표시 형식이 올바르지 않습니다.")
    if not count:
        return
    if not (has_lookup and coverage.keys() >= {"response_feeds", "response_feed_runs", "response_origins_sha256",
                                                "response_spec"}):
        raise ValueError("홈의 진료일 검색 기본값이 검증된 수록 범위와 맞지 않습니다.")


def verify_source_release(site, audit, *, files, data_root, permit_replay):
    verify_decoder_policy()
    files = tree_files(site) if files is None else files
    audit_sha = sha256(audit).hexdigest()
    if any(path == LEGACY_AUDIT_PATH or Path(path).name in {AUDIT_NAME, RELEASE_NAME} or checksum == audit_sha
           for path, (checksum, _) in files.items()):
        raise ValueError("비공개 출처 감사 자료가 게시 트리에 있습니다.")
    if any(path.startswith("data/") or {"raw_hira", "rules"}.intersection(Path(path).parts)
           or Path(path).suffix.lower() in {".xlsx", ".xlsm", ".xls"} for path in files):
        raise ValueError("원천 전용 자료 또는 별도 인가가 필요한 파일이 게시 트리에 있습니다.")
    validate_credential_urls(audit.decode("utf-8"))
    value = read_json(audit)
    authorization = value.get("authorization", {})
    product_permits = authorization.get("product-permits", {})
    covered, permits = verify_artifact_paths(site, files, value["receipts"], product_permits, data_root=data_root,
                                             permit_replay=permit_replay)
    public = read_json((site / MANIFEST_PATH).read_bytes())
    coverage = read_json((site / "coverage/phase1.json").read_bytes())
    if (value["version"] != 2 or value["build_id"] != coverage["build_id"]
            or value["policy_sha256"] != content_hash(SOURCE_POLICY) or not value["receipts"]
            or value["criteria_sha256"] != files["search-index.json"][0] or public != expected_source_editions(value)):
        raise ValueError("게시 산출물과 출처 인가 목록이 일치하지 않습니다.")
    for identifier, receipt in value["receipts"].items():
        grants = SOURCE_POLICY.get(receipt["source"], {}).get("roles", {}).get(receipt["role"])
        if not grants or identifier != content_hash(receipt) or grants != receipt["allowed_artifacts"]:
            raise ValueError("게시 출처의 필드 사용 범위가 일치하지 않습니다.")
    covered.add(MANIFEST_PATH)
    verify_pinned_artifacts(files, value)
    covered.update(verify_labels(site, files, data_root, permits))
    criteria = verify_search_index(site, value["field_bindings"], coverage, value["receipts"], permits=permits)
    covered.update(("search-index.json", "documents-index.json"))
    covered.update(verify_search_slices(site, files, read_json))
    has_lookup = "search-lookup.json" in files
    has_stage4b = "targets/stage4b.json" in files
    if (has_lookup != ("lookup" in authorization) or has_stage4b != ("exact" in authorization)
            or has_lookup != (RESPONSE_ORIGINS_PATH in files)
            or (not has_stage4b and any(artifact_grant(path).family == "exact-shards" for path in files))):
        raise ValueError("인가된 검색 파일 또는 해당 필드 목록이 누락되었습니다.")
    verify_procedure_receipts(value["receipts"].values(), has_lookup)
    if has_lookup:
        verify_lookup(read_json((site / "search-lookup.json").read_bytes()), authorization["lookup"],
                      as_of=coverage["as_of"], index_sha256=value["criteria_sha256"], criteria=criteria,
                      search_bindings=value["field_bindings"]["search-index.json"],
                      origins=(site / RESPONSE_ORIGINS_PATH).read_bytes())
        covered.update(("search-lookup.json", RESPONSE_ORIGINS_PATH))
    verify_coverage_response(site, coverage, has_lookup, value["criteria_sha256"])
    verify_response_default(site, files, coverage, has_lookup)
    targets = value.get("target_authorizations", {})
    verify_targets(site, files, targets)
    covered.update(targets)
    verify_target_routes(site, files, authorization.get("target-routes"), targets, read_json)
    covered.update(path for path in files if path == "targets/index.json" or path.startswith("targets/codes/"))
    if has_stage4b:
        covered.update(verify_shards(site, files, authorization, read_json, coverage=coverage, receipts=value["receipts"]))
    claims_files, claims = read_reviewed_claims_asset(site, files, coverage)
    covered.update(claims_files)
    verify_reviewed_claims(coverage, value["receipts"], enabled=has_stage4b, claims=claims)
    payload = {path: identity for path, identity in files.items() if path != RELEASE_POINTER}
    proof = {"version": 3, **tree_identity(payload), "build_id": value["build_id"],
             "policy_sha256": value["policy_sha256"], "field_policy_sha256": field_policy_digest(),
             "public_sources_sha256": files[MANIFEST_PATH][0],
             "audit_sha256": audit_sha, "code_sha256": code_identity(),
             "file_inventory": [[path, *identity] for path, identity in
                                sorted(payload.items(), key=lambda entry: entry[0].encode())]}
    if RELEASE_POINTER in files:
        if (site / RELEASE_POINTER).read_bytes() != encoded({"sha256": content_hash(proof)}):
            raise ValueError("공개 출처 릴리스 영수증 지문이 일치하지 않습니다.")
        covered.add(RELEASE_POINTER)
    required = {path for path in files if artifact_grant(path).decoder}
    if required != covered:
        raise ValueError("게시 필드 계열에 검증하지 않은 파일이 있습니다.")
    return proof


def read_reviewed_claims_asset(site, files, coverage):
    path, script = policy.REVIEWED_CLAIMS_PATH, policy.REVIEWED_CLAIMS_SCRIPT
    home = (site / "index.html").read_bytes() if "index.html" in files else b""
    pins = re.findall(rb'<meta name="reviewed-claims"[^>]*>', home)
    expected = {path, script} if pins else set()
    if (len(pins) > 1 or expected != {path, script}.intersection(files)
            or coverage.get("reviewed_claims") or (pins and "reviewed_claims" in coverage)):
        raise ValueError("공개 산정 근거 파일의 인가 범위가 일치하지 않습니다.")
    if not pins:
        return set(), None
    raw = (site / path).read_bytes()
    claims = read_json(raw)
    if not isinstance(claims, dict) or not claims or raw != encoded(claims):
        raise ValueError("공개 산정 근거의 형식이 일치하지 않습니다.")
    pin = reviewed_claims_pin(claims)
    revisions = " ".join(pin["revisions"])
    expected_pin = (f'<meta name="reviewed-claims" content="{path}" '
                    f'data-sha256="{pin["sha256"]}" data-revisions="{revisions}">')
    if pins != [expected_pin.encode()]:
        raise ValueError("공개 산정 근거의 지문 또는 개정 목록이 일치하지 않습니다.")
    return {path}, claims


def verify_reviewed_claims(coverage, receipts, *, enabled, claims=None):
    if claims is None:
        claims = coverage.get("reviewed_claims", {})
    records = load_reviewed_branch_records()["records"] if enabled else {}
    members = attested_members(coverage, records, complete=True) if enabled else {}
    expected = {revision for revision in members if records[revision]["claims"]}
    if claims.keys() != expected:
        revisions = ", ".join(sorted(claims.keys() ^ expected))
        raise review_error(revisions, "published claim revisions disagree with the reviewed inventory")
    require_source_role("mohw_benefit", "claim", "typed_evidence")
    granted = Counter((row["member"], row["edition"], row["artifact_sha256"], tuple(row["locator"]),
                       row["url"], row["field_sha256"])
                      for row in receipts.values() if row["source"] == "mohw_benefit" and row["role"] == "claim")
    seen = Counter()
    for revision, rows in claims.items():
        reviewed_rows = records[revision]["claims"]
        if not isinstance(rows, list) or len(rows) != len(reviewed_rows):
            raise review_error(revision, "published claims inventory drifted")
        if not all(map(valid_reviewed_claim, rows)):
            raise ValueError("공개 산정 근거에 인가되지 않은 필드가 있습니다.")
        validate_claim_inventory(revision, records[revision], published=rows)
        for row, reviewed in zip(rows, reviewed_rows, strict=True):
            prior_id = reviewed.get("carried_from")
            if prior_id:
                prior = members.get(prior_id)
                if not prior or prior["valid_to"] != members[revision]["valid_from"] or prior.get("unverified_from"):
                    raise review_error(revision, "carried coverage is missing or discontinuous")
            origin = records[prior_id or revision]["source"]
            citations = {"source": origin}
            if related := reviewed.get("related_source"):
                citations["related_source"] = related
            fields = ("kind", "value", "unit", "scope")
            expected_fields = set(fields) | citations.keys() | {"label", "group"}
            item = source_text(reviewed["item_span"]) if "item_span" in reviewed else None
            if item is not None:
                expected_fields.add("item")
            if (row.keys() != expected_fields
                    or any(row[field] != reviewed[field] for field in fields)
                    or row.get("item") != item
                    or row["label"] != normalized_claim_label(reviewed)
                    or row["group"] != reviewed_heading(records[revision], reviewed)):
                raise review_error(revision, "published claim disagrees with its reviewed statement")
            for key, citation in citations.items():
                notice, attachment, checksum, table, number, url = row[key]
                if (notice, attachment, checksum, table, number, url) != tuple(
                        citation[field] for field in ("notice", "attachment", "sha256", "table", "row", "url")):
                    raise review_error(revision, "published claim cites a different source cell")
                seen[revision, notice, checksum, (attachment, table, number), url, content_hash(row)] += 1
    if seen != granted:
        raise ValueError("공개 산정 근거의 인가 영수증이 일치하지 않습니다.")


def verify_artifact_paths(site, files, receipts, permit_proofs, *, data_root=DATA, permit_replay=None):
    product_permits = authorized_product_permits(permit_proofs)
    identifiers = {key.encode() for key in receipts}
    covered = set()
    permits = {}
    published_links = {}
    routes, shards = {}, {}
    for path, _ in files.items():
        grant = artifact_grant(path)
        raw = (site / path).read_bytes()
        if raw.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(256 * 1024 * 1024 + 1)
            if len(raw) > 256 * 1024 * 1024:
                raise ValueError("압축된 게시 파일의 인가를 확인할 수 없습니다.")
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            raw = raw.decode("utf-16").encode()
        verify_public_payload(path, raw, identifiers)
        data = verify_pinned_format(path, grant.family, raw, read_json)
        if grant.family == "product-index":
            published_links.update(verify_product_permits(data, product_permits))
            if path == "search-products.json":
                routes = data["routes"]
            else:
                if len({row[0] for row in data["rows"]}) != len(data["rows"]):
                    raise ValueError("약가기준 검색 파일에 같은 품목이 두 번 있습니다.")
                shards[path.removeprefix("search-products/").removesuffix(".json")] = (
                    sha256(raw).hexdigest(), data.get("queries", {}), {row[0]: row[3] for row in data["rows"]})
            covered.add(path)
        if grant.family == "mfds-items":
            permit = read_json(raw)
            verify_mfds_item(path, permit)
            permits[permit["item_seq"]] = {key: permit.get(key) or "" for key in (
                "item_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "status", "cancel_date",
            )}
            covered.add(path)
    verify_product_routes(routes, shards)
    if published_links != product_permits:
        raise ValueError("인가한 약가기준 품목의 허가 주소가 게시 자료에 없습니다.")
    verify_permit_sources(data_root, published_links)
    if published_links:
        if permit_replay is None or permit_replay(read_permit_link_inputs(data_root), published_links) != permit_proofs:
            raise ValueError("약가기준 품목의 허가 근거가 원천과 일치하지 않습니다.")
    return covered, permits


def verify_permit_sources(data_root, links):
    items = data_root / "mfds/items"
    if not links:
        return
    active = defaultdict(set)
    selected = set(links.values())
    observed = {}
    for path in sorted(items.glob("*.json")):
        if not path.is_file() or path.is_symlink():
            continue
        permit = read_json(path.read_bytes())
        if permit.get("item_seq") != path.stem or cancelled_permit(permit):
            if path.stem in selected:
                observed[path.stem] = False
            continue
        if path.stem in selected:
            observed[path.stem] = True
        for code in (part.strip().upper() for part in (permit.get("edi_code") or "").split(",")):
            if code in links:
                active[code].add(path.stem)

    for code, seq in links.items():
        if seq not in observed:
            raise ValueError(f"약가기준 품목의 허가 원천이 없습니다 ({code} → {seq}).")
        if not observed[seq]:
            raise ValueError(f"약가기준 품목의 허가 원천이 유효하지 않습니다 ({code} → {seq}).")
        if seq not in active[code]:
            raise ValueError(f"약가기준 품목의 허가 원천에 보험코드가 없습니다 ({code} → {seq}).")
        if active[code] != {seq}:
            raise ValueError(f"약가기준 품목에 활성 허가 원천이 여러 개 있습니다 ({code} → {seq}).")


def verify_mfds_item(path, value):
    require_source_role("mfds", "item", "permit-detail")
    require_source_role("mfds", "revision", "permit-detail")
    fields = set(MFDS_PUBLIC_ITEM_FIELDS) | {"revisions", "detail_version"}
    if (not isinstance(value, dict) or value.keys() - fields or value.get("item_seq") != Path(path).stem
            or value.get("complete") is not True or not value.get("revisions")):
        raise ValueError("식약처 품목에 인가되지 않은 필드 또는 품목 위치가 있습니다.")
    official = permit_detail_url(value["item_seq"])
    if "source_url" in value and value["source_url"] != official:
        raise ValueError("식약처 품목의 공식 출처 주소가 일치하지 않습니다.")
    revision_fields = set(MFDS_PUBLIC_REVISION_FIELDS)
    for revision in value["revisions"]:
        if (not isinstance(revision, dict) or revision.keys() - revision_fields
                or not revision.get("revision_id") or not re.fullmatch(r"[a-f0-9]{64}", revision.get("content_sha256", ""))):
            raise ValueError("식약처 허가 개정에 인가되지 않은 필드 또는 판본이 있습니다.")
    fields = {key: field for key, field in value.items() if key != "detail_version"}
    if value.get("detail_version") != sha256(encoded(fields) + b"\n").hexdigest()[:16]:
        raise ValueError("식약처 품목의 허가 판본 지문이 일치하지 않습니다.")


def verify_pinned_artifacts(files, value):
    pinned = {path: checksum for path, (checksum, _) in files.items()
              if artifact_grant(path).grant in {"pinned", "fields-and-pin"}}
    retired = {"input_receipt_groups", "derivatives", "artifact_integrity"}
    if retired.intersection(value) or pinned != value["pinned_artifacts"]:
        raise ValueError("게시 파일의 원천 필드와 산출물 영수증이 일치하지 않습니다.")


def expected_source_editions(audit):
    columns = ("source", "edition", "publisher", "attribution", "reuse")
    editions = {tuple(receipt[key] for key in columns) for receipt in audit["receipts"].values()}
    return {
        "version": 3,
        "build_id": audit["build_id"],
        "policy_sha256": audit["policy_sha256"],
        "criteria_sha256": audit["criteria_sha256"],
        "field_policy_sha256": field_policy_digest(),
        "sources": [dict(zip(columns, edition)) for edition in sorted(editions, key=encoded)],
    }


def search_source(row, path):
    if path == "documents-index.json":
        source = "reviewed_qa" if row.get("publisher") else "mohw_notice"
    else:
        source = row.get("series") or ("hira_drug" if row.get("hira_url") else "mohw_drug")
    require_booklet_fields(row, source)
    return source


def verify_link_only(row, source, editions, receipts):
    if (row.keys() - BOOK_SEARCH_FIELDS.keys() or row.get("body") != "" or row.get("link_only") is not True
            or not row.get("title") or row.get("source_url") != row.get("hira_url")):
        raise ValueError("심평원 링크 자료에 게시 권한이 없는 검색 필드가 있습니다.")
    if set(row.get("cited_codes", ())) - set(criterion_citations(row["title"], "", row["notice_number"])):
        raise ValueError("심평원 링크 자료의 인용 코드가 검토한 제목과 일치하지 않습니다.")
    aliases = ONC_SECTION_ALIASES.get(row["title"], "") if source == "hira_onc" else ""
    if row.get("aliases", "") != aliases:
        raise ValueError("심평원 링크 자료의 별칭이 검토한 제목과 일치하지 않습니다.")
    url = row["source_url"]
    try:
        address = urlsplit(url)
    except ValueError:
        raise ValueError("심평원 링크 자료의 공식 주소가 일치하지 않습니다.") from None
    if address.scheme != "https" or address.netloc != "www.hira.or.kr":
        raise ValueError("심평원 링크 자료의 공식 주소가 일치하지 않습니다.")
    if HIRA_BOOK.fullmatch(address.path):
        edition = editions[HIRA_LINK_SERIES[source]]
        pages = row.get("book_pages")
        if (not pages or any(type(page) is not int or page < 1 for page in pages)
                or url.partition("#")[0] != edition["edition_url"]
                or address.fragment != f"page={pages[0] + BOOK_PAGE_OFFSETS[source]}"):
            raise ValueError("심평원 책자 링크가 검토한 페이지와 일치하지 않습니다.")
    elif address.path not in {"/bbsDummy.do", "/rc/drug/insuadtcrtr/bbsView.do"}:
        raise ValueError("심평원 링크 자료의 공식 공고 주소가 일치하지 않습니다.")
    member = row["key"], row["sequence"]
    for role, field in (("title", "title"), ("link", "source_url"), ("alias", "aliases")):
        if field in row and (source, member, role, url, content_hash(row[field])) not in receipts:
            raise ValueError("심평원 링크 자료에 해당 판본의 원천 영수증이 없습니다.")


def verify_search_index(site, bindings, coverage, receipts, *, permits):
    expected_paths = {"search-index.json", "documents-index.json"}
    if bindings.keys() != expected_paths:
        raise ValueError("검색 인가 목록이 누락되었습니다.")
    editions = {edition["id"]: edition for edition in coverage.get("sources", ())}
    book_receipts = {(receipt["source"], tuple(receipt["member"]), receipt["role"], receipt["url"], receipt["field_sha256"])
                     for receipt in receipts.values() if receipt["source"] in HIRA_LINK_SERIES}
    permit_hashes = {seq: content_hash({"item_seq": seq, **record}) for seq, record in permits.items()}
    criteria = None
    for path in expected_paths:
        use = "criterion-search" if path == "search-index.json" else "document-search"
        expected = Counter()
        citations, aliases = {}, {}
        for source, row in bindings[path]:
            if (len(source) != 6 or source[0] not in SEARCH_SOURCES[use] or not all(source)
                    or not re.fullmatch(r"[a-f0-9]{64}", source[2])):
                raise ValueError("공개 검색 필드의 정확한 출처가 누락되었습니다.")
            source_id = source[0]
            policy = SOURCE_POLICY[source_id]["roles"]
            rules = BOOK_SEARCH_FIELDS if source_id in HIRA_LINK_SERIES else SEARCH_FIELDS
            fields = {}
            for field, (checksum, purpose, transform, evidence) in row.items():
                rule = rules.get(field)
                if (rule is None or not transform or purpose != use or rule[2] != transform
                        or (rule[0] == "proof" and field not in SEARCH_PROOF_FIELDS[source_id])
                        or rule[1] not in policy.get(rule[0], ())):
                    raise ValueError("공개 검색 필드의 인가 사용처 또는 변환이 다릅니다.")
                join_role = {"aliases": ("mfds", "alias"), "cited_codes": ("hira-product-catalogue", "code")}.get(field)
                if any(len(item) != 6 or not all(item)
                       or not join_role or item[0] != join_role[0]
                       or "lexical" not in SOURCE_POLICY[item[0]]["roles"].get(join_role[1], ())
                       for item in evidence):
                    raise ValueError("공개 검색 필드에 사용한 결합 원천이 인가 목록에 없습니다.")
                if field == "aliases" and source_id not in HIRA_LINK_SERIES and not evidence:
                    raise ValueError("공개 검색 필드의 결합 원천 인가가 누락되었습니다.")
                if field == "aliases" and any(permit_hashes.get(item[3][0]) != item[2] for item in evidence):
                    raise ValueError("공개 검색 별칭의 식약처 품목 원천 지문이 일치하지 않습니다.")
                fields[field] = checksum
            bound = source_id, encoded(fields)
            expected[bound] += 1
            if "cited_codes" in row:
                citations[bound] = {item[3][0].lower() for item in row["cited_codes"][3]}
            if "aliases" in row and source_id not in HIRA_LINK_SERIES:
                aliases[bound] = [permits[item[3][0]] for item in row["aliases"][3]]
        actual = Counter()
        rows = read_json((site / path).read_bytes())
        for row_number, row in enumerate(rows, 1):
            source = search_source(row, path)
            if not isinstance(source, str) or source not in SEARCH_SOURCES[use]:
                raise ValueError(f"원천 역할에 해당하는 게시 인가가 없습니다 ({path}, 행 {row_number}).")
            if source in HIRA_LINK_SERIES:
                verify_link_only(row, source, editions, book_receipts)
            bound = source, encoded({key: content_hash(value) for key, value in row.items()})
            if bound in aliases:
                verify_permit_aliases(row["aliases"], row["title"], aliases[bound])
            if {code for code in row.get("cited_codes", ()) if insurance_code(code)} != citations.get(bound, set()):
                raise ValueError("공개 검색 인용 코드의 결합 원천 위치가 일치하지 않습니다.")
            actual[bound] += 1
        if expected != actual:
            raise ValueError(f"공개 검색 색인에 인가 목록과 다른 필드가 있습니다 ({path}).")
        if use == "criterion-search":
            criteria = rows
    return criteria


def lookup_terms(rows):
    terms = {}
    previous = ""
    for prefix, suffix, weight, members in rows:
        if type(prefix) is not int or not 0 <= prefix <= len(previous) or not isinstance(suffix, str) or not suffix:
            raise ValueError("유사 기준 조회 용어의 인가 목록 형식이 일치하지 않습니다.")
        term = previous[:prefix] + suffix
        if term <= previous:
            raise ValueError("유사 기준 조회 용어의 인가 목록 순서가 일치하지 않습니다.")
        terms[term] = weight, unpack_targets(members)
        previous = term
    return terms


def verified_response_origins(criteria, bindings):
    witnesses = {}
    for (source, _, digest, locator, _, _), fields in bindings:
        require_source_role(source, "proof", "result_label")
        if not isinstance(locator, list) or not locator or type(locator[0]) is not int or locator[0] < 1:
            raise ValueError("진료일 검색 판본의 첨부 위치를 확인할 수 없습니다.")
        key = encoded({field: proof[0] for field, proof in fields.items()})
        witnesses.setdefault(key, set()).add((source, digest, locator[0]))
    outcomes = []
    for row in criteria:
        key = encoded({field: content_hash(content) for field, content in row.items()})
        allowed = witnesses.get(key, set())
        if len(allowed) != 1:
            outcomes.append(None)
        else:
            source, digest, ordinal = next(iter(allowed))
            outcomes.append({"source": source, "artifact_sha256": digest, "attachment_ordinal": ordinal})
    return outcomes


def verify_procedure_receipts(source_rows, has_lookup):
    pairs = lookup_procedure_names()
    attachment = PROCEDURE_SOURCE["attachment"]
    expected = {"source": "36723", "edition": PROCEDURE_SOURCE["notice"], "publisher": "보건복지부",
                "artifact_sha256": attachment["sha256"], "url": PROCEDURE_SOURCE["notice_url"],
                "locator": [attachment["flSeq"], 1, len(pairs)], "field_sha256": content_hash(pairs),
                "member": ["36723", PROCEDURE_SOURCE["notice"], "procedure_names"]}
    receipts = [{key: r.get(key) for key in expected} for r in source_rows
                if r["role"] == "procedure_name"]
    if receipts != ([expected] if has_lookup else []):
        raise ValueError("영문 행위명 출처가 검토한 고시와 일치하지 않습니다.")


def verify_lookup(value, authority, *, as_of, index_sha256, criteria, search_bindings=None, origins=None):
    fixed = {
        "procedure_names": lookup_procedure_names(),
        "version": LOOKUP_VERSION, "as_of": as_of, "model": MODEL, "commit": COMMIT,
        "onnx_sha256": FILE_HASHES[WEIGHTS], "index_sha256": index_sha256,
        "scoring": SCORING, "codes": {}, "relations": {},
    }
    if origins is not None and encoded(read_json(origins)) != encoded(verified_response_origins(criteria, search_bindings)):
        raise ValueError("진료일 검색 판본 출처가 인가 목록과 일치하지 않습니다.")
    derived = {"targets", "aliases", "title_terms", "generic", "forms", "formless"}
    if (value.keys() != fixed.keys() | derived | {"terms"} or authority.keys() != {"terms"}
            or any(encoded(value[key]) != encoded(allowed) for key, allowed in fixed.items())):
        raise ValueError("유사 기준 조회의 대상 또는 메타데이터가 인가 목록과 일치하지 않습니다.")
    metadata = verified_lookup_metadata(criteria, as_of)
    if any(encoded(value[key]) != encoded(allowed) for key, allowed in metadata.items()):
        raise ValueError("유사 기준 조회의 대상 또는 메타데이터가 인가 목록과 일치하지 않습니다.")
    postings = lookup_terms(value["terms"])
    if postings.keys() != authority["terms"].keys():
        raise ValueError("유사 기준 조회 용어가 인가 목록과 일치하지 않습니다.")
    target_count = len(value["targets"])
    for term, (weight, rows) in postings.items():
        allowed = set(authority["terms"][term])
        if not allowed or any(type(row) is not int or not 0 <= row < target_count for row in allowed):
            raise ValueError("유사 기준 조회 용어의 인가 위치가 범위를 벗어났습니다.")
        count = min(POSTINGS, len(allowed))
        if (type(weight) is not int or weight != round(math.log(target_count / len(allowed)) * 1000)
                or not isinstance(rows, list) or len(rows) != count
                or any(type(row) is not int for row in rows) or len(set(rows)) != count
                or not set(rows) <= allowed):
            raise ValueError("유사 기준 조회 용어의 사용 위치가 인가 목록과 일치하지 않습니다.")


def verified_release(site, audit_dir, *, files=None, data_root=DATA, permit_replay=None):
    check_detached_path(site, audit_dir)
    inventory, receipt = audit_dir / AUDIT_NAME, audit_dir / RELEASE_NAME
    if not inventory.is_file() or not receipt.is_file() or inventory.is_symlink() or receipt.is_symlink():
        raise ValueError("비공개 출처 감사 자료 또는 릴리스 영수증이 누락되었습니다.")
    files = tree_files(site) if files is None else files
    if RELEASE_POINTER not in files:
        raise ValueError("공개 출처 릴리스 영수증 지문이 누락되었습니다.")
    receipt_bytes = receipt.read_bytes()
    if (site / RELEASE_POINTER).read_bytes() != encoded({"sha256": sha256(receipt_bytes).hexdigest()}):
        raise ValueError("공개 출처 릴리스 영수증 지문이 일치하지 않습니다.")
    proof = source_release(site, inventory.read_bytes(), files=files, data_root=data_root, permit_replay=permit_replay)
    if receipt_bytes != encoded(proof):
        raise ValueError("게시 트리의 비공개 출처 릴리스 영수증이 일치하지 않습니다.")
    return proof


def verified_archived_inventory(audit_dir, receipt_sha256):
    raw = (audit_dir / RELEASE_NAME).read_bytes()
    if sha256(raw).hexdigest() != receipt_sha256:
        raise ValueError("보관한 출처 릴리스 영수증 지문이 일치하지 않습니다.")
    receipt = read_json(raw)
    inventory = {}
    for path, checksum, size in receipt["file_inventory"]:
        if (path in inventory or path == RELEASE_POINTER or not re.fullmatch(r"[a-f0-9]{64}", checksum)
                or type(size) is not int or size < 0):
            raise ValueError("보관한 게시 파일 목록의 형식이 올바르지 않습니다.")
        artifact_grant(path)
        inventory[path] = (checksum, size)
    if (receipt["version"] != 3 or any(receipt[key] != value for key, value in tree_identity(inventory).items())
            or file_sha256(audit_dir / AUDIT_NAME) != receipt["audit_sha256"]):
        raise ValueError("보관한 게시 파일 목록 또는 출처 감사 목록이 일치하지 않습니다.")
    return receipt


def verify_labels(site, files, data_root, permits):
    root = "mfds/labels/"
    paths = {path for path in files if path.startswith(root)}
    if not paths:
        return set()
    index = root + "index.json"
    raw = (site / index).read_bytes()
    digest = sha256(raw).hexdigest()
    if f'<meta name="permit-labels" content="{index}" data-sha256="{digest}">' not in (site / "index.html").read_text():
        raise ValueError("허가사항 목록의 게시 지문이 다릅니다.")
    routes = read_json(raw)
    links = root + "cards.json"
    cards = (site / links).read_bytes()
    pin = f'<meta name="drug-card-links" content="{links}" data-sha256="{sha256(cards).hexdigest()}">'
    pins = re.findall(r'<meta\b[^>]*drug-card-links[^>]*>', (site / "index.html").read_text())
    if policy.card_links(routes) != cards or pins != [pin]:
        raise ValueError("약제 대상과 후속 기준 연결이 게시 목록과 다릅니다.")
    expected = {index, links}
    for row in routes.values():
        if (set(row) - {"target", "label", "sequence", "permits", "digest", "successors"}
                or row.get("target") and row["target"] not in files
                or any(unquote(link.partition("#")[0]) not in files for _, link in row.get("successors", []))):
            raise ValueError("허가사항의 연결 대상이 유효하지 않습니다.")
        if not row["permits"]:
            continue
        if not re.fullmatch("[0-9a-f]{64}", row["digest"]):
            raise ValueError("허가사항 파일 지문이 올바르지 않습니다.")
        path = root + row["digest"] + ".json"
        expected.add(path)
        fields = []
        for seq in row["permits"]:
            if seq not in permits:
                raise ValueError("게시하지 않은 품목의 허가사항입니다.")
            source = read_json((data_root / "mfds/items" / (seq + ".json")).read_bytes())
            fields.append(policy.permit_label_fields(source, source.get("usage_revisions", ())))
        if encoded(fields) != (site / path).read_bytes() or sha256(encoded(fields)).hexdigest() != row["digest"]:
            raise ValueError("허가사항이 식약처 관측 자료와 일치하지 않습니다.")
    if paths != expected:
        raise ValueError("허가사항 파일의 목록이 일치하지 않습니다.")
    return paths
