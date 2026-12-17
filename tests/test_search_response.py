import ast
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path
import re
import subprocess
import sys

import pytest
from jsonschema import Draft202012Validator

from drug_criteria.cli.search import render_response_details, response_permits
from drug_criteria.contracts.code_tokens import code_tokens, query_has_code
from drug_criteria.contracts.ontology_checks import (
    Context, Fail, RESPONSE_SCHEMA, build, check_relation_answer, check_response_contract, fact_in_span,
    ranking_spec, relation_source, run_example, sha,
)
from drug_criteria.contracts.quantity_terms import quantity_phrases
from drug_criteria.contracts.source_authorization import content_hash
from drug_criteria.search.permit_crosswalk import ProductCrosswalk
from drug_criteria.search.response import assemble_response, criterion_evidence
from drug_criteria.storage.product_identity import CONTRACT, DETAIL_PINS, _read_details
from drug_criteria.storage.search_records import read_response_inputs, response_feed_coverage


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "response"
GOLDEN = json.loads((ROOT / "eval" / "response_golden.json").read_bytes())
EXAMPLES = json.loads((ROOT / "eval" / "ontology_examples.json").read_bytes())
RELATIONS = {row["id"]: row for row in EXAMPLES["relation_fixture"]["relations"]}
VERIFIED = {row["id"] for row in EXAMPLES["relation_fixture"]["verification"] if row["ok"]}
OVERLAY = json.loads((ROOT / "tests" / "fixtures" / "ontology" / "policy_overlay_vector.json").read_bytes())
GRAMMAR = json.loads((FIXTURES / "ledger_grammar.json").read_bytes())
FEEDS = json.loads((FIXTURES / "feeds.json").read_bytes())
DAY = "20261216"


def golden(case_id):
    case = next(entry for entry in GOLDEN["cases"] if entry["id"] == case_id)
    return deepcopy(case["expected"]), deepcopy(GOLDEN["fixtures"][case["fixture"]])


def wire(response, trusted):
    return check_response_contract(RESPONSE_SCHEMA, RELATIONS, VERIFIED, response, trusted,
                                   latest_request=response["request"], overlay=OVERLAY)


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda entry: entry["id"])
def test_assembly_matches_python_golden(case):
    trusted = GOLDEN["fixtures"][case["fixture"]]
    kwargs = {"relations": RELATIONS, "verified": VERIFIED, "overlay": OVERLAY}
    if "expected" in case:
        assert assemble_response(case["request"], trusted, **kwargs) == case["expected"]
    else:
        for delivery in case["deliveries"]:
            expected = delivery["response"]
            response = assemble_response(expected["request"], trusted, **kwargs)
            assert response == expected
            errors = check_response_contract(RESPONSE_SCHEMA, RELATIONS, VERIFIED, response, trusted,
                                             latest_request=case["request"], overlay=OVERLAY)
            assert errors == ([] if response["request"] == case["request"] else ["stale_generation"])


def test_ledger_period_phrases_keep_counts_and_implicit_denominators():
    rows = GRAMMAR["period_bearing_counts"]
    assert sum(case["occurrences"] for case in rows.values()) == 298
    for phrase, case in rows.items():
        assert fact_in_span("quantity_limit", case["value"], phrase), phrase


def test_ledger_bare_week_and_year_phrases():
    rows = GRAMMAR["bare_intervals"]
    assert sum(rows.values()) == 170
    for phrase in rows:
        period, per = ("week", "주") if phrase.startswith("주") else ("year", "연")
        count = "".join(char for char in phrase if char.isdigit())
        assert fact_in_span("quantity_limit", {"count": count, "unit": "회", "period": period, "per": per}, phrase), phrase


def test_ledger_hyphenated_procedure_assignments_do_not_leak_parent():
    rows = GRAMMAR["hyphenated_assignments"]
    assert sum(occurrences for _, _, occurrences in rows) == 45
    for spelling, assignment, _ in rows:
        assert query_has_code(spelling, assignment), spelling
        assert not query_has_code(spelling, spelling.rsplit("-", 1)[0]), spelling
    assert not query_has_code("찬11-나리아", "찬11")


