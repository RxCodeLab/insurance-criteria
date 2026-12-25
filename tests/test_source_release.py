from base64 import b64encode
from dataclasses import replace
from hashlib import sha256
import gzip
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
import yaml

from drug_criteria.contracts.public_search import WART_ITEM
from drug_criteria.contracts.site_series import BOOK_PAGE_OFFSETS, HIRA_BOOK_URLS, ONC_BOOK
from drug_criteria.contracts import source_authorization as policy
from drug_criteria.contracts.source_authorization import (
    ARTIFACT_GRANTS, AUDIT_NAME, ArtifactGrant, FieldGrant, LEGACY_AUDIT_PATH, MANIFEST_PATH, RELEASE_NAME, RELEASE_POINTER,
    SOURCE_POLICY, artifact_grant,
    compile_field, content_hash, encoded, public_sources,
)
from drug_criteria.contracts.stage4b import FEE_LOOKUP, MATERIAL_SOURCE
from drug_criteria.site import stage4b
from drug_criteria.site.presentation.tables import browser_entry_fields
from drug_criteria.site.source_manifest import (
    bind_artifacts, compile_search_field, compile_target_fields, source_receipt, verify_index_tables,
)
from drug_criteria.verify.source_release import (
    read_json, search_source, source_release, tree_files, verified_archived_inventory, verified_release,
    verify_coverage_response, verify_decoder_policy, verify_lookup, verify_mfds_item,
)
from drug_criteria.verify.source_shards import verify_shards
from drug_criteria.verify.source_targets import verify_targets


def write(public, path, raw):
    output = public / path
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(raw)


def test_join_requires_both_sources_to_allow_destination_and_transformation():
    grant = FieldGrant("fixture", "판본", "a" * 64, [1, 2], "제공기관", "출처",
                       frozenset({"display", "lexical"}), frozenset({"join"}))
    other = replace(grant, artifact="b" * 64, locator=[5, 7], uses=frozenset({"display"}))
    result = compile_field("승인된 값", use="display", transform="join", grants=(grant, other))
    assert [row[3] for row in result[3]] == [[1, 2], [5, 7]]
    for use, transform, grants in (("lexical", "join", (grant, other)),
                                   ("display", "embed", (grant, other)), ("display", "join", ())):
        with pytest.raises(ValueError, match="인가 범위"):
            compile_field("보류된 값", use=use, transform=transform, grants=grants)


@pytest.fixture
def release_pair(tmp_path):
    site = tmp_path / "public"
    audit_dir = tmp_path / "private"
    audit_dir.mkdir()
    page = HIRA_BOOK_URLS[ONC_BOOK] + "#page=42"
    edition = "검토한 판본"
    title = "허용된 제목"
    member = ["fixture", "one"]
    receipts = dict(source_receipt("hira_onc", "a" * 64, edition, [42, 42], member, role, page, value, None)
                    for role, value in (("title", title), ("link", page)))
    row = {"title": title, "series": "hira_onc", "body": "", "link_only": True, "key": member[0],
           "sequence": member[1], "source_url": page, "hira_url": page, "notice_number": edition,
           "book_pages": [42 - BOOK_PAGE_OFFSETS["hira_onc"]]}
    criteria = encoded([row])
    grants = {field: compile_search_field(field, value, "hira_onc", edition, "a" * 64, [42, 42],
                                          "건강보험심사평가원", edition, "criterion-search")
              for field, value in row.items()}
    source = {"version": 2, "build_id": "fixture", "policy_sha256": content_hash(SOURCE_POLICY),
              "criteria_sha256": sha256(criteria).hexdigest(), "receipts": receipts,
              "field_bindings": {"search-index.json": [
                  [grants["title"][3][0], {key: [*value[:3], []] for key, value in grants.items()}]],
                  "documents-index.json": []}}
    write(site, "search-index.json", criteria)
    write(site, "documents-index.json", b"[]")
    write(site, "coverage/phase1.json", encoded({"build_id": "fixture", "sources": [
        {"id": "hira-oncology", "edition_url": HIRA_BOOK_URLS[ONC_BOOK]}]}))
    write(site, MANIFEST_PATH, encoded(public_sources(source)))
    audit = bind_artifacts(encoded(source), {path: checksum for path, (checksum, _) in tree_files(site).items()})
    write(audit_dir, AUDIT_NAME, audit)
    receipt = encoded(source_release(site, audit))
    write(audit_dir, RELEASE_NAME, receipt)
    write(site, RELEASE_POINTER, encoded({"sha256": sha256(receipt).hexdigest()}))
    return site, audit_dir, source


@pytest.mark.parametrize("leaked", [LEGACY_AUDIT_PATH, AUDIT_NAME, RELEASE_NAME, "copied-inventory.json"])
def test_private_release_files_are_rejected_in_pages(release_pair, leaked):
    site, audit_dir, _ = release_pair
    assert verified_release(site, audit_dir)["build_id"] == "fixture"
    write(site, leaked, (audit_dir / AUDIT_NAME).read_bytes())
    with pytest.raises(ValueError, match="비공개 출처 감사 자료가 게시"):
        verified_release(site, audit_dir)


@pytest.mark.parametrize("leaked", ["data/rules/pilot.json", "raw_hira/reference.xlsx", "annex/reference.xlsx"])
def test_rules_and_original_workbooks_stay_off_pages(release_pair, leaked):
    site, audit_dir, _ = release_pair
    write(site, leaked, b"fixture")
    with pytest.raises(ValueError, match="원천 전용"):
        verified_release(site, audit_dir)


@pytest.mark.parametrize("path", ["coverage/graph/edges.json", "ontology/edges.json", "ontology/new.json", "vectors/new.f32",
                                  "embeddings/new.bin", "foo.json", "coverage/graph/x.json", "criteria/private.json",
                                  "search-products/new/1.json", "changes/feed.json", "mfds/items/123.json"])
def test_new_family_requires_a_code_change_to_authorize_or_pin(release_pair, path):
    site, audit_dir, _ = release_pair
    write(site, path, b"[]")
    with pytest.raises(ValueError, match="게시 사용처"):
        verified_release(site, audit_dir)
    with pytest.raises(ValueError, match="게시 사용처"):
        bind_artifacts(b"{}", {path: "0" * 64})


@pytest.mark.parametrize("file", [AUDIT_NAME, RELEASE_NAME])
@pytest.mark.parametrize("path", ["mfds/items/199500001.json", "criteria/fixture.html"])
def test_reformatted_private_release_rejected_even_under_pinned_path(release_pair, file, path):
    site, audit_dir, _ = release_pair
    reformatted = json.dumps(read_json((audit_dir / file).read_bytes()), ensure_ascii=False, indent=2).encode()
    write(site, path, reformatted)
    with pytest.raises(ValueError, match="비공개 출처 감사 자료가 게시"):
        verified_release(site, audit_dir)


def test_public_pointer_must_bind_canonical_detached_receipt_bytes(release_pair):
    site, audit_dir, _ = release_pair
    write(site, RELEASE_POINTER, encoded({"sha256": "0" * 64}))
    with pytest.raises(ValueError, match="릴리스 영수증 지문"):
        verified_release(site, audit_dir)


