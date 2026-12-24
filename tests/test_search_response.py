import ast
import json
import os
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
from drug_criteria.contracts.collection import FEED_SOURCES
from drug_criteria.contracts.ontology_checks import (
    Context, Fail, RESPONSE_SCHEMA, build, check_relation_answer, check_response_contract, fact_in_span,
    ranking_spec, relation_source, run_example, sha,
)
from drug_criteria.contracts.quantity_terms import quantity_phrases
from drug_criteria.contracts.source_authorization import content_hash
from drug_criteria.search.permit_crosswalk import ProductCrosswalk
from drug_criteria.search.response import assemble_response, criterion_evidence
from drug_criteria.storage.product_identity import CONTRACT, DETAIL_PINS, _read_details
from drug_criteria.storage.search_records import (
    RESPONSE_CRITERION_FEEDS, feed_coverage_gaps, read_response_inputs, response_feed_coverage, response_feed_windows,
)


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
        value = case["value"]
        if case.get("unclassified"):
            assert not any(parts for _, parts in quantity_phrases(phrase)
                           if parts and parts["count"] == value["count"] and parts["unit"] == value["unit"]), phrase
        else:
            assert fact_in_span("quantity_limit", value, phrase), phrase
        if value.get("comparator"):
            assert not fact_in_span("quantity_limit", {k: v for k, v in value.items() if k != "comparator"}, phrase)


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
        collection, others = input_case["collection"], {}
        if feed == "mfds":
            collection = {"last_success_date": DAY, "feeds": {name: _window(name) for name in FEED_SOURCES}}
            others = {"hira_drug": [DAY]}
        feeds = response_feed_coverage({}, collection, {**others, **input_case["observations"]})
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
    (data / "collection.json").write_text(json.dumps(_registry_feed(data, "mohw_benefit")))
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
    contract = json.loads(CONTRACT.read_bytes())
    permits = [("199500498", "", "alternative"), ("199500497", "", "own")]
    proven = {**evidence["199500497"], "chart": "무색 투명한 앰플에 든 무색-담황색의 등명한 주사제"}
    crosswalk = ProductCrosswalk(products, {"199500497": proven}, {"catalogue_on": DAY}, contract)
    assert response_permits("멕쿨", permits, products, crosswalk) == [
        ("199500497", "20261217", "own"), ("199500498", None, "alternative")]


def test_meccol_permit_without_a_finished_form_in_its_chart_is_not_promoted():
    fixture = json.loads((ROOT / "tests" / "fixtures" / "permit_links" / "meccol.json").read_bytes())
    row = fixture["row"]
    code = row["mdsCd"]
    products = {code: {"name": row["itmNm"], "insurance_code": code, "ingredient_code": row["gnlNmCd"],
                       "source_fields": row}}
    evidence, _ = _read_details(ROOT / "data" / DETAIL_PINS)
    crosswalk = ProductCrosswalk(products, {"199500497": evidence["199500497"]},
                                 {"catalogue_on": DAY}, json.loads(CONTRACT.read_bytes()))
    permits = [("199500498", "", "alternative"), ("199500497", "", "own")]
    assert response_permits("멕쿨", permits, products, crosswalk) == [
        ("199500498", None, "alternative"), ("199500497", None, "own")]


def test_ranked_lexical_candidate_is_not_promoted_to_phrase_answer():
    original, _ = _ledger_fixture()
    original = {**original, "title": "간장 대상 치료", "valid_to": None}
    work = original["item_id"]
    request = {"query": "간장 치료", "date": DAY, "filters": {"series": ["mohw_benefit"]}, "mode": "lexical_only",
               "build": "fixture", "session": "pytest", "generation": 1}
    collection = {"last_success_date": DAY, "feeds": {"mohw_benefit": _window("mohw_benefit")}}
    feeds = response_feed_coverage({}, collection, {"mohw_benefit": [DAY]})
    trusted = criterion_evidence(request, [original], feeds, lexical_rank=[work])
    actual = assemble_response(request, trusted)
    assert actual["answers"] == []
    assert [(row["criterion"]["item_id"], row["source"]) for row in actual["discovery"]] == [(work, "lexical")]
    trusted["lexical_rank"] = ()
    assert assemble_response(request, trusted)["state"] == "no_match"


def _request(*, series=None, query="확인 대상", day=DAY):
    return {"query": query, "date": day, "filters": {} if series is None else {"series": series},
            "mode": "lexical_only", "build": "fixture", "session": "pytest", "generation": 1}


def _window(feed, first="20210101", end=DAY, **fields):
    return {"feed": feed, "first_covered": first, "verified_through": end, "historical": "verified", "holes": [], **fields}