@pytest.mark.parametrize(("text", "expected"), [
    ("산정(코드 BT001)하되", ("bt001",)), ("산정코드 O1903", ("o1903",)),
    ("자658주1에도", ("자658주1",)), ("자658주1-자659", ("자658주1", "자659")),
])
def test_code_witness_boundaries(text, expected):
    assert code_tokens(text) == expected


@pytest.mark.parametrize(("case_id", "query", "code"), [
    ("child_code_navigation", "BT001", "BT001"),
    ("child_code_navigation", "O1903", "O1903"),
    ("child_code_navigation", "자658주1에도", "자658주1"),
    ("child_code_navigation", "자658주1-자659", "자658주1"),
])
def test_code_proof_matches_its_assignment(case_id, query, code):
    response, trusted = golden(case_id)
    request = response["request"]
    request["query"] = query
    assignment = trusted["assignments"][0]
    assignment["code"] = assignment["navigation"]["matched_code"] = code
    trusted["matches"][0]["matched_on"]["code"] = code
    actual = assemble_response(request, trusted)
    assert actual["answers"][0]["tier"] == "code"
    assert actual["answers"][0]["proof"]["matched_on"]["code"] == code


@pytest.mark.parametrize(("phrase", "count", "unit", "per", "period", "comparator"), [
    ("월 8개 인정", "8", "개", "월", None, None),
    ("편측당 1개 인정", "1", "개", "편측", None, None),
    ("내원당 1회 인정", "1", "회", "내원", None, None),
    ("환자당 월 8개이상", "8", "개", "환자", "month", "≥"),
    ("환자당 월 8개미만", "8", "개", "환자", "month", "<"),
    ("환자 1인당 60분 이상 실시한 경우 인정", "60", "분", "환자", None, "≥"),
])
def test_quantity_facts_retain_qualifiers(phrase, count, unit, per, period, comparator):
    value = {"count": count, "unit": unit, "per": per}
    if period:
        value["period"] = period
    if comparator:
        value["comparator"] = comparator
    schema = json.loads((ROOT / "drug_criteria" / "contracts" / "ontology.schema.json").read_bytes())
    Draft202012Validator(schema["$defs"]["fact_value"]).validate(value)
    assert fact_in_span("quantity_limit", value, phrase)
    record, trusted = build(EXAMPLES, {"base": "tavi"})
    text = f"1. 경피적 대동맥판막 삽입술 가. {phrase} 나. 그 외"
    trusted["renditions"][0]["fields"]["text"] = text
    start = text.index(phrase)
    record["span"].update(start=start, end=start + len(phrase), field_sha256=sha(text), quote_sha256=sha(phrase))
    grant = {**trusted["grants"][1], "field": "fact.quantity_limit"}
    trusted["grants"].append(grant)
    record.update(fact="quantity_limit", value=value, value_grant_ref=content_hash(grant))
    assert run_example(schema, RELATIONS, VERIFIED, record, trusted, overlay=OVERLAY) == []
    if comparator:
        del value["comparator"]
        assert not fact_in_span("quantity_limit", value, phrase)


def test_conflicting_period_markers_are_unclassified():
    assert list(quantity_phrases("월 8개/회")) == [("월 8개/회", None)]
    assert not fact_in_span("quantity_limit", {"count": "8", "unit": "개", "period": "month", "per": "월"}, "월 8개/회")


def test_grouped_number_is_a_single_token():
    assert list(quantity_phrases("748,380원(코드 N0071001)")) == [
        ("748,380원", {"count": "748380", "unit": "원", "per": None, "period": None})]
    phrase = "748,380원/환자"
    actual = {"count": "748380", "unit": "원", "per": "환자"}
    assert fact_in_span("quantity_limit", actual, phrase)
    assert not fact_in_span("quantity_limit", {**actual, "count": "380"}, phrase)


