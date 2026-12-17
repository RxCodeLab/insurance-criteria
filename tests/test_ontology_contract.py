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