def _registry_feed(data, feed, first="20210101", end=DAY):
    from drug_criteria.contracts.collection import FEED_HISTORY_FILES

    name, raw = FEED_HISTORY_FILES[feed]
    data.mkdir(parents=True, exist_ok=True)
    (data / name).write_text(json.dumps([{"시행일자": first, "행정규칙일련번호": feed}]))
    (data / raw / first).mkdir(parents=True)
    (data / raw / first / "meta.json").write_text(json.dumps({"complete": True, "version": {"행정규칙일련번호": feed}}))
    return {"source_dates": {"law": "", "benefit": "", "mfds": "", "hira": "", "hira_products": "",
                             FEED_SOURCES[feed]: end}}


@pytest.mark.parametrize("series", [None, []])
def test_partial_feed_coverage_cannot_prove_definitive_absence(series):
    names = ranking_spec()["filters"]["criterion_feeds"]
    request = _request(series=series)
    partial = {"feeds": {"mohw_drug": _window("mohw_drug")}}
    result = assemble_response(request, partial)
    assert result["reason"] == {"code": "feed_missing", "checked_through": None}
    assert result["uncovered_feeds"] == sorted(set(names) - {"mohw_drug"})
    full = {"feeds": {name: _window(name) for name in names}}
    assert assemble_response(request, full)["state"] == "no_match"


@pytest.mark.parametrize("empty_file", [False, True])
def test_collection_marker_cannot_cover_empty_or_missing_ledger(tmp_path, empty_file):
    (tmp_path / "items").mkdir()
    if empty_file:
        (tmp_path / "items" / "mohw_drug.jsonl").write_text("\n")
    (tmp_path / "collection.json").write_text(json.dumps(_registry_feed(tmp_path, "mohw_drug")))
    rows, feeds = read_response_inputs(tmp_path, {})
    assert rows == []
    assert feeds["mohw_drug"]["verified_through"] == DAY
    response = assemble_response(_request(series=["mohw_drug"]), {"feeds": feeds})
    assert response["reason"] == {"code": "feed_missing", "checked_through": DAY}


@pytest.mark.parametrize("mapping", ["series", "inventory"])
@pytest.mark.parametrize("series", [None, ["hira_onc"]])
def test_required_canonical_feeds_cannot_be_substituted(series, mapping):
    names = ranking_spec()["filters"]["criterion_feeds"]
    request = _request(series=series)
    trusted = {"feeds": {name: _window(name) for name in names if name != "hira_onc"}}
    if mapping == "series":
        trusted["series_feeds"] = {"hira_onc": ["mohw_drug", "added_feed"]}
    else:
        trusted["inventory"] = [{"series": "hira_onc", "item_id": "fixture",
                                 "revision_id": "a" * 16, "feeds": ["mohw_drug", "added_feed"]}]
    response = assemble_response(request, trusted)
    assert response["uncovered_feeds"] == ["added_feed", "hira_onc"]
    assert response["reason"]["code"] == "feed_missing"
    trusted["feeds"].update({"hira_onc": _window("hira_onc"), "added_feed": _window("added_feed")})
    assert assemble_response(request, trusted)["state"] == "no_match"


@pytest.mark.parametrize("valid_row_present", [False, True])
def test_misfiled_rows_cannot_extend_another_feeds_coverage(tmp_path, valid_row_present):
    items = tmp_path / "items"
    items.mkdir()
    row, _ = _ledger_fixture()
    rows = [row, {**row, "series": "mohw_drug"}] if valid_row_present else [row]
    (items / "mohw_drug.jsonl").write_text("\n".join(json.dumps(entry) for entry in rows))
    (tmp_path / "collection.json").write_text(json.dumps({"last_success_date": DAY}))
    rows, feeds = read_response_inputs(tmp_path, {})
    assert rows == [] and "mohw_drug" not in feeds
    request = _request(series=["mohw_drug"])
    assert assemble_response(request, {"feeds": feeds})["reason"] == {"code": "feed_missing", "checked_through": None}


@pytest.mark.parametrize("hole", [
    {"from": "20261220", "until": "20261210"}, {"from": "2026-12-10", "until": "2026-12-20"},
    {"from": "20261210"}, {"from": "20201231", "until": "20261210"},
])
def test_malformed_explicit_hole_cannot_prove_no_match(hole):
    names = ranking_spec()["filters"]["criterion_feeds"]
    windows = {name: _window(name, end="20261231") for name in names}
    windows["mohw_benefit"]["holes"] = [hole]
    feeds = response_feed_coverage({}, {"last_success_date": "20261231", "feeds": windows}, {"hira_drug": [DAY]})
    result = assemble_response(_request(), {"feeds": feeds})
    assert result["reason"] == {"code": "feed_missing", "checked_through": None}
    assert result["uncovered_feeds"] == ["mohw_benefit"]


