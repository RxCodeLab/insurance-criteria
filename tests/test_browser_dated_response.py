import json
from collections import Counter
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from drug_criteria.contracts.collection import FEED_HISTORY_FILES
from drug_criteria.contracts.lookup_scoring import LOOKUP_VERSION, SCORING
from drug_criteria.contracts.source_authorization import (
    RESPONSE_DEFAULT_META, RESPONSE_ORIGINS_PATH, encoded, response_feed_runs,
)
from drug_criteria.contracts.ontology_checks import (
    Context, assignment_for, check_ledger_qualifier, Fail, ranking_spec, supported, witness_rank,
)
from drug_criteria.search.response import _answers, _eligible, criterion_evidence, match_proof
from drug_criteria.site.build import build_output, coverage_contract_fields
from drug_criteria.site.home import render_index_page
from drug_criteria.site.inputs import SiteInputs
from drug_criteria.storage.search_records import read_response_inputs

ROOT = Path(__file__).resolve().parents[1]
BROWSER_ENTRY = ROOT / "tests" / "fixtures" / "response" / "browser_entry.js"
GOLDEN = json.loads((ROOT / "eval" / "response_golden.json").read_bytes())
RELATIONS = json.loads((ROOT / "eval" / "ontology_examples.json").read_bytes())["relation_fixture"]
OVERLAY = json.loads((ROOT / "tests" / "fixtures" / "ontology" / "policy_overlay_vector.json").read_bytes())
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="브라우저 JavaScript 실행기가 없습니다.")


def browser_evidence(request, trusted, relations=None, verified=(), overlay=None):
    day = request["date"]
    ctx = Context(trusted, relations or {}, verified, overlay)
    eligible = [row for row in ctx.matches if _eligible(ctx, request, row)]
    answer_seeds = _answers(ctx, request, eligible)
    candidates = []
    for row in ctx.matches:
        series, item, revision = identity = tuple(row[key] for key in ("series", "item_id", "revision_id"))
        try:
            check_ledger_qualifier(ctx, ctx.inventory[identity], day)
        except (KeyError, Fail):
            continue
        source = row.get("source", "lexical")
        answer = match_proof(ctx, request, row, "answer", wire=True) if source == "lexical" else None
        discovery = match_proof(ctx, request, row, source, answer_seeds, wire=True)
        candidate = dict(series=series, item_id=item, revision_id=revision, source=row.get("source"), answerProof=answer,
                         discoveryProof=discovery, tiers=sorted(supported(ctx, request, answer["matched_on"])) if answer else [],
                         required=row.get("required_exact", False), matchKind=row.get("match_kind"))
        if answer:
            candidate["witnessOrder"] = witness_rank(ctx, request, row)[1:]
            match = answer["matched_on"]
            if "code" in match:
                candidate["navigation"] = assignment_for(ctx, match, identity, day).get("navigation")
        candidates.append(candidate)
    return {**{key: trusted[key] for key in ("feeds", "inventory", "series_feeds", "requested_feeds") if key in trusted},
            "candidates": candidates}


