import json
import os
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from drug_criteria.contracts.ontology_checks import build, check_response_contract, corpus_gate, run_example
from drug_criteria.contracts.source_authorization import content_hash


ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "drug_criteria" / "contracts"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


SPEC = read_json(CONTRACTS / "ranking_spec.json")
ONTOLOGY = read_json(CONTRACTS / "ontology.schema.json")
RESPONSE = read_json(CONTRACTS / "response.schema.json")
EXAMPLES = read_json(ROOT / "eval" / "ontology_examples.json")
GOLDEN = read_json(ROOT / "eval" / "response_golden.json")
OVERLAY = read_json(ROOT / "tests" / "fixtures" / "ontology" / "policy_overlay_vector.json")
RELATIONS = EXAMPLES["relation_fixture"]["relations"]
VERIFICATION = EXAMPLES["relation_fixture"]["verification"]
CORPUS = {row["id"]: row for row in RELATIONS}
VERIFIED = {entry["id"] for entry in VERIFICATION if entry["ok"]}


def test_relation_corpus_keeps_published_ids():
    assert content_hash(RELATIONS) == "48a36a66b18878de28a0c777c1148bbb1e979d2ec9e62634be8447cc141276b8"
    assert content_hash(VERIFICATION) == "c9dc0135eea447606a1a8267669990cabaaa50defa3838f6a7fec860f60f45e0"
    assert corpus_gate(RELATIONS, VERIFICATION)


@pytest.mark.parametrize("example", EXAMPLES["examples"], ids=lambda example: example["id"])
def test_ontology_examples(example):
    reason = example.get("reason")
    if reason:
        assert len(example["patch"]) == 1
    record, trusted = build(EXAMPLES, example)
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ([reason] if reason else [])


def test_response_schema_tracks_ranking_spec():
    Draft202012Validator.check_schema(ONTOLOGY)
    Draft202012Validator.check_schema(RESPONSE)
    defs = RESPONSE["$defs"]
    response = defs["response"]["properties"]
    answer = defs["answer"]["properties"]
    identity = SPEC["request_identity"]["fields"]
    assert set(identity) == set(defs["request"]["required"])
    assert identity[-1] == "generation"
    assert response["spec_version"]["const"] == SPEC["version"] == GOLDEN["spec_version"]
    assert answer["tier"]["enum"] == [tier["id"] for tier in SPEC["tiers"]]
    assert set(answer["state"]["enum"]) == set(SPEC["within_tier"][0]["order"])
    assert set(defs["series"]["enum"]) == set(SPEC["within_tier"][2]["order"])
    assert response["discovery"]["maxItems"] == SPEC["discovery"]["cap"]
    assert response["sections"]["items"]["enum"] == SPEC["sections"]["order"]
    assert set(SPEC["sections"]["jump_order"]) == set(SPEC["sections"]["definitions"])


def check_golden(response, case):
    return check_response_contract(RESPONSE, CORPUS, VERIFIED, response, GOLDEN["fixtures"][case["fixture"]],
                                   latest_request=case["request"], overlay=OVERLAY)


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["id"])
def test_response_golden(case):
    if "expected" in case:
        assert case["expected"]["request"] == case["request"]
        assert check_golden(case["expected"], case) == []
        return
    earlier, later = (delivery["response"]["request"] for delivery in reversed(case["deliveries"]))
    assert later == case["request"]
    assert {**earlier, "generation": earlier["generation"] + 1} == later
    for delivery in case["deliveries"]:
        errors = check_golden(delivery["response"], case)
        if delivery["expected_action"] == "drop":
            assert errors == [delivery["reason"]]
        else:
            assert delivery["expected_action"] == "render"
            assert errors == []


@pytest.mark.parametrize(("key", "value"), [
    ("build", "other-build"),
    ("filters", {"kinds": ["other"]}),
    ("session", "other-session"),
])
def test_response_delivery_requires_full_identity(key, value):
    case = GOLDEN["cases"][0]
    latest = {**case, "request": {**case["request"], key: value}}
    assert check_golden(case["expected"], latest) == ["stale_generation"]


def test_child_navigation_requires_the_assignment():
    case = next(case for case in GOLDEN["cases"] if case["id"] == "child_code_navigation")
    changed = deepcopy(case["expected"])
    changed["answers"][0]["navigation"]["anchor"] = "code-ja658"
    assert check_golden(changed, case) == ["navigation_assignment"]


def golden_input(name):
    case = next(case for case in GOLDEN["cases"] if case["id"] == name)
    return deepcopy(case["expected"]), deepcopy(GOLDEN["fixtures"][case["fixture"]])


def validate_wire(response, trusted, corpus=CORPUS):
    return check_response_contract(RESPONSE, corpus, VERIFIED, response, trusted,
                                   latest_request=response["request"], overlay=OVERLAY)


def as_no_match(response):
    return {**response, "state": "no_match", "answers": [], "discovery": [], "context_editions": [], "sections": []}


def test_filtered_kind_does_not_require_a_match():
    response, trusted = golden_input("one_work_one_winning_witness")
    response["request"]["filters"]["kinds"] = ["other"]
    assert validate_wire(as_no_match(response), trusted) == []


def test_unassigned_code_does_not_outrank_title():
    response, trusted = golden_input("one_work_one_winning_witness")
    trusted["matches"].append({**trusted["matches"][0], "matched_on": {"code": "주사제", "assignment_locator": {}}})
    assert validate_wire(response, trusted) == []


def test_state_filters_precede_completeness():
    response, trusted = golden_input("one_work_one_winning_witness")
    response["request"]["filters"]["state"] = ["시행 중"]
    trusted["matches"].append({**trusted["matches"][0], "item_id": "[246]synthetic종료주사제",
                               "revision_id": "e1e1e1e1e1e1e1e1", "required_exact": False})
    assert validate_wire(response, trusted) == []


def test_alias_source_is_bound_to_artifact_and_edition():
    response, trusted = golden_input("approved_alias")
    trusted["sources"][0].update(edition="other", artifact_sha256="a" * 64)
    assert validate_wire(response, trusted) == ["alias_unsourced"]


def test_response_schema_rejects_incompatible_tier_and_proof():
    response, trusted = golden_input("one_work_one_winning_witness")
    response["answers"][0]["tier"] = "code"
    assert not Draft202012Validator(RESPONSE).is_valid(response)
    assert validate_wire(response, trusted)


def test_response_rejects_two_different_rows_for_the_same_work():
    response, trusted = golden_input("one_work_one_winning_witness")
    row = deepcopy(response["answers"][0])
    row["label"] += " "
    response["answers"].append(row)
    assert validate_wire(response, trusted) == ["answer_duplicate"]


def test_future_alias_is_not_exact():
    response, trusted = golden_input("approved_alias")
    trusted["aliases"][0]["interval"] = {"start": "20270101", "end": None}
    assert validate_wire(response, trusted) == ["alias_unproven"]


def test_approved_alias_phrase():
    response, trusted = golden_input("approved_alias")
    response["request"]["query"] = "가나다"
    response["answers"][0]["tier"] = "phrase"
    trusted["matches"][0]["required_exact"] = False
    assert validate_wire(response, trusted) == []


def test_punctuation_delimits_assigned_code():
    response, trusted = golden_input("child_code_navigation")
    response["request"]["query"] = "자658주1,"
    assert validate_wire(response, trusted) == []


def test_snapshot_proof_excludes_observations_in_holes():
    from drug_criteria.contracts.ontology_checks import horizon

    feed = {"first_covered": "20260101", "verified_through": "20260103", "historical": "snapshot",
            "observed_days": ["20260101", "20260102"], "holes": [{"from": "20260102", "until": "20260102"}]}
    assert horizon(feed, "20260103") == "20260101"