def test_retained_window_survives_missing_ledger_and_is_checked(tmp_path):
    (tmp_path / "collection.json").write_text(json.dumps(_registry_feed(tmp_path, "mohw_drug", end="20261215")))
    _, feeds = read_response_inputs(tmp_path, {})
    trusted = {"feeds": feeds}
    response = assemble_response(_request(series=["mohw_drug"]), trusted)
    assert response["state"] == "uncovered"
    assert response["reason"] == {"code": "feed_missing", "checked_through": "20261215"}
    response["reason"]["checked_through"] = DAY
    assert wire(response, trusted) == ["feed_unknown"]


@pytest.mark.parametrize("fields", [
    {"feed": "hira_onc"},
    {"feed": None},
    {"first_covered": "20261217"},
    {"historical": "unknown", "observed_days": ["20261217"]},
], ids=["mislabeled", "missing_label", "reversed_bounds", "observation_outside_window"])
def test_invalid_direct_feed_window_cannot_prove_absence(fields):
    feed = "mohw_drug"
    request = _request(series=[feed])
    valid = _window(feed)
    definitive = assemble_response(request, {"feeds": {feed: valid}})
    trusted = {"feeds": {feed: {**valid, **fields}}}
    response = assemble_response(request, trusted)
    assert response["state"] == "uncovered"
    assert response["uncovered_feeds"] == [feed]
    assert response["reason"] == {"code": "feed_missing", "checked_through": None}
    assert wire(response, trusted) == []
    assert wire(definitive, trusted) == ["feed_unknown"]


@pytest.mark.parametrize("fields", [
    {"holes": [{"from": "20261215", "until": "20261214"}]},
    {"historical": "unknown"},
], ids=["reversed_hole", "unknown_without_observations"])
def test_invalid_retained_feed_window_cannot_supply_a_horizon(fields):
    feed = "mohw_drug"
    request = _request(series=[feed])
    valid = _window(feed, end="20261215", ledger_missing=True)
    with_horizon = assemble_response(request, {"feeds": {feed: valid}})
    trusted = {"feeds": {feed: {**valid, **fields}}}
    response = assemble_response(request, trusted)
    assert response["state"] == "uncovered"
    assert response["uncovered_feeds"] == [feed]
    assert response["reason"] == {"code": "feed_missing", "checked_through": None}
    assert wire(response, trusted) == []
    assert wire(with_horizon, trusted) == ["feed_unknown"]


CONTRADICTION_DAY = "20261216"


@pytest.mark.parametrize("last_success", ["20261214", None])
def test_window_past_its_own_last_success_cannot_prove_absence(last_success):
    feed = "mohw_drug"
    request = _request(series=[feed], day=CONTRADICTION_DAY)
    valid = _window(feed, end="20261217", last_success="20261217")
    definitive = assemble_response(request, {"feeds": {feed: valid}})
    assert definitive["state"] == "no_match"
    trusted = {"feeds": {feed: {**valid, "last_success": last_success}}}
    response = assemble_response(request, trusted)
    assert response["state"] == "uncovered"
    assert response["reason"] == {"code": "feed_missing", "checked_through": None}
    assert wire(response, trusted) == []
    assert wire(definitive, trusted) == ["feed_unknown"]


@pytest.mark.parametrize(("marker", "kept"), [("20261214", False), ("20261217", True)])
def test_window_past_the_collection_marker_of_its_root_is_dropped(tmp_path, marker, kept):
    feed = "mohw_drug"
    window = _window(feed, end="20261217", last_success="20261217")
    collection = {"last_success_date": marker, "feeds": {feed: window}}
    feeds = response_feed_coverage({}, collection, {feed: [], "mohw_benefit": []})
    assert (feed in feeds) is kept
    from drug_criteria.storage.collection import feed_window

    dates = _registry_feed(tmp_path, feed, end=marker)
    cached = feed_window(tmp_path, feed, "20261217", None)
    (tmp_path / "collection.json").write_text(json.dumps({**dates, "feeds": {feed: cached}}))
    assert (feed in response_feed_windows(tmp_path, {}, {feed})) is kept
    response = assemble_response(_request(series=[feed], day=CONTRADICTION_DAY), {"feeds": feeds})
    assert response["state"] == ("no_match" if kept else "uncovered")


@pytest.mark.parametrize(("fields", "checked"), [
    ({"historical": "unknown", "observed_days": ["20261214"],
      "holes": [{"from": "20261214", "until": "20261214"}]}, None),
    ({"historical": "unknown", "observed_days": ["20261214"]}, "20261214"),
    ({"historical": "unknown", "observed_days": ["20261214", "20261216"],
      "holes": [{"from": "20261216", "until": "20261217"}]}, "20261214"),
    ({"holes": [{"from": "20261215", "until": "20261217"}]}, "20261214"),
    ({"first_covered": "20261215", "holes": [{"from": "20261215", "until": "20261217"}]}, None),
], ids=["point_in_hole", "point", "later_point_in_hole", "verified_tail_hole", "verified_all_hole"])
def test_retained_window_reports_only_its_last_covered_day(fields, checked):
    feed = "mohw_drug"
    window = {**_window(feed, first="20261214", end="20261217", ledger_missing=True), **fields}
    trusted = {"feeds": {feed: window}}
    response = assemble_response(_request(series=[feed]), trusted)
    assert response["reason"] == {"code": "feed_missing", "checked_through": checked}
    assert wire(response, trusted) == []
    if checked is None:
        response["reason"]["checked_through"] = "20261217"
        assert wire(response, trusted) == ["feed_unknown"]


