from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest

from drug_criteria.cli.rebuild_permit_link_coverage import ProductCrosswalk, coverage_receipt
from drug_criteria.search.permit_links import _number_text, compile_rules, link_product
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, _amount_ratio, _matches_active_mass, apply_permit_link,
    normalize_product_identity,
)
from drug_criteria.sources.mfds import client
from drug_criteria.storage.product_identity import (
    CONTRACT, DETAIL_CACHE, DETAIL_PINS, _read_details,
)


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
EVAL = ROOT / "eval"
CATALOGUE_DAY = "20261216"
RULES = compile_rules(json.loads(CONTRACT.read_bytes()), PRODUCT_FORMS["denominator_units"])
SCHEMA = json.loads(CONTRACT.with_name("permit_link.schema.json").read_bytes())
VALIDATOR = Draft202012Validator(SCHEMA)
FIXTURE = Path(__file__).with_name("fixtures") / "permit_links" / "meccol.json"
MOIETY = "metoclopramide"
ALIASES = {"메토클로프라미드염산염": MOIETY, "메토클로프라미드염산염수화물": MOIETY,
           "메토클로프라미드": MOIETY}


@pytest.fixture
def meccol():
    case = json.loads(FIXTURE.read_bytes())
    pins, _ = _read_details(DATA / DETAIL_PINS)
    permit = pins[case["permit_seq"]] | {"moieties": [MOIETY], "component_aliases": ALIASES}
    return case["row"], permit


def classify(row, permits, *, moieties=(MOIETY,), clinical=None, form=None, observed_on=CATALOGUE_DAY,
             aliases=ALIASES):
    identity = normalize_product_identity(row, catalogue_codes={row["mdsCd"]}, moieties=moieties)
    if clinical is not None:
        identity["clinical_route"] = clinical
    if form is not None:
        identity["form"] = form
    outcome = link_product(row, identity, permits, observed_on, aliases, RULES)
    for link in outcome["links"]:
        VALIDATOR.validate(link)
    return apply_permit_link(identity, outcome), outcome


def test_exact_meccol_link_requires_all_compatibility_checks(meccol):
    row, permit = meccol
    identity, outcome = classify(row, [permit])
    link, = outcome["links"]
    assert outcome["status"] == "exact" and link["item_seq"] == "199500497"
    assert {check["state"] for check in link["compatibility"]} == {"agree"}
    assert identity["strengths"][0]["basis"] == "salt"
    assert link["observations"]["catalogue_on"] == "20261216"
    assert link["observations"]["permit_on"] == "20261217"
    assert link["validity"] is None


@pytest.mark.parametrize("code", ["650500090", "A04950021"])
def test_barcodes_and_successors_do_not_supply_historical_edi(meccol, code):
    row, permit = meccol
    _, result = classify(dict(row, mdsCd=code, chgAfMdsCd="650500091"),
                         [dict(permit, edi_code=code)])
    assert result["status"] == "unlinked" and result["links"] == []
    assert result["reasons"] == ["historical_edi_unproven"]


@pytest.mark.parametrize(("updates", "reason"), [
    ({"entp_name": "다른제약"}, "maker_disagree"),
    ({"material": "총량 : 1mL 중|성분명 : 메토클로프라미드염산염수화물|분량 : 6|단위 : 밀리그램"}, "strengths_disagree"),
    ({"item_name": "같은성분다른브랜드주"}, "name_core_disagree"),
    ({"edi_code": "650500097"}, "edi_disagree"),
    ({"moieties": ["unrelated moiety"]}, "moieties_disagree"),
])
def test_each_mismatched_permit_field_denies_exact(meccol, updates, reason):
    row, permit = meccol
    _, result = classify(row, [permit | updates])
    assert result["status"] == "conflict"
    assert reason in result["reasons"]
    assert result["links"][0]["item_seq"] == permit["item_seq"]
    assert result["identity_updates"] == {}


def test_missing_component_amount_is_ambiguous(meccol):
    row, permit = meccol
    _, result = classify(row, [permit | {"material": ""}])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["strengths_missing"]
    assert result["identity_updates"] == {}


@pytest.mark.parametrize(("kwargs", "reason"), [
    ({"clinical": "oral"}, "route_disagree"),
    ({"form": "TB"}, "form_disagree"),
])
def test_route_or_form_conflict_retains_candidate_without_exactness(meccol, kwargs, reason):
    row, permit = meccol
    _, result = classify(row, [permit], **kwargs)
    assert result["status"] == "conflict"
    assert result["links"][0]["item_seq"] == permit["item_seq"]
    assert reason in result["reasons"]