def test_prior_context_edition_is_required():
    response, trusted = golden_input("one_hop_graph_discovery")
    trusted["inventory"][1]["role"] = "prior"
    response["context_editions"] = []
    response["sections"].remove("context_editions")
    assert validate_wire(response, trusted) == ["context_missing"]


def test_known_ended_run_cannot_seed_graph_or_semantic():
    from drug_criteria.contracts.ontology_checks import operative_or_proven

    member = {"kind": "operative", "valid_from": "20200101", "valid_to": None, "unverified_from": None,
              "intervals": [["20200101", "20260102"], ["20260102", None, "ended"]],
              "proof": [{"checked_through": "20260101"}]}
    assert not operative_or_proven(member, "20260103")


def test_discovery_cannot_demote_an_exact_proof():
    response, trusted = golden_input("lexical_only_excludes_semantic_candidate")
    answer = response["answers"].pop()
    response["discovery"] = [{"criterion": answer["criterion"], "revision_id": answer["revision_id"],
                              "source": "lexical", "proof": answer["proof"]}]
    response["sections"] = ["discovery"]
    trusted["matches"][0]["required_exact"] = False
    assert validate_wire(response, trusted) == ["exact_demoted"]


def test_graph_scope_ignores_the_native_citation_branch():
    response, trusted = golden_input("one_hop_graph_discovery")
    from drug_criteria.contracts.ontology_checks import Context, check_edge

    seed = response["answers"][0]["proof"]["matched_on"]["span"]
    relation = CORPUS[response["discovery"][0]["proof"]["matched_on"]["relation"]]
    title_span = {**seed, "field": "title"}
    ctx = Context(trusted, CORPUS, VERIFIED)
    check_edge(ctx, relation, title_span, response["request"]["date"])


def test_relation_corpus_rejects_truncation_and_renumbering():
    assert not corpus_gate(RELATIONS[:1], VERIFICATION[:1])
    rows = deepcopy(RELATIONS)
    report = deepcopy(VERIFICATION)
    report[0]["id"] = rows[0]["id"] = "0" * 20
    assert not corpus_gate(rows, report)


def test_tavi_fact_interval_cannot_cross_feed_hole():
    record, trusted = build(EXAMPLES, {"base": "tavi"})
    feed = next(iter(trusted["feeds"].values()))
    start = record["interval"]["start"]
    feed["holes"].append({"from": start, "until": start})
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ["fact_interval"]


def test_fact_tokens_require_full_units():
    from drug_criteria.contracts.ontology_checks import token_in

    assert not token_in("8 mg2", ("8", "mg"))
    assert not token_in("8개월", ("8", "개"))
    assert not token_in("18%", ("8", "%"))
    assert not token_in("-8%", ("8", "%"))


def test_conflicting_rendition_rows_cannot_replace_each_other():
    response, trusted = golden_input("one_work_one_winning_witness")
    conflicting = deepcopy(trusted["renditions"][0])
    conflicting["fields"]["title"] = "different"
    trusted["renditions"].insert(0, conflicting)
    assert validate_wire(response, trusted) == ["rendition_conflict"]


def test_tavi_lineage_cannot_be_dropped():
    record, trusted = build(EXAMPLES, {"base": "tavi_lineage"})
    record["span"].pop("lineage")
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ["lineage_required"]


def test_plan_false_exacts_have_positive_and_negative_evaluations():
    required = {"norepinephrine_not_steroid", "nosol_not_myeloma", "steroid_exact_control",
                "prednisolone_exact_control"}
    assert required <= {case["id"] for case in EXAMPLES["examples"]}


def test_multi_answer_golden_exercises_tier_and_subtype_order():
    response, trusted = golden_input("ordered_answers")
    answers = response["answers"]
    assert len(answers) >= 4
    assert len({answer["tier"] for answer in answers}) >= 2
    assert validate_wire(response, trusted) == []
    answers[1], answers[2] = answers[2], answers[1]
    assert validate_wire(response, trusted) == ["answer_order"]


def test_tavi_needs_a_typed_value_receipt():
    record, trusted = build(EXAMPLES, {"base": "tavi"})
    record.pop("value_grant_ref", None)
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ["fact_receipt"]


def test_qualifier_must_agree_with_the_clause():
    from drug_criteria.contracts.ontology_checks import fact_in_span

    assert not fact_in_span("applies_basis", {"basis": "prescription_date"}, "청구분부터 적용")
    assert fact_in_span("applies_basis", {"basis": "claim_date"}, "청구분부터 적용")
    assert not fact_in_span("quantity_limit", {"count": "8", "unit": "개", "period": "session"}, "월 8개")


def test_document_target_needs_dated_resolution():
    from drug_criteria.contracts.ontology_checks import Context, Fail, check_relation_answer

    response, trusted = golden_input("dated_relation_proof")
    answer = response["answers"][-1]
    matched = answer["proof"]["matched_on"]
    relation = deepcopy(CORPUS[matched["relation"]])
    relation["target"] = {"type": "document", "id": response["request"]["query"]}
    with pytest.raises(Fail, match="relation_endpoint"):
        check_relation_answer(Context(trusted, CORPUS, VERIFIED), response["request"], relation, matched,
                              answer["criterion"]["series"], answer["criterion"]["item_id"], answer["revision_id"])


def test_relation_golden_title_phrase_outranks_relation():
    response, trusted = golden_input("procedure_title_phrase")
    assert response["answers"][0]["tier"] == "phrase"
    assert validate_wire(response, trusted) == []


def test_discovery_policy_enforces_graph_order_and_cap():
    from drug_criteria.contracts.ontology_checks import Fail, check_discovery_order

    with pytest.raises(Fail, match="graph_cap"):
        check_discovery_order([{"source": "graph"}, {"source": "graph"}])
    with pytest.raises(Fail, match="discovery_order"):
        check_discovery_order([{"source": "graph"}, {"source": "lexical"}])


def test_joint_feed_coverage_and_last_common_day():
    response, trusted = golden_input("one_work_one_winning_witness")
    feed = deepcopy(trusted["feeds"]["mohw_drug"])
    feed["feed"] = "second_feed"
    feed["holes"] = [{"from": "20261208", "until": "20261208"}]
    trusted["feeds"]["second_feed"] = feed
    trusted["inventory"][0]["feeds"] = ["mohw_drug", "second_feed"]
    response["answers"][0].update(state="해당일 확인 불가", label="2026-12-07까지 시행 중 확인")
    response["uncovered_feeds"] = ["second_feed"]
    response["request"]["filters"].pop("state", None)
    assert validate_wire(response, trusted) == []


def test_adapter_does_not_assert_future_outside_coverage():
    response, trusted = golden_input("one_work_one_winning_witness")
    response["request"]["date"] = "20080101"
    response["answers"][0].update(state="시행 전", label="시행 전")
    response["uncovered_feeds"] = ["mohw_drug"]
    assert validate_wire(response, trusted) == ["date_state"]


def test_missing_past_witness_is_not_required():
    response, trusted = golden_input("future_witness_answers_when_b_takes_effect")
    past_response, past = golden_input("one_work_one_winning_witness")
    trusted["renditions"] += past["renditions"]
    trusted["grants"] += past["grants"]
    trusted["matches"] = past["matches"]
    response["request"]["query"] = past_response["request"]["query"]
    assert validate_wire(as_no_match(response), trusted) == []


def test_wrong_context_label_and_duplicate_edition():
    response, trusted = golden_input("future_witness_answers_when_b_takes_effect")
    future, trusted_future = golden_input("one_work_one_winning_witness")
    future["context_editions"] = [{**response["context_editions"][0], "revision_id": response["answers"][0]["revision_id"]}]
    future["sections"] = ["answers", "context_editions"]
    trusted_future["inventory"].append(trusted["inventory"][1])
    assert validate_wire(future, trusted_future) == ["context_label"]
    future["context_editions"][0]["label"] = "이후 판"
    future["context_editions"].append(deepcopy(future["context_editions"][0]))
    assert validate_wire(future, trusted_future) == ["context_duplicate"]


