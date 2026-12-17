import json
from copy import deepcopy
from pathlib import Path
import subprocess
import sys

import pytest
from jsonschema import Draft202012Validator

from drug_criteria.cli.search import render_response_details, response_permits
from drug_criteria.contracts.code_tokens import code_tokens, query_has_code
from drug_criteria.contracts.ontology_checks import (
    RESPONSE_SCHEMA, build, check_response_contract, fact_in_span, run_example, sha,
)
from drug_criteria.contracts.quantity_terms import quantity_phrases
from drug_criteria.contracts.source_authorization import content_hash
from drug_criteria.search.permit_crosswalk import ProductCrosswalk
from drug_criteria.search.response import assemble_response, criterion_evidence
from drug_criteria.storage.product_identity import CONTRACT, DETAIL_PINS, _read_details
from drug_criteria.storage.search_records import response_feed_coverage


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
    for input_case, expected in zip(case["input_fixture"], case["expected"], strict=True):
        feeds = response_feed_coverage({}, input_case["collection"], input_case["observations"])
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
    request = {"query": "간장 치료", "date": DAY, "filters": {}, "mode": "lexical_only",
               "build": "fixture", "session": "pytest", "generation": 1}
    feeds = response_feed_coverage({}, {}, {"mohw_benefit": [DAY]})
    trusted = criterion_evidence(request, [original], feeds, lexical_rank=[work])
    actual = assemble_response(request, trusted)
    assert actual["answers"] == []
    assert [(row["criterion"]["item_id"], row["source"]) for row in actual["discovery"]] == [(work, "lexical")]
    trusted["lexical_rank"] = ()
    assert assemble_response(request, trusted)["state"] == "no_match"
