from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError
import pytest

from drug_criteria.cli.rebuild_permit_link_coverage import coverage_receipt
from drug_criteria.search.permit_crosswalk import ProductCrosswalk, _named_substances
from drug_criteria.search.permit_links import _form, _number_text, _route, compile_rules, link_product
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, _amount_ratio, _matches_active_mass, apply_permit_link,
    normalize_product_identity,
)
from drug_criteria.sources.mfds import client
from drug_criteria.storage.product_identity import (
    CONTRACT, DETAIL_CACHE, DETAIL_PINS, _read_details, read_permit_link_inputs,
)


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
EVAL = ROOT / "eval"
CATALOGUE_DAY = "20261216"
RULES = compile_rules(json.loads(CONTRACT.read_bytes()), PRODUCT_FORMS["denominator_units"],
                      PRODUCT_FORMS["strength_policy"]["salt_markers"])
SCHEMA = json.loads(CONTRACT.with_name("permit_link.schema.json").read_bytes())
VALIDATOR = Draft202012Validator(SCHEMA)
ARTIFACT_SCHEMA = json.loads(CONTRACT.with_name("permit_link_artifacts.schema.json").read_bytes())
FIXTURE = Path(__file__).with_name("fixtures") / "permit_links" / "meccol.json"
MOIETY = "metoclopramide"
ALIASES = {"메토클로프라미드염산염": MOIETY, "메토클로프라미드염산염수화물": MOIETY,
           "메토클로프라미드": MOIETY}
SUBSTANCES = {
    "메토클로프라미드": MOIETY,
    "메토클로프라미드염산염": "metoclopramide hydrochloride",
    "메토클로프라미드염산염수화물": "metoclopramide hydrochloride hydrate",
    "메토클로프라미드수화물": "metoclopramide hydrate",
    "검토성분": "second component",
    "성분": "test substance",
}
HYDRATE_OFFER = "메토클로프라미드염산염수화물, "


@pytest.fixture
def meccol():
    case = json.loads(FIXTURE.read_bytes())
    pins, _ = _read_details(DATA / DETAIL_PINS)
    permit = pins[case["permit_seq"]] | {"moieties": [MOIETY], "component_aliases": ALIASES}
    return case["row"], permit


def classify(row, permits, *, moieties=(MOIETY,), clinical=None, form=None, observed_on=CATALOGUE_DAY,
             aliases=ALIASES, substance_keys=None):
    identity = normalize_product_identity(row, catalogue_codes={row["mdsCd"]}, moieties=moieties)
    if clinical is not None:
        identity["clinical_route"] = clinical
    if form is not None:
        identity["form"] = form
    keys = SUBSTANCES if substance_keys is None else substance_keys
    outcome = link_product(row, identity, permits, observed_on, aliases, RULES, substance_keys=keys)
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


def test_future_price_start_is_the_only_bar_to_an_interval(meccol):
    row, permit = meccol
    day = permit["observed_on"]
    _, observed = classify(dict(row, adtStaDd=day), [permit], observed_on=day)
    _, future = classify(dict(row, adtStaDd="20261218"), [permit], observed_on=day)
    assert observed["links"][0]["validity"]["valid_from"] == day
    assert future["status"] == "exact" and future["links"][0]["validity"] is None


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
        annotated = row["itmNm"].replace(HYDRATE_OFFER, "").replace("10mg/2mL", replacement)
        identity, result = classify(dict(row, itmNm=annotated), [permit])
        assert result["status"] == "exact"
        assert identity["strengths"][0]["basis"] == basis


def test_named_hydrate_cannot_match_a_free_moiety_amount(meccol):
    row, permit = meccol
    hydrate_offer = dict(row, itmNm=row["itmNm"].replace("10mg/2mL", "8462μg/2mL"))
    _, result = classify(hydrate_offer, [permit])
    assert result["status"] == "conflict"
    assert result["reasons"] == ["strengths_disagree"]
    assert not result["links"][0]["strength_basis"]
    free_offer = dict(hydrate_offer, itmNm=hydrate_offer["itmNm"].replace(HYDRATE_OFFER, "메토클로프라미드, "))
    identity, result = classify(free_offer, [permit])
    assert result["status"] == "exact"
    assert identity["strengths"][0]["basis_substance"] == MOIETY


