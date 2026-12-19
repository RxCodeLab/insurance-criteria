import json
from collections import defaultdict
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.reviewed_branch_records import load_reviewed_branch_records, reviewed_claims, reviewed_claims_pin
from drug_criteria.contracts.source_authorization import REVIEWED_CLAIMS_PATH, REVIEWED_CLAIMS_SCRIPT, encoded
from drug_criteria.l1.benefit_inputs import verify_reviewed_source_cells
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
        ("e6d2fb0c03ea9180", "20240101", None, "행위"),
        ("9cbc11e411fcba17", "20220901", None, "치료재료"),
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
    assert {claim["group"] for claim in claims.values() if claim["group"]} == {
        "급여대상: 1)~3) 중 어느 하나에 해당하는 경우", "산정 횟수", "치료재료",
    }
    assert ("team_branch_excluding_ma5" in claims) == (child == TAVI_NEW)
    if child == TAVI_NEW:
        team = claims["team_branch_excluding_ma5"]
        assert team["label"].startswith("심장통합진료팀 전원이 시술의 필요성에 동의한 경우")
        assert "「자658 경피적 대동맥판 삽입 급여기준」 세부인정사항란의 마. 적용." in team["label"]
        assert team["label"].endswith("마. 5)의 재논의의 경우는 해당하지 않음.")
        assert team["source"][3:5] == [4, 4]
        assert team["related_source"][3:5] == [4, 3]
    assert sum("related_source" in claim for claim in claims.values()) == (child == TAVI_NEW)
    assert claims["protection_device"]["label"] == claims["guide_wire"]["label"]
    assert claims["protection_device"]["label"].endswith("해당 행위의 본인부담률을 적용함.")
    assert claims["protection_device"]["item"] != claims["guide_wire"]["item"]
    assert all("*" not in claim["label"] for claim in claims.values())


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
    assert "cable_item_ceiling" not in claims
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
    view, members = read_published_coverage(tmp_path)
    assert view["build_id"] == "fixture"
    tavi = members[coverage["benefit_members"][2]["item_id"], TAVI_NEW, None]
    assert "claims" not in tavi and tavi["claims_state"] == "unavailable"
    assert tavi["valid_from"] == "20260706"
    root = members[coverage["benefit_members"][0]["item_id"], TAVI_ROOT, None]
    assert "claims_state" not in root and root["unverified_from"] == "20260706"
    claims_path.unlink()
    assert read_published_coverage(tmp_path) == (view, members)


@pytest.mark.parametrize("mutation", [
    "duplicate_revision", "float", "exponent", "float_attachment", "invalid_utf8", "whitespace",
])
def test_cli_validates_digest_matching_claim_pin_or_payload(coverage, tmp_path, mutation):
    from hashlib import sha256

    from drug_criteria.storage.search_records import read_published_coverage

    coverage["schema_version"] = 1
    claims = reviewed_claims(coverage)
    payload = encoded(claims)
    revisions = sorted(claims)
    if mutation == "duplicate_revision":
        revisions.append(TAVI_NEW)
    elif mutation == "float_attachment":
        payload = payload.replace(b'"2026-144",1,', b'"2026-144",1.0,')
    elif mutation == "float":
        payload = payload.replace(b'"value":80', b'"value":80.0')
    elif mutation == "exponent":
        payload = payload.replace(b'"value":80', b'"value":8e1')
    elif mutation == "invalid_utf8":
        payload = payload.replace(b'"label":"', b'"label":"\xff', 1)
    assert mutation in {"duplicate_revision", "whitespace"} or payload != encoded(claims)
    separator = "  \t\u00a0 " if mutation == "whitespace" else " "

    (tmp_path / "coverage").mkdir()
    (tmp_path / REVIEWED_CLAIMS_PATH).write_bytes(payload)
    raw = encoded(coverage)
    (tmp_path / "coverage/phase1.json").write_bytes(raw)
    (tmp_path / "index.html").write_text(
        f'<meta name="coverage-phase1" content="coverage/phase1.json" data-sha256="{sha256(raw).hexdigest()}">\n'
        f'<meta name="reviewed-claims" content="{REVIEWED_CLAIMS_PATH}" '
        f'data-sha256="{sha256(payload).hexdigest()}" data-revisions="{separator.join(revisions)}">')
    _, members = read_published_coverage(tmp_path)
    tavi = next(member for member in members.values() if member["revision_id"] == TAVI_NEW)
    if mutation == "whitespace":
        assert tavi["claims"] == claims[TAVI_NEW]
    else:
        assert tavi["claims_state"] == "unavailable"
        assert "claims" not in tavi