def test_relation_query_must_name_target():
    response, trusted = golden_input("dated_relation_proof")
    response["request"]["query"] = "자999"
    response["answers"].pop(0)
    response["context_editions"].clear()
    response["sections"] = ["answers"]
    assert validate_wire(response, trusted) == ["relation_target"]


def test_relation_reached_criterion_must_be_in_force():
    from drug_criteria.contracts.ontology_checks import Context, Fail, check_relation_answer

    response, trusted = golden_input("dated_relation_proof")
    proof = response["answers"][-1]["proof"]
    relation = deepcopy(CORPUS[proof["matched_on"]["relation"]])
    reached = next(row for row in trusted["inventory"] if row["item_id"] == relation["target"]["id"]
                   and row["ledger"].get("valid_to") is None)
    reached["ledger"]["valid_to"] = "20261201"
    with pytest.raises(Fail, match="relation_endpoint"):
        check_relation_answer(Context(trusted, CORPUS, VERIFIED), response["request"], relation, proof["matched_on"],
                              proof["series"], proof["item_id"], proof["revision_id"])


def test_graph_interval_and_receipt_are_checked():
    response, trusted = golden_input("one_hop_graph_discovery")
    corpus = deepcopy(CORPUS)
    proof = response["discovery"][0]["proof"]
    corpus[proof["matched_on"]["relation"]]["interval"] = {"start": "20200101", "end": "20261208"}
    from drug_criteria.contracts.ontology_checks import Context, Fail, check_edge

    seed = response["answers"][0]["proof"]["matched_on"]["span"]
    with pytest.raises(Fail, match="graph_interval"):
        check_edge(Context(trusted, corpus, VERIFIED), corpus[proof["matched_on"]["relation"]], seed, "20261208")
    unused = next(grant for grant in trusted["grants"] if grant["edition"] == response["answers"][0]["revision_id"]
                  and grant["field"] == "title")
    proof["receipt"].append(content_hash(unused))
    assert validate_wire(response, trusted) == ["receipt_extra"]


def test_graph_output_must_decode_to_the_granted_destination():
    response, trusted = golden_input("one_hop_graph_discovery")
    response["discovery"][0]["proof"]["output"]["destination"] = "/unrelated.html"
    assert validate_wire(response, trusted) == ["receipt_output"]


def test_section_order_and_series_filter_are_checked():
    response, trusted = golden_input("one_hop_graph_discovery")
    response["sections"].reverse()
    assert validate_wire(response, trusted) == ["section_order"]
    response["request"]["filters"]["series"] = ["mohw_drug"]
    assert "filter_series" in validate_wire(response, trusted)


def test_row_rendition_must_equal_span_rendition():
    response, trusted = golden_input("one_work_one_winning_witness")
    response["answers"][0]["proof"]["rendition"]["parser_version"] = "unrelated-parser"
    assert validate_wire(response, trusted) == ["proof_rendition"]


def test_multi_answer_golden_pins_state_order():
    response, trusted = golden_input("ordered_answers")
    answers = response["answers"]
    answers[1], answers[2] = answers[2], answers[1]
    assert validate_wire(response, trusted) == ["answer_order"]
    answers[1], answers[2] = answers[2], answers[1]
    answers[2], answers[3] = answers[3], answers[2]
    assert validate_wire(response, trusted) == ["answer_order"]
    answers[2], answers[3] = answers[3], answers[2]
    answers[0], answers[-1] = answers[-1], answers[0]
    assert validate_wire(response, trusted) == ["tier_order"]


def test_discovery_completeness_stops_at_ten_eligible_matches():
    record, trusted = build(EXAMPLES, {"base": "shared_attachment"})
    discovery = record["discovery"].pop()
    example_row = trusted["inventory"][1]
    example_rendition = trusted["renditions"][1]
    example_match = trusted["matches"][1]
    example_grant = next(grant for grant in trusted["grants"] if content_hash(grant) == discovery["proof"]["grant_ref"])
    trusted["inventory"] = trusted["inventory"][:1]
    trusted["renditions"] = trusted["renditions"][:1]
    trusted["matches"] = trusted["matches"][:1]
    candidates = []
    for index in range(11):
        item, revision = f"discovery-{index:02}", f"{index + 1:016x}"
        row, rendition, match, grant, found = deepcopy(
            (example_row, example_rendition, example_match, example_grant, discovery))
        row.update(item_id=item, revision_id=revision)
        rendition["revision_id"] = revision
        grant["edition"] = revision
        match.update(item_id=item, revision_id=revision, source="lexical")
        match["matched_on"]["span"]["revision_id"] = revision
        found["criterion"]["item_id"] = item
        found["revision_id"] = revision
        found["proof"].update(item_id=item, revision_id=revision, matched_on=match["matched_on"],
                              grant_ref=content_hash(grant), rendition=rendition["rendition"])
        trusted["inventory"].append(row)
        trusted["renditions"].append(rendition)
        trusted["matches"].append(match)
        trusted["grants"].append(grant)
        candidates.append(found)
    record["discovery"] = candidates[:10]
    record["answers"][0]["proof"]["rendition"] = record["answers"][0]["proof"]["matched_on"]["span"]["rendition"]
    record.update(spec_version=SPEC["version"],sections=["answers","discovery"],uncovered_feeds=[])
    assert validate_wire(record, trusted) == []
    record["discovery"].pop()
    assert validate_wire(record, trusted) == ["match_missing"]
    record["discovery"] = list(reversed(candidates[:10]))
    assert validate_wire(record, trusted) == ["discovery_order"]
    trusted["inventory"][1]["ledger"].update(applies_basis="claim_date", applies_from="20270101")
    record["discovery"] = candidates[1:]
    assert validate_wire(record, trusted) == []


def test_real_relation_corpus_matches_s8_pins():
    from collections import Counter

    from drug_criteria.contracts.ontology_checks import Context, Fail, check_edge

    configured = os.environ.get("P3A_PINNED_RELATION_DIR")
    if not configured:
        pytest.skip("P3A_PINNED_RELATION_DIR is unset for the S8 release snapshot")
    directory = Path(configured)
    files = tuple((directory / name).read_bytes() for name in ("relations.jsonl", "verification.jsonl"))
    rows, verification = ([json.loads(line) for line in data.splitlines()] for data in files)
    assert corpus_gate(rows, verification, raw_files=files)
    assert not corpus_gate(rows[::-1], verification, raw_files=files)
    ids = {entry["id"] for entry in verification}
    assert Counter(row["kind"] for row in rows if row["id"] not in ids) == {"candidate": 565, "mentions": 217}
    assert corpus_grammar_profile(rows) == read_json(GRAMMAR_FIXTURE)
    ctx = Context({}, {}, set())
    traversable = [row for row in rows if row["kind"] in {"references", "applies_mutatis_mutandis"}
                   and row["review"]["status"] == "confirmed"]
    assert len(traversable) == 1152
    rejected = Counter()
    for row in traversable:
        try:
            check_edge(ctx, row, None, row["interval"]["start"])
        except Fail as failure:
            rejected[failure.code] += 1
    assert rejected == {"graph_interval": 6}
    data = directory.parent / "items"
    editions = {row["revision_id"]: row for path in (
        data / "mohw_drug.jsonl", data / "mohw_benefit.jsonl", data / "hira_onc.jsonl",
    ) if path.is_file() for line in path.read_bytes().splitlines() if (row := json.loads(line))}
    for relation in traversable:
        if not relation["interval"]["start"]:
            continue
        rid = relation["id"]
        subject = relation["subject"]
        ledger = editions.get(subject.get("id"))
        if not ledger or not ledger.get("text"):
            continue
        text = ledger["text"]
        evidence = next((entry for entry in relation["evidence"] if entry.get("revision_id") == subject["id"]
                         and entry.get("field") == "text" and entry.get("quote")
                         and entry["quote"] in text), None)
        if evidence is None:
            continue
        quote = evidence["quote"]
        start = text.index(quote)
        rendition = {"kind": "ledger", "edition_id": subject["id"], "attachment": 1,
                     "sha256": ledger["source"]["attachment_sha256"], "parser_version": "ledger-replay"}
        span = {"rendition": rendition, "revision_id": subject["id"], "field": "text",
                "start": start, "end": start + len(quote)}
        entries = [{"rendition": rendition, "revision_id": subject["id"], "fields": {"text": text}}]
        path = Context({"renditions": entries}, {}, set()).branch_of(span)
        if not path:
            continue
        attributes = {"branch": path[:1], "scope": {"branch": path}}
        for expected in (path, ["99."]):
            attributes["scope"]["branch"] = expected
            scoped = Context({"renditions": entries, "relation_patch": {rid: {"attributes": attributes}}}, {rid: relation}, set())
            if expected == path:
                check_edge(scoped, scoped.corpus[rid], span, relation["interval"]["start"])
            else:
                with pytest.raises(Fail, match="graph_scope"):
                    check_edge(scoped, scoped.corpus[rid], span, relation["interval"]["start"])
        break
    else:
        pytest.fail("The pinned relation snapshot did not resolve an explicitly testable ledger branch")