def test_pinned_family_membership_is_explicit():
    assert {policy.family for policy in ARTIFACT_GRANTS if policy.grant == "pinned"} == {
        "annex-pages", "criterion-pages", "coverage-json", "coverage-page", "catalog", "changes", "home", "crawler",
        "static", "exact-shells", "exact-scripts", "mfds-index", "reviewed-claims-script",
    }
    assert artifact_grant("criteria/annex-1234567812345678.html").family == "annex-pages"
    assert all(policy.owner for policy in ARTIFACT_GRANTS)
    verify_decoder_policy()


def test_product_index_grant_and_manifest_format_are_exact():
    from drug_criteria.verify.source_artifacts import verify_pinned_format

    for path in ("search-products.json", "search-products/codes/073.json", "search-products/names/11.json",
                 f"search-products/groups/{'a' * 64}.json"):
        assert artifact_grant(path).family == "product-index"
    for path in ("search-products/codes.json", "search-products/names.json", "search-products/new/1.json",
                 "search-products/codes/0734.json", f"search-products/groups/{'a' * 63}.json"):
        with pytest.raises(ValueError, match="인가가 없는 경로"):
            artifact_grant(path)
    manifest = {"version": 2, "routes": {"codes/073": "a" * 32, "names/11": "b" * 32}}
    assert verify_pinned_format("search-products.json", "product-index", encoded(manifest), read_json) == manifest
    for broken in ({**manifest, "version": 3}, {**manifest, "extra": {}}, {"version": 2},
                   {"version": 2, "routes": {"codes/073": "a" * 31}}):
        with pytest.raises(ValueError, match="인가된 구조"):
            verify_pinned_format("search-products.json", "product-index", encoded(broken), read_json)


def rebound(site, source):
    (site / RELEASE_POINTER).unlink()
    write(site, MANIFEST_PATH, encoded(public_sources(source)))
    return bind_artifacts(encoded(source), {path: digest for path, (digest, _) in tree_files(site).items()})


@pytest.mark.parametrize("grant", ["fields", "pinned"])
def test_declared_family_without_decoder_cannot_publish(release_pair, monkeypatch, grant):
    site, _, source = release_pair
    grants = (*ARTIFACT_GRANTS, ArtifactGrant("ontology", r"ontology/[a-z]+\.json", "온톨로지", grant))
    monkeypatch.setattr(policy, "ARTIFACT_GRANTS", grants)
    monkeypatch.setattr(policy, "ARTIFACT_PATTERNS", tuple((re.compile(item.pattern), item) for item in grants))
    write(site, "ontology/edges.json", encoded({"edges": [["비공개 본문", "검토되지 않은 관계"]]}))
    with pytest.raises(ValueError, match="디코더 정책"):
        source_release(site, rebound(site, source))


@pytest.mark.parametrize("kind", ["wrapped", "partial", "receipt-only", "compressed", "bindings-only", "base64", "hex"])
def test_private_inventory_identifiers_rejected_in_other_shapes(release_pair, kind):
    site, detached, source = release_pair
    inventory = read_json((detached / AUDIT_NAME).read_bytes())
    if kind == "wrapped":
        raw = json.dumps([inventory], indent=1).encode()
    elif kind == "partial":
        raw = encoded({"receipts": inventory["receipts"], "field_bindings": inventory["field_bindings"]})
    elif kind == "receipt-only":
        raw = encoded([list(inventory["receipts"])])
    elif kind == "bindings-only":
        raw = encoded({"field_bindings": inventory["field_bindings"], "pinned_artifacts": inventory["pinned_artifacts"]})
    elif kind == "base64":
        raw = b64encode(encoded(inventory))
    elif kind == "hex":
        raw = encoded(inventory).hex().encode()
    else:
        raw = gzip.compress(encoded([inventory]))
    if kind in {"wrapped", "base64", "hex"}:
        raw = b"<!doctype html><html><head><title>Fixture</title></head><body>" + raw + b"</body></html>"
    write(site, "criteria/fixture.html", raw)
    with pytest.raises(ValueError, match="비공개 출처 감사 자료|인가되지 않은 긴 인코딩"):
        source_release(site, rebound(site, source))


@pytest.mark.parametrize("family", ["criterion", "product"])
def test_byte_pinned_files_must_match_the_family_container(release_pair, family):
    site, _, source = release_pair
    if family == "criterion":
        path = "criteria/new-projection.html"
        content = b"<!doctype html><main>new_field</main>"
    else:
        content = encoded({"rows": [{"new_field": "fixture"}], "links": {}, "criteria": {}})
        path = f"search-products/groups/{sha256(content).hexdigest()}.json"
    write(site, path, content)
    with pytest.raises(ValueError, match="문서 형식|그룹의 형식"):
        source_release(site, rebound(site, source))


def test_pinned_coverage_decoder_rejects_a_new_field_in_source_coordinates(release_pair):
    site, _, source = release_pair
    write(site, "coverage/phase1.json", encoded({"benefit_members": [
        {"proof": [{"locator": {"new": {"table": 2, "rows": [3, 4], "cells": [[3, 1]], "private": "새 필드"}}}]},
    ]}))
    with pytest.raises(ValueError, match="고정 게시 자료의 형식"):
        source_release(site, rebound(site, source))


def test_archived_inventory_can_be_checked_without_the_tree(release_pair):
    site, audit_dir, _ = release_pair
    digest = read_json((site / RELEASE_POINTER).read_bytes())["sha256"]
    receipt = verified_archived_inventory(audit_dir, digest)
    assert {path: (checksum, size) for path, checksum, size in receipt["file_inventory"]} == {
        path: value for path, value in tree_files(site).items() if path != RELEASE_POINTER}
    with pytest.raises(ValueError, match="영수증 지문"):
        verified_archived_inventory(audit_dir, "0" * 64)


@pytest.mark.skipif(shutil.which("gpg") is None or shutil.which("sha256sum") is None, reason="GNU release tooling unavailable")
def test_archive_round_trip_uses_hira_cache_key_and_verifies_receipt(tmp_path, release_pair):
    site, audit_dir, _ = release_pair
    runner = tmp_path / "runner"
    gpg_home = runner / "gpg"
    gpg_home.mkdir(parents=True, mode=0o700)
    (runner / "publication-source").symlink_to(audit_dir, target_is_directory=True)
    digest = read_json((site / RELEASE_POINTER).read_bytes())["sha256"]
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/update.yml").read_bytes())
    encrypt = next(step["run"] for step in workflow["jobs"]["build"]["steps"] if step.get("id") == "source_release")
    test_key = "synthetic-receipt-archive-passphrase"
    env = {**os.environ, "HIRA_CACHE_KEY": test_key, "RUNNER_TEMP": str(runner), "GNUPGHOME": str(gpg_home),
           "GITHUB_OUTPUT": str(runner / "outputs")}
    completed = subprocess.run(["bash", "-ex", "-c", encrypt], env=env, capture_output=True, text=True)
    assert completed.returncode == 0
    assert test_key not in completed.stdout + completed.stderr
    assert (runner / "outputs").read_text() == f"sha256={digest}\n"
    del env["HIRA_CACHE_KEY"]
    archive = runner / "publication-source.tar.gz.gpg"
    opened = subprocess.run(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase-fd", "0",
                             "--decrypt", str(archive)], input=(test_key + "\n").encode(), env=env,
                            capture_output=True, check=True).stdout
    restored = runner / "restored"
    restored.mkdir()
    with tarfile.open(fileobj=io.BytesIO(opened), mode="r:gz") as payload:
        assert set(payload.getnames()) == {AUDIT_NAME, RELEASE_NAME}
        for name in (AUDIT_NAME, RELEASE_NAME):
            (restored / name).write_bytes(payload.extractfile(name).read())
    proof = verified_archived_inventory(restored, digest)
    assert proof["file_inventory"] == read_json((audit_dir / RELEASE_NAME).read_bytes())["file_inventory"]


