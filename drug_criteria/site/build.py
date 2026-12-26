import gzip
import json
import sys
from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote, unquote

from drug_criteria.contracts.criterion_codes import code_key
from drug_criteria.contracts.hira_products import PRODUCT_INDEX_FILE
from drug_criteria.contracts.lookup_scoring import unpacked_lookup
from drug_criteria.contracts.reviewed_branch_records import reviewed_claims, reviewed_claims_pin
from drug_criteria.contracts.site_series import series_name
from drug_criteria.contracts.source_authorization import MANIFEST_PATH as SOURCE_MANIFEST_PATH
from drug_criteria.contracts.source_authorization import (
    FieldGrant, COVERAGE_CONTRACT_FIELDS, LOOKUP_RESPONSE_ORIGIN_FIELDS, REVIEWED_CLAIMS_PATH, REVIEWED_CLAIMS_SCRIPT,
    RESPONSE_DEFAULT_META, RESPONSE_ORIGINS_PATH, SOURCE_POLICY, compile_field, content_hash, encoded, public_sources,
    card_links, permit_label_fields, require_product_permit_grant, require_source_role, response_build_id, response_feed_runs, response_page_spec,
    search_join_grant,
)
from drug_criteria.search.criteria_slices import criteria_slices, slice_meta, word_gaps
from drug_criteria.search.indexes import build_index, criteria_index_bytes, document_grams, document_index_bytes
from drug_criteria.search.mfds_indexes import product_summary, project_mfds
from drug_criteria.search.names import criteria_names
from drug_criteria.search.drug_targets import (
    INDEX_GZIP_LIMIT, PAGE_GZIP_LIMIT, SHARD_GZIP_LIMIT, TARGET_INDEX, assemble_targets, prepare_membership, target_files,
    target_slugs,
)
from drug_criteria.search.hira_faq import faq_links
from drug_criteria.search.products import product_index
from drug_criteria.search.product_shards import product_shards
from drug_criteria.site.annex import annex_pages
from drug_criteria.site.assets import ASSETS, SITE_FILES, copy_static_files, static_files
from drug_criteria.site.changes import FEED, PAGE, atom_feed, change_page, revision_changes
from drug_criteria.site.catalog import CATALOG_PAGE, catalog_page, catalog_sections
from drug_criteria.site.coverage import coverage_page
from drug_criteria.site.criterion import criteria_page, criterion_catalog, criterion_pages
from drug_criteria.site.data import annex_documents, criteria_groups, criterion_collection_source
from drug_criteria.site.home import render_index_page
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, last_success_label, latest_notice_date, latest_notice_label
from drug_criteria.site.presentation.tables import browser_entry_fields
from drug_criteria.site.stage4b import stage4b_output
from drug_criteria.site.source_manifest import (
    compile_search_projection, compile_target_fields, manifest as source_manifest,
    verify_search_projection, verify_target_relations, target_heading_receipt,
)
from drug_criteria.site.targets import label_routes, target_pages
from drug_criteria.site.urls import SITE_URL, crawler_files, page_redirects, page_slugs, stored_page_paths


LOOKUP_PATH = "search-lookup.json"
DATED_RESPONSE_DEFAULT = True


def response_default_meta(enabled, source_guard, coverage, lookup_bytes) -> str:
    ready = (bool(enabled and source_guard) and lookup_bytes is not None
             and {"response_feeds", "response_feed_runs", "response_origins_sha256"} <= (coverage or {}).keys())
    return RESPONSE_DEFAULT_META if ready else ""


def search_checked_through(inputs: SiteInputs, groups) -> str:
    sources = {criterion_collection_source(record) for group in groups for record in group}
    if inputs.mfds_items:
        sources.add("mfds")
    # A price row is compared with its own start date, so the price list, often a day behind, does not hold the criteria back.
    # Reviewed stage4b snapshots are not collected daily; their pages and rows carry their own check dates.
    return inputs.checked_through(*sources)