def test_relation_id_recomputation_detects_extension_drift(monkeypatch):
    import drug_criteria.contracts.ontology_checks as checker

    assert checker.corpus_ids_stable(RELATIONS)
    monkeypatch.setattr(checker, "relation_id", lambda row: "0" * 20)
    assert not checker.corpus_ids_stable(RELATIONS)


def test_confirmed_end_is_ineligible_even_outside_feed_coverage():
    from drug_criteria.contracts.ontology_checks import adapted_member, operative_or_proven

    feed = {"first_covered": "20200101", "verified_through": "20260101", "holes": [], "historical": "verified"}
    member = adapted_member("mohw_drug", {"valid_from": "20200101", "valid_to": "20260102"}, feed, "20260103")
    assert not operative_or_proven(member, "20260103")


def test_approved_dose_alias_has_a_phrase_tier():
    response, trusted = golden_input("approved_alias")
    trusted["aliases"][0]["name"] = "가나다정10밀리그램"
    response["answers"][0]["tier"] = "phrase"
    assert validate_wire(response, trusted) == []


def test_expired_child_code_is_ineligible():
    response, trusted = golden_input("child_code_navigation")
    trusted["assignments"][0]["interval"] = {"start": "20261201", "end": "20261208"}
    assert validate_wire(response, trusted) == ["code_unproven"]


def test_source_policy_pin_matches_draft_baseline():
    from drug_criteria.contracts.source_authorization import SOURCE_POLICY

    assert content_hash(SOURCE_POLICY) == SPEC["corpus_pins"]["source_policy"]


def test_claim_or_prescription_ledger_requires_verified_branch_fact():
    response, trusted = golden_input("one_work_one_winning_witness")
    trusted["inventory"][0]["ledger"].update(applies_basis="claim_date", applies_from="20270101")
    assert validate_wire(response, trusted) == ["qualifier_missing"]


def test_alias_payload_cannot_change_with_the_same_grant():
    response, trusted = golden_input("approved_alias")
    source = trusted["sources"][0]
    source["artifact_record"]["text"] += " changed"
    source["text"] = source["artifact_record"]["text"]
    assert validate_wire(response, trusted) == ["alias_unsourced"]


def test_parent_query_cannot_use_child_assignment():
    response, trusted = golden_input("child_code_navigation")
    response["request"]["query"] = "자658"
    assert validate_wire(response, trusted) == ["code_unproven"]
    response["request"]["query"] = "자658주1-1"
    assert validate_wire(response, trusted) == ["code_unproven"]


def test_typed_basis_fact_rejects_wrong_clause_basis():
    from drug_criteria.contracts.ontology_checks import sha

    record, trusted = build(EXAMPLES, {"base": "tavi"})
    entry = trusted["renditions"][0]
    text = "1. 경피적 대동맥판막 삽입술 가. 청구분부터 적용"
    entry["fields"]["text"] = text
    start = text.index("청구")
    record["span"].update(start=start, end=len(text), field_sha256=sha(text), quote_sha256=sha(text[start:]))
    record.update(fact="applies_basis", value={"basis": "claim_date"})
    grant = {**trusted["grants"][0], "field": "fact.applies_basis"}
    trusted["grants"].append(grant)
    record["value_grant_ref"] = content_hash(grant)
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == []
    record["value"]["basis"] = "prescription_date"
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ["value_not_in_span"]


def test_explicit_series_without_a_known_feed_is_not_definitively_empty():
    response, trusted = golden_input("covered_without_matches")
    response["request"]["filters"] = {"series": ["hira_onc"]}
    assert validate_wire(response, trusted) == ["feed_unknown"]


def test_lexical_origin_does_not_disqualify_a_valid_exact_answer():
    response, trusted = golden_input("one_work_one_winning_witness")
    trusted["matches"][0]["source"] = "lexical"
    assert validate_wire(response, trusted) == []


def test_unflagged_code_requires_answer():
    response, trusted = golden_input("child_code_navigation")
    trusted["matches"][0]["required_exact"] = False
    assert validate_wire(as_no_match(response), trusted) == ["match_missing"]
    assert validate_wire(response, trusted) == []


@pytest.mark.parametrize(("ledger", "expected"), [
    ({"valid_from": "20261209"}, "해당일 확인 불가"),
    ({"valid_from": "20190801", "valid_to": "20261206"}, "2026-12-07까지 종료 확인"),
    ({"valid_from": "20190801"}, "2026-12-07까지 시행 중 확인"),
])
def test_joint_horizon_respects_the_edition_ledger(ledger, expected):
    from drug_criteria.contracts.ontology_checks import Context, operative_or_proven, state_label

    response, trusted = golden_input("one_hop_graph_discovery")
    row = trusted["inventory"][0]
    row["ledger"] = ledger
    row["feeds"] = ["mohw_drug", "second_feed"]
    trusted["feeds"]["second_feed"] = {
        **trusted["feeds"]["mohw_drug"], "feed": "second_feed", "verified_through": "20261207",
    }
    day = response["request"]["date"]
    member = Context(trusted, CORPUS, VERIFIED).member(row, day)
    assert state_label(member, day) == expected
    assert operative_or_proven(member, day) == (expected == "2026-12-07까지 시행 중 확인")


@pytest.mark.parametrize(("scope", "expected"), [(["9."], ["graph_scope"]), (["2."], [])])
def test_graph_scope_checks_explicit_s4_scope(scope, expected):
    response, trusted = golden_input("one_hop_graph_discovery")
    relation = response["discovery"][0]["proof"]["matched_on"]["relation"]
    trusted["relation_patch"] = {relation: {"attributes": {"branch": [], "scope": {"branch": scope}}}}
    assert validate_wire(response, trusted) == expected


def test_graph_seed_can_use_body_when_title_wins():
    from drug_criteria.contracts.ontology_checks import sha

    response, trusted = golden_input("one_hop_graph_discovery")
    proof = response["answers"][0]["proof"]
    query = response["request"]["query"]
    title = f"{query} Fentanyl citrate 주사제"
    entry = next(entry for entry in trusted["renditions"] if entry["revision_id"] == proof["revision_id"])
    entry["fields"]["title"] = title
    span = {**proof["matched_on"]["span"], "field": "title", "start": 0, "end": len(query),
            "field_sha256": sha(title), "quote_sha256": sha(query)}
    matched = {"field": "title", "span": span}
    trusted["matches"].insert(0, {**trusted["matches"][0], "matched_on": matched})
    grant = next(grant for grant in trusted["grants"] if grant["edition"] == proof["revision_id"]
                 and grant["field"] == "title")
    proof.update(matched_on=matched, grant_ref=content_hash(grant))
    assert validate_wire(response, trusted) == []
    rid = response["discovery"][0]["proof"]["matched_on"]["relation"]
    trusted["relation_patch"] = {rid: {"attributes": {"scope": {"branch": ["2.", "2)"]}}}}
    assert validate_wire(response, trusted) == []
    trusted["matches"].pop(1)
    assert validate_wire(response, trusted) == ["graph_scope"]