@pytest.mark.parametrize("series", [None, "hira_drug", "mohw_benefit"])
def test_booklet_locator_cannot_be_classified_as_another_source(series):
    row = {"title": "책자", "body": "비공개 본문", "hira_url": HIRA_BOOK_URLS[ONC_BOOK] + "#page=3"}
    if series:
        row["series"] = series
    with pytest.raises(ValueError, match="책자 위치"):
        search_source(row, "search-index.json")


@pytest.mark.parametrize("variant", ["without_series", "renamed", "nested", "embedded", "upper", "body",
                                      "duplicate_slash", "session", "upper_path", "escaped_path"])
def test_rebound_booklet_body_is_rejected_even_without_series(release_pair, variant):
    site, _, source = release_pair
    book = HIRA_BOOK_URLS[ONC_BOOK] + "#page=42"
    row = {"title": "책자 항목", "body": "비공개 본문", "hira_url": book,
           "key": "k1", "sequence": 1, "notice_number": "판본", "class_no": "421"}
    if variant == "renamed":
        row["series"] = "hira_drug"
    else:
        row["hira_url"] = {
            "upper": book.replace(".pdf", ".PDF"), "upper_path": book.replace("/ebooksc/", "/EBOOKSC/"),
            "duplicate_slash": book.replace("/ebooksc/", "/ebooksc//"), "session": book.replace(".pdf#", ".pdf;jsessionid=1#"),
            "escaped_path": book.replace("/ebooksc/", "/%65booksc%2F"),
        }.get(variant, book)
    if variant in {"body", "nested", "embedded"}:
        row["hira_url"] = "https://www.hira.or.kr/rc/normal"
        row["body"] = {"body": book, "nested": [{"url": book}], "embedded": f"원문 {book} 본문"}[variant]
    grants = {field: compile_search_field(field, value, "hira_drug", "판본", "a" * 64, [1, "k1"],
                                          "건강보험심사평가원", "판본", "criterion-search")
              for field, value in row.items() if field != "series"}
    raw = encoded([row])
    write(site, "search-index.json", raw)
    source["criteria_sha256"] = sha256(raw).hexdigest()
    source["field_bindings"]["search-index.json"] = [
        [grants["title"][3][0], {field: [*grant[:3], []] for field, grant in grants.items()}]]
    with pytest.raises(ValueError, match="책자 위치"):
        source_release(site, rebound(site, source))


@pytest.mark.parametrize("field, value, transform", [("body", "비공개 본문", "body-limit"), ("table_views", [], None)],
                         ids=["body", "table_views"])
def test_decoder_rechecks_link_only_fields_even_with_forged_authority(release_pair, field, value, transform):
    site, _, source = release_pair
    row = read_json((site / "search-index.json").read_bytes())[0]
    row[field] = value
    raw = encoded([row])
    write(site, "search-index.json", raw)
    source["criteria_sha256"] = sha256(raw).hexdigest()
    source["field_bindings"]["search-index.json"][0][1][field] = [content_hash(value), "criterion-search", transform, []]
    with pytest.raises(ValueError, match="심평원 링크 자료|인가 사용처 또는 변환"):
        source_release(site, rebound(site, source))


@pytest.mark.parametrize("name", [AUDIT_NAME, RELEASE_NAME])
def test_release_rejects_missing_evidence(release_pair, name):
    site, audit_dir, _ = release_pair
    (audit_dir / name).unlink()
    with pytest.raises(ValueError, match="누락"):
        verified_release(site, audit_dir)


def test_release_rejects_swapped_inventory(release_pair):
    site, audit_dir, _ = release_pair
    audit = audit_dir / AUDIT_NAME
    value = read_json(audit.read_bytes())
    value["other_release"] = "fixture"
    audit.write_bytes(encoded(value))
    with pytest.raises(ValueError, match="릴리스 영수증"):
        verified_release(site, audit_dir)


def test_rehashed_public_field_cannot_inherit_broad_source_authority(release_pair):
    site, _, source = release_pair
    row = read_json((site / "search-index.json").read_bytes())[0]
    row["body"] = "검토하지 않은 책자 본문"
    criteria = encoded([row])
    write(site, "search-index.json", criteria)
    source["criteria_sha256"] = sha256(criteria).hexdigest()
    source["field_bindings"]["search-index.json"][0][1]["body"][0] = content_hash(row["body"])
    write(site, MANIFEST_PATH, encoded(public_sources(source)))
    restamped = bind_artifacts(encoded(source), {path: checksum for path, (checksum, _) in tree_files(site).items()})
    with pytest.raises(ValueError, match="심평원 링크 자료"):
        source_release(site, restamped)
    broad = read_json(restamped)
    broad["input_receipt_groups"] = {"search": list(source["receipts"])}
    with pytest.raises(ValueError, match="산출물 영수증"):
        source_release(site, encoded(broad))


@pytest.mark.parametrize("field, value, source", [
    ("additional", "비공개 본문", "mohw_drug"),
    ("body", "비공개 본문", "hira_onc"),
    ("table_views", [], "hira_onc"),
    ("aliases", "임의 별칭", "hira_guideline"),
])
def test_search_compiler_denies_before_authorization_snapshot(field, value, source):
    with pytest.raises(ValueError, match="원천 인가|원천 역할"):
        compile_search_field(field, value, source, "판본", "a" * 64, [1, "문단"], "발행기관", "출처", "criterion-search")


def test_search_compiler_needs_the_source_role_even_for_known_fields(monkeypatch):
    monkeypatch.delitem(SOURCE_POLICY["mohw_drug"]["roles"], "title")
    with pytest.raises(ValueError, match="원천 역할"):
        compile_search_field("title", "제목", "mohw_drug", "판본", "a" * 64, [1, "문단"],
                             "발행기관", "출처", "criterion-search")


def test_search_decoder_rejects_forged_unknown_field_with_null_transform(release_pair):
    site, _, source = release_pair
    row = read_json((site / "search-index.json").read_bytes())[0]
    row["additional"] = "비공개 본문"
    raw = encoded([row])
    write(site, "search-index.json", raw)
    source["criteria_sha256"] = sha256(raw).hexdigest()
    source["field_bindings"]["search-index.json"][0][1]["additional"] = [
        content_hash(row["additional"]), "criterion-search", None, []]
    write(site, MANIFEST_PATH, encoded(public_sources(source)))
    audit = bind_artifacts(encoded(source), {path: checksum for path, (checksum, _) in tree_files(site).items()})
    with pytest.raises(ValueError, match="인가 사용처 또는 변환"):
        source_release(site, audit)


@pytest.mark.parametrize("mutation", ["term", "posting", "alias", "change_name", "remove_name", "extra_name", "unknown_field", "response_spec", "quantity_terms",
                                       "origin", "origin_locator", "origin_type", "origin_pin", "feed_rows"])