def coverage_contract_fields():
    directory = Path(__file__).parents[1] / "contracts"
    return {field: response_page_spec(json.loads((directory / name).read_bytes()))
            for field, name in COVERAGE_CONTRACT_FIELDS.items()}


def response_origins(criteria_bytes, bindings):
    by_fields = defaultdict(set)
    for receipt, fields in bindings:
        source, _, digest, locator, _, _ = receipt
        ordinal = locator[0]
        require_source_role(source, "proof", "result_label")
        by_fields[content_hash({field: proof[0] for field, proof in fields.items()})].add((source, digest, ordinal))
    origins = []
    for row in json.loads(criteria_bytes):
        witnesses = by_fields[content_hash({field: content_hash(value) for field, value in row.items()})]
        origins.append(dict(zip(LOOKUP_RESPONSE_ORIGIN_FIELDS, next(iter(witnesses)), strict=True))
                       if len(witnesses) == 1 else None)
    return origins


def project_output(inputs: SiteInputs, emit, *, lookup=None, books=None, prepared=None, report_size=False, audit=None):
    source = None
    source_guard = inputs.coverage is not None and inputs.stage4b is not None
    criteria_documents = [*inputs.documents, *inputs.hira_documents]
    drug_groups = criteria_groups(criteria_documents)
    for editions in drug_groups:
        for row in editions:
            locator = f'{row["sequence"]}:{row["attachment_ordinal"]}:{row["identity"]}'
            if restored := inputs.restored_drug_text.get((locator, row["attachment_sha256"])):
                row["operative_body"] = restored
    summaries = [product_summary(item) for _, item in inputs.mfds_items or ()]
    if summaries:
        require_source_role("mfds", "item", "permit-detail")
        require_source_role("mfds", "revision", "permit-detail")
    name_witnesses = {}
    names = criteria_names(drug_groups, summaries, witnesses=name_witnesses if source_guard else None)
    groups = [*drug_groups, *criteria_groups(inputs.series_documents)]
    catalog = criterion_catalog(groups, inputs.class_headings)
    if books is None:
        new_paths = stored_page_paths((entry["identity"], entry["path"], entry.get("series")) for entry in catalog)
    else:
        identifiers = [entry["block_identity"] for document in (*criteria_documents, *inputs.series_documents)
                       for entry in document["entries"] if entry["class_no"]]
        slugs = page_slugs(identifiers)
        new_paths = stored_page_paths(
            (entry["block_identity"], f"criteria/{quote(slugs[entry['block_identity']])}.html", series)
            for documents, series in ((criteria_documents, False), (inputs.series_documents, True))
            for document in documents for entry in document["entries"] if entry["class_no"])
    coverage = json.loads(inputs.coverage) if inputs.coverage is not None else None
    claims = reviewed_claims(coverage) if source_guard else {}
    claims_pin = reviewed_claims_pin(claims)
    members = None
    drug_editions = set()
    if coverage:
        members = {}
        for row in (*coverage["benefit_members"], *coverage.get("date_members", ())):
            key = row["item_id"], row["revision_id"]
            if "attachment_ordinal" in row:
                drug_editions.add(key)
                key = (*key, row["attachment_ordinal"])
            members[key] = row
    public_documents = [*criteria_documents, *inputs.series_documents]
    product_codes = {row["insurance_code"].lower() for row in inputs.hira_products}
    compiled = None
    if source_guard:
        permit_grants = {row["item_seq"]: search_join_grant(
            "mfds", "alias", row, inputs.mfds_checked_through or inputs.source_dates.get("mfds") or row["permit_date"],
            [row["item_seq"], "item_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "status"])
            for row in summaries}
        alias_grants = {key: tuple(permit_grants[seq] for seq in matches) for key, matches in name_witnesses.items()}
        citation_grants = {row["insurance_code"].lower(): search_join_grant(
            "hira-product-catalogue", "code", row,
            inputs.hira_products_fetched_on or inputs.source_dates.get("hira_products") or row["effective_date"],
            [row["insurance_code"], "insurance_code"]) for row in inputs.hira_products}
        compiled = compile_search_projection(public_documents, names, inputs.class_headings, paths=new_paths,
                                             drug_editions=drug_editions, product_codes=product_codes,
                                             presentation=browser_entry_fields, alias_grants=alias_grants,
                                             citation_grants=citation_grants)
    index = build_index(public_documents, names, class_headings=inputs.class_headings, presentation=browser_entry_fields)
    for record in index:
        if (record["key"], record["sequence"]) in drug_editions:
            record["coverage_ordinal"] = record["ordinal"]
        if record["key"] in new_paths:
            record["page_path"] = new_paths[record["key"]]
    criteria_bytes = criteria_index_bytes(index, product_codes)
    document_bytes = document_index_bytes(index)
    origins = None
    if source_guard:
        bindings = verify_search_projection(compiled, index, criteria=criteria_bytes, source_documents=document_bytes)
        if lookup is not None:
            origins = encoded(response_origins(criteria_bytes, bindings["search-index.json"]))
            if coverage is not None and "response_feeds" in coverage:
                spec = coverage_contract_fields()["response_spec"]
                fields = {"response_spec": spec, "response_index_sha256": sha256(criteria_bytes).hexdigest(),
                          "response_origins_sha256": sha256(origins).hexdigest(),
                          "response_feed_runs": response_feed_runs(json.loads(origins), spec["filters"]["criterion_feeds"])}
                coverage = {**coverage, **fields, "build_id": response_build_id(coverage["build_id"], fields)}
                inputs = replace(inputs, coverage=encoded(coverage))
        source = source_manifest(coverage, criteria_bytes, has_lookup=lookup is not None, index=index, stage=inputs.stage4b, faq=inputs.hira_faq,
                                 relations=inputs.relations or (), field_bindings=bindings)
    mfds_rows, mfds_build = project_mfds(inputs.mfds_items, lambda path, content: emit(f"mfds/{path}", content))
    emit("search-index.json", criteria_bytes)
    emit("documents-index.json", document_bytes)
    grams = document_grams(document_bytes) if source_guard else ""
    index_digest = sha256(criteria_bytes).hexdigest()
    lookup_bytes = None
    lookup_authority = {}
    if lookup is not None:
        authority = {"authority": sha256(source).hexdigest()} if source is not None else {}
        if source_guard and audit is not None:
            authority["authorize"] = lookup_authority.update
        lookup_bytes = lookup(drug_groups, catalog, index, index_digest, **authority)
    if lookup_bytes is not None:
        if origins is not None:
            emit(RESPONSE_ORIGINS_PATH, origins)
        emit(LOOKUP_PATH, lookup_bytes)
    response_meta = response_default_meta(DATED_RESPONSE_DEFAULT, source_guard, coverage, lookup_bytes)
    search_collected = search_checked_through(inputs, groups)
    product_digest = ""
    products = None
    if inputs.hira_products or inputs.mfds_items:
        if inputs.permit_links:
            require_product_permit_grant()
        prepared = prepared or prepare_targets(inputs)
        products = product_index(inputs.hira_products, [item for _, item in inputs.mfds_items or ()], index, catalog,
                                 membership=prepared["membership"] if prepared else None, permit_links=inputs.permit_links,
                                 english_names=inputs.english_names)
        product_bytes = product_shards(products, emit)
        product_digest = sha256(product_bytes).hexdigest()
        emit(PRODUCT_INDEX_FILE, product_bytes)
    if response_meta:
        pin, slices = criteria_slices(criteria_bytes, inputs.coverage, inputs.search_words, search_collected,
                                      unpacked_lookup(json.loads(lookup_bytes)) if lookup_bytes else None,
                                      set(products["aliases"].values()) if products else ())
        response_meta += "\n" + slice_meta(pin)
        for label, keys in zip(("검색어가 없는 기준", "검색어를 쓰지 않는 기준"), word_gaps(criteria_bytes, inputs.search_words) if inputs.search_words else ()):
            print(f"{label} {len(keys)}개" + "".join(f"\n  {key}" for key in keys[:40]), file=sys.stderr)
        for path, content in slices.items():
            emit(path, content)
    if coverage is not None:
        emit("coverage/phase1.json", inputs.coverage)
        if claims_pin:
            emit(REVIEWED_CLAIMS_PATH, encoded(claims))
            emit(REVIEWED_CLAIMS_SCRIPT, (ASSETS / "reviewed-claims.js").read_bytes())

    footer = latest_notice_label(inputs.documents) + last_success_label(inputs.latest_collected, inputs.stale_sources)
    target_digest, target_entries = "", []
    target_authorizations = {}
    label_pin = ""
    routes = {}
    target_routes = None
    if inputs.relations is not None:
        permits = [item for _, item in inputs.mfds_items or ()]
        prepared = prepared or prepare_targets(inputs)
        targets = assemble_targets(inputs.relations, inputs.title_targets, target_hira_entries(inputs),
                                   inputs.hira_products, permits, prepared=prepared)
        if source_guard:
            verify_target_relations(targets, inputs.relations, prepared)
        slugs = target_slugs(targets)
        product_records = {row["insurance_code"]: row for row in inputs.hira_products}
        permit_records = {item["item_seq"]: item for item in permits}
        if source_guard and inputs.usage:
            routes = label_routes(targets, slugs, groups, catalog, members, permit_records, name_witnesses, inputs.relations)
            for route in routes.values():
                if not route["permits"]:
                    continue
                labels = encoded([permit_label_fields(permit_records[seq], inputs.usage.get(seq, ()))
                                  for seq in route["permits"]])
                route["digest"] = sha256(labels).hexdigest()
                emit(f'mfds/labels/{route["digest"]}.json', labels)
            directory = encoded(routes)
            emit("mfds/labels/index.json", directory)
            cards = card_links(routes)
            emit("mfds/labels/cards.json", cards)
            label_pin = sha256(directory).hexdigest()
        if source_guard and audit is not None:
            target_routes = compile_target_routes(
                targets, slugs, inputs.hira_products, inputs.hira_products_fetched_on
            )
        index_bytes, files = target_files(targets, inputs.hira_products, slugs)
        budget(TARGET_INDEX, index_bytes, INDEX_GZIP_LIMIT)
        emit(TARGET_INDEX, index_bytes)
        for path, content in files.items():
            budget(path, content, SHARD_GZIP_LIMIT)
            emit(path, content)
        target_digest = sha256(index_bytes).hexdigest()
        faq = faq_links(inputs.hira_faq, targets, product_records, permit_records,
                        allow_body=source is None) if inputs.hira_faq else {}
        headings = {f"targets/drug/{slugs[key]}.html": row["label"] for key, row in targets.items()}
        if source_guard:
            faq_origins = {post["url"]: post for post in inputs.hira_faq}
            target_authorizations = {
                f"targets/drug/{slugs[key]}.html": compile_target_fields(
                    row, products=product_records, permits=permit_records, faq=faq.get(key, ()),
                    fetched=inputs.hira_products_fetched_on, checked=inputs.mfds_checked_through, faq_origins=faq_origins)
                for key, row in targets.items()
            }
        for path, page in target_pages(targets, slugs, groups=groups, catalog=catalog, members=members,
                                       products=inputs.hira_products, permits=permits, faq=faq,
                                       fetched_on=inputs.hira_products_fetched_on,
                                       mfds_checked=inputs.mfds_checked_through, footer=footer,
                                       checked_through=inputs.checked_through, newest_notices=inputs.newest_notices):
            if source_guard:
                target_heading_receipt(page, headings.get(path))
            content = page.encode()
            budget(path, content, PAGE_GZIP_LIMIT)
            emit(path, content)
            target_entries.append(path)
    book_pages = approved_book_pages(books, inputs, members) if books is not None else {}
    for path, page in criterion_pages(groups, catalog, footer, names, members,
                                      newest_notices=inputs.newest_notices, checked_through=inputs.checked_through,
                                      drugs={key: route for key, route in routes.items() if "target" in route}):
        emit(path, book_pages.pop(path, page).encode())
    if book_pages:
        raise ValueError("심평원 책자 이력 페이지의 허용 목록이 일치하지 않습니다.")
    for path, page in annex_pages(annex_documents(criteria_documents), footer, coverage=coverage is not None,
                                  checked_through=inputs.checked_through):
        emit(path, page.encode())
    for path, page in page_redirects(catalog, inputs.redirects):
        emit(path, page.encode())
    latest_notice = latest_notice_date(inputs.documents)
    as_of = coverage["as_of"] if coverage else "19700101"
    changes = revision_changes(groups, catalog, members or {}, as_of)
    emit(PAGE, change_page(changes))
    emit(FEED, atom_feed(changes, as_of))
    for path, content in crawler_files([(SITE_URL, latest_notice), (SITE_URL + CATALOG_PAGE, latest_notice)] +
                                      [(SITE_URL + entry["path"], entry["lastmod"]) for entry in catalog] +
                                      [(SITE_URL + path, latest_notice) for path in target_entries]):
        emit(path, content.encode())
    shared = [inputs.coverage, coverage_page(coverage, products=bool(product_digest)).encode()] if coverage is not None else []
    if shared:
        emit("coverage/index.html", shared[1])
    stage4b_digest, stage4b_assets = (
        stage4b_output(inputs.stage4b, coverage, inputs.relations, inputs.checked_through("benefit"), emit,
                       search_collected)
        if inputs.stage4b is not None else ("", None)
    )
    listed = catalog if books is None else approved_catalog(inputs, books)
    emit(CATALOG_PAGE, catalog_page(catalog_sections(listed, inputs.series_notes, coverage), footer,
                                    coverage=coverage is not None, collected=search_collected))
    if books is None:
        home = render_index_page(catalog, footer, inputs.documents, latest_notice, mfds_build,
                                 series_notes=inputs.series_notes, lookup_bytes=lookup_bytes, product_digest=product_digest,
                                 coverage=coverage, coverage_bytes=inputs.coverage, target_digest=target_digest,
                                 stage4b_digest=stage4b_digest, notice_grams=grams, claims_pin=claims_pin,
                                 collected=search_collected, newest_notices=inputs.newest_notices,
                                 response_meta=response_meta)
        home = (home + "\n").encode()
    else:
        home = approved_home(inputs, listed, mfds_build, lookup_bytes=lookup_bytes, product_digest=product_digest,
                             target_digest=target_digest, stage4b_digest=stage4b_digest, notice_grams=grams,
                             collected=search_collected, claims_pin=claims_pin, response_meta=response_meta)
    if label_pin:
        meta = f'<meta name="permit-labels" content="mfds/labels/index.json" data-sha256="{label_pin}">' \
               f'<meta name="drug-card-links" content="mfds/labels/cards.json" data-sha256="{sha256(cards).hexdigest()}">'
        home = home.replace(b"</head>", meta.encode() + b"</head>", 1)
    if stage4b_assets is not None:
        stage4b_assets.check_home(home, *shared)
        if report_size:
            stage4b_assets.report(len(home), *(len(content) for content in shared))
    emit("index.html", home)
    if source is not None:
        emit(SOURCE_MANIFEST_PATH, encoded(public_sources(json.loads(source))))
        if audit is not None:
            authorization = dict(stage4b_assets.authorization) if stage4b_assets else {}
            if lookup_authority:
                authorization["lookup"] = lookup_authority
            if target_routes is not None:
                authorization["target-routes"] = target_routes
            if products is not None and products.get("permits"):
                authorization["product-permits"] = {code: inputs.permit_links[code] for code in products["permits"]}
            audit(source, authorization, target_authorizations)
    return (len(index), len(mfds_rows), len(catalog), len(names)), drug_groups, catalog


def compile_target_routes(targets, slugs, products, edition):
    rows = {row["insurance_code"]: row for row in products}
    routes = defaultdict(list)
    types = {"ingredient": "성분", "ingredient_combination": "복합 성분"}
    headings = {}
    source = "hira-product-catalogue"
    policy = SOURCE_POLICY[source]
    use, transform = "target-code", "code-to-target"
    uses = frozenset({use}) if "exact_route" in policy["roles"]["code"] else frozenset()

    def add(code, row, field, value):
        if len(code) == 9 and code_key(code) == code.lower():
            proof = FieldGrant(source, edition or row["effective_date"], content_hash(row),
                               [row["insurance_code"], field], "건강보험심사평가원", policy["reuse"],
                               uses, frozenset({transform}))
            routes[code.lower()].append(compile_field(value, use=use, transform=transform, grants=(proof,)))

    for identifier, target in sorted(targets.items()):
        headings[identifier] = [f"targets/drug/{slugs[identifier]}.html", target["label"], types[target["type"]]]
        ingredients = {}
        for code in sorted(target["products"]):
            row = rows[code]
            add(code, row, "insurance_code", ["약가기준 보험코드", "제품", identifier, row["effective_date"]])
            if row["ingredient_code"]:
                ingredients.setdefault(row["ingredient_code"], row)
        for code, row in sorted(ingredients.items()):
            add(code, row, "ingredient_code", ["주성분코드", "성분", identifier, ""])
    return {"targets": {key: content_hash(value) for key, value in headings.items()}, "codes": dict(routes)}


def budget(path: str, content: bytes, limit: int) -> None:
    size = len(gzip.compress(content, 9, mtime=0))
    if size > limit:
        raise ValueError(f"약제 대상 게시 파일이 크기 한도를 넘었습니다: {path} {size:,}바이트 > {limit:,}바이트")


def approved_output(inputs: SiteInputs, books: dict, *, lookup=None, prepared=None) -> dict[str, str]:
    manifest = {path: sha256(source.read_bytes()).hexdigest() for path, source in static_files(SITE_FILES)}

    def approve(path, content):
        manifest[path] = sha256(content).hexdigest()

    project_output(inputs, approve, lookup=lookup, books=books, prepared=prepared)
    return manifest


def target_hira_entries(inputs: SiteInputs) -> list[dict]:
    return [{"block_identity": entry["block_identity"], "title": entry.get("title") or ""}
            for document in inputs.hira_documents for entry in document["entries"] if entry["class_no"]]


def prepare_targets(inputs: SiteInputs) -> dict | None:
    if inputs.relations is None or not inputs.hira_products:
        return None
    return prepare_membership(inputs.relations, inputs.title_targets, target_hira_entries(inputs), inputs.hira_products,
                              [item for _, item in inputs.mfds_items or ()])


def build_output(public: Path, inputs: SiteInputs, *, lookup=None, prepared=None, audit=None) -> tuple[int, int, int, int]:
    public.mkdir()
    copy_static_files(SITE_FILES, public=public)
    (public / "mfds" / "blocks").mkdir(parents=True, exist_ok=True)
    if inputs.mfds_items is not None:
        (public / "mfds" / "items").mkdir(exist_ok=True)

    def write(path, content):
        target = public / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    counts, _, _ = project_output(inputs, write, lookup=lookup, prepared=prepared,
                                  report_size=inputs.stage4b is not None, audit=audit)
    if inputs.stage4b is not None:
        sizes = [path.stat().st_size for path in public.rglob("*") if path.is_file()]
        print(f"사이트 전체 {sum(sizes):,} B / {len(sizes):,}개")
    return counts


def approved_book_pages(books: dict, inputs: SiteInputs, members: dict | None = None) -> dict[str, str]:
    groups = defaultdict(list)
    for row, notice_date in books.values():
        groups[row["page_path"]].append({
            **row, "notice_date": notice_date, "class_no": row["series_label"],
        })
    footer = latest_notice_label(inputs.documents) + last_success_label(inputs.latest_collected, inputs.stale_sources)
    paths = {row["key"]: row["page_path"].removeprefix("criteria/") for row, _ in books.values()}
    pages = {}
    for path, records in groups.items():
        records.sort(key=lambda row: (row["effective_date"], row["sequence"]), reverse=True)
        newest = records[0]
        page = criteria_page(newest, records, path, heading=f'{newest["title"]} · {series_name(newest["series_label"])}',
                             class_label=newest["class_header"], coverage_members=members or {}, notice_paths=paths,
                             collected=inputs.checked_through("hira"))
        pages[unquote(path)] = page.replace(FOOTER_LABEL_PLACEHOLDER, footer) + "\n"
    return pages


def approved_catalog(inputs: SiteInputs, books: dict) -> list[dict]:
    drug_documents = [*inputs.documents, *inputs.hira_documents]
    newest = {}
    for document in drug_documents:
        version = document["version"]
        for row in document["entries"]:
            if not row["class_no"]:
                continue
            item = row["block_identity"]
            order = row.get("effective_date") or version["시행일자"], version["행정규칙일련번호"]
            if item not in newest or order > newest[item][0]:
                newest[item] = order, row
    series_ids = {row["block_identity"] for document in inputs.series_documents for row in document["entries"]
                  if row["class_no"]}
    slugs = page_slugs([*newest, *series_ids])
    headings = {**inputs.class_headings, "일반원칙": "일반원칙"}
    catalog = [{
        "title": row["title"], "path": f"criteria/{quote(slugs[item])}.html",
        "class_no": row["class_no"], "class_header": headings.get(row["class_no"], f'[{row["class_no"]}]'),
    } for item, (_, row) in newest.items()]
    book_revisions = {}
    for (series, item, sequence), (row, _) in books.items():
        order = row["effective_date"], sequence
        key = series, item
        if key not in book_revisions or order > book_revisions[key][0]:
            book_revisions[key] = order, row
    catalog.extend({"series": series, "title": row["title"], "class_header": row["class_header"],
                    "path": row["page_path"]} for (series, _), (_, row) in book_revisions.items())
    return sorted(catalog, key=lambda row: row["title"].casefold())


def approved_home(inputs: SiteInputs, catalog: list[dict], mfds_build: str, *,
                  lookup_bytes: bytes | None = None, product_digest: str = "", target_digest: str = "",
                  stage4b_digest: str = "", notice_grams: str = "", collected: str = "",
                  claims_pin: dict | None = None, response_meta: str = "") -> bytes:
    footer = latest_notice_label(inputs.documents) + last_success_label(inputs.latest_collected, inputs.stale_sources)
    home = render_index_page(catalog, footer, inputs.documents, latest_notice_date(inputs.documents), mfds_build,
                             series_notes=inputs.series_notes, lookup_bytes=lookup_bytes, product_digest=product_digest,
                             coverage=json.loads(inputs.coverage), coverage_bytes=inputs.coverage,
                             target_digest=target_digest, stage4b_digest=stage4b_digest, notice_grams=notice_grams,
                             collected=collected,
                             newest_notices=inputs.newest_notices, claims_pin=claims_pin, response_meta=response_meta)
    return (home + "\n").encode()
