import json
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest

from drug_criteria.search.product_identity_normalize import normalize_product_identity, product_identity_coverage


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/product_identity"
SCHEMA = json.loads((ROOT / "drug_criteria/contracts/product_identity.schema.json").read_bytes())
ROUTES = json.loads((FIXTURES / "routes.json").read_bytes())
LOST_EXACT = json.loads((FIXTURES / "lost_exact.json").read_bytes())
OTHER = json.loads((FIXTURES / "other.json").read_bytes())
ROWS = {case["row"]["mdsCd"]: case["row"] for case in ROUTES + LOST_EXACT + OTHER}
MOIETIES = {
    "A02100232": ("water for injection",),
    "644912790": ("water for injection",),
    "664600110": ("norepinephrine",),
    "664600111": ("norepinephrine",),
    "649508641": ("bdde cross linked sodium hyaluronate gel",),
    "053600740": ("donepezil",),
    "053600750": ("donepezil",),
    "626900441": ("glatiramer",),
    "650003141": ("vilanterol", "fluticasone", "umeclidinium"),
    "052400761": ("hyaluronate",),
    "641100300": ("clotrimazole",),
    "653500530": ("tiotropium",),
}


def identity(code):
    record = normalize_product_identity(ROWS[code], catalogue_codes=ROWS.keys(), moieties=MOIETIES.get(code, ()))
    Draft202012Validator(SCHEMA).validate(record)
    return record


@pytest.mark.parametrize("case", ROUTES + LOST_EXACT, ids=[case["row"]["mdsCd"] for case in ROUTES + LOST_EXACT])
def test_catalogue_routes(case):
    result = identity(case["row"]["mdsCd"])
    assert result["billing_route"] == case["row"]["injcPthNm"]
    assert result["clinical_route"] == case["route"]
    assert result.get("route_review", False) == (case["route"] == "unknown")


def test_lost_exact_pair_coverage():
    assert len({(case["query"], case["criterion"]) for case in LOST_EXACT}) == 23


def test_form_and_raw_metadata():
    eye = identity("052400761")
    assert eye["raw"]["ingredient_code"] == "530054COS"
    assert (eye["code_format"], eye["form"]) == ("standard9", "OS")
    legacy = identity("A00301131")
    assert (legacy["code_format"], legacy["form"]) == ("legacy8", "unknown")
    norepinephrine = identity("664600111")
    assert norepinephrine["raw"]["meftDivNo"] == "245"
    assert "meftDivNo" not in norepinephrine
    assert norepinephrine["moieties"] == ["norepinephrine"]
    assert identity("A02100232")["form"] == identity("644912790")["form"] == "IS"


def test_strengths_keep_dimensions_and_source():
    assert identity("664600111")["strengths"] == [{
        "moiety": "norepinephrine", "amount": "8", "unit": "mg", "basis": "unknown", "per": "4 mL",
        "package": "4 mL/앰플", "certainty": "parsed", "source": "HIRA getDgamtList.itmNm suffix",
    }]
    assert identity("653500530")["strengths"][0]["amount"] == "0.0225"
    assert identity("053600740")["strengths"][0]["amount"] == "5.215"
    assert identity("626900441")["strengths"][0]["per"] == "1 mL"
    for code in ("649508641", "A02100232", "644912790", "650003141"):
        assert identity(code)["strengths"] == "unknown"
    assert identity("650003141")["moieties"] == ["fluticasone", "umeclidinium", "vilanterol"]


def test_succession_uses_source_fields():
    existing = identity("664600110")
    assert (existing["code_successor"], existing["successor_reason"], existing["dangling"]) == (
        "664600111", "chgAfMdsCd", False,
    )
    self_ref = identity("649807530")
    assert self_ref["raw"]["chgAfMdsCd"] == self_ref["insurance_code"]
    assert self_ref["code_successor"] is None
    assert self_ref["successor_reason"] == "self"
    missing = identity("058800091")
    assert (missing["code_successor"], missing["successor_reason"], missing["dangling"]) == (
        "653405560", "chgAfMdsCd", True,
    )
    assert identity("A02100232")["code_successor"] is None


def test_catalogue_coverage_reconciles_with_manifest():
    measurement = json.loads((ROOT / "eval/product_identity_coverage.json").read_bytes())
    manifest = json.loads((ROOT / "data/hira_products.manifest.json").read_bytes())
    assert measurement["catalogue_sha256"] == manifest["sha256"]
    by_status = measurement["counts_by_payTpNm"]
    assert set(by_status) == {"급여", "급여정지", "미생산", "보훈급여", "비급여", "삭제", "산정불가", "임의불가"}
    assert sum(counts["rows"] for counts in by_status.values()) == manifest["totalCount"] == measurement["catalogue_row_count"]
    for counts in by_status.values():
        assert all(0 <= counts[field] <= counts["rows"] for field in
                   ("unknown_route", "unknown_form", "unknown_strength", "unknown_moieties"))


def test_coverage_counts_unknowns_per_status():
    rows = [dict(ROWS["664600111"], payTpNm="급여"), dict(ROWS["A00301131"], payTpNm="삭제"),
            dict(ROWS["W00280071"], payTpNm="삭제")]
    assert product_identity_coverage(rows, MOIETIES) == {
        "급여": {"rows": 1, "unknown_route": 0, "unknown_form": 0, "unknown_strength": 0, "unknown_moieties": 0},
        "삭제": {"rows": 2, "unknown_route": 2, "unknown_form": 1, "unknown_strength": 2, "unknown_moieties": 2},
    }