def test_tavi_registered_lineage_can_be_clipped():
    from drug_criteria.contracts.ontology_checks import sha

    record, trusted = build(EXAMPLES, {"base": "tavi_lineage"})
    current, first, second = trusted["renditions"]
    span = record["span"]
    for clipped, entry in [(span, current), (span["lineage"][0], first)]:
        clipped["start"] += 1
        clipped["quote_sha256"] = sha(entry["fields"]["text"][clipped["start"]:clipped["end"]])
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == []
    span["lineage"][0]["quote_sha256"] = span["lineage"][1]["quote_sha256"]
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ["lineage_piece"]


@pytest.mark.parametrize(("text", "count", "period", "expected"), [
    ("월 8개, 회당 최대 2개", "8", "session", False),
    ("월 8개, 회당 최대 2개", "8", "month", True),
    ("월 8개, 회당 최대 2개", "2", "session", False),
    ("월 8개, 회당 최대 2개", "2", "month", False),
    ("회당 8개 (6개월 이상 투여 시)", "8", "month", False),
    ("1회당 8개, 월 2회", "8", "month", False),
    ("1회당 8개를 사용한다", "8", "session", True),
    ("최대 8개/월", "8", "month", False),
    ("8개월마다 확인", "8", "month", False),
])
def test_quantity_period_is_bound_to_its_count_and_unit(text, count, period, expected):
    from drug_criteria.contracts.ontology_checks import fact_in_span

    assert fact_in_span("quantity_limit", {"count": count, "unit": "개", "period": period}, text) == expected


@pytest.mark.parametrize(("start", "expected"), [("20260230", ["fact_interval"]), ("20260228", [])])
def test_fact_requires_real_calendar_dates(start, expected):
    record, trusted = build(EXAMPLES, {"base": "tavi"})
    trusted["inventory"][0]["ledger"]["valid_from"] = "20200101"
    record["interval"] = {"start": start, "end": "20260302"}
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == expected


@pytest.mark.parametrize(("query", "code", "expected"), [
    ("자471가(2)", "자471가(2)", True),
    ("(자511-1가(2)), 기준", "자511-1가(2)", True),
    ("누641나(1)주", "누641나(1)주", True),
    ("누351라(09)", "누351라(09)", True),
    ("자200나(1)(가)3)", "자200나(1)(가)3)", True),
    ("자658주1의", "자658주1", True),
    ("자658주1_기준", "자658주1", True),
    ("자658주1‐1", "자658주1", False),
    ("w03060121", "W03060121", True),
    ("６６４６００１１１", "664600111", True),
    ("자471가(2)", "자471가", False),
    ("자471(기준)", "자471", True),
    ("비자471가(2)", "자471가(2)", False),
    ("α자471가(2)", "자471가(2)", False),
])
def test_code_tokens_follow_assignment_grammar(query, code, expected):
    from drug_criteria.contracts.ontology_checks import query_has_code

    assert query_has_code(query, code) == expected


def test_semantic_overlay_cannot_demote_exact_title():
    response, trusted = golden_input("lexical_only_excludes_semantic_candidate")
    answer = response["answers"].pop()
    vector = next(grant for grant in trusted["grants"] if grant["use"] == "vector")
    vector = {**vector, "role": "title", "field": "title", "edition": answer["revision_id"],
              "locator": next(grant["locator"] for grant in trusted["grants"]
                              if content_hash(grant) == answer["proof"]["grant_ref"])}
    trusted["grants"].append(vector)
    trusted["matches"] = [trusted["matches"][0]]
    trusted["matches"][0].update(source="semantic", required_exact=False)
    answer["proof"]["grant_ref"] = content_hash(vector)
    response["request"]["mode"] = "default"
    response["discovery"] = [{key: answer[key] for key in ("criterion", "proof", "revision_id")} | {"source": "semantic"}]
    response["sections"] = ["discovery"]
    assert validate_wire(response, trusted) == ["exact_demoted"]


@pytest.mark.parametrize("snapshot", [False, True])
def test_joint_feeds_must_all_cover_the_requested_day(snapshot):
    response, trusted = golden_input("one_work_one_winning_witness")
    day = response["request"]["date"]
    second = {**trusted["feeds"]["mohw_drug"], "feed": "second_feed"}
    trusted["feeds"]["second_feed"] = second
    trusted["inventory"][0]["feeds"] = ["mohw_drug", "second_feed"]
    if snapshot:
        second.update(historical="unknown", observed_days=["20261201"])
    else:
        second.update(first_covered="20261209", verified_through="20261209", last_success="20261209")
    response["uncovered_feeds"] = ["second_feed"]
    assert validate_wire(response, trusted) == ["date_state"]
    if snapshot:
        second["observed_days"].append(day)
    else:
        second["first_covered"] = day
    response["uncovered_feeds"].clear()
    assert validate_wire(response, trusted) == []


def test_graph_cannot_traverse_from_a_future_seed_when_a_feed_lags():
    response, trusted = golden_input("one_hop_graph_discovery")
    row = trusted["inventory"][0]
    row["feeds"] = ["mohw_drug", "second_feed"]
    row["ledger"]["valid_from"] = "20261209"
    trusted["feeds"]["second_feed"] = {
        **trusted["feeds"]["mohw_drug"], "feed": "second_feed", "verified_through": "20261207",
    }
    response["uncovered_feeds"] = ["second_feed"]
    response["answers"][0].update(state="해당일 확인 불가", label="해당일 확인 불가")
    assert validate_wire(response, trusted) == ["graph_seed"]
    row["ledger"]["valid_from"] = "20261207"
    response["answers"][0]["label"] = "2026-12-07까지 시행 중 확인"
    assert validate_wire(response, trusted) == []


def test_alias_end_is_exclusive_and_unknown_bounds_are_consistent():
    response, trusted = golden_input("approved_alias")
    alias = trusted["aliases"][0]
    alias["interval"] = {"start": "20200101", "end": "20261208"}
    assert validate_wire(response, trusted) == ["alias_unproven"]
    alias["interval"]["end"] = "20261209"
    assert validate_wire(response, trusted) == []
    alias["interval"] = {"start": None, "end": None}
    assert validate_wire(response, trusted) == []
    alias["interval"]["end"] = "20261209"
    assert validate_wire(response, trusted) == ["alias_unproven"]
    alias.pop("interval")
    assert validate_wire(response, trusted) == []


def test_unknown_assignment_bounds_match_omitted_bounds():
    response, trusted = golden_input("child_code_navigation")
    trusted["assignments"][0]["interval"] = {"start": None, "end": None}
    assert validate_wire(response, trusted) == []
    trusted["assignments"][0]["interval"]["end"] = "20261209"
    assert validate_wire(response, trusted) == ["code_unproven"]


def test_alias_wire_rendition_is_registered():
    response, trusted = golden_input("approved_alias")
    assert validate_wire(response, trusted) == []
    response["answers"][0]["proof"]["rendition"]["parser_version"] = "unregistered-parser"
    assert validate_wire(response, trusted) == ["proof_rendition"]