def test_one_retained_feed_without_a_covered_day_hides_the_other_horizons():
    point = {**_window("mohw_drug", first="20261214", end="20261217", ledger_missing=True), "historical": "unknown",
             "observed_days": ["20261214"], "holes": [{"from": "20261214", "until": "20261214"}]}
    other = _window("mohw_benefit", end="20261215", ledger_missing=True)
    trusted = {"feeds": {"mohw_drug": point, "mohw_benefit": other}}
    response = assemble_response(_request(series=["mohw_drug", "mohw_benefit"]), trusted)
    assert response["reason"] == {"code": "feed_missing", "checked_through": None}
    assert wire(response, trusted) == []
    response["reason"]["checked_through"] = "20261215"
    assert wire(response, trusted) == ["feed_unknown"]
    del trusted["feeds"]["mohw_drug"]
    assert assemble_response(_request(series=["mohw_benefit"]), trusted)["reason"]["checked_through"] == "20261215"


def test_hira_drug_window_ends_at_the_reviewed_snapshot():
    window = _window("hira_drug", end="20261219", last_success="20261219")
    collection = {"last_success_date": "20261219", "feeds": {"hira_drug": window}}
    assert response_feed_coverage({}, collection, {"hira_drug": ["20261203"]})["hira_drug"]["verified_through"] == "20261203"
    assert "hira_drug" not in response_feed_coverage({}, collection, {})
    point = response_feed_coverage({}, {"last_success_date": "20261219"}, {"hira_drug": ["20261203"]})["hira_drug"]
    assert (point["verified_through"], point["observed_days"]) == ("20261203", ["20261203"])
    snapshot = {**window, "verified_through": "20261203", "last_success": "20261203"}
    kept = response_feed_coverage({}, {"feeds": {"hira_drug": snapshot}}, {"hira_drug": ["20261203"]})
    assert kept["hira_drug"]["verified_through"] == "20261203"


def test_recorded_collection_names_each_feed_it_cannot_cover(tmp_path):
    from drug_criteria.storage.collection import SOURCES, record_collection

    for name, raw, day in (("versions.json", "raw", "20180101"), ("versions_benefit.json", "raw_benefit", "20150630")):
        (tmp_path / name).write_text(json.dumps([{"시행일자": day, "행정규칙일련번호": name}]))
        (tmp_path / raw / day).mkdir(parents=True)
        (tmp_path / raw / day / "meta.json").write_text(json.dumps({"complete": True, "version": {"행정규칙일련번호": name}}))
    (tmp_path / "collection.json").write_text(json.dumps({
        "last_success_date": "20261208", "source_dates": {**dict.fromkeys(SOURCES, "20261208"), "hira": ""}}))
    record_collection(tmp_path / "collection.json", "20261219", set(SOURCES) - {"hira"},
                      fallback_dates={"hira": "20261208"})
    present = {"mohw_drug", "mohw_benefit", "hira_drug", "hira_onc"}
    feeds = response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    assert {name: (feed["first_covered"], feed["verified_through"]) for name, feed in feeds.items()} == {
        "mohw_drug": ("20180101", "20261219"), "mohw_benefit": ("20150630", "20261219"),
        "hira_drug": ("20261203", "20261203")}
    assert feed_coverage_gaps(feeds, "20261219") == {
        "hira_drug": ("after_window", "20261203"), "hira_onc": ("no_window", None),
        "hira_guideline": ("no_window", None)}
    assert feed_coverage_gaps(feeds, "20171231")["mohw_drug"] == ("before_window", "20180101")
    record_collection(tmp_path / "collection.json", "20261220", set(SOURCES))
    feeds = response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    assert feed_coverage_gaps(feeds, "20261220") == {
        "hira_drug": ("after_window", "20261203"), "hira_guideline": ("ledger_missing", "20261220")}
    assert feed_coverage_gaps(feeds, "20261219")["hira_onc"] == ("before_window", "20261220")
    record_collection(tmp_path / "collection.json", "20261222", set(SOURCES))
    feeds = response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    assert feed_coverage_gaps(feeds, "20261221")["hira_onc"] == ("not_observed", "20261222")
    assert "mohw_drug" not in feed_coverage_gaps(feeds, "20261221")
    response = assemble_response(_request(series=["mohw_drug"], day="20261220"), {"feeds": feeds})
    assert response["state"] == "partial"
    assert response["reason"] == {"code": "unplaced_revisions", "count": None, "feeds": ["mohw_drug"]}
    (tmp_path / "items").mkdir()
    (tmp_path / "items" / "mohw_drug.unplaced.jsonl").write_text("")
    feeds = response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    assert feeds["mohw_drug"]["unplaced"] == 0
    response = assemble_response(_request(series=["mohw_drug"], day="20261220"), {"feeds": feeds})
    assert response["state"] == "no_match"
    (tmp_path / "items" / "mohw_drug.unplaced.jsonl").write_text('{"title": "a"}\n\n{"title": "b"}\n')
    feeds = response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    response = assemble_response(_request(series=["mohw_drug"], day="20261220"), {"feeds": feeds})
    assert response["reason"] == {"code": "unplaced_revisions", "count": 2, "feeds": ["mohw_drug"]}