def run_browser(cases, *, site=None, spec=None):
    parameters = {"cases": cases, "spec": spec or ranking_spec()}
    if site is not None:
        parameters["site"] = str(site / "search-lookup.json")
    result = subprocess.run(["node", str(BROWSER_ENTRY)], text=True,
                            input=json.dumps(parameters, ensure_ascii=False), capture_output=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


PYTHON_EVIDENCE_ONLY = {"one_hop_graph_discovery", "approved_alias", "dated_relation_proof", "steroid_exact_control"}


def test_browser_ranking_and_delivery_golden():
    relations = {row["id"]: row for row in RELATIONS["relations"]}
    verified = {row["id"] for row in RELATIONS["verification"] if row["ok"]}
    cases, expected = [], []
    for case in GOLDEN["cases"]:
        trusted = GOLDEN["fixtures"][case["fixture"]]
        if "expected" in case:
            request = case["request"]
            if case["id"] in PYTHON_EVIDENCE_ONLY:
                cases.append({"request": request, "evidence": browser_evidence(request, trusted, relations, verified, OVERLAY)})
            else:
                cases.append({"request": request, "trusted": trusted})
            expected.append(case["expected"])
        else:
            deliveries = []
            for delivery in case["deliveries"]:
                response = delivery["response"]
                request = response["request"]
                deliveries.append({"request": request, "evidence": browser_evidence(request, trusted, relations, verified, OVERLAY)})
            cases.append({"request": case["request"], "deliveries": deliveries})
            expected.append([{"response": original["response"], "accepted": original["response"]["request"] == case["request"]}
                             for original in case["deliveries"]])
    for case, got, wanted in zip(GOLDEN["cases"], run_browser(cases), expected, strict=True):
        assert got == wanted, case["id"]


def test_golden_cases_outside_the_browser_evidence_path_need_relation_or_alias_proof():
    for case in GOLDEN["cases"]:
        if case["id"] in PYTHON_EVIDENCE_ONLY:
            kinds = {key for match in GOLDEN["fixtures"][case["fixture"]]["matches"] for key in match["matched_on"]}
            assert kinds & {"relation", "alias_id"}, case["id"]


def write_lookup(_, __, ___, digest, **options):
    return json.dumps({
        "version": LOOKUP_VERSION, "as_of": "20261216", "targets": [], "index_sha256": digest, "scoring": SCORING,
        "terms": {}, "codes": {}, "relations": {}, "aliases": {}, "title_terms": {}, "forms": {}, "formless": [], "generic": [],
    }).encode()


def test_packaged_spec_mutation_changes_cli_and_browser_order(tmp_path):
    checkout = tmp_path / "checkout"
    shutil.copytree(ROOT / "drug_criteria", checkout / "drug_criteria", ignore=shutil.ignore_patterns("__pycache__"))
    contract = checkout / "drug_criteria" / "contracts" / "ranking_spec.json"
    spec = ranking_spec()
    sources = ("mohw_drug", "mohw_benefit")
    data = tmp_path / "data"
    (data / "items").mkdir(parents=True)
    rows = [
        {"item_id": f"{series}:fixture", "series": series, "title": "확인 대상", "revision_id": char * 16,
         "valid_from": "20210101", "valid_to": None, "status": "in_force",
         "source": {"sequence": "2100000287566", "attachment_ordinal": 1, "attachment_sha256": char * 64}}
        for series, char in zip(sources, "ab", strict=True)
    ]
    for row in rows:
        (data / "items" / (row["series"] + ".jsonl")).write_text(json.dumps(row) + "\n")
    for name, (registry, raw) in ((name, FEED_HISTORY_FILES[name]) for name in sources):
        (data / registry).write_text(json.dumps([{"시행일자": "20210101", "행정규칙일련번호": name}]))
        (data / raw / "20210101").mkdir(parents=True)
        (data / raw / "20210101" / "meta.json").write_text(
            json.dumps({"complete": True, "version": {"행정규칙일련번호": name}}))
    (data / "collection.json").write_text(json.dumps({"last_success_date": "20261216"}))
    _, feeds = read_response_inputs(data, {})
    for name, order in (("original", sources), ("swapped", sources[::-1])):
        series_order = next(entry["order"] for entry in spec["within_tier"] if entry["key"] == "series")
        series_order[:2] = order
        contract.write_text(json.dumps(spec, ensure_ascii=False))
        site = tmp_path / name
        build_output(site, SiteInputs([], [], {}, {}, "", None), lookup=write_lookup)
        arguments = [sys.executable, "-m", "drug_criteria.cli.search", "--response", "--response-data", str(data),
                     "--site", str(site), "--date", "20261216", *(arg for series in sources for arg in ("--response-series", series)),
                     "확인 대상"]
        pythonpath = os.pathsep.join(filter(None, (str(checkout), os.environ.get("PYTHONPATH"))))
        result = subprocess.run(arguments, cwd=checkout, env={**os.environ, "PYTHONPATH": pythonpath},
                                capture_output=True, text=True, check=True)
        response = json.loads(result.stdout)
        request = response["request"]
        trusted = criterion_evidence(request, rows, feeds)
        browser, = run_browser([{"request": request, "trusted": trusted}], site=site, spec=json.loads(contract.read_bytes()))
        assert browser == response
        assert tuple(row["criterion"]["series"] for row in browser["answers"]) == order


DATED_DEFAULT = json.loads((ROOT / "tests" / "fixtures" / "response" / "dated_default.json").read_bytes())


def dated_default_site(site, *, meta=True):
    fixture = DATED_DEFAULT
    records = fixture["records"]
    origins = [{"source": row["series"], "artifact_sha256": char * 64, "attachment_ordinal": 1}
               for row, char in zip(records, fixture["origin_digits"], strict=True)]
    criteria_bytes = encoded(records)
    contract = coverage_contract_fields()
    coverage = {"schema_version": 1, "as_of": fixture["day"], "build_id": "published-p3c", "sources": [],
                "benefit_members": fixture["benefit_members"], "date_members": fixture["date_members"],
                "response_feeds": fixture["response_feeds"],
                "response_spec": contract["response_spec"], "response_index_sha256": sha256(criteria_bytes).hexdigest(),
                "response_origins_sha256": sha256(encoded(origins)).hexdigest(),
                "response_feed_runs": response_feed_runs(origins, contract["response_spec"]["filters"]["criterion_feeds"])}
    lookup = json.loads(write_lookup(None, None, None, sha256(criteria_bytes).hexdigest()))
    lookup.update(fixture["lookup"])
    origin_bytes = encoded(origins)
    lookup_bytes = encoded(lookup)
    coverage_bytes = encoded(coverage)
    (site / "coverage").mkdir(parents=True)
    (site / "coverage" / "phase1.json").write_bytes(coverage_bytes)
    (site / RESPONSE_ORIGINS_PATH).write_bytes(origin_bytes)
    (site / "search-index.json").write_bytes(criteria_bytes)
    (site / "documents-index.json").write_bytes(b"[]")
    (site / "search-lookup.json").write_bytes(lookup_bytes)
    (site / "index.html").write_text(render_index_page(
        [], "", coverage=coverage, coverage_bytes=coverage_bytes, lookup_bytes=lookup_bytes, collected=fixture["day"],
        response_meta=RESPONSE_DEFAULT_META if meta else ""))
    return coverage


def cli_lane(site, query, day, *extra):
    command = [sys.executable, "-m", "drug_criteria.cli.search", "--site", str(site), "--json", "--date", day, *extra, query]
    return subprocess.run(command, cwd=ROOT, text=True, capture_output=True)


@pytest.mark.parametrize("case", DATED_DEFAULT["cases"], ids=lambda case: f"{case['query']}-{case['date']}")
def test_dated_default_keeps_every_published_tier_and_adds_the_date_state(tmp_path, case):
    dated_default_site(tmp_path)
    result = cli_lane(tmp_path, case["query"], case["date"])
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    groups = output["groups"]
    first = [groups[0]["tier"], groups[0]["members"][0]["target"], groups[0]["members"][0]["state"]] if groups else None
    assert first == case["first"]
    assert output["criteria_state"]["state"] == case["state"]
    if first:
        kept = json.loads(cli_lane(tmp_path, case["query"], case["date"], "--in-force").stdout)["groups"]
        assert [group["members"][0]["target"] for group in kept][:1] == ([first[1]] if first[2] == "시행 중" else [])
    if "reason" in case:
        assert output["criteria_state"]["reason"] == case["reason"]


def test_dated_default_only_changes_the_criteria_lane(tmp_path):
    dated_default_site(tmp_path / "dated")
    dated_default_site(tmp_path / "legacy", meta=False)
    lanes = {}
    for name in ("dated", "legacy"):
        result = cli_lane(tmp_path / name, "다277", DATED_DEFAULT["day"])
        assert result.returncode == 0, result.stderr
        lanes[name] = json.loads(result.stdout)
    dated, legacy = lanes["dated"], lanes["legacy"]
    assert "criteria_state" in dated and "criteria_state" not in legacy
    assert [group["tier"] for group in dated["groups"]] == [group["tier"] for group in legacy["groups"]]
    assert {key: value for key, value in dated.items() if key not in ("groups", "criteria_state")} == \
        {key: value for key, value in legacy.items() if key != "groups"}
    text = subprocess.run([sys.executable, "-m", "drug_criteria.cli.search", "--site", str(tmp_path / "dated"),
                           "--no-open", "--date", DATED_DEFAULT["day"], "존재하지않는검색어"],
                          cwd=ROOT, text=True, capture_output=True)
    assert text.returncode == 0, text.stderr
    assert "시점을 확정하지 못한 개정 3건은 확인하지 못함 (보건복지부 보험급여 고시)" in text.stdout
    assert "HTML 보고서:" in text.stdout


@pytest.mark.parametrize("damage", ["coverage", "lookup", "origins"])
def test_dated_default_refuses_rather_than_falling_back(tmp_path, damage):
    dated_default_site(tmp_path)
    path = {"coverage": tmp_path / "coverage" / "phase1.json", "lookup": tmp_path / "search-lookup.json",
            "origins": tmp_path / RESPONSE_ORIGINS_PATH}[damage]
    path.write_bytes(path.read_bytes() + b" ")
    result = cli_lane(tmp_path, "아픽사반", DATED_DEFAULT["day"])
    assert result.returncode == 2
    assert result.stdout == ""


@pytest.mark.parametrize("enabled,guard,feeds,origins,expected", [
    (True, True, True, True, True), (False, True, True, True, False), (True, False, True, True, False),
    (True, True, False, True, False), (True, True, True, False, False)])
def test_dated_default_needs_the_build_flag_and_every_verified_input(enabled, guard, feeds, origins, expected):
    from drug_criteria.site.build import response_default_meta

    coverage = {**({"response_feeds": {}, "response_feed_runs": []} if feeds else {}),
                **({"response_origins_sha256": "a" * 64} if origins else {})}
    lookup = encoded({})
    assert response_default_meta(enabled, guard, coverage, lookup) == (RESPONSE_DEFAULT_META if expected else "")
    assert response_default_meta(enabled, guard, coverage, None) == ""


def test_the_build_flag_is_the_only_switch(tmp_path, monkeypatch):
    from drug_criteria.site import build

    calls = []
    monkeypatch.setattr(build, "response_default_meta", lambda *values: calls.append(values[0]) or "")
    coverage = {"schema_version": 1, "as_of": "20261216", "build_id": "flag", "sources": [],
                "benefit_members": [], "response_feeds": {}}
    for flag in (False, True):
        monkeypatch.setattr(build, "DATED_RESPONSE_DEFAULT", flag)
        inputs = SiteInputs([], [], {}, {}, "", None, coverage=encoded(coverage), stage4b=None)
        build_output(tmp_path / str(flag), inputs, lookup=write_lookup)
    assert calls == [False, True]


def _feed_window(feed, **fields):
    return {"feed": feed, "first_covered": "20261201", "verified_through": "20261217", "holes": [],
            "historical": "verified", **fields}


@pytest.mark.parametrize(("fields", "state", "checked"), [
    ({"last_success": "20261217"}, "no_match", None),
    ({"last_success": "20261214"}, "uncovered", None),
    ({"last_success": None}, "uncovered", None),
    ({"ledger_missing": True, "historical": "unknown", "observed_days": ["20261214"],
      "holes": [{"from": "20261214", "until": "20261214"}]}, "uncovered", None),
    ({"ledger_missing": True, "historical": "unknown", "observed_days": ["20261214"]}, "uncovered", "20261214"),
    ({"ledger_missing": True, "holes": [{"from": "20261215", "until": "20261217"}]}, "uncovered", "20261214"),
], ids=["consistent", "past_last_success", "null_last_success", "point_in_hole", "point", "tail_hole"])
def test_browser_rejects_self_contradicting_windows_like_python(fields, state, checked):
    from drug_criteria.search.response import assemble_response

    request = {"query": "없는 기준", "date": "20261216", "filters": {"series": ["mohw_drug"]},
               "mode": "lexical_only", "build": "fixture", "session": "pytest", "generation": 1}
    trusted = {"feeds": {"mohw_drug": _feed_window("mohw_drug", **fields)}}
    response = assemble_response(request, trusted)
    assert response["state"] == state
    if state == "uncovered":
        assert response["reason"] == {"code": "feed_missing", "checked_through": checked}
    paired = {"feeds": {**trusted["feeds"], "mohw_benefit": _feed_window("mohw_benefit", ledger_missing=True)}}
    both = {**request, "filters": {"series": ["mohw_drug", "mohw_benefit"]}}
    combined = assemble_response(both, paired)
    if "ledger_missing" in fields:
        assert combined["reason"]["checked_through"] == (None if checked is None else min(checked, "20261217"))
    browser = run_browser([{"request": request, "evidence": browser_evidence(request, trusted)},
                           {"request": both, "evidence": browser_evidence(both, paired)}])
    assert browser == [response, combined]


PUBLISHED_SLICE = ROOT / "tests" / "fixtures" / "response" / "published_date_members.json"
STATES_ENTRY = """
const {readFileSync} = require('node:fs');
const {publishedDatedStates} = require('./drug_criteria/site/assets/search-core.js');
const dates = require('./drug_criteria/site/assets/coverage-date.js');
const {records, origins, coverage, spec, days} = JSON.parse(readFileSync(0, 'utf8'));
const result = {};
for (const day of days) {
  const {states, empty} = publishedDatedStates(records, origins, coverage, spec, dates, day);
  result[day] = {states: Object.fromEntries([...states].map(([index, value]) => [String(index), [value.state, value.label, value.stands]])), empty};
}
process.stdout.write(JSON.stringify(result));
"""


def test_published_date_members_give_the_same_row_states_in_both_runtimes():
    from drug_criteria.search.response import published_dated_states, published_response_inputs

    fixture = json.loads(PUBLISHED_SLICE.read_bytes())
    spec = coverage_contract_fields()["response_spec"]
    payload = {**fixture, "spec": spec}
    result = subprocess.run(["node", "-e", STATES_ENTRY], cwd=ROOT, input=json.dumps(payload), text=True,
                            capture_output=True, check=True)
    browser = json.loads(result.stdout)
    rows, feeds = published_response_inputs(fixture["records"], fixture["coverage"], fixture["origins"])
    seen = set()
    for day in fixture["days"]:
        request = {"date": day, "filters": {"series": spec["filters"]["criterion_feeds"]}}
        states, empty = published_dated_states(request, rows, feeds)
        python = {str(index): list(value) for index, value in states.items()}
        assert python == browser[day]["states"], day
        assert empty == browser[day]["empty"], day
        seen |= {state for state, *_ in python.values()}
    assert seen >= set(fixture["expected_states"])
    members = [*fixture["coverage"]["benefit_members"], *fixture["coverage"]["date_members"]]
    ended = {(member["item_id"], member["revision_id"]) for member in members
             if member["kind"] == "observation" and member["valid_to"] and member["valid_to"] <= "20261216"}
    positions = [str(index) for index, record in enumerate(fixture["records"])
                 if (record["key"], record["sequence"].rsplit(":", 1)[-1]) in ended]
    assert len(positions) >= 4
    assert all(browser["20261216"]["states"][index] == ["종료", "종료", False] for index in positions)
    future = [str(index) for index, record in enumerate(fixture["records"])
              if record["key"] == "[119]donepezil경구제" and record["effective_date"] == "20250501"]
    assert future and all(browser["20230101"]["states"][index][0] == "시행 전" for index in future)


GATE_CASES = ROOT / "tests" / "fixtures" / "response" / "gate_parity_cases.json"


def test_gate_cases_give_the_same_row_states_in_both_runtimes():
    from drug_criteria.search.response import published_dated_states, published_response_inputs

    fixture = json.loads(GATE_CASES.read_bytes())
    spec = coverage_contract_fields()["response_spec"]
    days = sorted({case["date"] for case in fixture["cases"]})
    payload = {**fixture, "spec": spec, "days": days}
    result = subprocess.run(["node", "-e", STATES_ENTRY], cwd=ROOT, input=json.dumps(payload), text=True,
                            capture_output=True, check=True)
    browser = json.loads(result.stdout)
    rows, feeds = published_response_inputs(fixture["records"], fixture["coverage"], fixture["origins"])
    for case in fixture["cases"]:
        request = {"date": case["date"], "filters": {"series": spec["filters"]["criterion_feeds"]}}
        states, empty = published_dated_states(request, rows, feeds)
        python = {str(index): list(value) for index, value in states.items()}
        assert python == browser[case["date"]]["states"], case["id"]
        assert empty == browser[case["date"]]["empty"], case["id"]
        computed = Counter((record["key"], record["sequence"], python[str(index)][0])
                           for index, record in enumerate(fixture["records"]) if str(index) in python)
        assert Counter(map(tuple, case["members"])) <= computed, case["id"]


def test_a_notice_only_the_ministry_board_carries_is_dated_in_both_runtimes():
    from drug_criteria.search.response import published_dated_states, published_response_inputs

    item, revision = "mohw_benefit:" + "a" * 24, "b" * 16
    records = [{"key": item, "sequence": f"{number}:{revision}", "title": "검사 A의 급여기준", "body": "본문", "aliases": "",
                "series": "mohw_benefit", "effective_date": "20190101", "valid_to": ""} for number in ("mohw-347000", "other-1")]
    origins = [{"source": "mohw_benefit", "artifact_sha256": "1" * 64, "attachment_ordinal": 1}] * 2
    feed = {"first_covered": "20180101", "verified_through": "20261216", "holes": [], "historical": "verified"}
    coverage = {"benefit_members": [], "date_members": [], "response_feeds": {"mohw_benefit": feed}}
    spec = coverage_contract_fields()["response_spec"]
    result = subprocess.run(["node", "-e", STATES_ENTRY], cwd=ROOT, text=True, capture_output=True, check=True,
                            input=json.dumps({"records": records, "origins": origins, "coverage": coverage, "spec": spec,
                                              "days": ["20250601"]}))
    rows, feeds = published_response_inputs(records, coverage, origins)
    states, _ = published_dated_states({"date": "20250601", "filters": {"series": ["mohw_benefit"]}}, rows, feeds)
    assert {str(index): list(value) for index, value in states.items()} == json.loads(result.stdout)["20250601"]["states"]
    assert [str(index) for index in states] == ["0"]


def test_an_oncology_row_outside_its_feed_window_shows_its_own_notice_proof_in_both_runtimes():
    from drug_criteria.search.response import published_dated_states, published_response_inputs

    base = {"title": "pembrolizumab", "body": "", "aliases": "", "series": "hira_onc", "valid_to": "",
            "effective_date": "20240101"}
    records = [{**base, "key": "hira_onc:Ⅰ/1/1", "sequence": "2026-88:d4a163ccfc10bcbd", "notice_checked_through": "20261216"},
               {**base, "key": "hira_onc:Ⅰ/1/2", "sequence": "2026-88:d4a163ccfc10bcbd"},
               {**base, "key": "hira_onc:Ⅰ/1/3", "sequence": "2026-88:d4a163ccfc10bcbd", "notice_checked_through": "20261216",
                "effective_date": "20260101"}]
    origins = [{"source": "hira_onc", "artifact_sha256": str(index) * 64, "attachment_ordinal": 1} for index in range(3)]
    feed = {"first_covered": "20261216", "verified_through": "20261216", "holes": [], "historical": "snapshot",
            "observed_days": ["20261216"], "unplaced_revisions": 0}
    coverage = {"benefit_members": [], "date_members": [], "response_feeds": {"hira_onc": feed}}
    spec = coverage_contract_fields()["response_spec"]
    days = ["20250601"]
    result = subprocess.run(["node", "-e", STATES_ENTRY], cwd=ROOT, text=True, capture_output=True, check=True,
                            input=json.dumps({"records": records, "origins": origins, "coverage": coverage, "spec": spec,
                                              "days": days}))
    browser = json.loads(result.stdout)
    rows, feeds = published_response_inputs(records, coverage, origins)
    for day in days:
        states, _ = published_dated_states({"date": day, "filters": {"series": spec["filters"]["criterion_feeds"]}}, rows, feeds)
        python = {str(index): list(value) for index, value in states.items()}
        assert python == browser[day]["states"]
    assert [browser["20250601"]["states"][index][0] for index in "012"] == ["시행 중", "해당일 확인 불가", "시행 전"]


def test_what_applies_on_a_day_comes_from_the_same_check_dates_as_the_badge_in_both_runtimes():
    """The filter read the record's own dates, so it hid an announced edition and kept a guideline whose badge said unknown."""
    from drug_criteria.search.response import published_dated_states, published_response_inputs

    benefit = {"title": "중환자실 전담전문의", "body": "", "aliases": "", "series": "mohw_benefit", "key": "mohw_benefit:" + "a" * 24}
    records = [{**benefit, "sequence": "2100000000001:" + "1" * 16, "effective_date": "20240101", "valid_to": "20270101"},
               {**benefit, "sequence": "2100000000002:" + "2" * 16, "effective_date": "20270101", "valid_to": ""},
               # A second printing in the same notice. The history leaves it out, and it stayed "시행 중" after the criterion changed.
               {"title": "당뇨병용제", "body": "", "aliases": "", "key": "[일반원칙]당뇨병용제", "sequence": "2100000000003",
                "effective_date": "20220301", "valid_to": ""},
               {"title": "켈그렌", "body": "", "aliases": "", "series": "hira_guideline", "key": "hira_guideline:" + "b" * 24,
                "sequence": ":" + "4" * 16, "effective_date": "", "valid_to": "", "baseline_date": "20260701"},
               # A guideline with its own notice. Days before the collection began have no check, whenever it started.
               {"title": "켈그렌", "body": "", "aliases": "", "series": "hira_guideline", "key": "hira_guideline:" + "c" * 24,
                "sequence": "2020-340:" + "5" * 16, "effective_date": "20210101", "valid_to": ""}]
    origins = [{"source": source, "artifact_sha256": str(index) * 64, "attachment_ordinal": 1}
               for index, source in enumerate(("mohw_benefit", "mohw_benefit", "mohw_drug", "hira_guideline", "hira_guideline"))]
    checked = {"verified_through": "20261224", "last_success": "20261224", "holes": []}
    feeds = {"mohw_benefit": {**checked, "first_covered": "20180101", "historical": "verified", "observed_days": []},
             "mohw_drug": {**checked, "first_covered": "20180101", "historical": "verified", "observed_days": []},
             "hira_guideline": {**checked, "first_covered": "20261220", "historical": "unknown", "observed_days": ["20261220", "20261224"]}}
    feeds = {name: {**feed, "feed": name} for name, feed in feeds.items()}
    edition = {"item_id": benefit["key"], "kind": "operative", "unverified_from": None}
    coverage = {"response_feeds": feeds, "benefit_members": [
        {**edition, "revision_id": "1" * 16, "valid_from": "20240101", "valid_to": "20270101", "proof": [{"checked_through": "20261224"}]},
        {**edition, "revision_id": "2" * 16, "valid_from": "20270101", "valid_to": None, "proof": []}],
        "date_members": [{"item_id": records[3]["key"], "revision_id": records[3]["sequence"], "kind": "snapshot", "valid_from": "20260701",
                          "valid_to": None, "unverified_from": None, "proof": [{"checked_through": "20260701"}]},
                         {"item_id": records[4]["key"], "revision_id": records[4]["sequence"], "kind": "operative", "valid_from": "20210101",
                          "valid_to": None, "unverified_from": None, "proof": [{"checked_through": "20210101"}]}]}
    spec = coverage_contract_fields()["response_spec"]
    expected = {"20261130": [True, False, False, False, False], "20261224": [True, False, False, True, True],
                "20261225": [True, False, False, True, True], "20270101": [False, True, False, True, True],
                "20270115": [False, True, False, True, True]}
    result = subprocess.run(["node", "-e", STATES_ENTRY], cwd=ROOT, text=True, capture_output=True, check=True, input=json.dumps(
        {"records": records, "origins": origins, "coverage": coverage, "spec": spec, "days": list(expected)}))
    browser = json.loads(result.stdout)
    rows, feeds = published_response_inputs(records, coverage, origins)
    for day, stands in expected.items():
        states, _ = published_dated_states({"date": day, "filters": {"series": spec["filters"]["criterion_feeds"]}}, rows, feeds)
        assert {str(index): list(value) for index, value in states.items()} == browser[day]["states"], day
        assert [states[index][2] for index in range(5)] == stands, day
    assert [browser["20261130"]["states"][index][1] for index in "34"] == ["해당일 확인 불가"] * 2
    assert browser["20261225"]["states"]["0"][1] == "2026-12-24까지 시행 중 확인"
    assert {browser[day]["states"]["2"][1] for day in expected} == {"해당일 확인 불가"}


FILTERED_STATES_ENTRY = """
const {readFileSync} = require('node:fs');
const {publishedDatedStates} = require('./drug_criteria/site/assets/search-core.js');
const dates = require('./drug_criteria/site/assets/coverage-date.js');
const {records, origins, coverage, spec, day, series} = JSON.parse(readFileSync(0, 'utf8'));
const result = {};
for (const name of series) {
  const allowed = name === '*' ? null : record => record.series === name;
  result[name] = publishedDatedStates(records, origins, coverage, spec, dates, day, allowed).empty;
}
process.stdout.write(JSON.stringify(result));
"""


def test_filtered_empty_answers_follow_the_feeds_of_the_rows_the_filter_keeps():
    from drug_criteria.search.response import published_dated_states, published_response_inputs

    fixture = DATED_DEFAULT
    records = fixture["records"]
    origins = [{"source": row["series"], "artifact_sha256": char * 64, "attachment_ordinal": 1}
               for row, char in zip(records, fixture["origin_digits"], strict=True)]
    coverage = {"benefit_members": fixture["benefit_members"], "date_members": [], "response_feeds": fixture["response_feeds"]}
    spec = coverage_contract_fields()["response_spec"]
    day = fixture["day"]
    series = ["*", *sorted({row["series"] for row in records}), "none"]
    result = subprocess.run(["node", "-e", FILTERED_STATES_ENTRY], cwd=ROOT, text=True, capture_output=True, check=True,
                            input=json.dumps({"records": records, "origins": origins, "coverage": coverage, "spec": spec,
                                              "day": day, "series": series}))
    browser = json.loads(result.stdout)
    rows, feeds = published_response_inputs(records, coverage, origins)
    request = {"date": day, "filters": {"series": spec["filters"]["criterion_feeds"]}}
    python = {name: published_dated_states(request, rows, feeds, None if name == "*" else
                                           (lambda record, name=name: record["series"] == name))[1] for name in series}
    assert python == browser
    assert python["none"] == {"state": "no_match", "uncovered_feeds": []}
    for name in series[1:-1]:
        assert set(python[name]["uncovered_feeds"]) <= {name}
        assert set(python[name].get("reason", {}).get("feeds", [name])) <= {name}
    assert python["*"]["state"] == python["mohw_benefit"]["state"] == "partial"
    assert python["mohw_drug"] == {"state": "no_match", "uncovered_feeds": []}