@pytest.mark.parametrize("case", ["norepinephrine_not_steroid_covered", "nosol_not_myeloma_covered"])
def test_product_alias_canary_blocks_exact_wire_row(case):
    response, trusted = golden_input(case)
    assert validate_wire(response, trusted) == []
    match = trusted["matches"][0]
    criterion = {key: match[key] for key in ("series", "item_id")}
    alias = trusted["aliases"][0]
    response.update(state="answered", sections=["answers"], answers=[{
        "tier": "title_alias", "state": "시행 중", "label": "시행 중",
        "criterion": criterion, "revision_id": match["revision_id"], "proof": {
            **criterion, "revision_id": match["revision_id"], "matched_on": match["matched_on"],
            "rendition": trusted["sources"][0]["rendition"], "grant_ref": alias["grant_ref"]},
    }])
    assert validate_wire(response, trusted) == ["alias_canary"]
    keeper = trusted["aliases"][1]
    assert alias["canaries"] == []
    from drug_criteria.contracts.ontology_checks import Context, check_alias

    ctx = Context(trusted, CORPUS, VERIFIED)
    check_alias(ctx, keeper)
    check_alias(ctx, alias)
    source_name = trusted["sources"][0]["text"]
    response["request"]["query"] = alias["name"] = source_name
    assert validate_wire(response, trusted) == ["alias_canary"]
    alternate = "노르에피네프린타르타르산염수화물" if case.startswith("norepinephrine") else "포르테점안액"
    response["request"]["query"] = alias["name"] = alternate
    assert validate_wire(response, trusted) == ["alias_canary"]
    keeper["canaries"].clear()
    assert validate_wire(response, trusted) == []


def test_covered_fact_interval_allows_open_end_and_checks_interior_holes():
    record, trusted = build(EXAMPLES, {"base": "tavi"})
    feed = trusted["feeds"]["mohw_benefit"]
    feed["holes"] = [{"from": "20260707", "until": "20260707"}]
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ["fact_interval"]
    feed["holes"].clear()
    record["interval"]["end"] = None
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == []
    trusted["inventory"][0]["ledger"]["valid_to"] = "20261209"
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ["fact_interval"]
    record["interval"]["end"] = "20261209"
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == []


def test_typed_and_carried_facts_each_bind_their_own_edition_grant():
    record, trusted = build(EXAMPLES, {"base": "tavi_carried"})
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == []
    wrong_edition = next(grant for grant in trusted["grants"] if content_hash(grant) == record["value_grant_ref"])
    wrong_edition = {**wrong_edition, "edition": "0000000000000000"}
    trusted["grants"].append(wrong_edition)
    mistyped = {**record, "value_grant_ref": content_hash(wrong_edition)}
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, mistyped, trusted, overlay=OVERLAY) == ["grant_rendition"]
    record["carried_from"]["grant_ref"] = record["grant_ref"]
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == ["grant_rendition"]


def test_unpublished_semantic_hit_only_counts_when_in_force_or_proven():
    response, trusted = golden_input("lexical_only_excludes_semantic_candidate")
    response["request"]["mode"] = "default"
    semantic = next(row for row in trusted["inventory"] if row["item_id"].startswith("[300]"))
    assert validate_wire(response, trusted) == ["match_missing"]
    semantic["ledger"]["valid_to"] = "20261207"
    assert validate_wire(response, trusted) == []


@pytest.mark.parametrize(("text", "path"), [
    ("1. 가. 투여 대상 등. 나. 기타", ["1.", "나."]),
    ("1. 가) 투여 대상 등.", ["1.", "가)"]),
    ("1. 가) (1) ① 투여 대상 등.", ["1.", "가)", "(1)", "①"]),
])
def test_branch_enumerators_ignore_prose_punctuation(text, path):
    from drug_criteria.contracts.ontology_checks import Context

    record, trusted = build(EXAMPLES, {"base": "tavi"})
    trusted["renditions"][0]["fields"]["text"] = text
    span = {**record["span"], "start": text.index("기타" if text.endswith("기타") else "투여"),
            "end": len(text)}
    assert Context(trusted, CORPUS, VERIFIED).branch_of(span) == path
    if "등." in text:
        span.update(start=text.index("등."), end=text.index("등.") + 2)
        assert "등." not in Context(trusted, CORPUS, VERIFIED).branch_of(span)


def test_source_line_branch_matches_published_article_and_nested_labels():
    from drug_criteria.contracts.ontology_checks import Context

    text = "제3조(기준)\n② 적용 범위\n2. 투여 대상\n1)-(2) 적용 범위\n  (가) 참조 기준 등.\n제4조(다음)\n실제 조항"
    record, trusted = build(EXAMPLES, {"base": "tavi"})
    trusted["renditions"][0]["fields"]["text"] = text
    ctx = Context(trusted, CORPUS, VERIFIED)
    span = {**record["span"], "start": text.index("참조"), "end": text.index("등.") + 2}
    assert ctx.branch_of(span) == ["제3조", "②", "2.", "1)", "(2)", "(가)"]
    span.update(start=text.index("실제"), end=len(text))
    assert ctx.branch_of(span) == ["제4조"]


def test_release_gate_requires_confirmation_report_coverage(monkeypatch):
    from hashlib import sha256

    from drug_criteria.contracts import ontology_checks as checker

    rows = deepcopy(RELATIONS)
    report = deepcopy(VERIFICATION)
    report.pop()
    rows[-1]["review"] = {"status": "verification_failed", "reason": "fixture"}
    files = tuple("".join(json.dumps(row) + "\n" for row in records).encode() for records in (rows, report))
    release = {"rows": len(rows), **dict(zip(("relations", "verification"),
                                            (sha256(data).hexdigest() for data in files), strict=True))}
    monkeypatch.setitem(checker._SPEC["corpus_pins"], "release", release)
    assert corpus_gate(rows, report, raw_files=files)
    rows[-1]["review"]["status"] = "confirmed"
    changed = "".join(json.dumps(row) + "\n" for row in rows).encode()
    release["relations"] = sha256(changed).hexdigest()
    assert not corpus_gate(rows, report, raw_files=(changed, files[1]))


def test_answer_order_uses_date_then_series_then_item_id():
    response, trusted = golden_input("ordered_answers")
    hira, mohw = trusted["inventory"][1:3]
    response["answers"][2].update(state="시행 중", label="시행 중")
    trusted["feeds"]["mohw_drug"]["verified_through"] = response["request"]["date"]
    response["uncovered_feeds"] = []
    hira["ledger"]["valid_from"] = "20250101"
    assert validate_wire(response, trusted) == []
    hira["ledger"]["valid_from"] = mohw["ledger"]["valid_from"]
    answers = response["answers"]
    assert validate_wire(response, trusted) == ["answer_order"]
    answers[1], answers[2] = answers[2], answers[1]
    assert validate_wire(response, trusted) == []
    item = "aaa-before-named"
    clone = deepcopy(answers[1])
    clone["criterion"]["item_id"] = clone["proof"]["item_id"] = item
    trusted["inventory"].append({**mohw, "item_id": item})
    trusted["matches"].append({**trusted["matches"][2], "item_id": item})
    answers.insert(2, clone)
    assert validate_wire(response, trusted) == ["answer_order"]
    answers[1], answers[2] = answers[2], answers[1]
    assert validate_wire(response, trusted) == []


def test_default_subtype_keeps_named_order():
    response, trusted = golden_input("ordered_answers")
    trusted["matches"][1].pop("match_kind")
    assert validate_wire(response, trusted) == []