def test_mislabeled_collection_window_blocks_observation_fallback(tmp_path):
    feed = "mohw_benefit"
    collection = {"feeds": {feed: _window("mohw_drug")}}
    (tmp_path / "collection.json").write_text(json.dumps(collection))
    _, feeds = read_response_inputs(tmp_path, {})
    assert feeds == response_feed_coverage({}, collection, {feed: [DAY]}) == {}
    response = assemble_response(_request(series=[feed]), {"feeds": feeds})
    assert response["state"] == "uncovered"
    assert response["uncovered_feeds"] == [feed]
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
    options = {"last_success_date": DAY, "feeds": {"mohw_drug": _window("mohw_drug")}}
    assert response_feed_coverage({}, options, {})["mohw_drug"]["verified_through"] == DAY
    options["feeds"]["mohw_drug"]["first_covered"] = "20260230"
    assert response_feed_coverage({}, options, {"mohw_drug": [DAY]}) == {}


def test_ledger_observations_never_open_a_registry_feed_window():
    observed = {"mohw_drug": ["20261210"], "mohw_benefit": ["20261210", "20261220"]}
    feeds = response_feed_coverage({"as_of": "20261215"}, {"last_success_date": DAY}, observed)
    assert not feeds.keys() & {"mohw_drug", "mohw_benefit"}
    response = assemble_response(_request(series=["mohw_benefit"]), {"feeds": feeds})
    assert response["reason"] == {"code": "feed_missing", "checked_through": None}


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
    ("8개이하인", "≤"), ("최소 8개", "≥"), ("8개 이내", "≤"), ("최대 8개까지", "≤"),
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
    trusted = {"feeds": {"mohw_drug": _window("mohw_drug", end="20261215")}}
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
    trusted = {"feeds": {"mohw_drug": _window("mohw_drug", holes=[hole])}}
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
    (data / "collection.json").write_text(json.dumps({"feeds": {"hira_onc": _window("hira_onc")}}))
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


@pytest.mark.parametrize("built_site", [False, True])
def test_missing_validator_exits_with_one_korean_diagnostic(built_site):
    program = """
import sys
from importlib.abc import MetaPathFinder

class WithheldValidator(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "jsonschema":
            raise ModuleNotFoundError("simulated absent dependency", name=fullname)

sys.meta_path.insert(0, WithheldValidator())
from drug_criteria.cli import search
# A built site is read through the same package; without one the reader returns nothing.
search.published_dated_inputs = lambda site: __import__("jsonschema") if BUILT_SITE else None
sys.argv = ["search.py", "--response", "확인 대상"]
search.main()
""".replace("BUILT_SITE", str(built_site))
    run = subprocess.run([sys.executable, "-c", program], cwd=ROOT, text=True, capture_output=True)
    assert run.returncode == 2 and run.stdout == ""
    assert run.stderr.splitlines() == ["오류: 진료일 응답에 필요한 jsonschema 패키지가 설치되어 있지 않습니다."]


def test_permit_without_observation_prints_unknown_date():
    request = _request(series=["mohw_drug"])
    response = assemble_response(request, {})
    rendered = render_response_details(response, {"inventory": []}, [("199500497", None, "주소")])
    assert "199500497 · 확인일 알 수 없음" in rendered


@pytest.mark.parametrize(("phrase", "comparator"), [
    ("환자당 최대 8개", "≤"), ("환자당 최소 8개", "≥"), ("≥8개/환자", "≥"),
    ("<8개/환자", "<"), ("＞8개/환자", ">"), ("＜8개/환자", "<"),
    ("≧8개/환자", "≥"), ("≦8개/환자", "≤"),
    ("환자당 8개를 넘는 경우", ">"), ("환자당 8개 넘게", ">"),
    ("환자당 8개(이상)", "≥"),
    ("환자당 8개 (미만)", "<"), ("환자당 8개 以上", "≥"),
    ("환자당 8개까지", "≤"),
])
def test_attached_comparators_require_their_typed_value(phrase, comparator):
    value = {"count": "8", "unit": "개", "per": "환자"}
    assert fact_in_span("quantity_limit", {**value, "comparator": comparator}, phrase)
    assert not fact_in_span("quantity_limit", value, phrase)