def test_withheld_carried_cell_rejected_by_decoder(coverage):
    origin = next(member for member in coverage["benefit_members"] if member["revision_id"] == TAVI_OLD)
    coverage["reviewed_claims"] = reviewed_claims(coverage)
    assert {row["scope"] for row in coverage["reviewed_claims"][TAVI_NEW] if row["source"][0] == "2025-23"} == {
        "first_procedure", "protection_device", "guide_wire",
    }
    receipts = json.loads(manifest(coverage, b"[]"))["receipts"]
    verify_reviewed_claims(coverage, receipts, enabled=True)
    origin["proof"].clear()
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{TAVI_OLD}"):
        verify_reviewed_claims(coverage, receipts, enabled=True)
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{TAVI_OLD}"):
        reviewed_claims(coverage)


def test_extra_seeg_field_rejected_by_grant_and_decoder(coverage):
    coverage["reviewed_claims"] = reviewed_claims(coverage)
    receipts = json.loads(manifest(coverage, b"[]"))["receipts"]
    assert valid_coverage(coverage)
    verify_reviewed_claims(coverage, receipts, enabled=True)
    coverage["reviewed_claims"][SEEG_OLD][0]["ceiling"] = 123
    assert not valid_coverage(coverage)
    with pytest.raises(ValueError, match="검토한 셀"):
        manifest(coverage, b"[]")
    with pytest.raises(ValueError, match="인가되지 않은 필드"):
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
    aliases_limited_to_labels = {
        key: {**value, "allowed_artifacts": ["result_label"]} if value["role"] == "reviewed_alias" else value
        for key, value in receipts.items()
    }
    with pytest.raises(ValueError, match="목적지 인가 영수증"):
        verify_reviewed_routes(routes, coverage, aliases_limited_to_labels, records)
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
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{SEEG_NEW}"):
        verify_reviewed_routes(routes, coverage, receipts, records)


@pytest.mark.parametrize("revision", [TAVI_ROOT, TAVI_OLD, TAVI_NEW, SEEG_OLD, SEEG_NEW,
                                      "e6d2fb0c03ea9180", "9cbc11e411fcba17"])
def test_quoted_spans_are_in_verified_original_source(records, coverage, revision):
    verify_reviewed_source_cells(DATA, {revision: records[revision]})
    for published, claim in zip(reviewed_claims(coverage).get(revision, []), records[revision]["claims"], strict=True):
        span = " ".join(claim["quoted_span"].replace("*", "").split())
        assert all(line in span for line in published["label"].splitlines())


@pytest.mark.parametrize("electrode", ["Cortical Electrode", "Foramen ovale Electrode", "Depth Electrode"])
def test_seeg_excludes_each_pairing(coverage, electrode):
    for revision in (SEEG_OLD, SEEG_NEW):
        claim = next(row for row in reviewed_claims(coverage)[revision] if row["kind"] == "excluded_combination")
        assert electrode in claim["value"]
        assert all(word in claim["label"] for word in (electrode, "병용하여 사용할 수 없"))
    original = next(row for row in reviewed_claims(coverage)[SEEG_OLD] if row["kind"] == "excluded_combination")
    assert "\n가. 급여대상\n" in original["label"] and "\n나. 급여개수\n" in original["label"]


@pytest.mark.parametrize("revision", [TAVI_NEW, SEEG_NEW])
def test_title_drift_from_reviewer_probe_stops_producer_and_decoders(coverage, records, revision):
    member = next(m for m in coverage["benefit_members"] if m["revision_id"] == revision)
    member["title_display"] += " "
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{revision}"):
        reviewed_claims(coverage)
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{revision}"):
        criterion_assets(coverage, [], defaultdict(list))
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{revision}"):
        verify_reviewed_claims(coverage, {}, enabled=True, claims={})
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{revision}"):
        verify_reviewed_routes({}, coverage, {}, records)