@pytest.mark.parametrize(("case_id", "code", "text"), [
    ("norepinephrine_not_steroid_covered", "664600222", "노르핀주(노르에피네프린타르타르산염수화물)_(20mg/10mL)"),
    ("nosol_not_myeloma_covered", "W03060199", "노솔1%포르테점안액"),
])
def test_canary_blocks_an_independently_granted_alternate_product(case_id, code, text):
    response, trusted = golden(case_id)
    original = trusted["sources"][0]
    key = next(iter(original["locator"]))
    locator = {**original["locator"], key: code}
    payload = {**original["artifact_record"], "locator": locator, "text": text}
    digest = content_hash(payload)
    rendition = {**original["rendition"], "locator": locator, "sha256": digest}
    trusted["sources"].append({**original, "locator": locator, "text": text,
                               "artifact_record": payload, "artifact_sha256": digest, "rendition": rendition})
    original_grant = next(grant for grant in trusted["grants"] if grant["use"] == "target-name")
    grant = {**original_grant, "locator": locator, "artifact_sha256": digest}
    trusted["grants"].append(grant)
    alias_ref = f"catalogue:{code}"
    target = trusted["aliases"][0]["resolves_to"]
    trusted["aliases"].append({**trusted["aliases"][0], "id": alias_ref, "grant_ref": content_hash(grant),
                               "name": text, "canaries": []})
    trusted["alias_reviews"][alias_ref] = target
    match = {**trusted["matches"][0], "matched_on": {"alias_id": alias_ref}}
    trusted["matches"] = [match]
    criterion = {key: match[key] for key in ("series", "item_id")}
    response["request"]["query"] = text
    response.update(state="answered", sections=["answers"], answers=[{
        "tier": "title_alias", "state": "시행 중", "label": "시행 중", "criterion": criterion,
        "revision_id": match["revision_id"], "proof": {
            **criterion, "revision_id": match["revision_id"], "matched_on": match["matched_on"],
            "rendition": rendition, "grant_ref": content_hash(grant)},
    }])
    assert wire(response, trusted) == ["alias_canary"]
    trusted["aliases"][1]["canaries"].clear()
    assert wire(response, trusted) == []


@pytest.mark.parametrize(("prefix", "admitted"), [(["2.", "2)"], True), (["2.", "9)"], False)])
def test_graph_replay_uses_explicit_scope_on_the_seed(prefix, admitted):
    response, trusted = golden("one_hop_graph_discovery")
    rid = response["discovery"][0]["proof"]["matched_on"]["relation"]
    trusted["relation_patch"] = {rid: {"attributes": {"branch": ["2."], "scope": {"branch": prefix}}}}
    actual = assemble_response(response["request"], trusted, relations=RELATIONS, verified=VERIFIED)
    assert bool(actual["discovery"]) is admitted
    assert wire(response, trusted) == ([] if admitted else ["graph_scope"])


@pytest.mark.parametrize("case", FEEDS, ids=lambda case: case["feed"])
def test_feed_replay_after_last_check_and_when_missing(case):
    feed = case["feed"]
    request = {"query": "확인 대상", "date": DAY, "filters": {}, "mode": "lexical_only",
               "build": "fixture", "session": "pytest", "generation": 1}
    criterion_feeds = ranking_spec()["filters"]["criterion_feeds"]
    if feed != "mfds":
        request["filters"]["series"] = [feed]
    for input_case, expected in zip(case["input_fixture"], case["expected"], strict=True):
        others = {name: [DAY] for name in criterion_feeds} if feed == "mfds" else {}
        feeds = response_feed_coverage({}, input_case["collection"], {**others, **input_case["observations"]})
        trusted = {"feeds": feeds, "requested_feeds": [feed]}
        response = assemble_response(request, trusted)
        assert response["state"] == expected["destination"]
        assert response["reason"] == expected["coverage"]
        assert response["uncovered_feeds"] == [feed]
        assert response["answers"] == expected["records"]
        assert render_response_details(response, {"inventory": []}) == "해당일 확인 불가"
        forged = {key: value for key, value in response.items() if key != "reason"}
        forged.update(state="no_match", uncovered_feeds=[])
        assert wire(forged, trusted) == expected["rejected"]