def test_permit_bilingual_pair_resolves_a_named_offer_despite_global_variant(meccol):
    row, permit = meccol
    local = {"메토클로프라미드염산염수화물": "metoclopramide hydrochloride hydrate"}
    permit = dict(permit, substance_keys=local)
    global_variant = SUBSTANCES | {"메토클로프라미드염산염수화물": "metoclopramide hydrochloride monohydrate"}
    identity, result = classify(row, [permit], substance_keys=global_variant)
    assert result["status"] == "exact"
    assert identity["strengths"][0]["basis_substance"] == local["메토클로프라미드염산염수화물"]


def _synthetic_crosswalk(row, permit):
    code = row["mdsCd"]
    product = {"insurance_code": code, "name": row["itmNm"], "ingredient_code": row["gnlNmCd"],
               "source_fields": row, "coverage": "급여", "effective_date": CATALOGUE_DAY}
    return ProductCrosswalk({code: product}, {permit["item_seq"]: permit},
                            {"catalogue_on": CATALOGUE_DAY}, json.loads(CONTRACT.read_bytes()))


def test_korean_amlodipine_statement_resolves_to_base_from_bilingual_pair(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토정5mg(암로디핀베실산염)_(6.944mg/1정)", gnlNmCd="123401ATB",
               injcPthNm="내복", unit="정", nomNm="1")
    permit = dict(permit, item_name="검토정5mg(암로디핀베실산염)", chart="흰색의 정제",
                  usage="경구로 투여한다.", main_item_ingr="암로디핀베실산염",
                  main_item_ingr_eng="Amlodipine Besylate",
                  material="총량 : 1정 중|성분명 : 암로디핀베실산염|분량 : 6.944|단위 : 밀리그램|성분정보 : 암로디핀으로서 5mg")
    identity, result = _synthetic_crosswalk(row, permit).product(row["mdsCd"])
    assert result["status"] == "exact"
    assert (identity["strengths"][0]["basis"], identity["strengths"][0]["basis_substance"]) == ("base", "amlodipine")


@pytest.mark.parametrize(("name", "english", "moiety"), [
    ("리바록사반(미분화)", "Rivaroxaban Micronized", "rivaroxaban"),
    ("은행엽건조엑스", "Ginkgo Biloba Leaf Dried Extract", "ginkgo biloba leaf extract"),
    ("은행엽엑스", "Ginkgo Leaf Extract", "ginkgo biloba leaf extract"),
])
def test_physical_form_and_extract_spellings_are_base(meccol, name, english, moiety):
    row, permit = meccol
    label = name.partition("(")[0]
    row = dict(row, itmNm=f"검토정10mg({label})_(10mg/1정)", gnlNmCd="123401ATB",
               injcPthNm="내복", unit="정", nomNm="1")
    permit = dict(permit, item_name=row["itmNm"].split("_(")[0], chart="정제",
                  usage="경구로 투여한다.", main_item_ingr=name, main_item_ingr_eng=english,
                  material=f"총량 : 1정 중|성분명 : {name}|분량 : 10|단위 : 밀리그램")
    crosswalk = _synthetic_crosswalk(row, permit)
    identity, result = crosswalk.product(row["mdsCd"])
    assert result["status"] == "exact"
    strength = identity["strengths"][0]
    assert (strength["basis"], strength["basis_substance"]) == ("base", moiety)


@pytest.mark.parametrize(("bare", "label", "english", "canonical"), [
    ("리바록사반", "리바록사반미분화", "Rivaroxaban", "rivaroxaban"),
    ("은행엽엑스", "은행엽건조엑스", "Ginkgo Leaf Extract", "ginkgo biloba leaf extract"),
    ("애엽이소프로판올연조엑스", "애엽이소프로판올연조엑스",
     "Artemisiae Argyi Folium Isopropanol Soft Extract",
     "artemisiae argyi folium isopropanol extract"),
])
def test_qualified_offer_and_canonical_substance_share_one_normalization(meccol, bare, label, english, canonical):
    row, permit = meccol
    row = dict(row, itmNm=f"검토정10mg({bare})_({label}, 10mg/1정)", gnlNmCd="123401ATB",
               injcPthNm="내복", unit="정", nomNm="1")
    permit = dict(permit, item_name=f"검토정10mg({bare})", chart="정제",
                  usage="경구로 투여한다.", main_item_ingr=bare, main_item_ingr_eng=english,
                  material=f"총량 : 1정 중|성분명 : {bare}|분량 : 10|단위 : 밀리그램")
    identity, result = _synthetic_crosswalk(row, permit).product(row["mdsCd"])
    assert result["status"] == "exact"
    assert (identity["strengths"][0]["basis"], identity["strengths"][0]["basis_substance"]) == ("base", canonical)