@pytest.mark.parametrize("phrase", [
    "환자당 8개 이하가 아닌 경우", "환자당 8개 미만이 아닌 경우", "환자당 8개 이하가 아니면",
    "환자당 8개를 넘- 경우", "환자당 8개 또는 그 이상", "환자당 8개 한도",
    "환자당 8개 상한", "환자당 8개 하한", "환자당 최대 8개 이하", "환자당 8개 이상 이상",
    "환자당 8개 (이상", "환자당 8개 ≥≤",
    "환자당 8개를 넘지 않는 경우",
])
def test_unconsumed_or_ambiguous_clause_markers_prove_nothing(phrase):
    value = {"count": "8", "unit": "개", "per": "환자"}
    assert any(parts is None for _, parts in quantity_phrases(phrase))
    for comparator in (None, "≥", "≤", ">", "<", "="):
        assert not fact_in_span("quantity_limit", {**value, "comparator": comparator}, phrase)


@pytest.mark.parametrize(("fact", "phrase", "value", "comparator"), [
    ("ceiling", "최대 1,000원", {"amount": "1000", "unit": "원"}, "≤"),
    ("patient_share", "본인부담 ≥ 30%", {"percent": "30"}, "≥"),
    ("patient_share", "본인부담 30%(이상)", {"percent": "30"}, "≥"),
    ("patient_share", "본인부담 30% 넘는", {"percent": "30"}, ">"),
    ("patient_share", "antibody)>50%", {"percent": "50"}, ">"),
    ("patient_share", "≥ 6.5%", {"percent": "6.5"}, "≥"),
])
def test_numeric_fact_types_use_the_same_clause_proof(fact, phrase, value, comparator):
    assert fact_in_span(fact, {**value, "comparator": comparator}, phrase)
    assert not fact_in_span(fact, value, phrase)


@pytest.mark.parametrize("lexical", ["이상반응", "이상사례", "이상소견", "이상지질혈증"])
def test_lexical_alternatives_are_not_comparators(lexical):
    phrase = f"80% {lexical} 발생"
    assert fact_in_span("patient_share", {"percent": "80"}, phrase)
    assert not fact_in_span("patient_share", {"percent": "80", "comparator": "≥"}, phrase)


@pytest.mark.parametrize("boundary", [",", ".", ";", "\n", "이고 ", "이며 ", "이면 ", "하고 "])
def test_adjacent_clause_does_not_supply_comparator(boundary):
    text = f"8개 이상{boundary} 환자당 6개"
    assert fact_in_span("quantity_limit", {"count": "6", "unit": "개", "per": "환자"}, text)
    assert not fact_in_span("quantity_limit", {"count": "8", "unit": "개"}, text)
    assert fact_in_span("quantity_limit", {"count": "8", "unit": "개", "comparator": "≥"}, text)


def test_comparators_before_lab_threshold_and_parentheses():
    assert list(quantity_phrases("eGFR<60")) == [("<60", {
        "count": "60", "unit": "", "per": None, "period": None, "comparator": "<"})]
    assert fact_in_span("ceiling", {"amount": "200", "unit": "mg", "comparator": "≥"}, "≥ 200mg")
    assert fact_in_span("quantity_limit", {"count": "5", "unit": "시간", "comparator": "<"}, "5시간(미만)")
    assert fact_in_span("quantity_limit", {"count": "5", "unit": "시간", "comparator": "<"}, "(미만) 5시간")


def test_mohw_drug_infix_symbol_does_not_prove_patient_share():
    text = "‘45% ≦\nForced Vital Capacity(FVC) < 80%’인 경우"
    for comparator in (None, "≤", "≥"):
        value = {"percent": "45"}
        if comparator is not None:
            value["comparator"] = comparator
        assert not fact_in_span("patient_share", value, text)


def test_ledger_attached_comparators_are_never_bare():
    from drug_criteria.contracts.quantity_terms import _INTERVENING_COMPARATOR, classified_quantities

    directory = Path(os.environ.get("P3B_LEDGER_DIR", ROOT / "data" / "items"))
    paths = [directory / f"{name}.jsonl" for name in ("mohw_drug", "mohw_benefit")]
    if any(not path.is_file() for path in paths):
        pytest.skip("MOHW ledger text is not available")
    counts = Counter(typed=0, unclassified=0, bare=0)
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            text = record.get("text") or ""
            for match, parts in classified_quantities(text):
                after_parenthesis = _INTERVENING_COMPARATOR.match(text[match.end():])
                if after_parenthesis or any(match.groupdict().get(key) for key in (
                        "comparator_prefix", "comparator_prefix_bracket", "comparator", "comparator_after")):
                    counts["unclassified" if parts is None else "typed" if parts.get("comparator") else "bare"] += 1
    assert counts["typed"] and counts["unclassified"]
    assert counts["bare"] == 0, counts
    print(dict(counts))