def test_response_without_any_registered_feed_cannot_claim_no_match():
    expected, _ = golden("covered_without_matches")
    request = {**expected["request"], "filters": {}}
    response = assemble_response(request, {})
    assert response["state"] == "uncovered"
    assert response["reason"] == {"code": "feed_missing", "checked_through": None}
    assert "mohw_drug" in response["uncovered_feeds"]
    assert wire({**expected, "request": request}, {}) == ["feed_unknown"]


def _ledger_fixture():
    common = {"item_id": "mohw_benefit:fixture", "series": "mohw_benefit", "title": "확인 대상",
              "source": {"sequence": "2100000287566", "attachment_ordinal": 1, "attachment_sha256": "a" * 64,
                         "item": "다277 조영술"}}
    original = {**common, "revision_id": "a" * 16, "valid_from": "20210101", "valid_to": "20261112",
                "status": "in_force"}
    deletion = {**common, "revision_id": "b" * 16, "valid_from": "20261112", "valid_to": None,
                "status": "deleted"}
    return original, deletion


def test_cli_json_and_renderer_show_deleted_assignment(tmp_path):
    data = tmp_path / "data"
    (data / "items").mkdir(parents=True)
    (data / "items" / "mohw_benefit.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in _ledger_fixture()))
    feed = {"first_covered": "20210101", "verified_through": DAY, "historical": "verified", "holes": []}
    (data / "collection.json").write_text(json.dumps({"feeds": {"mohw_benefit": feed}}))
    command = [sys.executable, "-m", "drug_criteria.cli.search", "--response", "--response-details",
               "--response-data", str(data), "--site", str(tmp_path), "--response-series", "mohw_benefit",
               "--date", DAY, "다277"]
    completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=True)
    response = json.loads(completed.stdout)
    Draft202012Validator(RESPONSE_SCHEMA).validate(response)
    row, = response["answers"]
    assert (row["tier"], row["state"], row["proof"]["matched_on"]["code"]) == ("code", "종료", "다277")
    assert "다277" in completed.stderr and "종료일 2026-11-12" in completed.stderr
    assert "이전 판 시행일 2021-01-01" in completed.stderr
    assert "valid_from" not in row and "valid_to" not in row


def test_meccol_own_permit_precedes_alternatives_with_observation_day():
    fixture = json.loads((ROOT / "tests" / "fixtures" / "permit_links" / "meccol.json").read_bytes())
    row = fixture["row"]
    code = row["mdsCd"]
    products = {code: {"name": row["itmNm"], "insurance_code": code, "ingredient_code": row["gnlNmCd"],
                       "source_fields": row}}
    evidence, _ = _read_details(ROOT / "data" / DETAIL_PINS)
    crosswalk = ProductCrosswalk(products, {"199500497": evidence["199500497"]},
                                 {"catalogue_on": DAY}, json.loads(CONTRACT.read_bytes()))
    permits = [("199500498", "", "alternative"), ("199500497", "", "own")]
    rows = response_permits("멕쿨", permits, products, crosswalk)
    assert rows == [("199500497", "20261217", "own"), ("199500498", None, "alternative")]


def test_ranked_lexical_candidate_is_not_promoted_to_phrase_answer():
    original, _ = _ledger_fixture()
    original = {**original, "title": "간장 대상 치료", "valid_to": None}
    work = original["item_id"]
    request = {"query": "간장 치료", "date": DAY, "filters": {"series": ["mohw_benefit"]}, "mode": "lexical_only",
               "build": "fixture", "session": "pytest", "generation": 1}
    feeds = response_feed_coverage({}, {}, {"mohw_benefit": [DAY]})
    trusted = criterion_evidence(request, [original], feeds, lexical_rank=[work])
    actual = assemble_response(request, trusted)
    assert actual["answers"] == []
    assert [(row["criterion"]["item_id"], row["source"]) for row in actual["discovery"]] == [(work, "lexical")]
    trusted["lexical_rank"] = ()
    assert assemble_response(request, trusted)["state"] == "no_match"