def test_lookup_decoder_rejects_fields_and_postings_outside_the_approved_view(mutation):
    from drug_criteria.contracts.lookup_scoring import COMMIT, FILE_HASHES, LOOKUP_VERSION, MODEL, SCORING, WEIGHTS, packed_lookup, packed_terms
    from drug_criteria.site.build import coverage_contract_fields
    from drug_criteria.verify.source_lookup import verified_lookup_metadata

    spec = coverage_contract_fields()["response_spec"]

    date, digest = "20261212", "0" * 64
    common = {"effective_date": date, "sequence": "1", "action": "", "body": "", "class_header": ""}
    criteria = [{**common, "key": "one", "title": "가 약제", "aliases": "검토된 별칭"},
                {**common, "key": "two", "title": "나 약제"}]
    dynamic = verified_lookup_metadata(criteria, date)
    assert dynamic["aliases"] == {"검토된 별칭": [0]}
    authority = {"terms": {"검토된 용어": [0]}}
    bindings = [
        [["mohw_drug", str(index), digit * 64, [1, "비공개 원천 위치"], "발행기관", "출처"],
         {name: [content_hash(content)] for name, content in row.items()}]
        for index, (row, digit) in enumerate(zip(criteria, "ab", strict=True), 1)
    ]
    origins = [{"source": "mohw_drug", "artifact_sha256": digit * 64, "attachment_ordinal": 1} for digit in "ab"]
    from drug_criteria.contracts.procedure_names import lookup_procedure_names
    value = packed_lookup({**dynamic, "procedure_names": lookup_procedure_names(), "version": LOOKUP_VERSION, "as_of": date, "model": MODEL, "commit": COMMIT,
             "onnx_sha256": FILE_HASHES[WEIGHTS], "index_sha256": digest, "scoring": SCORING, "codes": {},
             "relations": {}, "terms": {"검토된 용어": [693, [0]]}})
    verify_lookup(value, authority, as_of=date, index_sha256=digest, criteria=criteria, search_bindings=bindings,
                  origins=encoded(origins))
    if mutation == "change_name":
        value["procedure_names"][0][1] += "변경"
    elif mutation == "remove_name":
        value["procedure_names"].pop()
    elif mutation == "extra_name":
        value["procedure_names"].append(["Extra", "추가"])
    elif mutation == "term":
        value["terms"] = packed_terms({"승인되지 않은 용어": [693, [0]]}, 2)
    elif mutation == "posting":
        value["terms"] = packed_terms({"검토된 용어": [693, [1]]}, 2)
    elif mutation == "alias":
        value["aliases"] = {"승인되지 않은 별칭": [0]}
    elif mutation == "response_spec":
        value["response_spec"] = spec
    elif mutation == "quantity_terms":
        value["quantity_terms"] = {}
    elif mutation == "origin":
        origins.reverse()
    elif mutation == "origin_locator":
        origins[0]["locator"] = "비공개 원천 위치"
    elif mutation == "origin_type":
        origins[0]["attachment_ordinal"] = True
    elif mutation == "origin_pin":
        value["response_origins_sha256"] = content_hash(origins)
    elif mutation == "feed_rows":
        value["response_feed_runs"] = [[0, 2]]
    else:
        value["additional"] = "승인되지 않은 내용"
        authority["metadata"] = content_hash({key: row for key, row in value.items() if key != "terms"})
    with pytest.raises(ValueError, match="인가 목록"):
        verify_lookup(value, authority, as_of=date, index_sha256=digest, criteria=criteria, search_bindings=bindings,
                      origins=encoded(origins))


