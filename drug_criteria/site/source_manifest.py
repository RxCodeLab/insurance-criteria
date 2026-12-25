import json
import re
from hashlib import sha256
from html import unescape
from urllib.parse import parse_qsl, quote, urlsplit

from collections import Counter, defaultdict

from drug_criteria.contracts.procedure_names import SOURCE as PROCEDURE_SOURCE, lookup_procedure_names
from drug_criteria.contracts.criterion_codes import criterion_citations, insurance_code, published_citations
from drug_criteria.contracts.criteria_constants import MAX_BODY_CHARS
from drug_criteria.contracts.criterion_text import criterion_text
from drug_criteria.contracts.site_series import BOOK_PAGE_OFFSETS, HIRA_BOOK_URLS, SERIES_FIELDS
from drug_criteria.contracts.mfds_permits import permit_detail_url
from drug_criteria.contracts.notice_links import notice_url
from drug_criteria.contracts.onc_titles import ONC_SECTION_ALIASES
from drug_criteria.contracts.public_paths import annex_page_path
from drug_criteria.contracts.public_search import ALIAS_ITEMS, WART_ITEM
from drug_criteria.contracts.reviewed_branch_records import attested_branch, load_reviewed_branch_records, reviewed_claims
from drug_criteria.contracts.source_authorization import (
    BOOK_SEARCH_FIELDS, FieldGrant, HIRA_BOOK, HIRA_LINK_SERIES, SEARCH_FIELDS, SEARCH_SOURCES, SEARCH_USES,
    SEARCH_PROOF_FIELDS, SOURCE_POLICY, artifact_grant, compile_field, content_hash,
    encoded, require_booklet_fields, require_source_role, target_row_fields,
)
from drug_criteria.contracts.stage4b import CLASS_PATTERN, FEE_LOOKUP, MATERIAL_SOURCE, OPERATIONS, RIGHTS, class_root, exact_key
from drug_criteria.contracts.table_records import _dehyphenate_cell_text, view_ranges
from drug_criteria.infra.common import is_official_https_url


def compile_search_field(field, value, source, edition, checksum, locator, owner, attribution, use, contributors=()):
    book = source in HIRA_LINK_SERIES
    rule = (BOOK_SEARCH_FIELDS if book else SEARCH_FIELDS).get(field)
    if rule is None or source not in SEARCH_SOURCES.get(use, ()):
        raise ValueError("게시 필드의 사용처 또는 변환에 대한 원천 인가가 없습니다.")
    role, permission, transform = rule
    if role == "proof" and field not in SEARCH_PROOF_FIELDS[source]:
        raise ValueError("게시 필드의 원천 역할에 해당하는 인가가 없습니다.")
    source_policy = SOURCE_POLICY[source]["roles"]
    if permission not in source_policy.get(role, ()) or (book and field == "body" and value != ""):
        raise ValueError("게시 필드의 원천 역할에 해당하는 인가가 없습니다.")
    evidence = FieldGrant(source, edition, checksum, locator, owner, attribution, frozenset({use}),
                          frozenset({transform}))
    for contributor in contributors:
        join_role = {"aliases": ("mfds", "alias"), "cited_codes": ("hira-product-catalogue", "code")}.get(field)
        if (join_role is None or contributor.source != join_role[0]
                or "lexical" not in SOURCE_POLICY[contributor.source]["roles"].get(join_role[1], ())):
            raise ValueError("게시 필드의 결합 원천 역할에 해당하는 인가가 없습니다.")
    if field == "aliases" and not book and not contributors:
        raise ValueError("게시 별칭의 결합 원천 인가가 누락되었습니다.")
    if field == "cited_codes":
        joined = {grant.locator[0].lower() for grant in contributors}
        if {code for code in value if insurance_code(code)} != joined:
            raise ValueError("게시 인용 코드의 결합 원천 위치가 일치하지 않습니다.")
    return compile_field(value, use=use, transform=transform, grants=(evidence, *contributors))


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
HIRA_NOTICE = re.compile(r"/(?:bbsDummy\.do|rc/drug/insuadtcrtr/bbsView\.do)")
LOCATOR_NUMBERS = {"table", "page", "row", "instruction", "child", "cell", "control", "paragraph", "outer_row", "section",
                   "column", "last_page", "slot", "occurrence"}
LOCATOR_LISTS = {"cells", "rows", "detail_rows", "container", "continuations"}
LOCATOR_OBJECTS = {"comparison", "new", "old"}
LOCATOR_ARTIFACT = re.compile(r"(?:onc|guideline)/(?:attachments/[0-9]+-[0-9]+\.bin|[A-Za-z0-9_-]+\.pdf)")


