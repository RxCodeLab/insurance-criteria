import json
from collections import defaultdict
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.reviewed_branch_records import load_reviewed_branch_records, reviewed_claims, reviewed_claims_pin
from drug_criteria.contracts.source_authorization import REVIEWED_CLAIMS_PATH, REVIEWED_CLAIMS_SCRIPT, encoded
from drug_criteria.l1.benefit_inputs import parse_notice
from drug_criteria.search.stage4b import resolve_rows
from drug_criteria.site.source_manifest import manifest
from drug_criteria.site.stage4b import criterion_assets
from drug_criteria.verify.source_artifacts import valid_coverage
from drug_criteria.verify.source_release import read_reviewed_claims_asset, verify_reviewed_claims
from drug_criteria.verify.source_shards import verify_reviewed_routes


TAVI_ROOT = "99cb79bca4cd6c13"
TAVI_OLD = "bfdc1ac50b785697"
TAVI_NEW = "f9f0963e3b28811d"
SEEG_OLD = "9b092549b9c0a395"
SEEG_NEW = "8732d8065f91e8cb"


@pytest.fixture(scope="module")
def records():
    return load_reviewed_branch_records()["records"]


@pytest.fixture
def coverage(records):
    members = []
    for revision, end, unverified, domain in (
        (TAVI_ROOT, None, "20260706", "행위"),
        (TAVI_OLD, "20260706", None, "행위"),
        (TAVI_NEW, None, None, "행위"),
        (SEEG_OLD, "20221101", None, "치료재료"),
        (SEEG_NEW, None, None, "치료재료"),
    ):
        record = records[revision]
        source = record["source"]
        members.append({
            "revision_id": revision, "item_id": record["item_id"], "kind": "operative",
            "valid_from": record["effective"], "valid_to": end, "unverified_from": unverified,
            "domain": domain, "official_url": source["url"], "notice_number": source["notice"],
            "page_path": record["destination"], "title_display": record["title"],
            "proof": [{"checked_through": "20261218", "attachment_ordinal": source["attachment"],
                       "attachment_sha256": source["sha256"], "locator": {
                           "new": {"table": source["table"], "rows": [source["row"]] * 2,
                                   "cells": source["cells"]}}}],
        })
    return {"build_id": "fixture", "as_of": "20261218", "benefit_members": members, "sources": []}


@pytest.fixture
def projected(coverage):
    root = coverage["benefit_members"][0]
    relation = {"subject": {"series": "mohw_benefit", "id": root["revision_id"]},
                "target": {"type": "procedure_code", "id": "자658"}, "kind": "applies_to",
                "method": "title_code", "status": "confirmed"}
    rows = defaultdict(list)
    criterion_assets(coverage, [relation], rows)
    return rows


@pytest.mark.parametrize(("day", "child", "root_status", "child_notice"), [
    ("20260705", TAVI_OLD, "시행 중", "2025-23"),
    ("20260706", TAVI_NEW, "해당일 확인 불가", "2026-144"),
])
def test_tavi_boundary_names_revisions_and_destinations(coverage, projected, day, child, root_status, child_notice):
    root, note = sorted(resolve_rows(projected["tavi"], day), key=lambda row: row["member_id"] != TAVI_ROOT)
    assert (root["label"], root["member_id"], root["state"]) == ("자658 경피적 대동맥판삽입 급여기준", TAVI_ROOT, root_status)
    assert "필터형 뇌색전 방어기구 거치술 급여기준" in note["label"]
    assert (note["member_id"], note["notice"], note["state"]) == (child, child_notice, "시행 중")
    for row in (root, note):
        destination = urlsplit(row["path"])
        assert destination.path == row["revisions"][0]["page_path"]
        assert destination.query == f"date={day}"
        assert destination.fragment == f"revision-{row['member_id']}"
    claims = {r["scope"]: r for r in reviewed_claims(coverage)[child]}
    assert (claims["child_service"]["value"], claims["child_service"]["unit"]) == (80, "%")
    unresolved = {scope for scope, claim in claims.items() if "참조 조항 확인 불가" in claim["label"]}
    assert unresolved == ({"team_branch_excluding_ma5"} if child == TAVI_NEW else set())
    if unresolved:
        assert "마.5 제외" in claims["team_branch_excluding_ma5"]["label"]