def test_price_start_alone_yields_no_validity_interval(meccol):
    row, permit = meccol
    _, result = classify(dict(row, adtStaDd="20261217"), [dict(permit, permit_date="", observed_on=None)])
    assert result["status"] == "exact"
    assert result["links"][0]["validity"] is None


def test_validity_is_only_the_day_observed_on_both_sources(meccol):
    row, permit = meccol
    _, result = classify(row, [permit], observed_on=permit["observed_on"])
    validity = result["links"][0]["validity"]
    assert validity["valid_from"] == validity["valid_through"] == "20261217"
    assert row["adtStaDd"] != validity["valid_from"]


def test_deletion_or_cancellation_blocks_interval_even_on_observation_day(meccol):
    row, permit = meccol
    _, deleted = classify(dict(row, payTpNm="삭제"), [permit], observed_on=permit["observed_on"])
    _, cancelled = classify(row, [dict(permit, cancel_date=permit["observed_on"])],
                            observed_on=permit["observed_on"])
    assert all(result["links"][0]["validity"] is None for result in (deleted, cancelled))


def test_multiple_edi_candidates_cannot_produce_an_exact_link(meccol):
    row, permit = meccol
    _, result = classify(row, [permit, dict(permit, item_seq="199500498", entp_name="다른제약")])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["multiple_permits"]
    assert {link["item_seq"] for link in result["links"]} == {"199500497", "199500498"}
    assert {link["status"] for link in result["links"]} == {"ambiguous"}
    assert "maker_disagree" in result["links"][1]["reasons"]
    assert not result["identity_updates"]


def test_base_and_salt_match_after_unit_conversion(meccol):
    row, permit = meccol
    for replacement, basis in [("0.01g/2mL", "salt"), ("8462μg/2mL", "base")]:
        identity, result = classify(dict(row, itmNm=row["itmNm"].replace("10mg/2mL", replacement)), [permit])
        assert result["status"] == "exact"
        assert identity["strengths"][0]["basis"] == basis


def test_decimal_evidence_preserves_exact_display_precision():
    amount = Fraction(1, 2**100)
    assert Fraction(_number_text(amount)) == amount


def test_iu_and_units_require_an_explicit_moiety_equivalence(meccol):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"].replace("10mg/2mL", "10단위/2mL"))
    material = "총량 : 1mL 중|성분명 : 성분|분량 : 5|단위 : IU"
    for moiety, status in [(MOIETY, "ambiguous"), ("human insulin", "exact")]:
        aliases = dict.fromkeys((*ALIASES, "성분"), moiety)
        _, result = classify(row, [dict(permit, material=material, moieties=[moiety], component_aliases=aliases)],
                             moieties=(moiety,), aliases=aliases)
        assert result["status"] == status


def test_every_component_needs_its_own_comparable_amount(meccol):
    row, permit = meccol
    material = (permit["material"] + ";총량 : 1mL 중|성분명 : 검토성분|분량 : 10|단위 : 밀리그램")
    aliases = {**ALIASES, "검토성분": "second component"}
    permit = dict(permit, material=material, moieties=[MOIETY, "second component"], component_aliases=aliases)
    row = dict(row, itmNm=row["itmNm"][:-1] + "+ 검토성분 20mg/2mL)")
    for amount, status in [("20mg", "exact"), ("21mg", "conflict")]:
        modified = dict(row, itmNm=row["itmNm"].replace("20mg", amount))
        _, result = classify(modified, [permit], moieties=(MOIETY, "second component"), aliases=aliases)
        assert result["status"] == status


def test_unmatched_extra_product_component_never_produces_exactness(meccol):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"][:-1] + "+ 다른성분 15mg/2mL)")
    _, result = classify(row, [permit])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["strengths_missing"]


def test_rectal_fallback_does_not_upgrade_route_agreement():
    permits, _ = _read_details(DATA / DETAIL_PINS)
    permit = permits["199504245"] | {"moieties": ["budesonide"], "component_aliases": {}}
    row = {"mdsCd": "641606380", "itmNm": permit["item_name"], "mnfEntpNm": permit["entp_name"],
           "gnlNmCd": "119501CMS", "injcPthNm": "외용"}
    identity, result = classify(row, [permit], moieties=("budesonide",))
    assert identity["clinical_route"] == "rectal"
    assert result["status"] != "exact" and "route_missing" in result["reasons"]