def _request(*, series=None, query="확인 대상", day=DAY):
    return {"query": query, "date": day, "filters": {} if series is None else {"series": series},
            "mode": "lexical_only", "build": "fixture", "session": "pytest", "generation": 1}


def _window(first="20210101", end=DAY, **fields):
    return {"first_covered": first, "verified_through": end, "historical": "verified", "holes": [], **fields}


@pytest.mark.parametrize("series", [None, []])
def test_partial_feed_coverage_cannot_prove_definitive_absence(series):
    names = ranking_spec()["filters"]["criterion_feeds"]
    request = _request(series=series)
    partial = {"feeds": {"mohw_drug": _window()}}
    result = assemble_response(request, partial)
    assert result["reason"] == {"code": "feed_missing", "checked_through": None}
    assert result["uncovered_feeds"] == sorted(set(names) - {"mohw_drug"})
    full = {"feeds": {name: _window() for name in names}}
    assert assemble_response(request, full)["state"] == "no_match"


@pytest.mark.parametrize("empty_file", [False, True])
def test_collection_marker_cannot_cover_empty_or_missing_ledger(tmp_path, empty_file):
    (tmp_path / "items").mkdir()
    if empty_file:
        (tmp_path / "items" / "mohw_drug.jsonl").write_text("\n")
    (tmp_path / "collection.json").write_text(json.dumps({
        "last_success_date": DAY, "feeds": {"mohw_drug": _window()}}))
    rows, feeds = read_response_inputs(tmp_path, {})
    assert rows == []
    assert feeds["mohw_drug"]["verified_through"] == DAY
    response = assemble_response(_request(series=["mohw_drug"]), {"feeds": feeds})
    assert response["reason"] == {"code": "feed_missing", "checked_through": None}


def test_member_proof_cannot_cover_benefit_or_oncology_feed(tmp_path):
    items = tmp_path / "items"
    items.mkdir()
    for feed in ("mohw_benefit", "hira_onc"):
        row = {**_ledger_fixture()[0], "series": feed}
        row["source"] = {**row["source"], "baseline_as_of": DAY}
        (items / f"{feed}.jsonl").write_text(json.dumps(row))
    (items / "mohw_benefit.audit.json").write_text(json.dumps({"notices": [{"effective": DAY}]}))
    (items / "hira_onc.reconciliation.jsonl").write_text(json.dumps({"valid_from": DAY, "published_unapplied": 1}))
    coverage = {"as_of": DAY, "benefit_members": [{"proof": [{"checked_through": DAY}]}]}
    rows, feeds = read_response_inputs(tmp_path, coverage)
    assert len(rows) == 2 and feeds == {}


def test_valid_window_survives_absent_observations_and_invalid_window_stops_fallback():
    options = {"feeds": {"mohw_drug": _window()}}
    assert response_feed_coverage({}, options, {})["mohw_drug"]["verified_through"] == DAY
    options["feeds"]["mohw_drug"]["first_covered"] = "20260230"
    assert response_feed_coverage({}, options, {"mohw_drug": [DAY]}) == {}


def test_legacy_observations_never_bridge_dates_or_go_past_site_date():
    observed = {"mohw_drug": ["20261210"], "mohw_benefit": ["20261210", "20261220"]}
    feeds = response_feed_coverage({"as_of": "20261215"}, {"last_success_date": DAY}, observed)
    assert feeds["mohw_drug"]["verified_through"] == "20261210"
    response = assemble_response(_request(series=["mohw_benefit"]), {"feeds": feeds})
    assert response["reason"]["code"] == "outside_window"


