from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError
import pytest

from drug_criteria.cli.rebuild_permit_link_coverage import coverage_receipt
from drug_criteria.search.permit_crosswalk import (
    PermitRouteEvidenceError, ProductCrosswalk, _named_substances, audited_exact_links, replay_product_permits,
)
from drug_criteria.search.permit_links import _form, _number_text, _usage_directions, compile_rules, link_product, substance_stem
from drug_criteria.search.permit_route_audit import marker_failures, route_evidence, route_evidence_review
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, _amount_ratio, _matches_active_mass, apply_permit_link,
    normalize_product_identity,
)
from drug_criteria.search.product_identity import (
    criterion_routes, matches_route, matches_strengths, product_route_and_form, product_strengths,
)
from drug_criteria.search.products import form_matches, product_index
from drug_criteria.storage.hira_products import read_products
from drug_criteria.storage.product_identity import (
    CONTRACT, DETAIL_CACHE, DETAIL_PINS, _read_details, read_permit_link_inputs, read_permit_link_replay_inputs,
)
from drug_criteria.verify import source_release
from drug_criteria.verify.source_release import tree_files, verify_artifact_paths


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
    permit = pins[case["permit_seq"]] | {"moieties": [MOIETY], "component_aliases": ALIASES,
                                          "chart": "무색 투명한 주사액"}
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


def test_matching_uses_exact_permit_and_preserves_heuristics_for_conflict(meccol):
    row, permit = meccol
    exact = classify(row, [permit])[1]["links"][0]
    withheld = classify(row, [dict(permit, entp_name="다른 제조사")])[1]["links"][0]
    assert exact["status"] == "exact"
    assert withheld["status"] == "conflict"
    assert product_route_and_form("검토정", exact)[0] == "injection"
    assert product_route_and_form("검토정", withheld)[0] == "oral"
    names = {}
    assert product_strengths("검토정", {MOIETY}, names, exact) == {MOIETY: frozenset({("mg/ml", Fraction(5))})}
    assert product_strengths("검토정", {MOIETY}, names, withheld) == {}


def store_fixture_permit(data, detail):
    seq = detail["item_seq"]
    path = data / f"mfds/items/{seq}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {key: detail[key] for key in (
        "item_seq", "item_name", "entp_name", "edi_code", "permit_date",
        "cancel_date", "main_item_ingr", "main_item_ingr_eng", "chart",
    )} | {"material_name": detail["material"], "pack_unit": detail["package"], "status": "정상"}
    record["usage_revisions"] = [{"revision_id": "fixture", "text": detail["usage"],
                                    "last_observed_at": "2026-12-17T20:00:00Z"}]
    path.write_text(json.dumps(record))
    return path, record


@pytest.mark.parametrize(
    ("mutation", "error"),
    [("clean", None), ("extra", "인가"), ("status", "정확 연결 인가"),
     ("reason", "정확 연결 인가"), ("wrong_destination", "주소가 정확 연결"),
     ("swapped_both", "원천에 보험코드"), ("missing_item", "허가 원천이 없습니다"),
     ("cancelled", "허가 원천이 유효하지"), ("cancelled_by_status", "허가 원천이 유효하지"),
     ("wrong_edi", "원천에 보험코드"), ("wrong_route", "연결 근거"),
     ("duplicate", "활성 허가 원천이 여러 개"), ("coherent_duplicate_swap", "활성 허가 원천이 여러 개"),
     ("identity", "허가 근거가 원천"), ("missing_replay", "허가 근거가 원천"),
     ("omitted_permit", "주소가 정확 연결"),
     ("omitted_shard", "주소가 게시 자료에 없습니다")],
)
def test_price_permit_decoder_requires_an_authorized_exact_link(meccol, tmp_path, monkeypatch, mutation, error):
    row, permit = meccol
    code = row["mdsCd"]
    source = tmp_path / "data"
    source_path, record = store_fixture_permit(source, permit)
    (source / "hira_products.manifest.json").write_text(json.dumps({"sha256": "fixture", "fetched_on": CATALOGUE_DAY}))
    product = {"insurance_code": code, "name": row["itmNm"], "ingredient_code": row["gnlNmCd"],
               "source_fields": row, "coverage": "급여", "effective_date": CATALOGUE_DAY}

    def read_fixture(data_root):
        return read_permit_link_inputs(data_root, products=[product])

    monkeypatch.setattr(source_release, "read_permit_link_inputs", read_fixture)
    link = replay_product_permits(read_fixture(source), {code})[code]
    if mutation == "status":
        link["status"] = "conflict"
    if mutation == "reason":
        link["reasons"] = ["route_ambiguous"]
    if mutation in {"swapped_both", "coherent_duplicate_swap"}:
        link["item_seq"] = "199500498"
    if mutation in {"swapped_both", "duplicate", "coherent_duplicate_swap"}:
        second = record | {"item_seq": "199500498", "item_name": "다른 주사액"}
        if mutation == "swapped_both":
            second["edi_code"] = "650500090"
        source_path.with_name("199500498.json").write_text(json.dumps(second))
    if mutation == "wrong_route":
        link["permit_route"] = "oral"
    if mutation == "identity":
        link["compatibility"][1].update(product_value="다른제조사", other_value="다른제조사")
    if mutation == "wrong_edi":
        record["edi_code"] = "650500090"
    if mutation == "cancelled":
        record["cancel_date"] = "20261217"
    if mutation == "cancelled_by_status":
        record["status"] = "취소"
    if mutation == "missing_item":
        source_path.unlink()
    else:
        source_path.write_text(json.dumps(record))
    site = tmp_path / "public"
    path = site / "search-products/codes/650.json"
    path.parent.mkdir(parents=True)
    body = {"rows": [[code, *([""] * 11)]], "links": {}, "criteria": {},
            "permits": {code: "199500498" if mutation == "wrong_destination" else link["item_seq"]}}
    if mutation == "extra":
        body["permit_route"] = "injection"
    if mutation in {"omitted_permit", "omitted_shard"}:
        body.pop("permits")
    if mutation == "omitted_shard":
        body["rows"][0][0] = "650500090"
    path.write_text(json.dumps(body))
    (path.parent / "654.json").write_text(json.dumps({
        "rows": [["654000250", *([""] * 11)]], "links": {}, "criteria": {},
    }))
    (site / "search-products.json").write_text(json.dumps({"version": 2, "routes": {
        f"codes/{file.stem}": sha256(file.read_bytes()).hexdigest()[:32] for file in path.parent.iterdir()}}))

    replay = None if mutation == "missing_replay" else replay_product_permits
    if error:
        with pytest.raises(ValueError, match=error):
            verify_artifact_paths(site, tree_files(site), {}, {code: link}, data_root=source, permit_replay=replay)
    else:
        covered, _ = verify_artifact_paths(site, tree_files(site), {}, {code: link}, data_root=source, permit_replay=replay)
        assert covered == {"search-products.json", "search-products/codes/650.json", "search-products/codes/654.json"}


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