def test_discovery_graph_cap_applies_to_two_eligible_candidates():
    from drug_criteria.contracts.relations import relation_id

    response, trusted = golden_input("one_hop_graph_discovery")
    shown = response["discovery"][0]
    retained = trusted["matches"][-1]
    matched = deepcopy(retained["matched_on"])
    original_id = matched["relation"]
    second = deepcopy(CORPUS[original_id])
    item_id = "mohw_benefit:synthetic-second-graph"
    second["target"]["id"] = item_id
    second["id"] = rid = relation_id(second)
    matched["relation"] = rid
    reached = next(row for row in trusted["inventory"] if row["revision_id"] == shown["revision_id"])
    trusted["inventory"].append({**reached, "item_id": item_id})
    trusted["matches"].append({**retained, "item_id": item_id, "matched_on": matched})
    edge_grant = next(grant for grant in trusted["grants"] if content_hash(grant) == shown["proof"]["receipt"][0])
    trusted["grants"].append({**edge_grant, "edition": rid, "locator": {"relation": rid},
                              "artifact_sha256": content_hash(second)})
    corpus = {**CORPUS, rid: second}
    verify = VERIFIED | {rid}

    def validate():
        return check_response_contract(RESPONSE, corpus, verify, response, trusted,
                                       latest_request=response["request"], overlay=OVERLAY)

    assert validate() == []
    response["discovery"].clear()
    response["context_editions"].clear()
    response["sections"] = ["answers"]
    assert validate() == ["match_missing"]


def test_dated_relation_uses_a_distinct_query_with_a_known_endpoint():
    response, trusted = golden_input("dated_relation_proof")
    conflicting, _ = golden_input("procedure_title_phrase")
    assert response["request"] != conflicting["request"]
    title, reached = response["answers"]
    relation = CORPUS[reached["proof"]["matched_on"]["relation"]]
    assert relation["target"]["type"] == "criterion"
    assert title["criterion"]["item_id"] == relation["target"]["id"]
    assert title["tier"] == "title_alias" and reached["tier"] == "relation"
    span = title["proof"]["matched_on"]["span"]
    original = next(entry["fields"]["title"] for entry in trusted["renditions"]
                    if entry["revision_id"] == span["revision_id"])
    assert response["request"]["query"] == original == "진정내시경 환자관리료 급여기준"
    assert validate_wire(response, trusted) == []


def test_graph_reached_phrase_witness_preempts_graph_row():
    response, trusted = golden_input("graph_reached_title_phrase_wins")
    assert validate_wire(response, trusted) == []
    graph, _ = golden_input("one_hop_graph_discovery")
    graph["request"] = response["request"]
    assert validate_wire(graph, trusted) == ["exact_demoted"]


@pytest.mark.parametrize(("text", "count", "unit", "per", "period", "expected"), [
    ("1회 최대 2개까지 처방", "2", "개", None, "session", False),
    ("매월 10회분(중증 환자)", "10", "회분", None, "month", True),
    ("Level Ⅰ : 1개월 2회", "2", "회", None, "month", True),
    ("회당 8개씩", "8", "개", None, "session", True),
    ("8개/1개월", "8", "개", None, "month", True),
    ("1개월당 8개", "8", "개", None, "month", True),
    ("월간 8개", "8", "개", None, "month", True),
    ("환자당 매월 8개를 인정한다", "8", "개", "환자", "month", True),
    ("환자당 12월 8개를 지급했다", "8", "개", "환자", "month", False),
    ("환자당 월 8개, 주사당 2개", "8", "개", "주사", "month", False),
    ("환자당 월 8개, 주사당 2개", "2", "개", "주사", None, True),
    ("-8개/월", "8", "개", None, "month", False),
])
def test_quantity_grammar_corpus_regressions(text, count, unit, per, period, expected):
    from drug_criteria.contracts.quantity_terms import quantity_in_span

    assert quantity_in_span({"count": count, "unit": unit, "per": per, "period": period}, text) == expected


@pytest.mark.parametrize("query", ["자471가(2)-1", "자471가(2)-1까지", "자471가(2)‐1부터"])
def test_post_parenthesis_child_is_one_code(query):
    from drug_criteria.contracts.code_tokens import code_tokens, query_has_code

    assert code_tokens(query) == ("자471가(2)-1",)
    assert not query_has_code(query, "자471가(2)")
    assert not query_has_code("자471가(2)의", "자471가(2)-1")


def test_uppercase_product_alias_code_normalizes_with_assignment():
    from drug_criteria.contracts.code_tokens import query_has_code

    assert query_has_code("W03060121까지 확인", "W03060121")


def test_unflagged_approved_alias_requires_answer():
    response, trusted = golden_input("approved_alias")
    trusted["matches"][0]["required_exact"] = False
    assert validate_wire(as_no_match(response), trusted) == ["match_missing"]


def test_snapshot_filters_proof_before_edition_start():
    from drug_criteria.contracts.ontology_checks import adapted_member

    day = "20261208"
    feed = {"verified_through": day}
    member = adapted_member("hira_drug", {"snapshot": True, "valid_from": "20261209"}, feed, day)
    assert member["proof"] == []


def test_open_fact_uses_earliest_feed_horizon():
    record, trusted = build(EXAMPLES, {"base": "tavi"})
    row = trusted["inventory"][0]
    row["feeds"] = ["mohw_benefit", "additional"]
    trusted["feeds"]["additional"] = {
        **trusted["feeds"]["mohw_benefit"], "feed": "additional", "verified_through": "20261209",
        "last_success": "20261209", "holes": [{"from": "20261209", "until": "20261209"}],
    }
    record["interval"]["end"] = None
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == []


def test_tavi_adjacent_lineage_is_reassembled_in_rendition_order():
    record, trusted = build(EXAMPLES, {"base": "tavi_lineage"})
    current = trusted["renditions"][0]
    region = current["lineage"]["text"][0]
    first, second = region["pieces"]
    middle = region["start"] + first["end"] - first["start"]
    current["lineage"]["text"] = [
        {"start": region["start"], "end": middle, "pieces": [first]},
        {"start": middle, "end": region["end"], "pieces": [second]},
    ]
    assert run_example(ONTOLOGY, CORPUS, VERIFIED, record, trusted, overlay=OVERLAY) == []


def test_graph_scope_requires_one_witness_to_satisfy_all_explicit_prefixes():
    from drug_criteria.contracts.ontology_checks import Context, Fail, check_edge

    response, trusted = golden_input("one_hop_graph_discovery")
    seed = response["answers"][0]["proof"]["matched_on"]["span"]
    entry = next(r for r in trusted["renditions"] if r["revision_id"] == seed["revision_id"])
    entry["fields"]["text"] += " 급여인정 범위"
    other = {**seed, "start": entry["fields"]["text"].rindex("급여인정 범위"), "end": len(entry["fields"]["text"])}
    rid = response["discovery"][0]["proof"]["matched_on"]["relation"]
    trusted["relation_patch"] = {rid: {"attributes": {"branch": ["2.", "2)"], "scope": {"branch": ["3."]}}}}
    ctx = Context(trusted, CORPUS, VERIFIED)
    assert ctx.branch_of(seed) == ["2.", "2)"]
    assert ctx.branch_of(other) == ["3."]
    with pytest.raises(Fail, match="graph_scope"):
        check_edge(ctx, ctx.corpus[rid], seed, response["request"]["date"], other_spans=[other])
    trusted["relation_patch"][rid]["attributes"]["scope"]["branch"] = ["2."]
    ctx = Context(trusted, CORPUS, VERIFIED)
    check_edge(ctx, ctx.corpus[rid], seed, response["request"]["date"], other_spans=[other])