def test_real_reviewed_hira_snapshot_reaches_response():
    from drug_criteria.cli.search import read_reviewed_hira

    snapshot = read_reviewed_hira(ROOT / "data")
    rows, feeds = read_response_inputs(ROOT / "data", {}, reviewed_hira=snapshot)
    row = next(row for row in rows if row["series"] == "hira_drug" and not row["valid_to"])
    day = snapshot[1]["as_of"]
    assert feeds["hira_drug"]["observed_days"] == [day]
    request = _request(series=["hira_drug"], query=row["title"], day=day)
    response = assemble_response(request, criterion_evidence(request, rows, feeds))
    assert response["answers"][0]["criterion"]["series"] == "hira_drug"
    assert response["answers"][0]["state"] == "시행 중"


def test_rejected_hira_snapshot_marks_feed_missing(tmp_path):
    from drug_criteria.storage.hira_snapshot import MANIFEST, SNAPSHOT, digest, read_snapshot

    rows, manifest = read_snapshot(ROOT / "data", required=True)
    rows[0]["title"] += " 변조"
    manifest["records_sha256"] = digest(rows)
    (tmp_path / SNAPSHOT).write_text(json.dumps(rows, ensure_ascii=False))
    (tmp_path / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False))
    command = [sys.executable, "-m", "drug_criteria.cli.search", "--response", "--response-data", str(tmp_path),
               "--site", str(tmp_path), "--response-series", "hira_drug", "--date", DAY, "변조"]
    run = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True)
    assert "경고:" in run.stderr
    response = json.loads(run.stdout)
    assert response["uncovered_feeds"] == ["hira_drug"]
    assert response["reason"] == {"code": "feed_missing", "checked_through": None}


@pytest.mark.parametrize(("phrase", "comparator"), [
    ("8개이상인 경우", "≥"), ("8개이상이면", "≥"), ("8개 이상이고", "≥"),
    ("8개 미만인", "<"), ("8개 초과하는", ">"), ("8개를 초과하는", ">"),
    ("8개이하인", "≤"), ("최소 8개", "≥"), ("8개 이내", "≤"),
])
def test_comparator_keeps_all_inflections(phrase, comparator):
    value = {"count": "8", "unit": "개"}
    assert fact_in_span("quantity_limit", {**value, "comparator": comparator}, phrase)
    assert not fact_in_span("quantity_limit", value, phrase)


@pytest.mark.parametrize("phrase", ["8개 ≠", "최소 8개 미만"])
def test_conflicting_or_unknown_comparator_cannot_prove_bare_amount(phrase):
    assert list(quantity_phrases(phrase)) == [(phrase, None)]
    assert not fact_in_span("quantity_limit", {"count": "8", "unit": "개"}, phrase)


def test_mohw_comparator_corpus_never_proves_a_bare_value():
    corpus = json.loads((FIXTURES / "ledger_comparators.json").read_bytes())
    observed = Counter()
    comparators = {"이상": "≥", "미만": "<", "초과": ">", "이하": "≤"}
    for phrase, count, unit, marker, frequency in corpus["cases"]:
        observed[marker] += frequency
        hits = [value for _, value in quantity_phrases(phrase)
                if value and (value["count"], value["unit"]) == (count, unit)]
        assert all(value.get("comparator") == comparators[marker] for value in hits), phrase
    assert observed == corpus["counts"] == {"이상": 423, "미만": 161, "초과": 142, "이하": 59}


def test_comparator_on_numeric_and_tokenless_facts():
    for fact, value, phrase in (
        ("ceiling", {"amount": "1000", "unit": "원"}, "1,000원 미만인 경우"),
        ("patient_share", {"percent": "80"}, "80% 미만이면"),
    ):
        assert fact_in_span(fact, {**value, "comparator": "<"}, phrase)
        assert not fact_in_span(fact, value, phrase)
    assert not fact_in_span("unresolved_reference", {"cited_text": "진정내시경", "comparator": "≥"}, "진정내시경")


def test_invalid_grouping_never_proves_the_tail():
    for phrase in ("7480,380원/환자", "1234,380원/환자"):
        assert not fact_in_span("quantity_limit", {"count": "380", "unit": "원", "per": "환자"}, phrase)