@pytest.mark.parametrize(("day", "revision", "notice", "stylet"), [
    ("20221031", SEEG_OLD, "2022-204", False),
    ("20221101", SEEG_NEW, "2022-248", True),
])
def test_seeg_boundary_acquisition_ceiling_stylet_and_exclusions(coverage, projected, day, revision, notice, stylet):
    row, = resolve_rows(projected["자473가(1)(다)"], day)
    assert (row["member_id"], row["notice"], row["state"]) == (revision, notice, "시행 중")
    assert projected.get("자473가(2)(다)") is None
    claims = {claim["scope"]: claim for claim in reviewed_claims(coverage)[revision]}
    assert (claims["cable_actual_acquisition"]["value"], claims["cable_actual_acquisition"]["unit"]) == (4, None)
    assert (claims["cable_item_ceiling"]["value"], claims["cable_item_ceiling"]["unit"]) == (None, "원")
    assert claims["seeg"]["kind"] == "excluded_combination"
    assert claims["seeg"]["value"] == ["Cortical Electrode", "Foramen ovale Electrode", "Depth Electrode"]
    assert ("guiding_stylet_per_surgery" in claims) is stylet
    if stylet:
        assert (claims["guiding_stylet_per_surgery"]["value"], claims["guiding_stylet_per_surgery"]["unit"]) == (1, "회")
    assert {claim["source"][0] for claim in claims.values()} == {notice}


def test_legacy_child_alias_cannot_become_an_issued_code(coverage):
    from drug_criteria.site.source_manifest import approved_assignments

    relations = [{"subject": {"series": "mohw_benefit", "id": TAVI_OLD},
                  "target": {"type": "procedure_code", "id": "자658주1"}, "kind": "applies_to",
                  "method": "title_code", "status": "confirmed"}]
    rows = defaultdict(list)
    criterion_assets(coverage, relations, rows)
    result, = resolve_rows(rows["자658주1"], "20260705")
    assert result["member_id"] == TAVI_OLD
    assert not result["issued_code"]
    assert ("자658주1", TAVI_OLD) not in approved_assignments(coverage, relations)


def test_claims_survive_serialization_of_original_cell_coordinates(coverage):
    for member in coverage["benefit_members"]:
        location = member["proof"][0]["locator"]["new"]
        location["cells"] = [tuple(cell) for cell in location["cells"]]
    coverage["reviewed_claims"] = reviewed_claims(coverage)
    assert set(coverage["reviewed_claims"]) == {TAVI_OLD, TAVI_NEW, SEEG_OLD, SEEG_NEW}
    emitted = json.loads(json.dumps(coverage))
    assert emitted["reviewed_claims"] == reviewed_claims(emitted)
    verify_reviewed_claims(emitted, json.loads(manifest(emitted, b"[]"))["receipts"], enabled=True)


def test_reviewed_claims_sidecar_has_a_pinned_inventory(coverage, tmp_path):
    from hashlib import sha256

    from drug_criteria.storage.search_records import read_published_coverage

    claims = reviewed_claims(coverage)
    coverage["schema_version"] = 1
    receipts = json.loads(manifest(coverage, b"[]"))["receipts"]
    assert valid_coverage(coverage)
    assert "reviewed_claims" not in coverage
    assert "reviewed_claims_asset" not in coverage
    (tmp_path / "coverage").mkdir()
    claims_path = tmp_path / REVIEWED_CLAIMS_PATH
    claims_path.write_bytes(encoded(claims))
    raw = encoded(coverage)
    (tmp_path / "coverage/phase1.json").write_bytes(raw)
    pin = reviewed_claims_pin(claims)
    revisions = " ".join(pin["revisions"])
    (tmp_path / "index.html").write_text(
        f'<meta name="coverage-phase1" content="coverage/phase1.json" data-sha256="{sha256(raw).hexdigest()}">\n'
        f'<meta name="reviewed-claims" content="{REVIEWED_CLAIMS_PATH}" '
        f'data-sha256="{pin["sha256"]}" data-revisions="{revisions}">')
    files = {"index.html", REVIEWED_CLAIMS_PATH, REVIEWED_CLAIMS_SCRIPT}
    assert read_reviewed_claims_asset(tmp_path, files, coverage) == ({REVIEWED_CLAIMS_PATH}, claims)
    with pytest.raises(ValueError, match="인가 범위"):
        read_reviewed_claims_asset(tmp_path, set(), {"reviewed_claims": claims})
    verify_reviewed_claims(coverage, receipts, enabled=True, claims=claims)
    _, members = read_published_coverage(tmp_path)
    assert members[coverage["benefit_members"][2]["item_id"], TAVI_NEW, None]["claims"] == claims[TAVI_NEW]
    with pytest.raises(ValueError, match="인가 범위"):
        read_reviewed_claims_asset(tmp_path, {"index.html", REVIEWED_CLAIMS_PATH}, coverage)
    claims[SEEG_NEW][0]["extra"] = "withheld"
    claims_path.write_bytes(encoded(claims))
    with pytest.raises(ValueError, match="지문"):
        read_reviewed_claims_asset(tmp_path, files, coverage)
    with pytest.raises(ValueError, match="버전"):
        read_published_coverage(tmp_path)