@pytest.mark.parametrize(("korean", "english"), [
    ("메토클로프라미드수화물", "hydrate"),
    ("메토클로프라미드염산염", "hydrochloride"),
    ("메토클로프라미드이수화물", "dihydrate"),
    ("메토클로프라미드수화물", "ethanol solvate"),
])
def test_english_chemical_aside_cannot_prove_bilingual_exactness(meccol, korean, english):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"].replace(HYDRATE_OFFER, "메토클로프라미드, "))
    permit = dict(permit, main_item_ingr=korean, main_item_ingr_eng=f"Metoclopramide ({english})",
                  material=f"총량 : 1mL 중|성분명 : {korean}|분량 : 5|단위 : 밀리그램")
    _, result = _synthetic_crosswalk(row, permit).product(row["mdsCd"])
    assert result["status"] != "exact"
    assert not result["links"][0]["strength_basis"]


@pytest.mark.parametrize(("amount", "status"), [(253, "ambiguous"), (100, "exact")])
def test_dispersion_weight_has_unknown_basis_but_stated_moiety_amount_is_base(meccol, amount, status):
    row, permit = meccol
    row = dict(row, itmNm=f"검토정{amount}mg(이트라코나졸)_({amount}mg/1정)", gnlNmCd="123401ATB",
               injcPthNm="내복", unit="정", nomNm="1")
    permit = dict(permit, item_name=f"검토정{amount}mg(이트라코나졸)", chart="정제",
                  usage="경구로 투여한다.", main_item_ingr="이트라코나졸고체분산체",
                  main_item_ingr_eng="Itraconazole Solid Dispersions",
                  material="총량 : 1정 중|성분명 : 이트라코나졸고체분산체|분량 : 253|단위 : 밀리그램|성분정보 : 이트라코나졸로서 100mg")
    name, moiety = "이트라코나졸고체분산체", "itraconazole"
    aliases = {name: moiety, "이트라코나졸": moiety}
    keys, local = _named_substances({permit["item_seq"]: permit}, set(), {moiety}, aliases, RULES)
    permit = dict(permit, moieties=[moiety], component_aliases={name: moiety},
                  substance_keys=local[permit["item_seq"]])
    _, result = classify(row, [permit], moieties=(moiety,), aliases=aliases,
                         substance_keys=keys)
    link = result["links"][0]
    assert result["status"] == status
    strengths = next(check["other_value"] for check in link["compatibility"] if check["field"] == "strengths")
    assert {entry["amount"]: entry["basis"] for entry in strengths} == {"253": "unknown", "100": "base"}


def test_bare_escitalopram_statement_uses_bilingual_base_stem(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토정10mg(에스시탈로프람)_(10mg/1정)", gnlNmCd="123401ATB",
               injcPthNm="내복", unit="정", nomNm="1")
    permit = dict(permit, item_name="검토정10mg(에스시탈로프람)", chart="정제",
                  usage="경구로 투여한다.", main_item_ingr="에스시탈로프람옥살산염",
                  main_item_ingr_eng="Escitalopram Oxalate",
                  material="총량 : 1정 중|성분명 : 에스시탈로프람옥살산염|분량 : 12.77|단위 : 밀리그램|성분정보 : 에스시탈로프람으로서 10mg")
    identity, result = _synthetic_crosswalk(row, permit).product(row["mdsCd"])
    assert result["status"] == "exact"
    assert (identity["strengths"][0]["basis"], identity["strengths"][0]["basis_substance"]) == ("base", "escitalopram")


def test_unresolved_substance_has_unknown_basis_and_cannot_prove_exactness(meccol):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"].replace(HYDRATE_OFFER, ""))
    _, result = classify(row, [permit], substance_keys={})
    assert result["status"] == "ambiguous"
    check = next(c for c in result["links"][0]["compatibility"] if c["field"] == "strengths")
    assert {amount["basis"] for amount in check["other_value"]} == {"unknown"}
    assert not result["identity_updates"]