@pytest.mark.parametrize(("revision", "scope", "span"), [
    (TAVI_NEW, "child_service", "본인부담률 70%로 적용함."),
    (SEEG_NEW, "seeg", "SEEG Electrode는 수술시 실사용량으로 인정함."),
])
def test_cited_span_must_support_its_value_or_statement(tmp_path, monkeypatch, revision, scope, span):
    from drug_criteria.contracts import reviewed_branch_records as registry

    data = load_reviewed_branch_records()
    claim = next(row for row in data["records"][revision]["claims"] if row["scope"] == scope)
    claim["quoted_span"] = span
    path = tmp_path / "registry.json"
    path.write_bytes(encoded(data))
    monkeypatch.setattr(registry, "_RECORDS_PATH", path)
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{revision}.*{scope}"):
        load_reviewed_branch_records()


def test_sourced_group_and_scopes_reach_cli_response(coverage, records, capsys):
    from drug_criteria.cli.search import print_reviewed_claims, rendered_group

    claims = reviewed_claims(coverage)[TAVI_NEW]
    record = {"sequence": TAVI_NEW, "key": "example", "effective_date": "20260706", "title": "example",
              "care_state": "시행 중", "coverageMember": {"claims": claims}}
    group = SimpleNamespace(records=[record], matched=None, representative=None, tier="exact", match_type=None)
    response = rendered_group(group, "example", {"date": "20260706"})
    assert response["members"][0]["claims"] == claims
    print_reviewed_claims(claims)
    text = capsys.readouterr().out
    heading = records[TAVI_NEW]["eligibility_heading"]["quoted_span"]
    assert text.index(heading) < text.index("산정 횟수") < text.index("치료재료")
    assert text.count("해당 행위의 본인부담률을 적용함.") == 1
    assert all(f"- {claim['item']}" in text for claim in claims if "item" in claim)


@pytest.mark.parametrize(("removed", "revisions"), [
    ("age_branch", (TAVI_NEW,)),
    ("child_service", (TAVI_OLD, TAVI_NEW)),
])
def test_numbered_source_item_omission_stops_loader_replay_and_decoder(
        tmp_path, monkeypatch, coverage, removed, revisions):
    from drug_criteria.contracts import reviewed_branch_records as registry

    data = load_reviewed_branch_records()
    claims = reviewed_claims(coverage)
    for revision in revisions:
        claims[revision] = [row for row in claims[revision] if row["scope"] != removed]
    with pytest.raises(ValueError, match="ReviewedBranchRecordError.*published claims inventory"):
        verify_reviewed_claims(coverage, {}, enabled=True, claims=claims)

    for revision in revisions:
        record = data["records"][revision]
        record["claims"] = [claim for claim in record["claims"] if claim["scope"] != removed]
        with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{revision}.*{removed}"):
            verify_reviewed_source_cells(DATA, {revision: record})
    path = tmp_path / "registry.json"
    path.write_bytes(encoded(data))
    monkeypatch.setattr(registry, "_RECORDS_PATH", path)
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{removed}"):
        load_reviewed_branch_records()
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{removed}"):
        verify_reviewed_claims(coverage, {}, enabled=True, claims=claims)


def test_numbered_eligibility_range_cannot_hide_a_branch_as_excluded(records):
    from drug_criteria.contracts.reviewed_branch_records import validate_claim_inventory

    record = deepcopy(records[TAVI_NEW])
    record["claims"] = [claim for claim in record["claims"] if claim["scope"] != "age_branch"]
    record["claim_inventory"]["items"]["2)"] = "Out of scope."
    with pytest.raises(ValueError, match="ReviewedBranchRecordError.*numbered branch claims"):
        validate_claim_inventory(TAVI_NEW, record)

