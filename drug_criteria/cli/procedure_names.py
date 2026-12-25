"""Produce a private review file. Refresh never changes a published lookup."""

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from drug_criteria.contracts.criterion_codes import code_key
from drug_criteria.contracts.procedure_names import current_evidence, name_key, procedure_map, query_name, split_cell
from drug_criteria.contracts.stage4b import MANIFEST_PATH
from drug_criteria.infra.common import atomic_json
from drug_criteria.parsing.documents import checked_hwp_tables
from drug_criteria.parsing.fee_list import name_cells
from drug_criteria.search.local import checked_lookup, matches, phrase_fields
from drug_criteria.search.query_shape import compact_name, criteria_phrase, normalize_query_text, normalize_search_text, parse_query, product_query, writes_name
from drug_criteria.search.stage4b import resolve_with_manifest
from drug_criteria.sources.law.fee_list import ATTACHMENT, NOTICE_URL, fetch_fee_list
from drug_criteria.storage.search_records import (
    PUBLIC, published_product_key_hits, read_published_indexes, read_published_lookup, read_published_stage4b,
)
from drug_criteria.storage.stage4b import source_blob
from drug_criteria.verify.coverage import lookup_gzip_size

STATISTICS = {"name": "fee-statistical-navigation.json.gz", "bytes": 144544,
              "sha256": "c6dbc2e2fb9674f5becdd76949d5c59191856402603a7eb7deb30bbbf3cdbce7"}


def current_names(statistics):
    by_code = defaultdict(set)
    for _, _, code, _, name, _ in statistics:
        for end in range(1, len(code) + 1):
            if not code[end:end + 1].isdigit():
                by_code[code[:end]].add(name)
    return by_code


def source_candidates(cells, current):
    groups = defaultdict(list)
    excluded = Counter()
    for row in cells:
        key = code_key(row["classification"])
        names = split_cell(row["cell"])
        if not re.match("[가-힣]", key):
            excluded["unsupported"] += 1
        elif not names:
            excluded["no_pair"] += 1
        elif not current.get(key):
            excluded["absent"] += 1
        elif not any((evidence := current_evidence(names[0], current[key])).values()):
            excluded["renamed"] += 1
        elif not re.search("[가-힣]", query_name(names[0])):
            excluded["empty_korean"] += 1
        else:
            korean, english = names
            groups[name_key(english)].append(dict(row, key=key, korean=korean, english=english, current=evidence))
    return groups, excluded


def review(groups, records, lookup):
    cited = {code for row in records if row.get("series") == "mohw_benefit" for code in row.get("cited_codes", [])}
    text = "\0".join(normalize_search_text(row[field]) for row in records for field in ("title", "body"))
    unspaced = text.replace(" ", "")
    # Normalize the corpus once. Only English hits need the full Korean matcher.
    fields = ["\0".join([*map(normalize_search_text, phrase_fields(row)), normalize_query_text(row["title"]),
                         normalize_query_text(row.get("aliases") or "")]) for row in records]
    by_key = defaultdict(list)
    for row in records:
        by_key[row["key"]].append(row)
    candidates, losses, ambiguous, contextual = [], {}, [], []
    for key, rows in sorted(groups.items()):
        queries = {query_name(row["korean"]) for row in rows}
        if len(queries) != 1:
            ambiguous.append(key)
            continue
        korean = queries.pop()
        mentioned = any(row["key"] in cited for row in rows)
        # A notice may space the name another way (러버댐 장착), and the search finds it all the same.
        name = normalize_search_text(korean)
        if not (mentioned or name in text or name.replace(" ", "") in unspaced and any(matches(row, name) for row in records)):
            continue
        english = rows[0]["english"]
        effective = criteria_phrase(normalize_query_text(korean), {}, lookup)
        variants = {normalize_query_text(row["english"]) for row in rows}
        hits = {row["key"] for row, field in zip(records, fields) if any(v in field for v in variants)}
        lost = sorted(k for k in hits if not any(matches(row, effective) or writes_name(row, key) for row in by_key[k]))
        if lost:
            losses[english] = lost
        elif len(korean.replace(" ", "")) <= 2:
            contextual.append([english, korean])
        else:
            candidates.append(dict(pair=[english, korean], cited=mentioned, evidence=rows))
    return dict(candidates=candidates, lost=losses, ambiguous=ambiguous, contextual=contextual)