def official_receipt_url(source, url, member=None):
    if source == "36723":
        return url == PROCEDURE_SOURCE["notice_url"]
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

    if source in {"mohw_benefit", "mohw_relation"} and (post := query.get("list_no")):
        return url == notice_url("mohw-" + post)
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
            elif (key, value) in (("kind", "tableCell"), ("title_side", "old")):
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
    field = {"publisher": rule.get("owner") or (value.get("publisher") if role == "attribution" else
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


def verify_index_tables(entry, body, projected):
    tables = entry.get("tables", ())
    eligible = []
    for table in view_ranges(tables):
        if table["view"]["source_end"] > len(body):
            break
        eligible.append(table)
    views = projected.get("table_views", [])
    annex = annex_page_path(entry) if entry.get("action") == "annex" and not entry["class_no"] and tables else None
    keys = ({"annex_path"} if annex else set()) | ({"table_views"} if eligible else set())
    if len(views) != len(eligible) or projected.get("annex_path") != annex or projected.keys() != keys:
        raise ValueError("공개 검색 표 또는 별지 연결이 원본 범위와 일치하지 않습니다.")
    for table, (start, end, title, headers, rows) in zip(eligible, views):
        view = table["view"]
        bounds = [len(body[:view[field]].encode("utf-16-le")) // 2 for field in ("source_start", "source_end")]
        if (bounds != [start, end] or title != (view["heading"] or entry["title"])
                or headers != len(table["header_rows"]) or len(rows) != table["rows"]):
            raise ValueError("공개 검색 표의 제목 또는 행 범위가 원본과 일치하지 않습니다.")
        cells = sorted(table["cells"], key=lambda cell: (cell["row"], cell["col"]))
        labels = table["cols"] - len(table["column_labels"]) if table["shape"] == "matrix" else 1
        scopes = [(3 if cell["colSpan"] > 1 else 1) if cell["row"] < headers else
                  (4 if cell["rowSpan"] > 1 else 2) if cell["col"] < labels and table["shape"] in {"matrix", "key-value"}
                  else 0 for cell in cells]
        detailed = headers > 1 or 3 in scopes or 4 in scopes
        column_headers = [(index, cell) for index, cell in enumerate(cells) if scopes[index] in {1, 3}]
        row_headers = [(index, cell) for index, cell in enumerate(cells) if scopes[index] in {2, 4}]
        expected = [[] for _ in rows]
        for cell, scope in zip(cells, scopes):
            row, col, height, width = (cell[key] for key in ("row", "col", "rowSpan", "colSpan"))
            text = cell["text"]
            yes = (table["shape"] == "matrix" and row >= headers and col >= labels
                   and _dehyphenate_cell_text(text) in {"인정", "○", "◯", "O", "✓", "●"})
            record = [text, height, width, scope | (8 if col == 0 else 0) | (16 if yes else 0)]
            if detailed and not scope:
                column_ids = [index for index, heading in column_headers if heading["col"] < col + width
                              and col < heading["col"] + heading["colSpan"]]
                row_ids = [index for index, heading in row_headers if heading["col"] < col and heading["row"] < row + height
                           and row < heading["row"] + heading["rowSpan"]]
                if column_ids or row_ids:
                    record.append(column_ids + row_ids)
            expected[row].append(record)
        if rows != expected:
            raise ValueError("공개 검색 표의 셀 내용 또는 병합이 원본과 일치하지 않습니다.")


def compile_search_projection(documents, names, headings, *, paths=None, drug_editions=(),
                              product_codes=(), presentation=None, alias_grants=None, citation_grants=None):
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
            name_grants = ()
            if not alias and class_no and (name := names.get(key)):
                alias = "\n".join((name["ingredient"], ", ".join(brand for brand, _ in name["brands"][:3]))).strip()
                if alias and not (name_grants := (alias_grants or {}).get(key)):
                    raise ValueError("식약처 품명 별칭의 원천 인가가 누락되었습니다.")
            fields = {"key": key, "title": entry["title"], "class_header": heading, "body": body,
                      "aliases": alias or "", "class_no": class_no, "sequence": sequence,
                      "source_sha256": attachment["sha256"], "ordinal": attachment["ordinal"], "series": entry.get("series")}
            expected[content_hash(fields)] += 1
            fields = presentation(entry, body) if presentation else {}
            verify_index_tables(entry, body, fields)
            public = {"title": entry["title"], "body": body, "notice_number": version["발령번호"],
                      "effective_date": entry.get("effective_date") or version["시행일자"], "sequence": sequence,
                      **fields}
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
            source = entry.get("series")
            if not source:
                if class_no:
                    source = "hira_drug" if "hira_url" in attachment else "mohw_drug"
                else:
                    source = "reviewed_qa" if attachment.get("qa_source") else "mohw_notice"
            if source not in SOURCE_POLICY:
                raise ValueError("공개 검색 색인의 출처 사용 정책이 누락되었습니다.")
            require_booklet_fields(public, source)
            credit = public.get("attribution")
            owner = ("보건복지부" if source.startswith("mohw_") or public.get("publisher") == "mohw.go.kr"
                     else "건강보험심사평가원")
            edition = version["발령번호"] or str(sequence)
            location = [attachment["ordinal"], entry.get("source_locator") or key]
            use = SEARCH_USES[bool(class_no)]
            code_grants = ()
            if public.get("cited_codes"):
                available = citation_grants or {}
                code_grants = tuple(available[code.lower()] for code in public["cited_codes"] if code.lower() in available)
            granted = {field: compile_search_field(
                field, value, source, edition, attachment["sha256"], location, owner, credit or edition, use,
                {"aliases": name_grants, "cited_codes": code_grants}.get(field, ()))
                for field, value in public.items()}
            fields = {field: [*grant[:3], grant[3][1:]] for field, grant in granted.items()}
            authorized.append((bool(class_no), [granted["title"][3][0], fields]))
    bindings = {path: sorted((row for flag, row in authorized if flag == classed), key=encoded)
                for path, classed in (("search-index.json", True), ("documents-index.json", False))}
    return expected, bindings


def verify_search_projection(compiled, rows, *, criteria, source_documents):
    expected, bindings = compiled
    keys = ("key", "title", "class_header", "body", "aliases", "class_no", "sequence", "source_sha256", "ordinal", "series")
    actual = Counter(content_hash({key: row.get(key, "" if key == "aliases" else None) for key in keys}) for row in rows)
    if expected != actual:
        raise ValueError("검색 색인의 필드가 검토한 원본 자료와 일치하지 않습니다.")
    for path, raw in (("search-index.json", criteria), ("documents-index.json", source_documents)):
        expected = Counter(encoded({field: grant[0] for field, grant in row.items()}) for _, row in bindings[path])
        actual = Counter(encoded({field: content_hash(value) for field, value in row.items()}) for row in json.loads(raw))
        if expected != actual:
            raise ValueError("공개 검색 필드가 검토한 원본 투영과 일치하지 않습니다.")
    return bindings


def approved_assignments(coverage, relations):
    authorized = {}
    members = {member["revision_id"]: member for member in coverage["benefit_members"]}
    records = load_reviewed_branch_records()["records"]
    for row in relations or ():
        subject, target = row["subject"], row["target"]
        code = target["id"]
        if (subject.get("series") == "mohw_benefit" and target.get("type") == "procedure_code"
                and row["kind"] == "applies_to" and row["status"] == "confirmed"
                and subject["id"] in members and CLASS_PATTERN.fullmatch(code) and row["method"] == "title_code"
                and code not in records.get(subject["id"], {}).get("aliases", ())):
            member = members[subject["id"]]
            if permit_assignment(member):
                authorized[exact_key(code), member["revision_id"]] = member
    for revision, member in members.items():
        branch = attested_branch(member, records)
        if branch and branch["assignment"] and permit_assignment(member):
            authorized[exact_key(branch["assignment"]), revision] = member
    return authorized


def expected_criterion_routes(members, relations, issued):
    registry = load_reviewed_branch_records()
    records = registry["records"]
    direct = defaultdict(set)
    for relation in relations or ():
        subject, target = relation["subject"], relation["target"]
        code = target["id"]
        if (subject.get("series") == "mohw_benefit" and target.get("type") == "procedure_code"
                and relation["kind"] == "applies_to" and relation["status"] == "confirmed"
                and CLASS_PATTERN.fullmatch(code) and relation["method"] == "title_code"
                and code not in records.get(subject["id"], {}).get("aliases", ())):
            direct[subject["id"]].add(code)
    expected = defaultdict(list)
    for member in members:
        revision, item = member["revision_id"], member["item_id"]
        codes = direct[revision]
        keys = {alias for alias, target in ALIAS_ITEMS.items() if target == item}
        branch = attested_branch(member, records)
        if branch:
            keys.update(branch["aliases"])
            if branch["assignment"]:
                codes.add(branch["assignment"])
        if item == WART_ITEM:
            keys.add("사마귀제거술")
        if "Detachable coil" in member["title_display"]:
            keys.add("Detachable coil")
        keys.update(class_root(code) for code in codes.difference(registry["excluded_class_roots"]))
        for key in {exact_key(code) for code in keys | codes}:
            expected[key, item].append({**member, **({"issued_code": key} if (key, revision) in issued else {})})
    return {key: {"namespace": "criterion", "area": members[0]["domain"], "item_id": key[1], "revisions": members}
            for key, members in expected.items()}


def verify_exact_projection(rows, coverage, relations, data):
    authorized = approved_assignments(coverage, relations)
    expected_criteria = expected_criterion_routes(coverage["benefit_members"], relations, authorized)
    endpoints = {row["scope"]: row["endpoint"] for row in data.fee_receipt["operations"]}
    expected = Counter((code, encoded(row)) for (code, _), row in expected_criteria.items())
    for operation, label in data.fee_rows:
        expected[exact_key(label), encoded({
            "namespace": "15021028", "operation": operation, "label": label, "area": "행위",
            "path": FEE_LOOKUP, "source": FEE_LOOKUP, "state": "수가 코드 관측",
            "locator": [endpoints[operation]], "observed": data.fee_receipt["fetched_on_kst"], "rights": RIGHTS,
        })] += 1
    for code, name in data.observed_materials:
        expected[exact_key(code), encoded(["a", code, name])] += 1
    actual = Counter()
    for code, packed in rows.items():
        for row in packed:
            if isinstance(row, list):
                if row[0] == "a":
                    actual[code, encoded(row)] += 1
                elif row[0] not in {"m", "c"} or len(row) != 6:
                    raise ValueError("치료재료 정확 조회 행 형식이 다릅니다.")
            elif row["namespace"] in {"criterion", "15021028"}:
                actual[code, encoded(row)] += 1
            elif row["namespace"] in {"3074384", "15074794"}:
                raise ValueError("공개 허용 범위 밖의 공급자 필드입니다.")
    if actual != expected:
        changed = (actual - expected) or (expected - actual)
        _, raw = next(iter(changed))
        row = json.loads(raw)
        if isinstance(row, list):
            raise ValueError("치료재료 관측판의 게시 필드가 검토한 원천과 다릅니다.")
        if row["namespace"] == "criterion":
            raise ValueError("정확 조회 기준의 필드 또는 조회 키가 검토한 원장과 다릅니다.")
        raise ValueError("수가 코드 관측의 게시 필드가 검토한 원천과 다릅니다.")
    return expected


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
        if view.get("url"):
            certified.append(content_hash(view))
    displayed = [content_hash(view) for view in row.get("evidence", ()) if view.get("url")]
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


def manifest(coverage, criteria_bytes, *, has_lookup=False, index=(), stage=None, faq=(), relations=(), field_bindings=None):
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
    if has_lookup:
        pairs = lookup_procedure_names()
        attachment = PROCEDURE_SOURCE["attachment"]
        save("36723", attachment["sha256"], PROCEDURE_SOURCE["notice"], [attachment["flSeq"], 1, len(pairs)],
             ["36723", PROCEDURE_SOURCE["notice"], "procedure_names"], "procedure_name",
             PROCEDURE_SOURCE["notice_url"], pairs, None)
    claims = reviewed_claims(coverage, complete=stage is not None)
    if "reviewed_claims" in coverage and claims != coverage["reviewed_claims"]:
        raise ValueError("구조화한 청구 근거가 검토한 셀과 일치하지 않습니다.")
    for member, rows in claims.items():
        for row in rows:
            for citation in (row["source"], *([row["related_source"]] if "related_source" in row else [])):
                edition, attachment, checksum, table, number, url = citation
                save("mohw_benefit", checksum, edition, [attachment, table, number], member,
                     "claim", url, row, None)
    if stage is not None:
        records = load_reviewed_branch_records()["records"]
        for member in coverage["benefit_members"]:
            branch = attested_branch(member, records)
            if branch is None:
                continue
            source = branch["source"]
            revision = member["revision_id"]
            destination = f"{member['page_path']}#revision-{revision}"
            for alias in branch["aliases"]:
                save("mohw_benefit", source["sha256"], source["notice"],
                     [source["attachment"], source["table"], source["row"]], revision,
                     "reviewed_alias", source["url"], [exact_key(alias), destination], None)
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


def compile_target_fields(target, *, products, permits, faq, fetched, checked, faq_origins=None):
    def day(value):
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if len(value) >= 8 else ""

    def status(kind, start, end, horizon, *, unverified="", points=None):
        fields = {"kind": kind, "start": start, "end": end, "checked": horizon, "unverified": unverified,
                  "known-from": "", "conflicts": "[]", "intervals": "[]"}
        if points is not None:
            fields["points"] = points
        return fields

    def authorize(parts, source, edition, checksum, locator, owner, attribution, transform):
        use = "target-display"
        require_source_role(source, transform, use)
        grant = FieldGrant(source, edition, checksum, locator, owner, attribution,
                           frozenset({use}), frozenset({transform}))
        return compile_field(target_row_fields(parts), use=use, transform=transform, grants=(grant,))

    product_rows, permit_rows, faq_rows = [], [], []
    for code in target.get("products", ()):
        row = products[code]
        price = f'{int(row["ceiling_price"]):,}원 / {row["unit"]}' if row["ceiling_price"].isdigit() else "상한금액 없음"
        coverage = row["coverage"]
        operative = coverage in {"급여", "임의불가", "삭제"}
        parts = [f"보험코드 {code}", row["manufacturer"], coverage if operative else "", price,
                 f'적용일 {day(row["effective_date"])}' if row["effective_date"] else ""]
        fields = None
        if not operative:
            marker = coverage or "급여 구분 없음"
        elif not fetched:
            marker = "해당일 확인 불가"
        else:
            marker = ""
            fields = (status("deletion", fetched, "", fetched) if coverage == "삭제"
                      else status("snapshot", fetched, "", fetched, points=fetched))
        meta = marker + " " + " · ".join(filter(None, parts))
        product_rows.append(authorize(
            (row["name"], meta, [], fields), "hira-product-catalogue", fetched or row["effective_date"],
            content_hash(row), [code, "name", "manufacturer", "coverage", "ceiling_price", "unit", "effective_date"],
            "건강보험심사평가원", "약가기준정보조회", "product-display"))
    for seq in target.get("permits", ()):
        row = permits[seq]
        start, end, permit_status = row.get("permit_date") or "", row.get("cancel_date") or "", row.get("status") or ""
        end_label = f"{permit_status} {day(end)}" if end else permit_status if permit_status != "정상" else ""
        parts = [f"품목기준코드 {seq}", row.get("entp_name", ""), f"허가일 {day(start)}", end_label, "허가 정보"]
        fields = (status("operative", start, end, checked,
                         unverified="" if end or permit_status in {"", "정상"} else start)
                  if checked and re.fullmatch(r"[0-9]{8}", start) else None)
        meta = ("해당일 확인 불가 " if fields is None else "") + " · ".join(filter(None, parts))
        url = permit_detail_url(quote(seq))
        permit_rows.append(authorize(
            (row["item_name"], meta, [url], fields), "mfds", checked or start,
            content_hash(row), [seq, "item_name", "entp_name", "permit_date", "status", "cancel_date"],
            "식품의약품안전처", "의약품안전나라 품목허가", "permit-display"))
    for row in faq:
        original = (faq_origins or {})[row["url"]]
        if any(row[field] != original[field] for field in ("title", "posted", "url")):
            raise ValueError("약제 대상 FAQ의 게시물 제목과 주소가 검토한 원문과 일치하지 않습니다.")
        faq_rows.append(authorize(
            (row["title"], f'게시일 {day(row["posted"])}', [row["url"]], None), "hira_faq", row["posted"],
            original["detail_sha256"], [original["id"], "title", "posted", "url"], "건강보험심사평가원",
            "암질환 사용약제 및 요법 FAQ", "faq-link"))
    relation_links = Counter()
    for lane in ("regimens", "related", "candidates"):
        for relation in target.get(lane, ()):
            urls = {view["url"] for view, _, locator in relation["source_cells"] if view.get("url") and locator}
            relation_links.update(urls)
    return {"heading": content_hash(["target-label", target["label"]]), "relation_links": dict(relation_links),
            "rows": {"target-products": sorted(product_rows), "target-permits": sorted(permit_rows),
                     "target-faq": sorted(faq_rows)}}


def bind_artifacts(source, approved, authorization=None, targets=None):
    value = json.loads(source)
    if authorization:
        value["authorization"] = authorization
    if targets:
        value["target_authorizations"] = targets
    value["pinned_artifacts"] = {path: checksum for path, checksum in approved.items()
                                 if artifact_grant(path).grant in {"pinned", "fields-and-pin"}}
    return encoded(value)