@pytest.mark.parametrize(("revision", "scope", "before", "after"), [
    (TAVI_NEW, "age_branch", "이상", "미만"),
    (SEEG_NEW, "seeg", "사용할 수 없음", "사용할 수 있음"),
])
def test_display_only_drift_stops_loader_build_and_decoder(tmp_path, monkeypatch, coverage, revision, scope, before, after):
    from drug_criteria.contracts import reviewed_branch_records as registry
    from drug_criteria.site.build import project_output
    from drug_criteria.site.inputs import SiteInputs

    data = load_reviewed_branch_records()
    claims = reviewed_claims(coverage)
    receipts = json.loads(manifest(coverage, b"[]"))["receipts"]
    emitted = deepcopy(claims)
    published = next(row for row in emitted[revision] if row["scope"] == scope)
    assert before in published["label"]
    published["label"] = published["label"].replace(before, after)
    with pytest.raises(ValueError, match="published claim disagrees"):
        verify_reviewed_claims(coverage, receipts, enabled=True, claims=emitted)

    reviewed = next(row for row in data["records"][revision]["claims"] if row["scope"] == scope)
    reviewed["label"] = published["label"]
    path = tmp_path / "registry.json"
    path.write_bytes(encoded(data))
    monkeypatch.setattr(registry, "_RECORDS_PATH", path)
    inputs = SiteInputs([], [], {}, {}, "20261218", None, stage4b=object(), coverage=encoded(coverage))
    for run in (load_reviewed_branch_records,
                lambda: project_output(inputs, lambda *_: pytest.fail("emitted before rejecting wording")),
                lambda: verify_reviewed_claims(coverage, receipts, enabled=True, claims=emitted)):
        with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{revision}.*label"):
            run()


@pytest.mark.parametrize(("rule", "field", "replacement"), [
    ("protection_device", "subject", "가이드 와이어"),
    ("acquisition_divisor", "subject", "Guiding Stylet"),
    ("sts", "subject", "EuroSCORE"),
    ("team_reference", "exception", "마.6 설명"),
    ("team_reference", "condition", "마.7 수술 우선 권고"),
    ("age", "template", "$value$unit 이상 제외"),
    ("age", "template", "$value$unit 이상 $unknown"),
    ("age", "comparator", "above"),
    ("age", "comparator", "below"),
    ("seeg_exclusion", "polarity", "recognized"),
    ("age", "source_pattern", "{value}{unit} {comparator} {unknown}"),
    ("age", "source_pattern", "{value}{unit} {comparator} $unknown"),
])
def test_reviewer_rule_mutations_stop_with_named_error(tmp_path, monkeypatch, rule, field, replacement):
    from drug_criteria.contracts import reviewed_branch_records as registry

    data = load_reviewed_branch_records()
    data["claim_evidence"][rule][field] = replacement
    path = tmp_path / "registry.json"
    path.write_bytes(encoded(data))
    monkeypatch.setattr(registry, "_RECORDS_PATH", path)
    with pytest.raises(ValueError, match="ReviewedBranchRecordError"):
        load_reviewed_branch_records()


@pytest.mark.parametrize("wording", ["급여대상 · 다음을 모두 충족", "급여대상 · 모두 충족"])
def test_authored_and_source_heading_flips_stop_loader_and_decoder(tmp_path, monkeypatch, coverage, wording):
    from drug_criteria.contracts import reviewed_branch_records as registry

    data = load_reviewed_branch_records()
    claims = reviewed_claims(coverage)
    record = data["records"][TAVI_NEW]
    path = tmp_path / "registry.json"
    monkeypatch.setattr(registry, "_RECORDS_PATH", path)
    record["claims"][1]["group"] = wording
    path.write_bytes(encoded(data))
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{TAVI_NEW}.*group"):
        load_reviewed_branch_records()

    del record["claims"][1]["group"]
    record["eligibility_heading"]["quoted_span"] = wording
    path.write_bytes(encoded(data))
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{TAVI_NEW}.*connective"):
        verify_reviewed_claims(coverage, {}, enabled=True, claims=claims)


def test_follow_up_date_is_bound_to_registered_assignment(tmp_path, monkeypatch):
    from drug_criteria.contracts import reviewed_branch_records as registry

    data = load_reviewed_branch_records()
    note = data["procedure_notes"]["자658주1"]
    assert note["follow_revision"] == TAVI_NEW
    assert note["follow_from"] == data["records"][TAVI_NEW]["effective"] == "20260706"
    note["follow_from"] = "20260705"
    path = tmp_path / "registry.json"
    path.write_bytes(encoded(data))
    monkeypatch.setattr(registry, "_RECORDS_PATH", path)
    with pytest.raises(ValueError, match=f"ReviewedBranchRecordError.*{TAVI_NEW}.*follow-up date"):
        load_reviewed_branch_records()