def route_conflicts(site, raw, pairs):
    manifest, problem = read_published_stage4b(site, MANIFEST_PATH)
    if problem or not manifest:
        raise ValueError("치료재료·행위 대상 색인을 확인할 수 없습니다.")
    lookup = checked_lookup(dict(raw, procedure_names=pairs))
    keys = {}
    for pair in pairs:
        for text in pair:
            query = parse_query(text)["query"]
            keys[text] = {compact_name(query), product_query(query)[0]}
    products = published_product_key_hits(site, set().union(*keys.values()))
    conflicts = {}
    for english, korean in pairs:
        if products.intersection(keys[english] | keys[korean]):
            conflicts[english] = "product"
            continue
        outcomes = []
        for text in (english, korean):
            _, day, routes = resolve_with_manifest(site, manifest, text, raw["as_of"], lookup=lookup)
            effective = criteria_phrase(parse_query(text)["literal"], {}, lookup)
            outcomes.append((day, routes, effective))
        if outcomes[0] != outcomes[1]:
            conflicts[english] = "route"
    return conflicts


def projected_size(raw, pairs):
    procedure_map(pairs)
    data = json.dumps(dict(raw, procedure_names=pairs), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return lookup_gzip_size(data.encode())


def read_tables(output_dir, attachment):
    def checked(path):
        if path.stat().st_size != ATTACHMENT["bytes"]:
            raise ValueError("첨부 크기가 다릅니다.")
        return checked_hwp_tables(path, ATTACHMENT["sha256"])

    if attachment:
        return checked(attachment)
    with TemporaryDirectory(dir=output_dir) as scratch:
        return checked(fetch_fee_list(Path(scratch)))


def main():
    parser = argparse.ArgumentParser(description="고시 영문 행위명 검토 후보 추출")
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--attachment", type=Path, help="해시를 확인할 2018-50호 첨부")
    args = parser.parse_args()
    if any(args.output_dir.resolve().is_relative_to(root.resolve()) for root in (PUBLIC, args.site)):
        parser.error("검토 파일은 게시 경로 밖에 저장해야 합니다.")
    raw, problem = read_published_lookup(args.site)
    indexes = read_published_indexes(args.site)
    if problem or not raw or not indexes or raw.get("index_sha256") != indexes[1]["search-index.json"]:
        parser.error("검색 색인과 조회 자료의 지문을 확인할 수 없습니다.")
    lookup = checked_lookup(dict(raw, procedure_names=[]))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        tables = read_tables(args.output_dir, args.attachment)
    except ValueError as error:
        parser.error(str(error))
    statistics = source_blob(Path("data/stage4b"), STATISTICS, STATISTICS["name"])
    groups, excluded = source_candidates(name_cells(tables), current_names(statistics))
    report = review(groups, [r for r in indexes[0] if not r.get("role")], lookup)
    broad = [row["pair"] for row in report["candidates"]]
    narrow = [row["pair"] for row in report["candidates"] if row["cited"]]
    try:
        conflicts = route_conflicts(args.site, raw, broad)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(f"영문 행위명 연결 확인 실패 ({type(error).__name__})")
    if conflicts:
        parser.error(f"약가 품목 또는 행위 연결 충돌 {len(conflicts)}건")
    sizes = {"union": projected_size(raw, broad), "cited": projected_size(raw, narrow)}
    scope = "union" if sizes["union"] < 385000 else "cited"
    if sizes[scope] > 400000:
        parser.error("조회 자료의 압축 용량 한도를 넘었습니다.")
    report["prefix_only"] = [row["pair"] for row in report["candidates"]
                             if not any(item["current"]["exact"] for item in row["evidence"])]
    report.update(source=NOTICE_URL, attachment=ATTACHMENT, statistics=STATISTICS, excluded=excluded,
                  index_sha256=raw["index_sha256"], gzip_bytes=sizes, membership=scope)
    atomic_json(args.output_dir / "procedure_names.review.json", report)
    print(f"검토 후보 {len(broad)}건, 인용 {len(narrow)}건, 기존 검색 결과 누락 {len(report['lost'])}건")


if __name__ == "__main__":
    main()