def test_medical_gas_package_comes_from_permit_only(meccol):
    row, permit = meccol
    row = dict(row, mdsCd="699917050", itmNm="아산화질소", unit="L", nomNm="45")
    permit = dict(permit, edi_code=row["mdsCd"], item_name=row["itmNm"], package="20L/실린더")
    untreated, missing = classify(row, [])
    linked, _ = classify(row, [permit])
    assert "package" not in untreated and missing["identity_updates"] == {"package": None}
    assert linked["package"] == permit["package"]


def test_active_mass_per_sachet_does_not_become_a_package(meccol):
    row, _ = meccol
    row = dict(row, mdsCd="664001681", itmNm="에픽콜레스티라민현탁용산4그램_(4g/1포)",
               gnlNmCd="132301APD", injcPthNm="내복", unit="g/포", nomNm="4")
    identity, result = classify(row, [], moieties=())
    assert "package" not in identity
    assert result["identity_updates"] == {"package": None}


def test_p2a_counted_bare_volume_retains_the_pack_count():
    row = {"mdsCd": "650100640", "itmNm": "검토액", "unit": "mL", "nomNm": "10(2)"}
    identity = normalize_product_identity(row, catalogue_codes={row["mdsCd"]})
    assert identity["package"] == "10 mL × 2"


def test_p2a_same_unit_annotation_alone_is_not_active_mass():
    assert not _matches_active_mass("30", "g", "검토연고30g", "검토연고30g(검토성분)", PRODUCT_FORMS)


@pytest.mark.parametrize(("label", "suffix"), [
    ({"amount": "10", "per": "1 mL"}, {"amount": "300"}),
    ({"amount": "300"}, {"amount": "300", "per": "30 mL"}),
])
def test_p2a_strength_uses_fill_volume_instead_of_multiplied_pack(label, suffix):
    component = {"moiety": MOIETY, "unit": "mg"}
    assert _amount_ratio(component | label, component | suffix, "30 mL × 2",
                         PRODUCT_FORMS["strength_policy"]) == Fraction(1)


def test_receipt_reconciles_statuses_and_p2a_cohort():
    receipt = json.loads((EVAL / "permit_link_coverage.json").read_bytes())
    assert sum(receipt["rows_by_status"].values()) == receipt["rows"] == 94_437
    assert receipt["links_without_permit_record"] == 0
    assert receipt["linked_rows"] == receipt["rows"] - receipt["rows_by_status"]["unlinked"]
    counts = receipt["p2a_basis_cohort"]["counts"]
    assert (counts["급여"]["total"], counts["other"]["total"]) == (383, 659)
    assert sum(group.get("unknown", 0) + group.get("resolved", 0) for group in counts.values()) == 1_042
    assert sum(group.get("unknown", 0) for group in counts.values()) == len(receipt["p2a_basis_cohort"]["unresolved_codes"])


def test_receipt_rebuild_with_pinned_inputs():
    receipt = json.loads((EVAL / "permit_link_coverage.json").read_bytes())
    inputs = receipt["inputs"]
    manifest = json.loads((DATA / "hira_products.manifest.json").read_bytes())
    moved = []
    if (manifest["sha256"], manifest["fetched_on"]) != (inputs["catalogue_sha256"], inputs["catalogue_on"]):
        moved.append("HIRA catalogue snapshot")
    for path, field, name in [(DATA / DETAIL_CACHE, "api_detail_cache_sha256", "private MFDS API cache"),
                              (DATA / DETAIL_PINS, "api_pins_sha256", "MFDS API pins")]:
        digest = sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if digest != inputs[field]:
            moved.append(name)
    if moved:
        pytest.skip("P2b receipt pinned to earlier inputs (" + ", ".join(moved) + ")")
    crosswalk = ProductCrosswalk(DATA)
    if crosswalk.inputs["tracked_permits_sha256"] != inputs["tracked_permits_sha256"]:
        pytest.skip("P2b receipt pinned to earlier inputs (tracked MFDS permit evidence)")
    cohort = json.loads((EVAL / "permit_link_basis_cohort.json").read_bytes())
    assert coverage_receipt(crosswalk, cohort) == receipt


def test_detail_cache_page_overlap_is_rejected(monkeypatch):
    monkeypatch.setattr(client, "UNIVERSE_PAGE_SIZE", 1)
    monkeypatch.setattr(client, "fetch_page", lambda *_, **__: {
        "totalCount": 2, "items": [{"ITEM_SEQ": "200000001", "EDI_CODE": "650500091"}],
    })
    with pytest.raises(RuntimeError, match="repeated"):
        client.collect_permit_link_details("fake-key", {"650500091"})