def test_missing_feed_reason_cannot_be_replaced_with_another_window():
    request = _request(series=["mohw_drug", "mohw_benefit"])
    trusted = {"feeds": {"mohw_drug": _window(end="20261215")}}
    response = assemble_response(request, trusted)
    response["reason"] = {"code": "outside_window", "feeds": [
        {"feed": "mohw_drug", "window": {"from": "20210101", "until": "20261215"}},
        {"feed": "mohw_benefit", "window": {"from": "20210101", "until": "20261215"}},
    ]}
    assert wire(response, trusted) == ["feed_unknown"]


def test_answered_response_keeps_missing_feed_and_downgrades_deleted_edition():
    original, deletion = _ledger_fixture()
    request = _request(series=["mohw_benefit"], query="다277")
    trusted = criterion_evidence(request, [original, deletion], {"mohw_benefit": None})
    result = assemble_response(request, trusted)
    assert result["answers"][0]["state"] == "해당일 확인 불가"
    assert result["uncovered_feeds"] == ["mohw_benefit"]
    result["uncovered_feeds"] = []
    assert wire(result, trusted) == ["uncovered_feeds"]


def test_missing_feed_cannot_use_an_ended_interval_as_proof():
    expected, trusted = golden("child_code_navigation")
    trusted["feeds"] = {}
    trusted["inventory"][0]["ledger"]["valid_to"] = "20200102"
    result = assemble_response(expected["request"], trusted)
    assert result["answers"][0]["state"] == "해당일 확인 불가"


def test_assembled_outside_response_reports_the_actual_hole():
    hole = {"from": "20261210", "until": DAY, "evidence": "fixture"}
    trusted = {"feeds": {"mohw_drug": _window(holes=[hole])}}
    result = assemble_response(_request(series=["mohw_drug"]), trusted)
    assert result["reason"]["feeds"][0]["hole"] == {"from": "20261210", "until": DAY}


def test_relation_target_title_needs_a_grant():
    response, trusted = golden("dated_relation_proof")
    title, answer = response["answers"]
    proof = answer["proof"]
    matched = proof["matched_on"]
    args = response["request"], RELATIONS[matched["relation"]], matched, *(
        proof[key] for key in ("series", "item_id", "revision_id"))
    check_relation_answer(Context(trusted, RELATIONS, VERIFIED), *args)
    trusted["grants"] = [grant for grant in trusted["grants"] if grant["edition"] != title["revision_id"]]
    with pytest.raises(Fail, match="relation_target"):
        check_relation_answer(Context(trusted, RELATIONS, VERIFIED), *args)


def test_an_unrecognized_publisher_has_no_relation_source_role():
    with pytest.raises(Fail, match="relation_publication"):
        relation_source("알 수 없는 발행기관")


def test_code_and_period_rules_are_loaded_from_contracts():
    package = ROOT / "drug_criteria" / "contracts"
    literals = {}
    for module in ("code_tokens", "quantity_terms"):
        tree = ast.parse((package / (module + ".py")).read_text())
        literals[module] = [node.value for node in ast.walk(tree)
                            if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    for token in ("에도", "bt[0-9]", "o[0-9]", "-(?=", "\\1\\2", "주"):
        assert not any(token.casefold() in literal.casefold() for literal in literals["code_tokens"])
    for token in ("주", "연", "년", "(?<![0-9],)"):
        assert not any(token in literal for literal in literals["quantity_terms"])
    assert query_has_code("찬11나", "찬11-나")


def test_comparator_words_are_not_unit_particles():
    from drug_criteria.contracts import quantity_terms

    for marker in quantity_terms._COMPARATORS:
        assert not re.fullmatch(quantity_terms._PARTICLE, marker)


@pytest.mark.parametrize(("query", "flags", "cancer", "matched"), [
    ("확인 대상", ["--cancer", "소세포폐암"], "소세포폐암", True),
    ("확인 대상", ["--cancer", "유방암"], "유방암", False),
    ("확인 대상 소세포폐암 1차", ["--cancer", "유방암"], "소세포폐암", True),
])
def test_cli_filters_echo_and_apply_oncology_facets(tmp_path, query, flags, cancer, matched):
    data = tmp_path / "data"
    (data / "items").mkdir(parents=True)
    row, _ = _ledger_fixture()
    row.update(series="hira_onc", valid_to=None,
               path=["Ⅰ. 항암요법", "주요 암종별 항암요법", "1. 소세포폐암", "투여단계: 1차"])
    row["source"]["locator"] = {"artifact": "fixture"}
    (data / "items" / "hira_onc.jsonl").write_text(json.dumps(row, ensure_ascii=False))
    (data / "collection.json").write_text(json.dumps({"feeds": {"hira_onc": _window()}}))
    command = [sys.executable, "-m", "drug_criteria.cli.search", "--response", "--response-data", str(data),
               "--site", str(tmp_path), "--response-series", "hira_onc", "--date", DAY, *flags, query]
    run = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=True)
    response = json.loads(run.stdout)
    assert response["request"]["filters"]["cancer"] == cancer
    if "1차" in query:
        assert response["request"]["filters"]["line"] == "1차"
    assert bool(response["answers"]) is matched


