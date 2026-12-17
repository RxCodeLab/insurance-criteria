import json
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


def test_graph_scope_uses_the_citation_branch():
    response, trusted = golden_input("one_hop_graph_discovery")
    from drug_criteria.contracts.ontology_checks import Context, Fail, check_edge

    seed = response["answers"][0]["proof"]["matched_on"]["span"]
    relation = CORPUS[response["discovery"][0]["proof"]["matched_on"]["relation"]]
    title_span = {**seed, "field": "title"}
    ctx = Context(trusted, CORPUS, VERIFIED)
    with pytest.raises(Fail, match="graph_scope"):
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
    answer = response["answers"][0]
    matched = answer["proof"]["matched_on"]
    relation = deepcopy(CORPUS[matched["relation"]])
    relation["target"] = {"type": "document", "id": "자223"}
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
    assert validate_wire(response, trusted) == ["relation_target"]


def test_relation_reached_criterion_must_be_in_force():
    from drug_criteria.contracts.ontology_checks import Context, Fail, check_relation_answer

    response, trusted = golden_input("dated_relation_proof")
    proof = response["answers"][0]["proof"]
    relation = deepcopy(CORPUS[proof["matched_on"]["relation"]])
    reached = {**trusted["inventory"][0], "item_id": "자223", "revision_id": "a" * 16,
               "ledger": {"valid_from": "20240101", "valid_to": "20261201"}}
    trusted["inventory"].append(reached)
    relation["target"] = {"type": "criterion", "series": reached["series"], "id": "자223"}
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
        if index < 10:
            record["discovery"].append(found)
    record["answers"][0]["proof"]["rendition"] = record["answers"][0]["proof"]["matched_on"]["span"]["rendition"]
    record.update(spec_version=SPEC["version"],sections=["answers","discovery"],uncovered_feeds=[])
    assert validate_wire(record, trusted) == []
    record["discovery"].pop()
    assert validate_wire(record, trusted) == ["match_missing"]


def test_real_relation_corpus_matches_s8_pins():
    from collections import Counter

    snapshots = (ROOT / "data" / "relations",
                 ROOT.parent / "runtime" / "s5-ci-main.mbv2okzD" / "data" / "relations")
    directory = next((path for path in snapshots if (path / "relations.jsonl").exists()), None)
    if directory is None:
        pytest.skip("pinned relation snapshot is absent")
    files = tuple((directory / name).read_bytes() for name in ("relations.jsonl", "verification.jsonl"))
    rows, verification = ([json.loads(line) for line in data.splitlines()] for data in files)
    assert corpus_gate(rows, verification, raw_files=files)
    ids = {entry["id"] for entry in verification}
    assert Counter(row["kind"] for row in rows if row["id"] not in ids) == {"candidate": 565, "mentions": 217}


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