def test_typed_interval_proves_only_the_attested_period():
    value = {"count": "1", "unit": "회", "period": "6개월"}
    ontology = ROOT / "drug_criteria" / "contracts" / "ontology.schema.json"
    assert Draft202012Validator(json.loads(ontology.read_bytes())["$defs"]["fact_value"]).is_valid(value)
    assert fact_in_span("quantity_limit", value, "6개월에 1회 인정")
    assert not fact_in_span("quantity_limit", {**value, "period": "3개월"}, "6개월에 1회 인정")


def test_portable_shared_grammar_examples():
    from drug_criteria.contracts.portable_patterns import compile_pattern, expand

    fixture = json.loads((FIXTURES / "portable_grammar.json").read_bytes())
    for text, expected, assignments in fixture["codes"]:
        assert list(code_tokens(text)) == expected
        for assignment, allowed in assignments:
            assert query_has_code(text, assignment) is allowed
    for text, expected in fixture["quantities"]:
        assert [list(entry) for entry in quantity_phrases(text)] == expected
    for text, forbidden in fixture["withheld_quantities"]:
        parts = {tuple(value[key] for key in ("count", "unit")) for _, value in quantity_phrases(text) if value}
        assert not parts.intersection(map(tuple, forbidden)), text
    spec = ranking_spec()
    for name, text, expected in fixture["checker"]:
        regex = expand(spec["checker_tables"][name], **spec["normalization"]["regex_classes"])
        found = compile_pattern(regex).search(text)
        assert (found[0] if found else None) == expected


def test_billing_formats_do_not_expand_product_identity_formats():
    from drug_criteria.contracts.ontology_checks import code_format

    assert code_format("BT001") == code_format("O1903") == "other"
    assert query_has_code("BT001", "BT001") and query_has_code("O1903", "O1903")


def test_all_criteria_facet_keeps_an_authorized_answer():
    expected, trusted = golden("child_code_navigation")
    request = expected["request"]
    request["filters"]["type"] = "급여기준 (전체)"
    assert assemble_response(request, trusted) == expected


def test_regex_patterns_are_loaded_instead_of_inlined():
    package = ROOT / "drug_criteria" / "contracts"
    regex_use = {"compile_pattern", "compile", "finditer", "fullmatch", "search", "match", "sub"}
    regex_meta = re.compile(r"[\\^$*+?()[\]{}|]")
    for module in ("code_tokens", "quantity_terms"):
        tree = ast.parse((package / (module + ".py")).read_text())
        definitions = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
                       for target in node.targets if isinstance(target, ast.Name)}

        def literal_pattern(node, seen=()):
            if isinstance(node, (ast.Constant, ast.JoinedStr)):
                return True
            if isinstance(node, ast.Name) and node.id in definitions and node.id not in seen:
                return literal_pattern(definitions[node.id], (*seen, node.id))
            if isinstance(node, ast.BinOp):
                return literal_pattern(node.left, seen) or literal_pattern(node.right, seen)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "expand":
                return literal_pattern(node.args[0], seen)
            return False

        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not regex_meta.search(node.value), (module, node.lineno, node.value)
            if isinstance(node, ast.Call) and node.args:
                function = node.func.id if isinstance(node.func, ast.Name) else (
                    node.func.attr if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "re" else None)
                if function in regex_use:
                    assert not literal_pattern(node.args[0]), (module, node.lineno)