def test_index_table_cells_are_checked_in_utf16_locations_against_the_source():
    body = "😀허용된 셀"
    table = {"index": 0, "rows": 1, "cols": 1, "header_rows": [], "shape": "plain",
             "view": {"inline": True, "start": 1, "source_start": 1, "source_end": len(body), "heading": ""},
             "cells": [{"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "text": "허용된 셀"}]}
    entry = {"title": "검토된 표", "class_no": "219", "tables": [table]}
    projection = browser_entry_fields(entry, body)
    assert projection["table_views"][0][0] == 2
    verify_index_tables(entry, body, projection)
    projection["table_views"][0][4][0][0][0] = "인가되지 않은 셀"
    with pytest.raises(ValueError, match="셀이|셀 내용"):
        verify_index_tables(entry, body, projection)


def test_lookup_response_origins_are_bound_to_the_authorized_criterion_row():
    from drug_criteria.site.build import response_origins
    from drug_criteria.verify.source_release import verified_response_origins

    rows = [{"title": "가상 기준", "sequence": "201"},
            {"title": "가상 기준", "sequence": "202"}]
    bindings = [
        [["mohw_drug", f"고시 {index}", digit * 64, [index, "비공개 경로"], "발행기관", "표시"],
         {field: [content_hash(value)] for field, value in row.items()}]
        for index, (row, digit) in enumerate(zip(rows, "ab", strict=True), 1)
    ]
    origins = response_origins(encoded(rows), bindings[::-1])
    assert origins == verified_response_origins(rows, bindings)
    assert origins[0] == {"source": "mohw_drug", "artifact_sha256": "a" * 64, "attachment_ordinal": 1}
    assert "비공개 경로" not in json.dumps(origins, ensure_ascii=False)

    other = [*bindings[0][0]]
    other[2] = "c" * 64
    conflicting = [*bindings, [other, bindings[0][1]]]
    assert response_origins(encoded(rows), conflicting)[0] is None
    assert verified_response_origins(rows, conflicting)[0] is None


@pytest.fixture
def stage():
    return SimpleNamespace(
        material_locators={0: ("2020-99", 1, "a" * 64, "표", 4, 1)},
        observed_materials=[("D0001010", "카테터")],
        historical_materials={"D0001010": [("20200501", "20200601", "active", {"name": ["카테터", 0]}, 0)]},
        december_materials={}, december_checked="20261212", fee_rows=[("diagnosis", "10100")],
        fee_receipt={"fetched_on_kst": "20261212", "operations": [{"scope": "diagnosis", "endpoint": "/getFee"}]},
        material_receipt={"source": "3074384", "fetched_on_kst": "20261212", "official_lookup": MATERIAL_SOURCE,
                          "rights": "공식 출처", "ordered_page_receipts_sha256": "b" * 64,
                          "projection": {"sha256": "c" * 64}, "transport": {"endpoint": MATERIAL_SOURCE}},
        statistic_rows=[], statistics={}, witness_rows=[], special={}, selective_classes={},
    )


@pytest.mark.parametrize("mutation", [None, "fee_locator", "fee_path", "packed_label", "material_reference",
                                       "material_cell", "criterion_field", "credential_namespace"])
def test_decoder_rejects_public_shards_even_after_pack_and_rehash(tmp_path, monkeypatch, stage, mutation):
    original_exact = stage4b.exact_assets
    original_history = stage4b.material_history
    credential_namespace = "https://fixture.invalid/api?" + urlencode({"serviceKey": "synthetic-sensitive-value"})

    def exact(assets, rows):
        if mutation == "fee_locator":
            rows["10100"][0]["locator"] = ["/unreviewed"]
        if mutation == "fee_path":
            assert rows["10100"][0]["path"] == FEE_LOOKUP
            rows["10100"][0]["path"] = MATERIAL_SOURCE
        if mutation == "packed_label":
            rows["d0001010"][0][2] = "다른 명칭"
        if mutation == "material_reference":
            rows["d0001010"][1][4][2] = "D0001011"
        if mutation == "criterion_field":
            rows["사마귀제거술"][0]["other"] = "승인되지 않은 필드"
        if mutation == "credential_namespace":
            rows["10100"][0]["namespace"] = credential_namespace
        return original_exact(assets, rows)

    def history(*args):
        result = original_history(*args)
        if mutation == "material_cell":
            result[0][0][3][0][1] = "승인되지 않은 셀"
        return result

    monkeypatch.setattr(stage4b, "exact_assets", exact)
    monkeypatch.setattr(stage4b, "material_history", history)
    member = {"item_id": WART_ITEM, "title_display": "사마귀", "revision_id": "wart",
              "domain": "행위", "page_path": "criteria/wart.html"}
    _, assets = stage4b.stage4b_output(stage, {"build_id": "fixture", "benefit_members": [member]}, [],
                                     "20261212", lambda path, raw: write(tmp_path, path, raw), "20261222")
    files = tree_files(tmp_path)
    if mutation is None:
        assert read_json((tmp_path / stage4b.MANIFEST_PATH).read_bytes())["collected"] == "20261222"
        assert 'data-collected="20261222"' not in (tmp_path / "targets/material.html").read_text(encoding="utf-8")
        verify_shards(tmp_path, files, assets.authorization, read_json)
    else:
        with pytest.raises(ValueError, match="인가") as error:
            verify_shards(tmp_path, files, assets.authorization, read_json)
        if mutation == "credential_namespace":
            assert "synthetic-sensitive-value" not in str(error.value)
            assert "targets/exact/" in str(error.value)
            assert "행 1" in str(error.value)


def test_decoder_rejects_final_pdf_link_on_the_wrong_page(tmp_path):
    certified = HIRA_BOOK_URLS[ONC_BOOK] + "#page=42"
    proof = {"url": certified, "page": 42}
    target = {"label": "검토한 약제", "related": [{"source_cells": [(proof, "a" * 64, {"page": 42})]}]}
    authority = compile_target_fields(target, products={}, permits={}, faq=(), fetched="", checked="")
    path = "targets/drug/fixture.html"
    markup = f'<main><h1>검토한 약제</h1><a href="{certified}">원문</a></main>'.encode()
    write(tmp_path, path, markup)
    verify_targets(tmp_path, tree_files(tmp_path), {path: authority})
    write(tmp_path, path, markup.replace(b"#page=42", b"#page=43"))
    with pytest.raises(ValueError, match="인가한 판본과 쪽수"):
        verify_targets(tmp_path, tree_files(tmp_path), {path: authority})


def test_target_product_and_permit_decoders_check_visible_fields_and_state(tmp_path):
    from drug_criteria.site.targets import keep_dates, permit_row, product_row

    product = {"insurance_code": "650500091", "name": "검토정 10mg", "manufacturer": "제조사",
               "ceiling_price": "1200", "unit": "정", "coverage": "급여", "effective_date": "20250101"}
    permit = {"item_seq": "199500497", "item_name": "검토정 10mg", "entp_name": "허가사",
              "permit_date": "19950408", "status": "정상", "cancel_date": ""}
    day = "20261216"
    target = {"label": "검토한 약제", "products": ["650500091"], "permits": ["199500497"]}
    authority = compile_target_fields(target, products={"650500091": product}, permits={"199500497": permit},
                                      faq=(), fetched=day, checked=day)
    product_markup = keep_dates(product_row(product, day)[0])
    permit_markup = keep_dates(permit_row(permit, day)[0])
    markup = (f'<main><h1>검토한 약제</h1><section id="target-products">{product_markup}</section>'
              f'<section id="target-permits">{permit_markup}</section></main>').encode()
    path = "targets/drug/fixture.html"
    write(tmp_path, path, markup)
    verify_targets(tmp_path, tree_files(tmp_path), {path: authority})
    for wrong in (markup.replace(b"1,200", b"2,200"), markup.replace(b"19950408", b"19950409"),
                  markup.replace(b"itemSeq=199500497", b"itemSeq=199500498")):
        write(tmp_path, path, wrong)
        with pytest.raises(ValueError, match="필드가 인가 목록"):
            verify_targets(tmp_path, tree_files(tmp_path), {path: authority})


@pytest.mark.parametrize("mutation", ["packed_label", "material_reference", "fee_locator", "criterion_field"])
def test_exact_source_compiler_rejects_mutations_before_snapshot(tmp_path, monkeypatch, stage, mutation):
    original_material = stage4b.material_assets
    original_procedure = stage4b.procedure_assets
    original_criterion = stage4b.criterion_assets

    def material(data, assets, rows, sources):
        result = original_material(data, assets, rows, sources)
        if mutation == "packed_label":
            rows["d0001010"][0][2] = "승인되지 않은 명칭"
        if mutation == "material_reference":
            rows["d0001010"][1][4] = [*rows["d0001010"][1][4][:2], "D0001011"]
        return result

    def procedure(data, assets, rows):
        original_procedure(data, assets, rows)
        if mutation == "fee_locator":
            rows["10100"][0]["locator"] = ["/not-approved"]

    def criterion(coverage, relations, rows):
        original_criterion(coverage, relations, rows)
        if mutation == "criterion_field":
            rows["사마귀제거술"][0]["additional"] = "승인되지 않은 필드"

    monkeypatch.setattr(stage4b, "material_assets", material)
    monkeypatch.setattr(stage4b, "procedure_assets", procedure)
    monkeypatch.setattr(stage4b, "criterion_assets", criterion)
    member = {"item_id": WART_ITEM, "title_display": "사마귀", "revision_id": "wart",
              "domain": "행위", "page_path": "criteria/wart.html"}
    with pytest.raises(ValueError, match="검토한 원천|검토한 원장"):
        stage4b.stage4b_output(stage, {"build_id": "fixture", "benefit_members": [member]}, [],
                              "20261212", lambda path, raw: write(tmp_path, path, raw))


@pytest.mark.parametrize("mutation", ["metadata", "routes", "procedure_notes"])
def test_manifest_fields_and_routes_need_more_than_emitted_checksums(tmp_path, monkeypatch, stage, mutation):
    original_add = stage4b.Assets.add
    original_compact = stage4b.compact

    def add(assets, family, value):
        if family == "routes" and mutation == "routes":
            value = [*value, "criteria/other.html#revision-unreviewed"]
        return original_add(assets, family, value)

    def compact(value):
        if isinstance(value, dict) and "criterion_routes" in value and mutation == "metadata":
            value = {**value, "snippets": ["승인되지 않은 필드"]}
        return original_compact(value)

    monkeypatch.setattr(stage4b.Assets, "add", add)
    monkeypatch.setattr(stage4b, "compact", compact)
    _, assets = stage4b.stage4b_output(stage, {"build_id": "fixture", "benefit_members": []}, [],
                                     "20261212", lambda path, raw: write(tmp_path, path, raw))
    if mutation == "procedure_notes":
        shell = tmp_path / "targets/procedure.html"
        shell.write_text(shell.read_text().replace("20260706", "20260707"))
    with pytest.raises(ValueError, match="인가 목록"):
        verify_shards(tmp_path, tree_files(tmp_path), assets.authorization, read_json)


def test_publish_commits_detached_audit_and_pointer_together(tmp_path, monkeypatch, release_pair):
    import shutil
    from pathlib import Path

    from drug_criteria.cli import build_site
    from drug_criteria.contracts.publication import PublicationRecords
    from drug_criteria.site.inputs import SiteInputs

    built, _, source = release_pair
    (built / RELEASE_POINTER).unlink()
    coverage = (built / "coverage/phase1.json").read_bytes()
    approved = {path: checksum for path, (checksum, _) in tree_files(built).items()}
    inputs = SiteInputs([], [], {}, {}, "20261216", None, stage4b=object())
    monkeypatch.setattr(build_site, "prepare_publication", lambda *args, **kwargs: PublicationRecords([], [], frozenset()))
    monkeypatch.setattr(build_site, "load_normalized", lambda path: [])
    monkeypatch.setattr(build_site, "load_site_inputs", lambda *args, **kwargs: inputs)
    monkeypatch.setattr(build_site, "publication_drug_rows", lambda *args: [])
    monkeypatch.setattr(build_site, "assemble_coverage", lambda *args, **kwargs: (coverage, {}))
    monkeypatch.setattr(build_site, "approved_output", lambda *args, **kwargs: approved)
    monkeypatch.setattr(build_site, "validate_staged", lambda *args, **kwargs: set())

    def build(site, inputs, *, audit):
        shutil.copytree(built, site)
        audit(encoded(source), {}, {})
        return 1, 0, 0, 0

    monkeypatch.setattr(build_site, "build_output", build)
    public = tmp_path / "outside-preview"
    detached = tmp_path / "detached"
    with pytest.raises(ValueError, match="게시 디렉터리 밖"):
        build_site.publish(tmp_path, public, phase1=True, audit_dir=public / "audit")
    build_site.publish(tmp_path, public, phase1=True, audit_dir=detached)
    assert verified_release(public, detached)["build_id"] == "fixture"
    assert {path.name for path in detached.iterdir()} == {AUDIT_NAME, RELEASE_NAME}
    assert detached.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        build_site.publish(tmp_path, public, phase1=True, audit_dir=detached)

    real_rename = Path.rename
    failed = tmp_path / "failed"

    def rename(path, target):
        if target == failed:
            raise PermissionError("감사 디렉터리에 쓸 수 없습니다.")
        return real_rename(path, target)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(PermissionError):
        build_site.publish(tmp_path, public, phase1=True, audit_dir=failed)
    assert not failed.exists()
    assert verified_release(public, detached)["build_id"] == "fixture"
    assert not list(tmp_path.glob(".source-release-*"))


def test_mfds_decoder_rejects_ungranted_revision_field_with_new_detail_digest():
    from drug_criteria.verify.source_release import verify_mfds_item

    path = "mfds/items/199500001.json"
    row = {"item_seq": "199500001", "item_name": "제품", "complete": True, "revisions": [
        {"revision_id": "rev-1", "content_sha256": "a" * 64, "ee_text": "허가 효능"}]}
    detail = sha256(encoded(row) + b"\n").hexdigest()[:16]
    verify_mfds_item(path, {**row, "detail_version": detail})
    row["revisions"][0]["raw_cell"] = "승인되지 않은 개정 필드"
    detail = sha256(encoded(row) + b"\n").hexdigest()[:16]
    with pytest.raises(ValueError, match="인가되지 않은 필드"):
        verify_mfds_item(path, {**row, "detail_version": detail})


def test_target_code_decoder_refuses_rehashed_route_with_different_located_value(tmp_path):
    from drug_criteria.search.drug_targets import target_files
    from drug_criteria.site.build import compile_target_routes
    from drug_criteria.verify.source_targets import verify_target_routes

    code = "650500091"
    target = {"parts": [], "label": "검토한 약제", "type": "ingredient", "korean_names": {"검토한 약제"},
              "products": {code}, "ingredient_codes": set()}
    targets, slugs = {"one": target}, {"one": "one"}
    products = [{"insurance_code": code, "ingredient_code": "", "effective_date": "20260101"}]
    grants = compile_target_routes(targets, slugs, products, "20261216")
    index, shards = target_files(targets, products, slugs)
    write(tmp_path, "targets/index.json", index)
    for path, raw in shards.items():
        write(tmp_path, path, raw)
    authorities = {"targets/drug/one.html": {"heading": content_hash(["target-label", target["label"]])}}
    verify_target_routes(tmp_path, tree_files(tmp_path), grants, authorities, read_json)
    path, raw = next(iter(shards.items()))
    changed = read_json(raw)
    changed[code][0][-1] = "20260102"
    raw = encoded(changed)
    write(tmp_path, path, raw)
    altered_index = read_json(index)
    altered_index["shards"][code[:3]] = sha256(raw).hexdigest()
    write(tmp_path, "targets/index.json", encoded(altered_index))
    with pytest.raises(ValueError, match="원천 판본 또는 사용처"):
        verify_target_routes(tmp_path, tree_files(tmp_path), grants, authorities, read_json)



def test_vector_cache_uses_the_compiler_manifest_before_release_bindings(release_pair):
    from runpy import run_path

    _, detached, source = release_pair
    vector_authority = run_path(".github/scripts/audit-public-search-cache.py")["vector_authority"]
    assert vector_authority(read_json((detached / AUDIT_NAME).read_bytes())) == sha256(encoded(source)).hexdigest()


@pytest.mark.parametrize(("source", "collection", "key", "row"), [
    ("hira-product-catalogue", "products", "650500091", {
        "insurance_code": "650500091", "name": "검토정", "manufacturer": "회사", "coverage": "급여",
        "ceiling_price": "1000", "unit": "정", "effective_date": "20261216",
    }),
    ("mfds", "permits", "199500001", {
        "item_seq": "199500001", "item_name": "검토정", "permit_date": "19950101",
    }),
])
def test_target_compiler_denies_revoked_source_role(monkeypatch, source, collection, key, row):
    monkeypatch.setitem(SOURCE_POLICY[source], "roles", {})
    catalogs = {"products": {}, "permits": {}}
    catalogs[collection][key] = row
    with pytest.raises(ValueError, match="원천 역할"):
        compile_target_fields({"label": "검토 약제", collection: [key]}, **catalogs, faq=(),
                              fetched="20261216", checked="20261216")


def test_mfds_item_with_rehashed_detail_needs_source_grant(monkeypatch):
    row = {"item_seq": "199500001", "item_name": "제품", "complete": True,
           "revisions": [{"revision_id": "one", "content_sha256": "a" * 64}]}
    path = "mfds/items/199500001.json"
    detail = {**row, "detail_version": sha256(encoded(row) + b"\n").hexdigest()[:16]}
    verify_mfds_item(path, detail)
    monkeypatch.setitem(SOURCE_POLICY["mfds"], "roles", {})
    with pytest.raises(ValueError, match="원천 역할"):
        verify_mfds_item(path, detail)


@pytest.mark.parametrize("source, field", [("mohw_drug", "book_pages"), ("hira_drug", "publisher")])
def test_search_proof_field_requires_its_own_source_grant(source, field):
    with pytest.raises(ValueError, match="원천 역할"):
        compile_search_field(field, "추가 증명", source, "판본", "a" * 64, [1, "위치"],
                             "발행기관", "출처", "criterion-search")


def test_search_alias_cannot_use_an_unrelated_permit_value(release_pair):
    from drug_criteria.contracts.source_authorization import FieldGrant
    from drug_criteria.verify.source_release import verify_search_index

    site, _, _ = release_pair
    seq = "199500001"
    permit = {"item_name": "검토정10mg", "main_item_ingr": "시험성분", "main_item_ingr_eng": "",
              "permit_date": "19950101", "status": "정상", "cancel_date": ""}
    use = "criterion-search"
    contributor = FieldGrant("mfds", "20261216", content_hash({"item_seq": seq, **permit}),
                             [seq, "item_name"], "식품의약품안전처", "의약품안전나라", frozenset({use}),
                             frozenset({"reviewed-alias"}))
    for alias, allowed in (("시험성분\n검토정", True), ("시험성분\n미인가정", False)):
        row = {"title": "검토 기준", "aliases": alias}
        grant = compile_search_field("aliases", alias, "mohw_drug", "판본", "a" * 64, [1, "위치"],
                                     "발행기관", "출처", use, (contributor,))
        title = compile_search_field("title", row["title"], "mohw_drug", "판본", "a" * 64, [1, "위치"],
                                     "발행기관", "출처", use)
        raw = encoded(row)
        write(site, "search-index.json", b"[" + raw + b"]")
        bindings = {"search-index.json": [[title[3][0], {
            "title": [*title[:3], []], "aliases": [*grant[:3], grant[3][1:]],
        }]], "documents-index.json": []}
        if allowed:
            verify_search_index(site, bindings, {}, {}, permits={seq: permit})
        else:
            with pytest.raises(ValueError, match="별칭이 식약처 품목 원천"):
                verify_search_index(site, bindings, {}, {}, permits={seq: permit})


@pytest.mark.parametrize("source,role", [("hira-product-catalogue", "product-display"), ("mfds", "permit-display")],
                         ids=["product", "permit"])
def test_target_decoder_rejects_source_role_revoked_after_snapshot(tmp_path, monkeypatch, source, role):
    from drug_criteria.site.targets import keep_dates, permit_row, product_row
    from drug_criteria.verify.source_targets import verify_targets

    code, day = "650500091", "20261216"
    product = {"insurance_code": code, "name": "검토정", "manufacturer": "회사", "coverage": "급여",
               "ceiling_price": "1000", "unit": "정", "effective_date": day}
    sequence = "199500497"
    permit = {"item_seq": sequence, "item_name": "검토정", "entp_name": "제조사", "status": "정상",
              "permit_date": "19950408", "cancel_date": ""}
    target = {"label": "검토 약제", "products": [code], "permits": [sequence]}
    authority = compile_target_fields(target, products={code: product}, permits={sequence: permit},
                                      faq=(), fetched=day, checked=day)
    path = "targets/drug/fixture.html"
    price_markup = keep_dates(product_row(product, day)[0])
    permit_markup = keep_dates(permit_row(permit, day)[0])
    markup = (f'<main><h1>{target["label"]}</h1><section id="target-products">{price_markup}</section>'
              f'<section id="target-permits">{permit_markup}</section></main>')
    write(tmp_path, path, markup.encode())
    files = tree_files(tmp_path)
    verify_targets(tmp_path, files, {path: authority})
    monkeypatch.delitem(SOURCE_POLICY[source]["roles"], role)
    with pytest.raises(ValueError, match="원천 역할"):
        verify_targets(tmp_path, files, {path: authority})


def test_coverage_decoder_accepts_recorded_feed_windows_and_rejects_withheld_fields(tmp_path):
    from drug_criteria.storage.collection import SOURCES, record_collection
    from drug_criteria.storage.search_records import response_feed_windows
    from drug_criteria.verify.source_artifacts import valid_coverage

    for name, raw in (("versions.json", "raw"), ("versions_benefit.json", "raw_benefit")):
        (tmp_path / name).write_text(json.dumps([{"시행일자": "20180101", "행정규칙일련번호": "1"}]))
        (tmp_path / raw / "20180101").mkdir(parents=True)
        (tmp_path / raw / "20180101" / "meta.json").write_text(
            json.dumps({"complete": True, "version": {"행정규칙일련번호": "1"}}))
    record_collection(tmp_path / "collection.json", "20261219", set(SOURCES))
    feeds = response_feed_windows(tmp_path, {}, {"mohw_drug", "hira_drug", "hira_onc"}, hira_reviewed_through="20261203")
    assert {"mohw_drug", "mohw_benefit", "hira_drug", "hira_onc", "hira_guideline"} == feeds.keys()
    assert valid_coverage({"build_id": "fixture", "response_feeds": feeds})
    assert all(feeds[name]["unplaced"] is None for name in ("mohw_drug", "mohw_benefit", "hira_onc", "hira_guideline"))
    assert "unplaced" not in feeds["hira_drug"]
    assert valid_coverage({"response_feeds": {**feeds, "mohw_drug": {**feeds["mohw_drug"], "unplaced": 317}}})
    for name, change in (("mohw_drug", {"evidence_url": "https://example.test/?key=1"}),
                         ("mohw_drug", {"last_success": "20261218"}),
                         ("hira_onc", {"observed_days": ["20261220"]}),
                         ("hira_guideline", {"ledger_missing": False}),
                         ("mohw_benefit", {"feed": "mohw_drug"}),
                         ("mohw_drug", {"unplaced": -1}),
                         ("mohw_drug", {"unplaced": "3"}),
                         ("mohw_drug", {"unplaced": True})):
        assert not valid_coverage({"response_feeds": {**feeds, name: {**feeds[name], **change}}}), change
    assert not valid_coverage({"response_feeds": {**feeds, "added_feed": feeds["mohw_drug"]}})


def test_pinned_coverage_decoder_rejects_a_withheld_feed_window_field(release_pair):
    site, _, source = release_pair
    window = {"feed": "mohw_drug", "first_covered": "20180101", "verified_through": "20261219", "holes": [],
              "historical": "verified", "collector_token": "withheld"}
    write(site, "coverage/phase1.json", encoded({"benefit_members": [], "response_feeds": {"mohw_drug": window}}))
    with pytest.raises(ValueError, match="고정 게시 자료의 형식"):
        source_release(site, rebound(site, source))


def test_guarded_build_publishes_feed_windows_and_names_uncovered_feeds(tmp_path, monkeypatch, capsys, release_pair):
    from drug_criteria.cli import build_site
    from drug_criteria.contracts.publication import PublicationRecords
    from drug_criteria.site.inputs import SiteInputs
    from drug_criteria.storage.collection import SOURCES, record_collection

    built, _, source = release_pair
    (built / RELEASE_POINTER).unlink()
    coverage = (built / "coverage/phase1.json").read_bytes()
    approved = {path: checksum for path, (checksum, _) in tree_files(built).items()}
    for name, raw in (("versions.json", "raw"), ("versions_benefit.json", "raw_benefit")):
        (tmp_path / name).write_text(json.dumps([{"시행일자": "20180101", "행정규칙일련번호": "1"}]))
        (tmp_path / raw / "20180101").mkdir(parents=True)
        (tmp_path / raw / "20180101" / "meta.json").write_text(
            json.dumps({"complete": True, "version": {"행정규칙일련번호": "1"}}))
    record_collection(tmp_path / "collection.json", "20261219", set(SOURCES))
    inputs = SiteInputs([], [], {}, {}, "20261219", None, stage4b=object(), hira_reviewed_through="20261203")
    captured = {}
    monkeypatch.setattr(build_site, "today_kst", lambda: "20261219")
    monkeypatch.setattr(build_site, "prepare_publication",
                        lambda *args, **kwargs: PublicationRecords([{"entries": []}], [{"entries": []}], frozenset()))
    monkeypatch.setattr(build_site, "load_normalized", lambda path: [])
    monkeypatch.setattr(build_site, "load_site_inputs", lambda *args, **kwargs: inputs)
    monkeypatch.setattr(build_site, "publication_drug_rows", lambda *args: [])
    monkeypatch.setattr(build_site, "assemble_coverage",
                        lambda *args, **kwargs: captured.update(kwargs) or (coverage, {}))
    monkeypatch.setattr(build_site, "approved_output", lambda *args, **kwargs: approved)
    monkeypatch.setattr(build_site, "validate_staged", lambda *args, **kwargs: set())

    def build(site, inputs, *, audit):
        shutil.copytree(built, site)
        audit(encoded(source), {}, {})
        return 1, 0, 0, 0

    monkeypatch.setattr(build_site, "build_output", build)
    build_site.publish(tmp_path, tmp_path / "public", phase1=True, audit_dir=tmp_path / "audit")
    feeds = captured["response_feeds"]
    assert feeds["mohw_drug"]["first_covered"] == "20180101" and feeds["mohw_drug"]["verified_through"] == "20261219"
    assert (feeds["hira_drug"]["verified_through"], feeds["hira_onc"].get("ledger_missing")) == ("20261203", True)
    lines = [line for line in capsys.readouterr().err.splitlines() if line.startswith("진료일 검색 수록 범위 밖")]
    assert lines == ["진료일 검색 수록 범위 밖 mohw_benefit: 게시 원장 없음 (확인 20261219)",
                     "진료일 검색 수록 범위 밖 hira_drug: 마지막 확인일 이후 (확인 20261203)",
                     "진료일 검색 수록 범위 밖 hira_onc: 게시 원장 없음 (확인 20261219)",
                     "진료일 검색 수록 범위 밖 hira_guideline: 게시 원장 없음 (확인 20261219)"]


@pytest.mark.parametrize("home", ["meta", "twice", "variant"])
def test_release_decoder_rejects_a_dated_default_without_its_verified_inputs(release_pair, home):
    from drug_criteria.contracts.source_authorization import RESPONSE_DEFAULT_META

    site, _, source = release_pair
    marker = {"meta": RESPONSE_DEFAULT_META, "twice": RESPONSE_DEFAULT_META * 2,
              "variant": '<meta name="search-response" content="legacy">'}[home]
    write(site, "index.html", f"<html><head>{marker}</head></html>".encode())
    with pytest.raises(ValueError, match="진료일 검색 기본값"):
        source_release(site, rebound(site, source))


@pytest.mark.parametrize("mutation", [None, "runs", "spec", "full_spec", "index", "pin", "partial", "no_origins"])
def test_coverage_carries_the_dated_lane_inputs_only_as_derived(tmp_path, mutation):
    from drug_criteria.contracts.source_authorization import RESPONSE_ORIGINS_PATH, response_feed_runs
    from drug_criteria.site.build import coverage_contract_fields

    spec = coverage_contract_fields()["response_spec"]
    origins = [{"source": "mohw_drug", "artifact_sha256": "a" * 64, "attachment_ordinal": 1}, None]
    (tmp_path / "coverage").mkdir()
    (tmp_path / RESPONSE_ORIGINS_PATH).write_bytes(encoded(origins))
    coverage = {"response_feeds": {}, "response_spec": spec, "response_index_sha256": "b" * 64,
                "response_origins_sha256": content_hash(origins),
                "response_feed_runs": response_feed_runs(origins, spec["filters"]["criterion_feeds"])}
    if mutation is None:
        verify_coverage_response(tmp_path, coverage, True, "b" * 64)
        verify_coverage_response(tmp_path, {"response_feeds": {}}, False, "b" * 64)
        return
    if mutation == "runs":
        coverage["response_feed_runs"] = [[0, 2]]
    elif mutation == "spec":
        coverage["response_spec"] = {**spec, "withheld": "승인되지 않은 내용"}
    elif mutation == "full_spec":
        from drug_criteria.contracts.ontology_checks import ranking_spec

        coverage["response_spec"] = ranking_spec()
    elif mutation == "index":
        coverage["response_index_sha256"] = "c" * 64
    elif mutation == "pin":
        coverage["response_origins_sha256"] = "c" * 64
    elif mutation == "partial":
        del coverage["response_index_sha256"]
    with pytest.raises(ValueError, match="인가 목록"):
        verify_coverage_response(tmp_path, coverage, mutation != "no_origins", "b" * 64)


def test_coverage_decoder_accepts_the_dated_lane_inputs_only_whole_and_well_formed():
    from drug_criteria.verify.source_artifacts import valid_coverage

    base = {"schema_version": 1, "as_of": "20261219", "build_id": "fixture", "sources": [], "benefit_members": [],
            "response_feeds": {}}
    whole = {**base, "response_spec": {}, "response_index_sha256": "a" * 64, "response_origins_sha256": "b" * 64,
             "response_feed_runs": [[0, 2], [-1, 1]]}
    assert valid_coverage(base) and valid_coverage(whole)
    for broken in ({**whole, "response_feed_runs": [[0, 0]]}, {**whole, "response_feed_runs": [[-2, 1]]},
                   {**whole, "response_index_sha256": "A" * 64}, {**whole, "response_spec": []},
                   {key: value for key, value in whole.items() if key != "response_origins_sha256"},
                   {key: value for key, value in whole.items() if key != "response_feeds"},
                   {key: value for key, value in whole.items() if key != "response_index_sha256"}):
        assert not valid_coverage(broken)


def test_the_independent_coverage_decoder_names_the_same_dated_lane_fields_as_the_contract():
    from drug_criteria.contracts.source_authorization import RESPONSE_COVERAGE_FIELDS
    from drug_criteria.verify.source_artifacts import RESPONSE_FIELDS

    assert RESPONSE_FIELDS == RESPONSE_COVERAGE_FIELDS


def test_mfds_card_observations_use_only_permitted_fields_and_korean_dates(monkeypatch):
    from drug_criteria.contracts.source_authorization import permit_label_fields, SOURCE_POLICY

    stamp = "2026-12-20T16:00:00Z"
    item = {"item_name": "약제", "item_seq": "123456789",
            "revisions": [{"first_observed_at": stamp, "ee_text": "효능 원문", "private": "미공개"}]}
    usage = [{"first_observed_at": stamp, "text": "용법 원문", "private": "미공개"}]
    projected = permit_label_fields(item, usage)
    assert projected["usage"] == [["2026-12-21T01:00:00+09:00", "용법 원문"]]
    assert projected["efficacy"] == [["2026-12-21T01:00:00+09:00", "효능 원문"]]
    assert "미공개" not in str(projected)
    monkeypatch.delitem(SOURCE_POLICY["mfds"]["roles"], "usage")
    with pytest.raises(ValueError):
        permit_label_fields(item, usage)