def test_canonical_key_can_itself_be_a_salt(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토정70mg(알렌드론산나트륨수화물)_(91.37mg/1정)", gnlNmCd="123401ATB",
               injcPthNm="내복", unit="정", nomNm="1")
    permit = dict(permit, item_name=row["itmNm"].split("_(")[0], chart="정제", usage="경구로 투여한다.",
                  main_item_ingr="알렌드론산나트륨수화물", main_item_ingr_eng="Sodium Alendronate Hydrate",
                  material="총량 : 1정 중|성분명 : 알렌드론산나트륨수화물|분량 : 91.37|단위 : 밀리그램|성분정보 : 알렌드론산으로서 70mg")
    identity, result = _synthetic_crosswalk(row, permit).product(row["mdsCd"])
    assert result["status"] == "exact"
    strength = identity["strengths"][0]
    assert (strength["moiety"], strength["basis"], strength["basis_substance"]) == (
        "sodium alendronate", "salt", "alendronate")


def test_decimal_evidence_preserves_exact_display_precision():
    amount = Fraction(1, 2**100)
    assert Fraction(_number_text(amount)) == amount


def test_iu_and_units_require_an_explicit_moiety_equivalence(meccol):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"].replace(HYDRATE_OFFER, "").replace("10mg/2mL", "10단위/2mL"))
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


@pytest.mark.parametrize("extra", ["다른성분 15mg/2mL", "다른성분 5mEq", "다른성분"])
def test_unmatched_extra_product_component_never_produces_exactness(meccol, extra):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"][:-1] + f"+ {extra})")
    _, result = classify(row, [permit])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["strengths_missing", "unrecognized_product_component"]


def test_unrecognized_permit_component_needs_an_explicit_excipient_type(meccol):
    row, permit = meccol
    extra = ";총량 : 1mL 중|성분명 : 염화나트륨|분량 : 4|단위 : 밀리그램"
    _, active = classify(row, [dict(permit, material=permit["material"] + extra)])
    _, excipient = classify(row, [dict(permit, material=permit["material"] + extra + "|성분구분 : 첨가제")])
    assert active["status"] == "ambiguous"
    assert active["reasons"] == ["strengths_missing", "unrecognized_permit_component"]
    assert not active["identity_updates"]
    assert excipient["status"] == "exact"


def test_two_positive_routes_leave_the_permit_route_unresolved(meccol):
    row, permit = meccol
    _, result = classify(row, [dict(permit, usage="정맥 주사한다. 경구로 투여하고 1일 1회 복용한다.")])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["route_ambiguous"]
    assert result["links"][0]["permit_route"] is None


@pytest.mark.parametrize("usage", [
    "정맥 주사한다는 것은 잘못된 설명이다. 입으로 복용한다.",
    "정맥 주사한다는 의미가 아니며 경구로 복용한다.",
    "정맥 주사한다 (정맥 투여 금지); 경구로 투여해야 한다.",
    "정맥 주사한다는 문구가 있어도 주사하지 말고; 식후 복용한다.",
])
def test_negated_and_incidental_route_clauses_do_not_match(meccol, usage):
    row, permit = meccol
    _, result = classify(row, [dict(permit, usage=usage)])
    assert result["status"] == "conflict"
    assert result["links"][0]["permit_route"] == "oral"
    assert "route_disagree" in result["reasons"]


def test_form_alone_does_not_prove_route(meccol):
    row, permit = meccol
    _, result = classify(row, [dict(permit, usage="1일 1회.")])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["route_missing"]


def test_explicit_injection_instruction_outranks_oral_fallback(meccol):
    row, permit = meccol
    _, result = classify(row, [dict(permit, usage="슬관절강내에 투여하고 관찰한다. 식후에 복용한다.")])
    assert result["status"] == "exact"


@pytest.mark.parametrize("usage", json.loads(FIXTURE.with_name("ambiguous_usage.json").read_bytes()))
def test_multiple_affirmative_route_families_never_prove_route(meccol, usage):
    row, permit = meccol
    _, result = classify(row, [dict(permit, usage=usage)])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["route_ambiguous"]
    assert result["links"][0]["permit_route"] is None


def test_route_question_does_not_count_as_an_instruction(meccol):
    row, permit = meccol
    _, result = classify(row, [dict(permit, usage="정맥 주사한다? 이 약은 식후에 입으로 복용한다.")])
    assert result["status"] == "conflict"
    assert result["links"][0]["permit_route"] == "oral"