def test_push_build_derives_the_scheduled_windows_from_tracked_inputs(tmp_path):
    from drug_criteria.storage.collection import SOURCES, derived_feed_windows, read_collection, record_collection

    for feed in ("mohw_drug", "mohw_benefit"):
        _registry_feed(tmp_path, feed, first="20180101")
    path = tmp_path / "collection.json"
    path.write_text(json.dumps({"last_success_date": "20261216"}))
    present = set(RESPONSE_CRITERION_FEEDS)
    pushed = response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    record_collection(path, "20261216", set(SOURCES))
    scheduled = response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    assert pushed == scheduled
    assert {name: (feed["first_covered"], feed["verified_through"], feed["historical"]) for name, feed in pushed.items()} == {
        "mohw_drug": ("20180101", "20261216", "verified"), "mohw_benefit": ("20180101", "20261216", "verified"),
        "hira_drug": ("20261203", "20261203", "unknown"), "hira_onc": ("20261216", "20261216", "unknown"),
        "hira_guideline": ("20261216", "20261216", "unknown")}
    record = read_collection(path)
    assert derived_feed_windows(tmp_path, record) == (record["feeds"], set())
    for change in ({"first_covered": "20100101"}, {"verified_through": "20261217", "last_success": "20261217"}):
        damaged = {**record, "feeds": {**record["feeds"], "mohw_drug": {**record["feeds"]["mohw_drug"], **change}}}
        path.write_text(json.dumps(damaged))
        assert derived_feed_windows(tmp_path, damaged)[1] == {"mohw_drug"}
        assert "mohw_drug" not in response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    hand_kept = {**_window("hira_drug", first="20180101", end="20261203"), "scope": "x", "last_success": "20261203"}
    path.write_text(json.dumps({**record, "feeds": {**record["feeds"], "hira_drug": hand_kept, "added_feed": hand_kept}}))
    feeds = response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")
    assert "added_feed" not in feeds and feeds["hira_drug"]["observed_days"] == ["20261203"]
    path.write_text(json.dumps({**record, "source_dates": {**record["source_dates"], "law": ""}}))
    assert "mohw_drug" not in response_feed_windows(tmp_path, {}, present, hira_reviewed_through="20261203")


def test_window_without_a_collection_marker_is_rejected():
    window = {**_window("mohw_drug", end="20991231"), "scope": "x"}
    assert response_feed_coverage({}, {"feeds": {"mohw_drug": window}}, {"mohw_drug": []}) == {}
    collection = {"source_dates": dict.fromkeys(("law", "mfds", "benefit", "hira", "hira_products"), ""),
                  "feeds": {"mohw_drug": window, "mfds": window}}
    assert response_feed_coverage({}, collection, {"mohw_drug": []}) == {}


def test_uncollected_in_force_version_leaves_the_feed_uncovered(tmp_path):
    from drug_criteria.storage.collection import SOURCES, record_collection

    (tmp_path / "versions.json").write_text(json.dumps([
        {"시행일자": "20260101", "행정규칙일련번호": "1"}, {"시행일자": "20261201", "행정규칙일련번호": "2"}]))
    (tmp_path / "raw" / "1").mkdir(parents=True)
    (tmp_path / "raw" / "1" / "meta.json").write_text(json.dumps({"complete": True, "version": {"행정규칙일련번호": "1"}}))
    path = tmp_path / "collection.json"
    path.write_text(json.dumps({"last_success_date": "20261219"}))
    assert "mohw_drug" not in response_feed_windows(tmp_path, {}, {"mohw_drug"})
    record_collection(path, "20261219", set(SOURCES))
    assert "mohw_drug" not in json.loads(path.read_bytes())["feeds"]
    response = assemble_response(_request(series=["mohw_drug"], day="20261219"),
                                 {"feeds": response_feed_windows(tmp_path, {}, {"mohw_drug"})})
    assert response["state"] == "uncovered"


def test_first_scheduled_run_keeps_the_window_a_push_build_derived_for_a_failed_source(tmp_path):
    from drug_criteria.storage.collection import SOURCES, read_collection, record_collection

    _registry_feed(tmp_path, "mohw_drug", first="20180101")
    path = tmp_path / "collection.json"
    path.write_text(json.dumps({"last_success_date": "20261216"}))
    pushed = response_feed_windows(tmp_path, {}, {"mohw_drug"})["mohw_drug"]
    record_collection(path, "20261219", set(SOURCES) - {"law"})
    kept = read_collection(path)["feeds"]["mohw_drug"]
    assert (kept["first_covered"], kept["verified_through"]) == ("20180101", "20261216")
    assert response_feed_windows(tmp_path, {}, {"mohw_drug"})["mohw_drug"] == pushed


def test_build_names_a_cached_window_that_disagrees_with_the_tracked_inputs(tmp_path):
    from drug_criteria.storage.collection import SOURCES, read_collection, record_collection
    from drug_criteria.storage.search_records import collection_window_mismatches

    _registry_feed(tmp_path, "mohw_drug", first="20180101")
    path = tmp_path / "collection.json"
    path.write_text(json.dumps({"last_success_date": "20261216"}))
    record_collection(path, "20261219", set(SOURCES))
    assert collection_window_mismatches(tmp_path) == []
    record = read_collection(path)
    record["feeds"]["mohw_drug"]["first_covered"] = "20100101"
    path.write_text(json.dumps(record))
    assert collection_window_mismatches(tmp_path) == ["mohw_drug"]


def test_empty_line_names_the_observed_days_of_a_feed_without_verified_history():
    from drug_criteria.search.response import empty_state_line

    fixture = json.loads((Path(__file__).with_name("fixtures") / "response" / "empty_lines.json").read_text(encoding="utf-8"))
    for case in fixture["cases"]:
        assert empty_state_line(case["empty"], fixture["feeds"]) == case["line"]