def test_withheld_carried_cell_rejected_by_decoder(coverage):
    origin = next(member for member in coverage["benefit_members"] if member["revision_id"] == TAVI_OLD)
    coverage["reviewed_claims"] = reviewed_claims(coverage)
    assert {row["scope"] for row in coverage["reviewed_claims"][TAVI_NEW] if row["source"][0] == "2025-23"} == {
        "first_procedure", "protection_device", "guide_wire",
    }
    receipts = json.loads(manifest(coverage, b"[]"))["receipts"]
    verify_reviewed_claims(coverage, receipts, enabled=True)
    origin["proof"].clear()
    with pytest.raises(ValueError, match="검토한 범위"):
        verify_reviewed_claims(coverage, receipts, enabled=True)
    assert {row["scope"] for row in reviewed_claims(coverage)[TAVI_NEW]} == {
        "child_service", "age_branch", "sts_branch", "team_branch_excluding_ma5",
    }


def test_extra_seeg_field_rejected_by_grant_and_decoder(coverage):
    coverage["reviewed_claims"] = reviewed_claims(coverage)
    receipts = json.loads(manifest(coverage, b"[]"))["receipts"]
    assert valid_coverage(coverage)
    verify_reviewed_claims(coverage, receipts, enabled=True)
    coverage["reviewed_claims"][SEEG_OLD][0]["ceiling"] = 123
    assert not valid_coverage(coverage)
    with pytest.raises(ValueError, match="검토한 셀"):
        manifest(coverage, b"[]")
    with pytest.raises(ValueError, match="검토한 범위"):
        verify_reviewed_claims(coverage, receipts, enabled=True)


def test_reviewed_route_grants_reject_changed_destination_and_withheld_seeg(coverage, projected, records, monkeypatch):
    from drug_criteria.site import source_manifest

    monkeypatch.setattr(source_manifest, "provider_receipts", lambda stage, save: None)
    coverage["reviewed_claims"] = reviewed_claims(coverage)
    receipts = json.loads(manifest(coverage, b"[]", stage=SimpleNamespace()))["receipts"]
    routes = defaultdict(dict)
    for key, rows in projected.items():
        for row in rows:
            for member in row["revisions"]:
                routes[member["revision_id"]][key] = deepcopy(member)
    verify_reviewed_routes(routes, coverage, receipts, records)
    without_assignment = {key: value for key, value in receipts.items()
                          if (value["role"], value["member"]) != ("assignment", SEEG_NEW)}
    with pytest.raises(ValueError, match="인가 영수증"):
        verify_reviewed_routes(routes, coverage, without_assignment, records)
    forged = deepcopy(routes)
    forged[TAVI_NEW]["tavi"]["page_path"] = "criteria/other.html"
    with pytest.raises(ValueError, match="목적지"):
        verify_reviewed_routes(forged, coverage, receipts, records)
    next(member for member in coverage["benefit_members"] if member["revision_id"] == SEEG_NEW)["proof"].clear()
    for member in routes[SEEG_NEW].values():
        member["proof"].clear()
    with pytest.raises(ValueError, match="원천이 확인되지 않은"):
        verify_reviewed_routes(routes, coverage, receipts, records)


@pytest.mark.parametrize("revision", [TAVI_ROOT, TAVI_OLD, TAVI_NEW, SEEG_OLD, SEEG_NEW])
def test_quoted_spans_are_in_verified_original_source(records, revision):
    record = records[revision]
    source = record["source"]
    version = next(row for row in json.loads((DATA / "versions_benefit.json").read_text())
                   if row["행정규칙일련번호"] == source["url"].split("=")[-1])
    parsed = json.loads(json.dumps(parse_notice(version, DATA / "raw_benefit", require_verified=True)))
    entries = [entry for entry in parsed["entries"] if entry["source"]["attachment_sha256"] == source["sha256"]
               and entry["source"]["attachment_ordinal"] == source["attachment"]
               and entry["locator"]["new"] == {"table": source["table"], "rows": [source["row"]] * 2,
                                               "cells": source["cells"]}]
    entry, = entries
    assert source["quoted_span"] in " ".join((entry["제목"] + " " + entry["new_text"]).split())
    for claim in record["claims"]:
        assert claim.get("carry_span", claim["quoted_span"]) in " ".join(entry["new_text"].split())