def _synthetic_crosswalk(row, permit, *references):
    code = row["mdsCd"]
    product = {"insurance_code": code, "name": row["itmNm"], "ingredient_code": row["gnlNmCd"],
               "source_fields": row, "coverage": "급여", "effective_date": CATALOGUE_DAY}
    return ProductCrosswalk({code: product}, {item["item_seq"]: item for item in (permit, *references)},
                            {"catalogue_on": CATALOGUE_DAY}, json.loads(CONTRACT.read_bytes()))


def test_korean_amlodipine_statement_resolves_to_base_from_bilingual_pair(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토정5mg(암로디핀베실산염)_(6.944mg/1정)", gnlNmCd="123401ATB",
               injcPthNm="내복", unit="정", nomNm="1")
    permit = dict(permit, item_name="검토정5mg(암로디핀베실산염)", chart="흰색의 필름코팅정",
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
    permit = dict(permit, item_name=row["itmNm"].split("_(")[0], chart="필름코팅정",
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
    permit = dict(permit, item_name=f"검토정10mg({bare})", chart="필름코팅정",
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
    ("메토클로프라미드오수화물", "pentahydrate"),
    ("메토클로프라미드칠수화물", "heptahydrate"),
    ("메토클로프라미드수화물", "unclassified chemical derivative"),
])
def test_english_chemical_aside_cannot_prove_bilingual_exactness(meccol, korean, english):
    row, permit = meccol
    row = dict(row, itmNm=row["itmNm"].replace(HYDRATE_OFFER, "메토클로프라미드, "))
    permit = dict(permit, main_item_ingr=korean, main_item_ingr_eng=f"Metoclopramide ({english})",
                  material=f"총량 : 1mL 중|성분명 : {korean}|분량 : 5|단위 : 밀리그램")
    free = dict(permit, item_seq="199500498", edi_code="", main_item_ingr="메토클로프라미드",
                main_item_ingr_eng="Metoclopramide")
    control = dict(free, edi_code=row["mdsCd"],
                   material="총량 : 1mL 중|성분명 : 메토클로프라미드|분량 : 5|단위 : 밀리그램")
    assert _synthetic_crosswalk(row, control).product(row["mdsCd"])[1]["status"] == "exact"
    _, result = _synthetic_crosswalk(row, permit, free).product(row["mdsCd"])
    assert result["status"] != "exact"
    assert not result["links"][0]["strength_basis"]


@pytest.mark.parametrize(("amount", "status"), [(253, "ambiguous"), (100, "exact")])
def test_dispersion_weight_has_unknown_basis_but_stated_moiety_amount_is_base(meccol, amount, status):
    row, permit = meccol
    row = dict(row, itmNm=f"검토정{amount}mg(이트라코나졸)_({amount}mg/1정)", gnlNmCd="123401ATB",
               injcPthNm="내복", unit="정", nomNm="1")
    permit = dict(permit, item_name=f"검토정{amount}mg(이트라코나졸)", chart="필름코팅정",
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
    permit = dict(permit, item_name="검토정10mg(에스시탈로프람)", chart="필름코팅정",
                  usage="경구로 투여한다.", main_item_ingr="에스시탈로프람옥살산염",
                  main_item_ingr_eng="Escitalopram Oxalate",
                  material="총량 : 1정 중|성분명 : 에스시탈로프람옥살산염|분량 : 12.77|단위 : 밀리그램|성분정보 : 에스시탈로프람으로서 10mg")
    identity, result = _synthetic_crosswalk(row, permit).product(row["mdsCd"])
    assert result["status"] == "exact"
    assert (identity["strengths"][0]["basis"], identity["strengths"][0]["basis_substance"]) == ("base", "escitalopram")


@pytest.mark.parametrize("field", ["성분정보", "비고"])
def test_dispersion_named_in_equivalent_stays_unknown(meccol, field):
    row, permit = meccol
    name, moiety = "이트라코나졸고체분산체", "itraconazole"
    row = dict(row, itmNm=f"검토정({name})_(253mg/1정)", gnlNmCd="123401ATB", injcPthNm="내복",
               unit="정", nomNm="1")
    permit = dict(permit, item_name=f"검토정({name})", chart="필름코팅정", usage="경구로 투여한다.",
                  moieties=[moiety], component_aliases={"이트라코나졸": moiety},
                  material=f"총량 : 1정 중|성분명 : 이트라코나졸|분량 : 100|단위 : 밀리그램|{field} : {name}로서 253mg")
    aliases = {name: moiety, "이트라코나졸": moiety}
    keys = {name: "itraconazole solid dispersion", "이트라코나졸": moiety}
    _, result = classify(row, [permit], moieties=(moiety,), aliases=aliases, substance_keys=keys)
    assert result["status"] == "ambiguous"
    strengths = next(check["other_value"] for check in result["links"][0]["compatibility"]
                     if check["field"] == "strengths")
    assert {entry["amount"]: entry["basis"] for entry in strengths} == {"253": "unknown", "100": "base"}


@pytest.mark.parametrize(("name", "expected"), [
    ("메게스트롤아세테이트", "메게스트롤"),
    ("플루티카손프로피오네이트", "플루티카손"),
    ("모메타손푸로에이트", "모메타손"),
    ("이매티닙메실레이트", "이매티닙"),
    ("소라페닙토실레이트", "소라페닙"),
    ("클린다마이신포스페이트", "클린다마이신"),
    ("염화석사메토늄", "석사메토늄"),
    ("포수클로랄", "클로랄"),
    ("오데빅시바트1.5수화물", "오데빅시바트"),
    ("nilotinib hydrochrloride", "nilotinib"),
])
def test_reviewed_substance_stem_spellings(name, expected):
    assert substance_stem(name, RULES) == expected


def test_bilingual_stem_registry_preserves_strength_basis():
    permits = {
        "acetate": {"main_item_ingr": "메게스트롤아세테이트", "main_item_ingr_eng": "Megestrol Acetate"},
        "bare_with_hydrate": {"main_item_ingr": "가도부트롤", "main_item_ingr_eng": "Gadobutrol Hydrate"},
        "same_substance": {"main_item_ingr": "일질산이소소르비드", "main_item_ingr_eng": "Isosorbide 5 Mononitrate"},
    }
    aliases = {"메게스트롤": "megestrol", "가도부트롤": "gadobutrol",
               "일질산이소소르비드": "isosorbide mononitrate"}
    global_keys, local = _named_substances(permits, set(), set(aliases.values()), aliases, RULES)
    assert global_keys["메게스트롤"] == local["acetate"]["메게스트롤"] == "megestrol"
    assert local["acetate"]["메게스트롤아세테이트"] == "megestrol acetate"
    assert local["bare_with_hydrate"]["가도부트롤"] is None
    assert local["same_substance"]["일질산이소소르비드"] == "isosorbide mononitrate"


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
    permit = dict(permit, item_name=row["itmNm"].split("_(")[0], chart="필름코팅정", usage="경구로 투여한다.",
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


def test_either_affirmative_disjunct_can_veto_a_finished_form(meccol):
    row, permit = meccol
    permit = dict(permit, item_name="검토정", chart="필름코팅정",
                  usage="이 약은 정맥주사 또는 경구 투여한다.")
    row = dict(row, itmNm="검토정_(10mg/2mL)")
    _, outcome = classify(row, [permit], clinical="oral", form="TB")
    assert outcome["status"] == "ambiguous"
    assert outcome["reasons"] == ["route_ambiguous"]


def test_dialysis_solution_is_not_an_injection_chart(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토복막투석액_(10mg/2mL)")
    permit = dict(permit, item_name="검토복막투석액", chart="무색 투명한 액이 들어있는 백",
                  usage="복강 내에 주입하고 4시간 저류시킨다.")
    _, outcome = classify(row, [permit], clinical="peritoneal_dialysis", form="IJ")
    assert outcome["status"] == "ambiguous"
    assert {"form_missing", "route_missing"} <= set(outcome["reasons"])
    assert outcome["links"][0]["permit_route"] is None


def test_inhalation_capsule_chart_does_not_authorize_oral_route(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토캡슐_(10mg/2mL)")
    permit = dict(permit, item_name="검토캡슐", chart="무색 투명한 흡입용 경질캡슐", usage="")
    _, outcome = classify(row, [permit], clinical="oral", form="CH")
    assert outcome["status"] == "ambiguous"
    assert outcome["reasons"] == ["route_ambiguous"]
    assert outcome["links"][0]["permit_route"] is None


def test_finished_chart_supplies_route_without_usage_and_requires_hira_agreement(meccol):
    row, permit = meccol
    _, exact = classify(row, [dict(permit, usage="")])
    assert exact["status"] == "exact"
    assert exact["links"][0]["permit_route"] == "injection"
    _, mismatch = classify(row, [dict(permit, usage="")], clinical="oral")
    assert mismatch["status"] == "conflict" and "route_disagree" in mismatch["reasons"]


def test_cancelled_permit_keeps_an_explicit_reason_even_when_fields_agree(meccol):
    row, permit = meccol
    _, result = classify(row, [dict(permit, cancel_date="20261217")])
    assert result["reasons"] == ["permit_cancelled"]
    assert result["status"] == "ambiguous"


def test_unnamed_preparation_section_cannot_lift_the_route_veto(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토정_(10mg/2mL)")
    usage = "(정제) 이 약은 경구투여한다. (주사제) 이 약은 정맥주사한다."
    _, outcome = classify(row, [dict(permit, item_name="검토정", chart="필름코팅정", usage=usage)],
                          clinical="oral", form="TB")
    assert outcome["status"] == "ambiguous"
    assert outcome["reasons"] == ["route_ambiguous"]


@pytest.mark.parametrize("usage", [
    "슬관절강내에 투여하고 관찰한다. 식후에 복용한다.",
    "정맥 주사한다. 위 투여 방법은 사용하지 않는다. 이 약은 식후, 1정 복용한다.",
])
def test_explicit_injection_and_oral_fallback_withhold_route(meccol, usage):
    row, permit = meccol
    _, result = classify(row, [dict(permit, usage=usage)])
    assert result["status"] == "ambiguous"
    assert result["reasons"] == ["route_ambiguous"]


def test_comparator_route_alone_does_not_prove_the_permit_route(meccol):
    row, permit = meccol
    usage = "비교약은 정맥 주사한다. 이 약은 1일 1회 사용한다."
    _, result = classify(row, [dict(permit, usage=usage, chart="무색의 액")])
    assert result["status"] == "ambiguous"
    assert {"route_missing", "form_missing"} <= set(result["reasons"])


@pytest.mark.parametrize(("usage", "expected"), [
    ("복강 내에 주입하고 4시간 저류시킨다.", {"peritoneal_dialysis"}),
    ("복강 내에 주입한다.", {"injection"}),
    ("덱사메타손을 정맥 또는 경구 투여하고 4일간 감량한다.", {"injection", "oral"}),
])
def test_peritoneal_and_disjunctive_routes(usage, expected):
    assert _usage_directions(usage, RULES) == expected


@pytest.mark.parametrize(("usage", "expected"), [
    (usage, {"oral"} if index in {2, 4} else {"injection", "oral"})
    for index, usage in enumerate(json.loads(FIXTURE.with_name("ambiguous_usage.json").read_bytes())[:-1])
])
def test_only_an_explicit_named_subject_can_lift_a_usage_veto(usage, expected):
    aliases = {"sodium chloride": "sodium chloride", "카페시타빈": "capecitabine"}
    assert _usage_directions(usage, RULES, aliases=aliases, own=(MOIETY,)) == expected


def test_unresolved_reference_does_not_hide_two_affirmative_directions():
    usage = json.loads(FIXTURE.with_name("ambiguous_usage.json").read_bytes())[-1]
    assert _usage_directions(usage, RULES) == {"injection", "oral"}
    assert _usage_directions("위 투여 방법을 따른다. 이 약은 입안에 붙인다.", RULES) == {"oromucosal"}


def test_route_question_cannot_prove_an_instruction():
    assert _usage_directions("정맥 주사한다?", RULES) == set()
    assert _usage_directions("정맥 주사한다? 이 약은 식후에 입으로 복용한다.", RULES) == {"oral"}


def test_comparator_cannot_supply_oral_fallback(meccol):
    row, permit = meccol
    row = dict(row, itmNm="검토정_(10mg/2mL)")
    usage = "앞서 사용하던 기타 약제를 복용한다. 이 약은 혀 밑에서 녹여 사용한다."
    _, result = classify(row, [dict(permit, item_name="검토정", chart="필름코팅정", usage=usage)], clinical="oral", form="TB")
    assert result["status"] != "exact"
    assert result["links"][0]["permit_route"] is None


def test_prohibition_only_affects_route_evidence_in_scope():
    assert _usage_directions("정맥 주사하고 다른 약은 함께 복용하지 않는다.", RULES) == {"injection"}
    assert _usage_directions("이 약은 정맥주사한다. 위 투여 방법은 소아에게 금기이다.", RULES) == {"injection"}
    assert _usage_directions("이 약은 정맥주사한다. 소아에게 금기이다.", RULES) == {"injection"}


def test_643307351_companion_capecitabine_does_not_contest_oxaliplatin_route():
    use = "이 약을 2시간에 걸쳐 정맥주입하며, 병용투여하는 카페시타빈은 1일 2회 경구투여하고 1주 휴약한다."
    assert _usage_directions(use, RULES, aliases={"카페시타빈": "capecitabine"}) == {"injection"}


@pytest.mark.parametrize("use", [
    "슬관절강내 또는 견관절(견관절강, 견봉하활액포) 내에 투여하나, 증상에 따라 조절한다.",
    "이 약은 슬관절강내에 투여하므로 엄격한 무균 조작 하에서 실시한다.",
])
def test_629701431_joint_cavity_inflections(use):
    assert _usage_directions(use, RULES) == {"injection"}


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
    assert _form("검토캡슐", "서방캡슐", RULES) == ("CH", True)
    assert _form("검토캡슐", "장용캡슐", RULES) == ("CH", True)
    assert _form("검토캡슐", "연질캡슐", RULES) == ("CS", False)
    assert _form("검토정", "", RULES) == (None, False)


@pytest.mark.parametrize(("name", "chart", "form"), [
    pytest.param(name, chart, form, id=f"{code}-{seq}")
    for code, seq, name, chart, form in json.loads(FIXTURE.with_name("finished_forms.json").read_bytes())
])
def test_finished_form_wins_over_capsule_contents_and_injectable_suspensions(name, chart, form):
    disagrees = form == "CR" and "경질" in chart
    assert _form(name, chart, RULES) == (form, disagrees)


@pytest.mark.parametrize(("chart", "form"), [
    ("흰색 필름코팅정제", "TR"),
    ("과립이 들어있는 경질캡슐", "TR"),
])
def test_permit_name_cannot_replace_chart_form_within_family(meccol, chart, form):
    row, permit = meccol
    name = "검토서방정10/1000밀리그램"
    _, result = classify(dict(row, itmNm=name + "_(10mg/2mL)"),
                         [dict(permit, item_name=name, chart=chart)], form=form)
    assert result["status"] != "exact"
    assert "form_disagree" in result["reasons"]


@pytest.mark.parametrize("label", ["검토점안액0.1%", "검토점안액1밀리그램/1밀리리터"])
def test_form_is_read_after_stripping_strength(label, meccol):
    row, permit = meccol
    _, result = classify(dict(row, itmNm=label + "_(10mg/2mL)"),
                         [dict(permit, item_name=label, usage="결막낭에 점안한다.", chart="무색의 점안액")],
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
        _, result = classify(row, [dict(permit, item_name=name, chart="필름코팅정", usage="")], clinical="oral", form="TB")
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
    permit = dict(permit, item_name="검토정", chart="필름코팅정", usage="",
                  material="총량 : 1정 중|성분명 : 메토클로프라미드수화물|분량 : 10|단위 : 밀리그램")
    _, result = classify(row, [permit], form="TB", clinical="oral", aliases=ALIASES | {"메토클로프라미드수화물": MOIETY})
    assert result["reasons"] == ["strengths_disagree"]


def test_rectal_fallback_does_not_upgrade_route_agreement():
    permits, _ = _read_details(DATA / DETAIL_PINS)
    permit = permits["199504245"] | {"moieties": ["budesonide"], "component_aliases": {}}
    row = {"mdsCd": "641606380", "itmNm": permit["item_name"], "mnfEntpNm": permit["entp_name"],
           "gnlNmCd": "119501CMS", "injcPthNm": "외용"}
    identity, result = classify(row, [permit], moieties=("budesonide",))
    assert identity["clinical_route"] == "unknown"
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
    if inputs["api_detail_cache_sha256"] is not None:
        for path, field, name in [(DATA / DETAIL_CACHE, "api_detail_cache_sha256", "private MFDS API cache"),
                                  (DATA / DETAIL_PINS, "api_pins_sha256", "MFDS API pins")]:
            digest = sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            if digest != inputs[field]:
                moved.append(name)
    if moved:
        pytest.skip("P2b receipt pinned to earlier inputs (" + ", ".join(moved) + ")")
    replay = (read_permit_link_replay_inputs(DATA, DATA / DETAIL_CACHE)
              if inputs["api_detail_cache_sha256"] is not None else read_permit_link_inputs(DATA))
    crosswalk = ProductCrosswalk(*replay)
    if crosswalk.inputs["tracked_permits_sha256"] != inputs["tracked_permits_sha256"]:
        pytest.skip("P2b receipt pinned to earlier inputs (tracked MFDS permit evidence)")
    cohort = json.loads((EVAL / "permit_link_basis_cohort.json").read_bytes())
    assert coverage_receipt(crosswalk, cohort) == receipt


def test_crosswalk_reads_standalone_details_and_ignores_private_cache_and_pins(tmp_path, meccol):
    row, detail = meccol
    seq, code = detail["item_seq"], row["mdsCd"]
    item_path = tmp_path / f"mfds/items/{seq}.json"
    item_path.parent.mkdir(parents=True)
    stored = {key: detail[key] for key in ("item_seq", "item_name", "entp_name", "edi_code", "permit_date",
                                           "cancel_date", "main_item_ingr", "main_item_ingr_eng")}
    stored.update(material_name=detail["material"], pack_unit=detail["package"], chart=detail["chart"],
                  usage_revisions=[{"revision_id": "observed-usage", "text": detail["usage"],
                                    "last_observed_at": "2026-12-17T20:00:00Z"}])
    item_path.write_text(json.dumps(stored))
    (tmp_path / "hira_products.manifest.json").write_text(json.dumps({"sha256": "fixture", "fetched_on": CATALOGUE_DAY}))
    (tmp_path / DETAIL_PINS).write_text("invalid")
    (tmp_path / DETAIL_CACHE).parent.mkdir(parents=True)
    (tmp_path / DETAIL_CACHE).write_text("invalid")

    product = {"insurance_code": code, "name": row["itmNm"], "ingredient_code": row["gnlNmCd"],
               "source_fields": row, "coverage": "급여", "effective_date": CATALOGUE_DAY}
    products, permits, inputs, rules = read_permit_link_inputs(tmp_path, products=[product])
    assert list(permits) == [seq]
    assert permits[seq]["chart"] == detail["chart"]
    assert permits[seq]["package"] == detail["package"]
    assert permits[seq]["usage_on"] == "20261218"
    assert inputs["api_detail_cache_sha256"] is inputs["api_pins_sha256"] is None
    link = dict(ProductCrosswalk(products, permits, inputs, rules).exact_links())[code]
    assert link["item_seq"] == seq
    assert link["validity"] is None
    assert link["strength_basis"][0]["source"].endswith("#material_name")

    second = "199500498"
    item_path.with_name(f"{second}.json").write_text(json.dumps(stored | {"item_seq": second}))
    second_crosswalk = ProductCrosswalk(*read_permit_link_inputs(tmp_path, products=[product]))
    assert set(second_crosswalk.permits) == {seq, second}
    assert not dict(second_crosswalk.exact_links())


@pytest.mark.parametrize("usage", [
    "정맥 주사한다. 다만 상기 투여 방법은 사용하지 않는다.",
    "정맥 주사한다. 위의 투여 방법은 사용하지 않는다.",
    "정맥 주사한다. 정맥으로 투여하는 것은 금지한다.",
    "정맥 주사한다. 정맥 내 투여는 절대 금기이다.",
    "정맥 주사한다. 이 약은 정맥 주입하면 안 된다.",
    "위약을 정맥 주사한다. 이 약은 용량을 조절한다.",
    "위약 투여군은 정맥 주사한다. 이 약은 용량을 조절한다.",
    "대조약물은 경구 투여한다.",
    "비교 약물은 경구 투여한다.",
    "디기톡신은 경구 투여한다.",
])
def test_usage_cannot_supply_route_without_a_qualified_chart(meccol, usage):
    row, permit = meccol
    _, outcome = classify(row, [dict(permit, usage=usage, chart="무색의 액")])
    assert outcome["status"] != "exact"
    assert {"route_missing", "form_missing"} <= set(outcome["reasons"])
    assert outcome["links"][0]["permit_route"] is None


@pytest.mark.parametrize("usage", [
    "정맥 주사한다는 것은 잘못된 설명이다. 입으로 복용한다.",
    "정맥 주사한다는 의미가 아니며 경구로 복용한다.",
    "정맥 주사한다는 문구가 있어도 주사하지 말고; 식후 복용한다.",
])
def test_quoted_or_rejected_injection_does_not_displace_own_oral_route(usage):
    assert _usage_directions(usage, RULES) == {"oral"}


@pytest.mark.parametrize("usage", [
    "위약군에는 정맥 주사한다. 이 약은 입안에 붙인다.",
    "위약군에는 정맥 주사한다, 이 약은 입안에 붙인다.",
    "비교약은 정맥 주사한다. 이 약은 입안에 붙인다.",
])
def test_placebo_route_cannot_hide_a_buccal_conflict(meccol, usage):
    row, permit = meccol
    _, outcome = classify(row, [dict(permit, usage=usage)])
    assert outcome["status"] == "ambiguous"
    assert outcome["reasons"] == ["route_ambiguous"]
    assert outcome["links"][0]["permit_route"] is None


@pytest.mark.parametrize(("usage", "expected"), [
    ("점이 많고 이 약은 복용한다.", {"oral"}),
    ("이 약은 복용한다. 나누거나, 으깨거나 씹어서 복용하지 않는다.", {"oral"}),
    ("이 약은 복용한다. 취침 직전에는 복용하지 않도록 한다.", {"oral"}),
    ("이 약은 경구투여한다. 이 약을 개봉한 후 씹거나 부순 후 복용해서는 안 된다.", {"oral"}),
    ("캡슐을 물과 함께 복용하여야 하며 캡슐을 열거나 씹어 복용해서는 안 된다.", {"oral"}),
    ("이 약을 정맥주사한다. 프레드니솔론은 이 약을 투여하는 동안 경구투여한다.", {"injection"}),
    ("이 약의 적용은 점막주사를 이용해야 하며, 정맥투여하지 말아야 한다.", {"injection"}),
    ("근육주사한다. 경막외 또는 수막강내로 투여하지 않는다.", {"injection"}),
    ("이 약은 근육주사한다. 이전에 복용하고 있던 용량에서 조절하여 경구용 아리피프라졸(10mg)을 계속하여 복용한다.", {"injection", "oral"}),
    ("이 약은 근육주사한다. 다른 경구용 항정신병약물에 안정화된 환자는 이 약 투여 시작 후 복용하고 있는 항정신병약물을 계속 복용한다.", {"injection", "oral"}),
    ("이 약은 경구투여한다. 예정 시각이 가까우면, 누락된 용량을 복용해서는 안 된다.", {"oral"}),
    ("이 약은 정맥주사한다. 환자의 상태를 관찰한다. 이 방법은 효과적이다.", {"injection"}),
    ("이 약은 경구 투여한다. 이 약을 정맥주사하지 말 것.", {"oral"}),
    ("이 약을 정맥주사하지 말 것.", set()),
    ("이 약은 병용 시에도 정맥주입한다.", {"injection"}),
    ("이 약은 정맥주사한다. 병용약은 정맥 투여가 금지된다.", {"injection"}),
    ("이 약을 정맥주사한다. 리도카인 용액은 정맥주사하지 않는다.", {"injection"}),
    ("이 약을 경구투여한다. 보르테조밉의 초기 용량은 피하주사로 투여한다.", {"injection", "oral"}),
])
def test_route_scopes_affirmative_directions(usage, expected):
    aliases = {"리도카인": "lidocaine", "보르테조밉": "bortezomib", "프레드니솔론": "prednisolone"}
    assert _usage_directions(usage, RULES, aliases=aliases, own=(MOIETY,)) == expected


@pytest.mark.parametrize("usage", [
    "(정제) 이 약은 경구투여한다. (주사제) 성인은 정맥주사한다.",
    "(정제 250, 500 mg) 이 약은 경구투여한다. 용량조절 할 필요 없음 (주사제) ○ 성인은 정맥주사한다.",
    "(경구 : 정제, 엘릭실제) 1. 성인 디곡신으로서 경구투여한다. (주사제) 1. 성인은 정맥주사한다.",
    "(정제) 이 약은 경구투여한다 (주사제) ○ 성인은 정맥주사한다.",
])
def test_unnamed_preparation_sections_do_not_establish_subject(usage):
    assert _usage_directions(usage, RULES) == {"oral", "injection"}


def test_elixir_chart_does_not_scope_usage_sections():
    usage = "(경구 : 정제, 엘릭실제) 1. 경구투여한다. (주사제) 1. 정맥주사한다."
    assert _form("카데프엘릭서(디곡신)", "미황색의 엘릭서제", RULES) == ("EL", False)
    assert _usage_directions(usage, RULES) == {"oral", "injection"}


def test_unequivocal_injection_subroute_prohibition_keeps_the_allowed_subroute():
    usage = "이 약은 정맥주사한다. 이 약은 근육주사로 투여해서는 안 된다."
    assert _usage_directions(usage, RULES) == {"injection"}
    assert _usage_directions("정맥주사한다. 정맥 또는 피하로 투여해서는 안 된다.", RULES) == {"injection"}


@pytest.mark.parametrize("usage", ["위장관독성이 있는 경우 비경구투여한다.", "다른 조치는 비 경구 투여한다."])
def test_parenteral_mentions_cannot_stand_in_for_oral_administration(usage):
    assert _usage_directions(usage, RULES) == set()


ROUTE_V2_CASES = json.loads(FIXTURE.with_name("route_v2.json").read_bytes())


@pytest.fixture(scope="module")
def route_v2_crosswalk():
    permits = {case["permit"]["item_seq"]: case["permit"] for case in ROUTE_V2_CASES}
    codes = {code for permit in permits.values() for code in permit["edi_code"].split(",")}
    products = {row["insurance_code"]: row for row in read_products(DATA, required=True)
                if row["insurance_code"] in codes}
    return ProductCrosswalk(products, permits, {"catalogue_on": CATALOGUE_DAY}, json.loads(CONTRACT.read_bytes()))


@pytest.mark.parametrize("case", ROUTE_V2_CASES, ids=[case["reason"] for case in ROUTE_V2_CASES])
def test_reviewed_labels_use_finished_chart_evidence(case, route_v2_crosswalk):
    for code in case["permit"]["edi_code"].split(","):
        _, outcome = route_v2_crosswalk.product(code)
        link, = outcome["links"]
        seq = case["permit"]["item_seq"]
        assert link["item_seq"] == seq
        if seq == "202102237":
            assert outcome["status"] == "ambiguous" and "form_missing" in outcome["reasons"]
            assert link["permit_route"] is None
        elif seq == "201700875":
            assert outcome["status"] == "conflict" and "form_disagree" in outcome["reasons"]
        else:
            assert outcome["status"] == "exact"
            assert link["permit_route"] == case["route"]


REVIEWED_PERMITS = json.loads(FIXTURE.with_name("chart_and_routes.json").read_bytes())


@pytest.fixture(scope="module")
def reviewed_catalogue_rows():
    codes = {code for code, _ in REVIEWED_PERMITS}
    return {row["insurance_code"]: row["source_fields"] for row in read_products(DATA, required=True)
            if row["insurance_code"] in codes}


@pytest.mark.parametrize(("code", "stored"), REVIEWED_PERMITS, ids=[row[0] for row in REVIEWED_PERMITS])
def test_real_permit_chart_and_route_evidence(code, stored, meccol, reviewed_catalogue_rows):
    _, base = meccol
    row = reviewed_catalogue_rows[code]
    permit = base | stored
    if code == "645700681":
        _, complete = classify(row, [permit], moieties=(), clinical="oral", form="SY")
        assert "permit_form_sources_disagree" in complete["reasons"]
        _, partial = classify(row, [dict(permit, chart="")], moieties=(), clinical="oral", form="SY")
        form = next(check for check in partial["links"][0]["compatibility"] if check["field"] == "form")
        assert form["state"] == "missing"
        assert partial["status"] != "exact"
    elif code == "650003241":
        _, outcome = classify(row, [permit], moieties=(), clinical="injection")
        assert outcome["links"][0]["permit_route"] is None
        assert "route_ambiguous" in outcome["reasons"]
    else:
        _, outcome = classify(row, [permit], moieties=(), clinical="skin")
        assert outcome["links"][0]["permit_route"] == "skin"
        assert "route_disagree" not in outcome["reasons"]


@pytest.mark.parametrize(("usage", "route"), [
    ("성인에게 권장되는 투여량은 1회 3mL(600mg) 근육 주사이다.", "injection"),
    ("이 약은 손상되지 않은 피부에 부착하여야 한다.", "skin"),
])
def test_own_dosage_instructions_supply_route(usage, route):
    assert _usage_directions(usage, RULES) == {route}


@pytest.mark.parametrize(("head", "name"), [
    ("메만틴 extended release 경구제", "Foo extended-release 정"),
    ("검토 transdermal patch", "검토 transdermal patch 제제"),
])
def test_product_form_fallback_requires_exact_evidence_to_override(head, name):
    row = {"name": name}
    assert form_matches(head, row)
    for status in ("conflict", "ambiguous", "unlinked"):
        assert form_matches(head, row | {"permit_link": {"status": status}})
    exact = {"status": "exact", "permit_route": "oral", "compatibility": [{"field": "form", "other_value": "TB"}]}
    assert not form_matches(head, row | {"permit_link": exact})


def test_product_index_does_not_publish_a_conflict(meccol):
    source, permit = meccol
    code = source["mdsCd"]
    product = {"insurance_code": code, "name": source["itmNm"], "manufacturer": source["mnfEntpNm"],
               "ingredient_code": source["gnlNmCd"], "coverage": source["payTpNm"], "ceiling_price": "447",
               "effective_date": source["adtStaDd"], "prescription": "전문", "unit": source["unit"]}
    original = product_index([product], [permit], [], [])
    exact, = classify(source, [permit])[1]["links"]
    linked = product_index([product], [permit], [], [], permit_links={code: exact})
    withheld = product_index([product], [permit], [], [], permit_links={code: exact | {"status": "conflict"}})
    assert linked["permits"] == {code: permit["item_seq"]}
    assert withheld == original


@pytest.mark.parametrize(("amount", "required"), [("0.5", "0.05"), ("5", "0.5")])
def test_eye_permit_converts_concentration_to_criterion_percentage(meccol, amount, required):
    row, permit = meccol
    eye_row = dict(row, itmNm=f"검토점안액_({amount}mg/1mL)", nomNm="1")
    eye_permit = dict(permit, item_name="검토점안액", chart="무색의 점안액",
                      usage="결막낭에 점안한다.", material=f"총량 : 1mL 중|성분명 : 메토클로프라미드염산염수화물|분량 : {amount}|단위 : 밀리그램")
    link = classify(eye_row, [eye_permit], clinical="eye", form="OS")[1]["links"][0]
    assert link["status"] == "exact"
    offered = product_strengths(eye_row["itmNm"], {MOIETY}, {}, link)
    assert matches_strengths({MOIETY: {("%", Fraction(required))}}, offered)
    assert not matches_strengths({MOIETY: {("%", Fraction(required) / 10)}}, offered)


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


@pytest.mark.parametrize(("name", "chart", "form", "route"), [
    ("검토정", "질 삽입용 흰색 필름코팅정", "TB", "oral"),
    ("검토정", "질용 흰색 필름코팅정", "TB", "oral"),
    ("검토정", "협측 부착용 흰색 필름코팅정", "TB", "oral"),
    ("검토정", "설하 투여용 흰색 필름코팅정", "TB", "oral"),
    ("검토정", "구강 부착용 흰색 필름코팅정", "TB", "oral"),
    ("검토 질정", "흰색 필름코팅정", "TB", "oral"),
    ("검토캡슐", "피하 이식용 흰색 경질캡슐", "CH", "oral"),
    ("검토이식용캡슐", "흰색 경질캡슐", "CH", "oral"),
    ("검토흡입용캡슐", "흰색 경질캡슐", "CH", "oral"),
    ("검토주", "복막투석용 무색 주사액", "IJ", "injection"),
    ("검토관류용주", "무색 주사액", "IJ", "injection"),
    ("검토주", "점안용 무색 주사액", "IJ", "injection"),
    ("검토주", "점이용 무색 주사액", "IJ", "injection"),
    ("검토주", "직장 적용 무색 주사액", "IJ", "injection"),
    ("검토점이용점안액", "무색 점안액", "OS", "eye"),
])
def test_site_in_either_permit_field_vetoes_an_otherwise_qualified_chart(meccol, name, chart, form, route):
    row, permit = meccol
    _, result = classify(dict(row, itmNm=name + "_(10mg/2mL)"),
                         [dict(permit, item_name=name, chart=chart, usage="")], clinical=route, form=form)
    assert result["reasons"] == ["route_ambiguous"]
    assert result["links"][0]["permit_route"] is None


@pytest.mark.parametrize(("name", "chart", "route", "form", "usage"), [
    ("검토주", "무색 주사액", "injection", "IJ", "이 약은 입 안에 붙인다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "다른 약물 요법을 받지 않은 경우 이 약으로서 정맥 주사한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "카페시타빈이 효과가 없는 경우 정맥 주사한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "카페시타빈이 효과가 없으면 정맥 주사한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "카페시타빈을 투여 중인 환자는 정맥 주사한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "카페시타빈은 이전에 복용했다. 정맥 주사한다."),
])
def test_usage_conflict_survives_spacing_and_conditions(meccol, name, chart, route, form, usage):
    row, permit = meccol
    _, result = classify(dict(row, itmNm=name + "_(10mg/2mL)"),
                         [dict(permit, item_name=name, chart=chart, usage=usage)], clinical=route, form=form,
                         aliases=ALIASES | {"카페시타빈": "capecitabine"})
    assert result["reasons"] == ["route_ambiguous"]


def test_specific_enteric_name_conflicts_with_its_sustained_release_chart(meccol):
    row, permit = meccol
    name = "검토장용정"
    _, result = classify(dict(row, itmNm=name + "_(10mg/2mL)"),
                         [dict(permit, item_name=name, chart="흰색 서방정", usage="")], clinical="oral", form="TR")
    assert result["status"] == "conflict"
    assert {"form_disagree", "permit_form_sources_disagree"} <= set(result["reasons"])


def test_missing_chart_key_withholds(meccol):
    row, permit = meccol
    permit.pop("chart")
    _, result = classify(row, [permit])
    assert {"route_missing", "form_missing"} <= set(result["reasons"])


@pytest.fixture(scope="module")
def vaginal_token_controls():
    rows = json.loads(FIXTURE.with_name("route_vaginal_tokens.json").read_bytes())
    permits = {permit["item_seq"]: permit for permit in rows}
    codes = {permit["edi_code"] for permit in rows}
    products = {row["insurance_code"]: row for row in read_products(DATA, required=True)
                if row["insurance_code"] in codes}
    return ProductCrosswalk(products, permits, {"catalogue_on": CATALOGUE_DAY}, json.loads(CONTRACT.read_bytes())), rows


def test_real_donepezil_and_cefprozil_permit_names_retain_chart_route(vaginal_token_controls):
    crosswalk, permits = vaginal_token_controls
    for permit in permits:
        _, result = crosswalk.product(permit["edi_code"])
        assert result["links"][0]["item_seq"] == permit["item_seq"]
        assert result["links"][0]["permit_route"] == "oral"


def test_electrolyte_solution_and_spots_in_chart_are_not_site_markers(meccol):
    row, permit = meccol
    chart = "반점이 있는 용기에 든 무색의 전해질 용액인 주사액"
    _, result = classify(row, [dict(permit, chart=chart)])
    assert result["status"] == "exact"


def test_finished_form_and_site_evidence_is_rederived_from_stored_inputs(meccol, tmp_path):
    row, permit = meccol
    catalogue = {"insurance_code": row["mdsCd"], "source_fields": row}
    store_fixture_permit(tmp_path, permit)
    store_fixture_permit(tmp_path, dict(permit, item_seq="199500498", chart="복막투석용 경질캡슐",
                                       item_name="검토흡입용캡슐"))
    manifest = {"sha256": "fixture", "fetched_on": CATALOGUE_DAY}
    (tmp_path / "hira_products.manifest.json").write_text(json.dumps(manifest))
    products, permits, _, rules = read_permit_link_inputs(tmp_path, products=[catalogue])
    marked = permits["199500498"]
    expected = {"IJ": {"route": "injection", "backfill_permits": {"injection": 1}},
                "CH": {"route": "oral", "backfill_permits": {"oral": 1}}}
    routes = rules | {"finished_form_chart_requirements": {"IJ": None, "CH": None}}
    oral_code = "642003510"
    oral_row = dict(row, mdsCd=oral_code, gnlNmCd="148703ACH", injcPthNm="내복", itmNm="검토캡슐")
    products[oral_code] = {"insurance_code": oral_code, "source_fields": oral_row}
    permits["199500499"] = dict(marked, item_seq="199500499", edi_code=oral_code,
                               chart="흰색 경질캡슐", item_name="검토캡슐")
    evidence = route_evidence(products, permits, routes)
    counts = {marker: {"chart": 0, "name": 0} for marker in rules["route_site_markers"]}
    counts["투석"]["chart"] = counts["복막"]["chart"] = counts["흡입"]["name"] = 1
    assert evidence["form_fixes_route"] == expected
    assert evidence["route_site_marker_counts"] == counts
    pinned = routes | {"form_fixes_route": expected, "route_site_marker_counts": counts}
    assert route_evidence_review(products, permits, pinned)["drift"] == []
    drifted = route_evidence_review(products, permits, pinned | {"route_site_marker_counts": {}})
    assert drifted["failures"] == [] and {entry[0] for entry in drifted["drift"]} == {"marker_count"}


ROUTE_STORE = FIXTURE.with_name("route_evidence_store.json")


@pytest.fixture(scope="module")
def route_store():
    permits = {permit["item_seq"]: permit for permit in json.loads(ROUTE_STORE.read_bytes())}
    codes = {code for permit in permits.values() for code in permit["edi_code"].split(",") if code}
    codes.add("642001040")
    products = {row["insurance_code"]: row for row in read_products(DATA, required=True)
                if row["insurance_code"] in codes}
    return products, permits, json.loads(CONTRACT.read_bytes())


def _store_with(store, **changes):
    products, permits, contract = store
    permits = dict(permits)
    for seq, permit in changes.items():
        permits[seq] = dict(permits.get(seq, {}), **permit)
    return products, permits, contract


def test_route_evidence_gate_passes_on_real_charted_permits(route_store):
    products, permits, contract = route_store
    review = route_evidence_review(products, permits, contract)
    assert review["failures"] == []
    assert set(review["evidence"]["form_fixes_route"]) == set(contract["form_fixes_route"])
    assert {entry[0] for entry in review["drift"]} <= {"backfill_permits", "marker_count"}


def test_route_evidence_gate_passes_on_the_tracked_store():
    products, permits, _, contract = read_permit_link_inputs(DATA)
    review = route_evidence_review(products, permits, contract)
    assert review["failures"] == []


def _contract_with(contract, path, value):
    contract = json.loads(json.dumps(contract))
    target = contract
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return contract


@pytest.mark.parametrize(("path", "value", "failure"), [
    (("form_fixes_route", "TB", "route"), "injection", "form_route_changed"),
    (("route_site_markers", "협측", "pattern"), "(?!)", "marker_stopped_withholding"),
    (("route_site_markers", "부착용", "pattern"), "(?!)", "marker_stopped_withholding"),
    (("route_site_markers", "투석", "compatible_routes"), ["oral", "injection", "eye", "skin"], "marker_stopped_withholding"),
    (("ambiguous_route_site_names", "질 삽입·질용", "pattern"), "(?!)", "marker_stopped_withholding"),
    (("route_site_marker_witnesses", "트로키"), [], "marker_without_witness"),
])
def test_route_evidence_gate_fails_when_a_rule_stops_holding(route_store, path, value, failure):
    products, permits, contract = route_store
    review = route_evidence_review(products, permits, _contract_with(contract, path, value))
    assert failure in {entry[0] for entry in review["failures"]}


def test_route_evidence_gate_fails_on_an_admitted_permit_with_a_conflicting_reference(route_store):
    products, permits, contract = route_store
    seq = next(seq for seq, permit in sorted(permits.items())
               if permit["chart"] and "필름코팅" in permit["chart"] and permit["edi_code"] in products)
    changed = _store_with(route_store, **{seq: {"edi_code": permits[seq]["edi_code"] + ",642001040"}})
    failures = route_evidence_review(*changed)["failures"]
    assert ["incompatible_admitted_reference", "TB", seq, ["oral", "vaginal"]] in failures


def test_route_evidence_count_drift_is_reported_without_failing(route_store):
    products, permits, contract = route_store
    seq = next(seq for seq, permit in sorted(permits.items())
               if permit["chart"] and "필름코팅" in permit["chart"] and permit["edi_code"] in products)
    changed = _store_with(route_store, **{"299900001": dict(permits[seq], item_seq="299900001", edi_code="")})
    before = route_evidence_review(products, permits, contract)
    after = route_evidence_review(*changed)
    assert after["failures"] == []
    tb = lambda review: next(entry for entry in review["drift"] if entry[:2] == ["backfill_permits", "TB"])[3]
    assert tb(after).get("no_reference", 0) == tb(before).get("no_reference", 0) + 1


def test_publication_links_fail_closed_on_route_evidence_failures(route_store):
    products, permits, contract = route_store
    links, drift = audited_exact_links((products, permits, {"catalogue_on": CATALOGUE_DAY}, contract))
    assert isinstance(links, dict) and all(entry[0] != "form_route_changed" for entry in drift)
    broken = _contract_with(contract, ("route_site_markers", "협측", "pattern"), "(?!)")
    with pytest.raises(PermitRouteEvidenceError, match="허가 경로 근거 검사 실패"):
        audited_exact_links((products, permits, {"catalogue_on": CATALOGUE_DAY}, broken))


def test_contract_marker_witnesses_still_withhold():
    assert marker_failures(json.loads(CONTRACT.read_bytes())) == []


def test_glued_vaginal_names_carry_the_marker_when_hira_says_vaginal(route_store):
    products, permits, contract = route_store
    crosswalk = ProductCrosswalk(products, {"199604597": permits["199604597"]}, {"catalogue_on": CATALOGUE_DAY}, contract)
    _, result = crosswalk.product("642001040")
    assert result["status"] != "exact" and result["links"][0]["permit_route"] is None
    pairs = ((("vaginal", "TB"),))
    assert "질 삽입·질용" in RULES_AMBIGUOUS("지노프로질정", "oral", pairs)
    assert not RULES_AMBIGUOUS("아리페질정10밀리그램(도네페질염산염수화물)", "oral", (("oral", "TB"),))
    evidence = route_evidence(products, permits, contract)
    assert evidence["route_site_marker_counts"]["질 삽입·질용"]["name"] >= 1


def RULES_AMBIGUOUS(name, route, pairs):
    from drug_criteria.search.permit_links import _ambiguous_name_markers
    return _ambiguous_name_markers(name, route, pairs, RULES)


@pytest.mark.parametrize(("name", "chart", "clinical", "form", "usage"), [
    ("검토질정", "흰색 필름코팅정", "oral", "TB", "1일 1회 1정을 질내 깊숙이 삽입한다."),
    ("검토질정", "흰색 필름코팅정", "vaginal", "TB", ""),
    ("검토질정", "흰색 필름코팅정", "unknown", "unknown", ""),
    ("검토질연질캡슐", "노란색 연질캡슐", "vaginal", "CS", ""),
    ("검토질연질캡슐", "노란색 연질캡슐", "oral", "SY", ""),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "취침 전 질에 삽입한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "1회 1정을 질 내 깊숙이 삽입한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "질안으로 깊숙히 삽입하며 1일 1회 사용한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "1일 2회 직장내 깊이 삽입한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "직장내 삽입한다."),
    ("검토트로키", "흰색 필름코팅정", "oral", "TB", ""),
    ("검토박칼정", "흰색 필름코팅정", "oral", "TB", ""),
    ("검토나잘스프레이주", "무색 주사액", "injection", "IJ", ""),
    ("검토주", "무색 점비액이 든 주사액", "injection", "IJ", ""),
])
def test_synthetic_vaginal_and_site_probes_are_withheld(meccol, name, chart, clinical, form, usage):
    row, permit = meccol
    _, result = classify(dict(row, itmNm=name + "_(10mg/2mL)"),
                         [dict(permit, item_name=name, chart=chart, usage=usage)], clinical=clinical, form=form)
    assert result["status"] != "exact"
    assert result["links"][0]["permit_route"] is None


@pytest.mark.parametrize(("name", "chart", "route", "form", "usage"), [
    ("검토정", "흰색 필름코팅정", "oral", "TB", "전해질 내 삽입 여부를 확인한다. 1일 1회 경구 투여한다."),
    ("검토정", "흰색 필름코팅정", "oral", "TB", "세포질에 투여하는 실험에서 확인되었다."),
    ("검토정", "흰색의 수직 장방형 필름코팅정", "oral", "TB", ""),
    ("유나잘탄정", "흰색 필름코팅정", "oral", "TB", ""),
    ("검토구강용해필름", "흰색 구강붕해정", "oral", "TD", ""),
    ("검토정", "구강 내에서 붕해되는 흰색 구강붕해정", "oral", "TD", ""),
])
def test_whole_token_markers_and_usage_do_not_over_withhold(meccol, name, chart, route, form, usage):
    row, permit = meccol
    _, result = classify(dict(row, itmNm=name + "_(10mg/2mL)"),
                         [dict(permit, item_name=name, chart=chart, usage=usage)], clinical=route, form=form)
    assert result["status"] == "exact"
    assert result["links"][0]["permit_route"] == route


@pytest.mark.parametrize(("usage", "exact"), [
    ("보르테조밉은 1, 4, 8, 11일에 피하주사로 투여한다.", True),
    ("보르테조밉은 1일과 4일에 피하주사로 투여한다.", True),
    ("1, 4, 8, 11일에 피하주사로 투여한다.", False),
    ("보르테조밉은 10mg, 피하주사로 투여한다.", False),
])
def test_number_list_commas_keep_the_named_subject_scope(meccol, usage, exact):
    row, permit = meccol
    _, result = classify(dict(row, itmNm="검토정_(10mg/2mL)"),
                         [dict(permit, item_name="검토정", chart="흰색 필름코팅정", usage=usage)],
                         clinical="oral", form="TB", aliases=ALIASES | {"보르테조밉": "bortezomib"})
    assert (result["status"] == "exact") is exact


def test_real_ibuprofen_tablet_with_a_rectal_section_is_withheld(route_store):
    products, permits, contract = route_store
    crosswalk = ProductCrosswalk(products, {"198800776": permits["198800776"]}, {"catalogue_on": CATALOGUE_DAY}, contract)
    _, result = crosswalk.product("644801570")
    assert result["reasons"] == ["route_ambiguous"] and result["links"][0]["permit_route"] is None


@pytest.fixture(scope="module")
def glued_vaginal_rows():
    rows = read_products(DATA, required=True)
    return [row for row in rows
            if "질정" in row["name"] or "질연질" in row["name"]]


def _hira(row):
    return row["source_fields"].get("injcPthNm", ""), row["ingredient_code"]


def test_reimbursed_donepezil_tablets_match_the_oral_criterion_route(glued_vaginal_rows):
    donepezil = [row for row in glued_vaginal_rows
                 if row["ingredient_code"].startswith("1486") and row["coverage"] == "급여"]
    assert len(donepezil) >= 13 and "642100910" in {row["insurance_code"] for row in donepezil}
    routes = criterion_routes("donepezil경구제")
    for row in donepezil:
        assert product_route_and_form(row["name"], hira=_hira(row))[0] == "oral"
        assert matches_route(row["name"], routes, None, _hira(row))


def test_glued_vaginal_label_follows_the_hira_dosage_form(glued_vaginal_rows):
    by_billing = {}
    for row in glued_vaginal_rows:
        by_billing.setdefault(row["source_fields"]["injcPthNm"], set()).add(
            product_route_and_form(row["name"], hira=_hira(row))[0])
    assert by_billing["외용"] == {"suppository"}
    assert by_billing["내복"] == {"oral"}
    assert product_route_and_form("검토질정_(1정)", hira=("", ""))[0] == ""
    assert product_route_and_form("검토 질정_(1정)", hira=("내복", "148601ATB"))[0] == "suppository"
    assert product_route_and_form("로맥신질연질캅셀200mg", hira=("외용", "158402CCS"))[0] == "suppository"