def test_relation_loader_checks_own_inputs_and_cannot_mutate_caller(tmp_path, monkeypatch):
    from drug_criteria.cli import search as cli
    from drug_criteria.l1 import drug_evidence
    from drug_criteria.verify import relation_publication as publication

    data = tmp_path / "separate-data"
    folder, policy = data / "relations", data / "coverage"
    folder.mkdir(parents=True)
    policy.mkdir()
    (policy / "ledger_successions.json").write_text('{"sentinel": true}')
    (policy / "relation_failures.json").write_text('{"ids": []}')
    raw = [{"id": "reviewed"}]
    (folder / "relations.jsonl").write_text(json.dumps(raw[0]))
    digest = publication.canonical_digest(raw)
    (folder / publication.MANIFEST).write_text(json.dumps({"relations_sha256": digest}))
    monkeypatch.setattr(cli, "DATA", tmp_path / "default-data-must-not-be-read")

    def drug_rows(root, claims):
        assert root == data and claims == {"sentinel": True}
        return [{"series": "mohw_drug", "item_id": "verified"}]

    def load(root, inputs, pinned):
        assert root == folder and pinned == set()
        assert inputs["pinned_failures"] == sha((policy / "relation_failures.json").read_text())
        return [{"id": "reviewed", "status": "confirmed"}], {}

    monkeypatch.setattr(drug_evidence, "publication_drug_rows", drug_rows)
    monkeypatch.setattr(publication, "load_publication", load)
    rows = [{"series": "mohw_drug", "item_id": "before"}]
    relations, verified, result_rows = cli.response_relations(data, rows)
    assert verified == {"reviewed"} and list(relations) == ["reviewed"]
    assert result_rows[0]["item_id"] == "verified" and rows[0]["item_id"] == "before"
    (folder / "relations.jsonl").write_text('{"id": "tampered"}')
    with pytest.raises(ValueError, match="매니페스트"):
        cli.response_relations(data, rows)


def test_missing_validator_exits_with_one_korean_diagnostic():
    program = """
import sys
from importlib.abc import MetaPathFinder

class WithheldValidator(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "jsonschema":
            raise ModuleNotFoundError("simulated absent dependency", name=fullname)

sys.meta_path.insert(0, WithheldValidator())
from drug_criteria.cli.search import main
sys.argv = ["search.py", "--response", "확인 대상"]
main()
"""
    run = subprocess.run([sys.executable, "-c", program], cwd=ROOT, text=True, capture_output=True)
    assert run.returncode == 2 and run.stdout == ""
    assert run.stderr.splitlines() == ["오류: 진료일 응답에 필요한 jsonschema 패키지가 설치되어 있지 않습니다."]


def test_permit_without_observation_prints_unknown_date():
    request = _request(series=["mohw_drug"])
    response = assemble_response(request, {})
    rendered = render_response_details(response, {"inventory": []}, [("199500497", None, "주소")])
    assert "199500497 · 확인일 알 수 없음" in rendered