def test_expired_qualifier_cannot_count_or_shadow_an_active_fact():
    from drug_criteria.contracts.ontology_checks import Context, Fail, check_ledger_qualifier, match_is_eligible, sha

    fact, trusted = build(EXAMPLES, {"base": "tavi"})
    row = trusted["inventory"][0]
    row["ledger"]["applies_basis"] = "claim_date"
    text = "1. 적용 기준 가. 청구분부터 적용"
    trusted["renditions"][0]["fields"]["text"] = text
    fact["span"].update(start=text.index("청구분"), end=len(text), field_sha256=sha(text),
                        quote_sha256=sha("청구분부터 적용"))
    fact.update(fact="applies_basis", value={"basis": "claim_date"})
    value_grant = {**trusted["grants"][0], "field": "fact.applies_basis"}
    trusted["grants"].append(value_grant)
    fact["value_grant_ref"] = content_hash(value_grant)
    expired = {**fact, "interval": {"start": "20260706", "end": "20261208"}}
    trusted["branch_facts"] = [expired]
    ctx = Context(trusted, CORPUS, VERIFIED)
    check_ledger_qualifier(ctx, row, "20261207")
    with pytest.raises(Fail, match="qualifier_missing"):
        check_ledger_qualifier(ctx, row, "20261208")
    response, wire = golden_input("child_code_navigation")
    wire["inventory"][0]["ledger"]["applies_basis"] = "claim_date"
    wire["grants"].extend(trusted["grants"])
    wire["renditions"] = trusted["renditions"]
    wire["branch_facts"] = [expired]
    assert validate_wire(response, wire) == ["qualifier_missing"]
    match = wire["matches"][0]
    assert not match_is_eligible(Context(wire, CORPUS, VERIFIED), response["request"], match)
    expired["value_grant_ref"] = "0" * 64
    trusted["branch_facts"].append(fact)
    check_ledger_qualifier(ctx, row, "20261208")
    wire["branch_facts"].append(fact)
    assert match_is_eligible(Context(wire, CORPUS, VERIFIED), response["request"], match)
    assert validate_wire(response, wire) == []


@pytest.mark.parametrize("with_lexical", [False, True])
def test_discovery_keeps_the_best_source_per_work(with_lexical):
    from drug_criteria.contracts.ontology_checks import sha

    response, trusted = golden_input("lexical_only_excludes_semantic_candidate")
    response["request"]["mode"] = "default"
    semantic = trusted["matches"][1]
    semantic["required_exact"] = True
    rendition = trusted["renditions"][1]
    query = response["request"]["query"]
    text = f"급여기준 {query}"
    rendition["fields"]["text"] = text
    span = semantic["matched_on"]["span"]
    span.update(start=text.index(query), end=len(text), field_sha256=sha(text), quote_sha256=sha(query))
    vector = trusted["grants"][1]
    if with_lexical:
        lexical = {**vector, "use": "snippet", "transform": "excerpt", "destination": "snippet_view"}
        trusted["grants"].append(lexical)
        trusted["matches"].append({**semantic, "source": "lexical", "required_exact": False})
    keys = {key: semantic[key] for key in ("series", "item_id", "revision_id", "matched_on")}
    found = {"source": "semantic", "revision_id": semantic["revision_id"],
             "criterion": {key: semantic[key] for key in ("series", "item_id")},
             "proof": {**keys, "rendition": rendition["rendition"], "grant_ref": content_hash(vector)}}
    response["discovery"] = [found]
    response["sections"].append("discovery")
    assert validate_wire(response, trusted) == (["discovery_order"] if with_lexical else [])
    if with_lexical:
        found.update(source="lexical")
        found["proof"]["grant_ref"] = content_hash(lexical)
        assert validate_wire(response, trusted) == []


GRAMMAR_FIXTURE = ROOT / "tests" / "fixtures" / "response" / "corpus_grammar_v2.json"


def eval_documents():
    yield EXAMPLES
    yield GOLDEN
    for name in ("queries_v1.jsonl", "public_search_v2.jsonl", "semantic_regression_v1.jsonl"):
        yield from (json.loads(line) for line in (ROOT / "eval" / name).read_text(encoding="utf-8").splitlines())


def grammar_strings(value, fields):
    if isinstance(value, dict):
        for key, member in value.items():
            if key in fields and isinstance(member, str):
                yield member
            elif key == "fields" and isinstance(member, dict) and "text" in fields:
                yield from (text for name, text in member.items() if name != "link" and isinstance(text, str))
            else:
                yield from grammar_strings(member, fields)
    elif isinstance(value, list):
        if len(value) == 4 and value[0] in ("record", "ctx") and isinstance(value[2], list):
            path, replacement = value[2:]
            if path and isinstance(path[-1], str) and path[-1] in fields and isinstance(replacement, str):
                yield replacement
        for member in value:
            yield from grammar_strings(member, fields)


def corpus_grammar_profile(rows):
    from drug_criteria.contracts.code_tokens import code_tokens
    from drug_criteria.contracts.quantity_terms import quantity_phrases

    evals = list(eval_documents())
    eval_titles = {title for entry in evals for title in grammar_strings(entry, {"title", "label"})}
    eval_codes = {code.upper() for title in eval_titles for code in code_tokens(title)}
    assigned_codes = {row["target"]["value"] for row in rows if row["target"]["type"] == "procedure_code"}
    public = {text for entry in evals for text in grammar_strings(entry, {"quote", "text", "expected", "title"})}
    restricted = set()
    relation_codes = set(assigned_codes)
    restricted_codes = set()
    for row in rows:
        for node in (row["subject"], row["target"]):
            relation_codes.update(code.upper() for code in code_tokens(node.get("label", "")))
        restricted.update(grammar_strings(row["attributes"], {"finding", "claim", "text", "quote"}))
        for evidence in row["evidence"]:
            quote = evidence.get("quote")
            if quote is None:
                continue
            if evidence["publication"]["mode"] == "본문 게시 가능":
                relation_codes.update(code.upper() for code in code_tokens(quote))
                public.add(quote)
            else:
                restricted_codes.update(code.upper() for code in code_tokens(quote))
                restricted.add(quote)
    assert all(code_tokens(code) and code_tokens(code) == code_tokens(f"해당 {code}에서는 확인한다")
               for code in restricted_codes)
    classified = {}
    for text in public:
        for phrase, parts in quantity_phrases(text):
            identity = json.dumps([phrase, parts], ensure_ascii=False, sort_keys=True)
            classified[identity] = [phrase, parts]
    closed = {json.dumps([phrase, parts], ensure_ascii=False, sort_keys=True)
              for text in restricted for phrase, parts in quantity_phrases(text)}
    return {
        "assigned_procedure_codes": len(assigned_codes),
        "relation_codes": sorted(relation_codes),
        "eval_title_codes": sorted(eval_codes),
        "restricted_relation_code_count": len(restricted_codes),
        "restricted_relation_code_digest": content_hash(sorted(restricted_codes)),
        "public_quantities": [classified[key] for key in sorted(classified)],
        "restricted_quantity_count": len(closed),
        "restricted_unclassified_count": sum(json.loads(entry)[1] is None for entry in closed),
        "restricted_quantity_digest": content_hash(sorted(closed)),
    }


def test_corpus_code_tokens_round_trip_with_particles_and_children():
    from drug_criteria.contracts.code_tokens import code_tokens, normalize_code, query_has_code

    fixture = read_json(GRAMMAR_FIXTURE)
    codes = set(fixture["relation_codes"]) | set(fixture["eval_title_codes"])
    assert fixture["assigned_procedure_codes"] == 822
    for code in codes:
        expected = (normalize_code(code),)
        assert code_tokens(code) == expected, code
        for particle in ("이", "까지", "에서는", "의"):
            assert code_tokens(f"해당 {code}{particle} 확인된다") == expected, (code, particle)
        assert not query_has_code(f"{code}-1의", code), code
        assert not query_has_code(code, f"{code}-1"), code
    for child in codes:
        for end in range(1, len(child)):
            parent = child[:end]
            if parent in codes:
                assert not query_has_code(child, parent), (child, parent)
                assert not query_has_code(parent, child), (parent, child)


def test_corpus_quantity_phrases_round_trip():
    from drug_criteria.contracts.quantity_terms import quantity_phrases

    fixture = read_json(GRAMMAR_FIXTURE)
    phrases = {}
    for phrase, parts in fixture["public_quantities"]:
        if parts is not None:
            phrases.setdefault(phrase, []).append(parts)
    for phrase, options in phrases.items():
        assert list(quantity_phrases(phrase)) == [(phrase, parts) for parts in options], phrase