def test_comparator_cannot_supply_oral_fallback(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토정_(10mg/2mL)")
    usage = "앞서 사용하던 기타 약제를 복용한다. 이 약은 혀 밑에서 녹여 사용한다."
    _, result = classify(row, [dict(permit, item_name="검토정", chart="정제", usage=usage)], clinical="oral", form="TB")
    assert result["status"] != "exact"
    assert result["links"][0]["permit_route"] != "oral"


def test_prohibition_only_excludes_its_own_clause():
    assert _route("정맥 주사하고 다른 약은 함께 복용하지 않는다.", RULES) == (None, None)
    assert _route("이 약은 정맥주사한다. 위 투여 방법은 소아에게 금기이다.", RULES) == ("injection", None)


def test_643307351_oxaliplatin_and_capecitabine_supply_two_routes():
    use = "이 약을 2시간에 걸쳐 정맥주입하며, 병용투여하는 카페시타빈은 1일 2회 경구투여하고 1주 휴약한다."
    assert _route(use, RULES) == (None, "route_ambiguous")


@pytest.mark.parametrize("use", [
    "슬관절강내 또는 견관절(견관절강, 견봉하활액포) 내에 투여하나, 증상에 따라 조절한다.",
    "이 약은 슬관절강내에 투여하므로 엄격한 무균 조작 하에서 실시한다.",
])
def test_629701431_joint_cavity_inflections(use):
    assert _route(use, RULES) == ("injection", None)


@pytest.mark.parametrize("ending", ["제", "제이다", "이다", "으로"])
def test_chart_form_accepts_declared_grammatical_endings(ending):
    assert _form("검토캡슐", f"흰색의 경질캡슐{ending}.", RULES) == ("CH", False)


def test_chart_capsule_container_takes_precedence_over_its_granules(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토약_(10mg/2mL)")
    permit = dict(permit, item_name="검토약", chart="과립 등이 들어 있는 경질캡슐이다.", usage="경구로 투여한다.")
    _, result = classify(row, [permit], clinical="oral", form="GN")
    assert result["status"] == "conflict" and "form_disagree" in result["reasons"]


@pytest.mark.parametrize(("name", "chart", "expected"), [
    ("나제론오디정", "엷은 적황색 구강붕해정", "TD"),
    ("실로스탄씨알정", "원형의 서방정", "TR"),
    ("검토서방정", "흰색의 필름코팅정제", "TR"),
    ("검토정", "흰색의 원형정제이다.", "TB"),
])
def test_specific_chart_refines_generic_name_within_family(name, chart, expected):
    assert _form(name, chart, RULES) == (expected, False)


def test_incompatible_chart_and_permit_name_keep_a_form_conflict(meccol):
    row, permit = meccol
    _, result = classify(row, [dict(permit, chart="흰색의 필름코팅정제")], form="TB")
    assert result["status"] == "conflict"
    assert "permit_form_sources_disagree" in result["reasons"]


@pytest.mark.parametrize(("name", "chart", "form"), [
    ("검토정", "흰색의 경질캡슐제이다", "TB"),
    ("검토정", "균일한 과립제이다", "TB"),
    ("검토캡슐", "흰색의 필름코팅정제이다", "CH"),
    ("검토서방정", "무색의 액상주사제이다", "TR"),
])
def test_incompatible_chart_keeps_named_form_and_denies_exactness(meccol, name, chart, form):
    row, permit = meccol
    row = dict(row, itmNm=name + "_(10mg/2mL)")
    permit = dict(permit, item_name=name, chart=chart)
    assert _form(name, chart, RULES) == (form, True)
    _, result = classify(row, [permit], form=form)
    assert result["status"] == "conflict"
    assert {"form_disagree", "permit_form_sources_disagree"} <= set(result["reasons"])


@pytest.mark.parametrize("chart", ["당의정", "코팅정제", "필름정제이다", "제피정제"])
def test_compact_tablet_chart_without_name_suffix(chart):
    assert _form("검토품목", f"흰색의 {chart}.", RULES) == ("TB", False)


def test_generic_capsule_switches_only_for_soft_capsule():
    assert _form("검토캡슐", "서방캡슐", RULES) == ("CH", False)
    assert _form("검토캡슐", "연질캡슐", RULES) == ("CS", False)
    assert _form("검토정", "", RULES) == ("TB", False)


@pytest.mark.parametrize(("chart", "form"), [
    ("흰색 필름코팅정제", "TR"),
    ("과립이 들어있는 경질캡슐", "TR"),
])
def test_permit_name_decides_form_within_family(meccol, chart, form):
    row, permit = meccol
    name = "검토서방정10/1000밀리그램"
    _, result = classify(dict(row, itmNm=name + "_(10mg/2mL)"),
                         [dict(permit, item_name=name, chart=chart)], form=form)
    assert result["status"] == "exact"


@pytest.mark.parametrize("label", ["검토점안액0.1%", "검토점안액1밀리그램/1밀리리터"])
def test_form_is_read_after_stripping_strength(label, meccol):
    row, permit = meccol
    _, result = classify(dict(row, itmNm=label + "_(10mg/2mL)"),
                         [dict(permit, item_name=label, usage="결막낭에 점안한다.", chart="")],
                         clinical="eye", form="OS")
    check = next(check for check in result["links"][0]["compatibility"] if check["field"] == "form")
    assert check["state"] == "agree"


def test_unqualified_chart_substring_is_not_a_form(meccol):
    row, permit = meccol
    _, result = classify(dict(row, itmNm="검토제품_(10mg/2mL)"),
                         [dict(permit, item_name="검토제품", chart="과립이 들어 있는 흰색의 내용물")], form="GN")
    assert result["status"] == "ambiguous" and "form_missing" in result["reasons"]


def test_name_core_normalizes_unit_spelling_and_explicit_export_annotation_only(meccol):
    row, permit = meccol
    product = "검토정40/12.5mg"
    domestic = "검토정40/12.5밀리그램"
    row = dict(row, itmNm=product + "_(10mg/2mL)")
    for name, status in [(domestic + "[수출명: 검토정40/12.5mg(수출용)]", "exact"),
                         (domestic + ", 두번째국내명", "conflict"),
                         (domestic + "(알수없는염)", "conflict")]:
        _, result = classify(row, [dict(permit, item_name=name, chart="정제")], form="TB")
        assert result["status"] == status


def test_two_distinct_permit_amount_variants_remain_unresolved(meccol):
    row, permit = meccol
    material = permit["material"]
    other_variant = material.replace("분량 : 5", "분량 : 6")
    _, result = classify(row, [dict(permit, material=f"{material};{other_variant}")])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["strengths_missing"]


@pytest.mark.parametrize("wording", ["메토클로프라미드로서", "메토클로프라미드(으)로서"])
def test_alternate_basis_uses_global_alias_and_named_ingredient_key(meccol, wording):
    row, permit = meccol
    material = f"총량 : 1mL 중|성분명 : 메토클로프라미드수화물|분량 : 5|단위 : 밀리그램|성분정보 : {wording} 4.231mg"
    scoped = {"메토클로프라미드수화물": MOIETY}
    permit = dict(permit, material=material, component_aliases=scoped)
    labelled = dict(row, itmNm=row["itmNm"].replace(HYDRATE_OFFER, "").replace("10mg/2mL", "8462μg/2mL"))
    result, outcome = classify(labelled, [permit])
    assert outcome["status"] == "exact" and result["strengths"][0]["basis"] == "base"
    result, outcome = classify(dict(row, itmNm=row["itmNm"].replace(HYDRATE_OFFER, "")), [permit])
    assert outcome["status"] == "exact" and result["strengths"][0]["basis"] == "salt"


def test_equivalent_of_unrecognized_substance_cannot_prove_strength(meccol):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"].replace(HYDRATE_OFFER, "").replace("10mg/2mL", "8462μg/2mL"))
    for aliases in (ALIASES, ALIASES | {"다른성분": "other moiety"}):
        material = permit["material"].replace("메토클로프라미드로서", "다른성분으로서")
        _, result = classify(row, [dict(permit, material=material)], aliases=aliases)
        assert result["reasons"] == ["strengths_disagree"]


def test_unparsed_basis_statement_keeps_component_missing(meccol):
    row, permit = meccol
    material = permit["material"].replace("4.231mg", "수치 미상")
    _, result = classify(row, [dict(permit, material=material)])
    assert result["reasons"] == ["strengths_missing"]


def test_equal_numeric_claims_on_two_bases_do_not_pick_a_basis(meccol):
    row, permit = meccol
    material = permit["material"].replace("4.231mg", "5mg")
    _, result = classify(dict(row, itmNm=row["itmNm"].replace(HYDRATE_OFFER, "")), [dict(permit, material=material)])
    assert result["reasons"] == ["strengths_missing"]
    assert not result["identity_updates"]


def test_single_moiety_cannot_agree_with_combination_permit(meccol):
    row, permit = meccol
    _, result = classify(row, [dict(permit, moieties=[MOIETY, "second component"])])
    assert result["status"] == "conflict" and "moieties_disagree" in result["reasons"]


def test_missing_permit_amount_for_second_component_blocks_strength_agreement(meccol):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"][:-1] + "+ 검토성분 20mg/2mL)")
    moieties = (MOIETY, "second component")
    _, result = classify(row, [dict(permit, moieties=list(moieties))],
                         moieties=moieties, aliases=ALIASES | {"검토성분": moieties[1]})
    assert result["reasons"] == ["strengths_missing"]


def test_an_agreeing_suffix_does_not_hide_a_disagreeing_label_offer(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토정20mg_(10mg/1정)", unit="정", nomNm="1")
    permit = dict(permit, item_name="검토정", chart="정제",
                  material="총량 : 1정 중|성분명 : 메토클로프라미드수화물|분량 : 10|단위 : 밀리그램")
    _, result = classify(row, [permit], form="TB", aliases=ALIASES | {"메토클로프라미드수화물": MOIETY})
    assert result["reasons"] == ["strengths_disagree"]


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
    path = DATA / "hira_products.manifest.json"
    if not path.is_file():
        pytest.skip("P2b receipt pinned to earlier inputs (HIRA catalogue manifest missing)")
    manifest = json.loads(path.read_bytes())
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
    crosswalk = ProductCrosswalk(*read_permit_link_inputs(DATA))
    if crosswalk.inputs["tracked_permits_sha256"] != inputs["tracked_permits_sha256"]:
        pytest.skip("P2b receipt pinned to earlier inputs (tracked MFDS permit evidence)")
    cohort = json.loads((EVAL / "permit_link_basis_cohort.json").read_bytes())
    assert coverage_receipt(crosswalk, cohort) == receipt


@pytest.mark.parametrize(("shape", "path"), [
    ("pins", DATA / DETAIL_PINS),
    ("receipt", EVAL / "permit_link_coverage.json"),
])
def test_tracked_artifact_has_a_closed_offline_schema(shape, path):
    Draft202012Validator.check_schema(ARTIFACT_SCHEMA)
    validator = Draft202012Validator(ARTIFACT_SCHEMA | {"$ref": f"#/$defs/{shape}"})
    value = json.loads(path.read_bytes())
    validator.validate(value)
    with pytest.raises(ValidationError):
        validator.validate(value | {"unexpected": {"mxCprc": "synthetic"}})
    nested = next(iter(value["details"].values())) if shape == "pins" else value["inputs"]
    nested["mxCprc"] = "synthetic"
    with pytest.raises(ValidationError):
        validator.validate(value)


def test_reader_rejects_an_extra_pin_envelope_field(tmp_path):
    pins = json.loads((DATA / DETAIL_PINS).read_bytes())
    pins["unexpected"] = {"mxCprc": "synthetic"}
    path = tmp_path / DETAIL_PINS.name
    path.write_text(json.dumps(pins), encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid MFDS detail envelope"):
        _read_details(path)


def test_absent_manifest_skips_pinned_replay_with_a_named_reason(tmp_path, monkeypatch):
    monkeypatch.setitem(test_receipt_rebuild_with_pinned_inputs.__globals__, "DATA", tmp_path)
    with pytest.raises(pytest.skip.Exception, match="HIRA catalogue manifest missing"):
        test_receipt_rebuild_with_pinned_inputs()


def test_detail_cache_page_overlap_is_rejected(monkeypatch):
    monkeypatch.setattr(client, "UNIVERSE_PAGE_SIZE", 1)
    monkeypatch.setattr(client, "fetch_page", lambda *_, **__: {
        "totalCount": 2, "items": [{"ITEM_SEQ": "200000001", "EDI_CODE": "650500091"}],
    })
    with pytest.raises(RuntimeError, match="repeated"):
        client.collect_permit_link_details("fake-key", {"650500091"})
