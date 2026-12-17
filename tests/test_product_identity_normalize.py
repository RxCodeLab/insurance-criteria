import json
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest

from drug_criteria.contracts.source_authorization import REPOSITORY_FIXTURE_FIELDS, SOURCE_POLICY
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, _clinical_route, normalize_product_identity, product_identity_coverage,
)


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
    "680900180": ("edoxaban",),
    "641502670": ("rosuvastatin",),
    "646901470": ("hydromorphone",),
    "648504570": ("oxaliplatin",),
    "659700450": ("epirubicin",),
    "645001301": ("mycophenolate mofetil",),
    "643306751": ("mycophenolate mofetil",),
    "668100760": ("paclitaxel",),
    "644305860": ("ketamine",),
    "642506820": ("epoetin alfa",),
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
    norepinephrine = identity("664600111")
    base, = norepinephrine["strengths"]
    salt, = norepinephrine["strength_evidence"]
    assert (base["amount"], base["basis"], base["per"], base["package"], base["certainty"]) == (
        "4", "base", "4 mL", "4 mL/앰플", "reviewed",
    )
    assert (salt["amount"], salt["basis"], salt["substance"]) == (
        "8", "salt", "노르에피네프린타르타르산염수화물",
    )
    tiotropium = identity("653500530")
    assert tiotropium["strengths"][0]["amount"] == "0.018"
    assert tiotropium["strength_evidence"][0]["amount"] == "0.0225"
    donepezil = identity("053600740")
    assert donepezil["strengths"][0]["amount"] == "5"
    assert donepezil["strengths"][0]["substance"] == "도네페질염산염"
    assert donepezil["strength_evidence"][0]["amount"] == "5.215"
    assert identity("626900441")["strengths"][0]["per"] == "1 mL"
    for code in ("649508641", "A02100232", "644912790", "650003141"):
        assert identity(code)["strengths"] == "unknown"
    assert identity("650003141")["moieties"] == ["fluticasone", "umeclidinium", "vilanterol"]


def test_label_suffix_disagreements():
    edoxaban = identity("680900180")
    assert edoxaban["strengths"][0]["amount"] == "30"
    assert edoxaban["strength_evidence"][0]["amount"] == "40.41"
    assert edoxaban["strength_evidence"][0]["substance"] == "에독사반토실산염수화물"
    assert identity("641502670")["strengths"][0]["amount"] == "5"
    typo = identity("646901470")
    assert typo["strengths"] == "unknown"
    assert typo["strength_review"] == "implausible_salt_ratio"
    assert {value["amount"] for value in typo["strength_evidence"]} == {"4", "4360"}
    row = dict(ROWS["664600111"], mdsCd="111111111")
    unresolved = normalize_product_identity(row, catalogue_codes=ROWS.keys(), moieties=["norepinephrine"])
    assert unresolved["strengths"] == "unknown"
    assert unresolved["strength_evidence"][0]["amount"] == "8"


@pytest.mark.parametrize(("code", "package"), [
    ("648504570", "40 mL/병"), ("659700450", "50 mL/병"), ("668100760", "25 mL/병"),
    ("644305860", "20 mL/병"), ("642506820", "0.6 mL/관"),
])
def test_package_uses_quantity_in_nomnm(code, package):
    result = identity(code)
    assert result["package"] == package
    assert result["strengths"][0]["package"] == package
    assert result["strengths"][0]["per"] == "1 mL"


def test_concentration_and_explicit_volume_are_independent():
    for code, package in (("648504570", "40 mL/병"), ("659700450", None)):
        row = {key: value for key, value in ROWS[code].items() if key != "nomNm"}
        result = normalize_product_identity(row, catalogue_codes=ROWS.keys(), moieties=MOIETIES[code])
        assert result.get("package") == package
        assert result["strengths"][0]["per"] == "1 mL"
    assert identity("A02100232")["package"] == "1000 mL"


@pytest.mark.parametrize("code", ["645001301", "643306751"])
def test_reconstituted_concentration_keeps_total_active_amount(code):
    strengths = identity(code)["strengths"]
    assert [(value["role"], value["amount"], value["per"]) for value in strengths] == [
        ("reconstituted_concentration", "1000", "5 mL"), ("total_active_amount", "34980", "1 병"),
    ]


def test_longest_token_first_with_reordered_contract_and_billing_guard():
    table = dict(PRODUCT_FORMS, route_tokens=list(reversed(PRODUCT_FORMS["route_tokens"])))
    assert _clinical_route("약질좌제", "외용", "SP", "", table) == "vaginal"
    assert _clinical_route("약질연질캅셀", "내복", "CS", "", table) == "oral"
    assert _clinical_route("제품투석", "내복", "IS", "", table) == "unknown"


def test_unmapped_standard_form_preserves_raw_suffix_for_review():
    result = identity("640002490")
    assert (result["code_format"], result["form"], result["form_review"]) == ("standard9", "unknown", True)
    assert result["raw"]["ingredient_code"].endswith("TH")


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
        for dimension in ("route", "form", "strength"):
            assert counts[f"known_{dimension}"] + counts[f"unknown_{dimension}"] == counts["rows"]
            assert counts[f"review_{dimension}"] <= counts[f"unknown_{dimension}"]


def test_coverage_counts_unknowns_per_status():
    rows = [dict(ROWS["664600111"], payTpNm="급여"), dict(ROWS["A00301131"], payTpNm="삭제"),
            dict(ROWS["W00280071"], payTpNm="삭제")]
    assert product_identity_coverage(rows, MOIETIES) == {
        "급여": {"rows": 1, "unknown_route": 0, "unknown_form": 0, "unknown_strength": 0, "unknown_moieties": 0,
               "known_route": 1, "known_form": 1, "known_strength": 1,
               "review_route": 0, "review_form": 0, "review_strength": 0},
        "삭제": {"rows": 2, "unknown_route": 2, "unknown_form": 1, "unknown_strength": 2, "unknown_moieties": 2,
               "known_route": 0, "known_form": 1, "known_strength": 0,
               "review_route": 2, "review_form": 0, "review_strength": 0},
    }


def test_fixture_rows_carry_only_granted_catalogue_fields():
    assert SOURCE_POLICY["hira-product-catalogue"]["reuse"].startswith("공공누리 제1유형")
    allowed = REPOSITORY_FIXTURE_FIELDS["hira-product-catalogue"]
    for path in sorted((Path(__file__).parent / "fixtures" / "product_identity").glob("*.json")):
        for case in json.loads(path.read_text(encoding="utf-8")):
            assert set(case.get("row") or {}) <= allowed, (path.name, sorted(set(case["row"]) - allowed))


def test_ungranted_catalogue_field_is_rejected():
    assert {"mxCprc", "sbstPsblTpNm", "mnfEntpNm"}.isdisjoint(REPOSITORY_FIXTURE_FIELDS["hira-product-catalogue"])
    assert set(REPOSITORY_FIXTURE_FIELDS) <= set(SOURCE_POLICY)
