import gzip
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from xml.etree import ElementTree

from jsonschema import Draft202012Validator
import pytest

from drug_criteria.cli import rebuild_product_identity_coverage as rebuild
from drug_criteria.contracts.hira_products import (
    API_BASE, CATALOGUE_SCHEMA_VERSION, CATALOGUE_TRANSPORT, OPERATION, valid_product_date,
)
from drug_criteria.contracts.source_authorization import (
    REPOSITORY_API_FIXTURE_FIELDS, REPOSITORY_FIXTURE_FIELDS, REPOSITORY_SNAPSHOT_FIELDS, SOURCE_POLICY,
)
from drug_criteria.infra.common import atomic_json
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, _clinical_route, normalize_product_identity, product_identity_coverage,
)
from drug_criteria.storage.hira_products import product_snapshot_path, read_products


ROOT = Path(__file__).resolve().parents[1]
ALL_FIXTURES = ROOT / "tests/fixtures"
FIXTURES = ALL_FIXTURES / "product_identity"
CATALOGUE = "hira-product-catalogue"
FIXTURE_ENVELOPES = {
    "routes.json": {"row", "route"},
    "lost_exact.json": {"row", "route", "query", "criterion"},
}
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
    "052400761": ("sodium hyaluronate",),
    "050400011": ("nivolumab",),
    "654400091": ("insulin aspart",),
    "670800431": ("human insulin",),
    "670800441": ("human insulin",),
    "652001241": ("imiglucerase",),
    "644914051": ("lanthanum",),
    "641606311": ("clostridium botulinum toxin type a",),
    "651601741": ("sodium hyaluronate",),
    "643502642": ("cefaclor",),
    "644307891": ("calcium folinate",),
    "644307901": ("calcium folinate",),
    "649806421": ("sodium folinate",),
    "651903970": ("duloxetine",),
    "655602711": ("prednisolone",),
    "662503691": ("cefaclor",),
    "694003780": ("lansoprazole",),
    "648200310": ("roxatidine",),
    "051700030": ("solifenacin",),
    "641902121": ("sodium bicarbonate",),
    "642401450": ("clopidogrel",),
    "670305130": ("nintedanib",),
    "075000050": ("zinc",),
    "079300010": ("zinc",),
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
    record = normalize_product_identity(
        ROWS[code], catalogue_codes=ROWS.keys(), moieties=MOIETIES.get(code, ()),
        moiety_aliases={"탄산수소나트륨": "sodium bicarbonate"},
    )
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
    assert donepezil["strengths"][0]["basis"] == "unknown"
    assert donepezil["strength_evidence"][0]["amount"] == "5.215"
    assert donepezil["strength_evidence"][0]["basis"] == "unknown"
    assert identity("626900441")["strengths"][0]["per"] == "1 mL"
    for code in ("649508641", "A02100232", "644912790", "650003141"):
        assert identity(code)["strengths"] == "unknown"
    assert identity("650003141")["moieties"] == ["fluticasone", "umeclidinium", "vilanterol"]


def test_label_suffix_disagreements():
    edoxaban = identity("680900180")
    assert edoxaban["strengths"][0]["amount"] == "30"
    assert edoxaban["strength_evidence"][0]["amount"] == "40.41"
    assert edoxaban["strength_evidence"][0]["basis"] == "unknown"
    assert "substance" not in edoxaban["strength_evidence"][0]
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
    result = identity(code)
    assert "package" not in result
    strengths = result["strengths"]
    assert [(value["role"], value["amount"], value["per"]) for value in strengths] == [
        ("reconstituted_concentration", "1000", "5 mL"), ("total_active_amount", "34980", "1 병"),
    ]
    assert all("package" not in value for value in strengths)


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


def test_catalogue_coverage_reconciles_with_pinned_receipt():
    measurement = json.loads((ROOT / "eval/product_identity_coverage.json").read_bytes())
    assert valid_product_date(measurement["catalogue_fetched_on"])
    by_status = measurement["counts_by_payTpNm"]
    assert set(by_status) == {"급여", "급여정지", "미생산", "보훈급여", "비급여", "삭제", "산정불가", "임의불가"}
    assert sum(counts["rows"] for counts in by_status.values()) == measurement["catalogue_row_count"]
    assert measurement["catalogue_row_count"] - measurement["plan_row_count"] == measurement["row_count_difference"]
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


def validate_identity_fixture(path, payload):
    expected = FIXTURE_ENVELOPES.get(path.name, {"row"})
    assert isinstance(payload, list) and payload, path
    for case in payload:
        assert isinstance(case, dict) and case.keys() == expected, path
        assert all(isinstance(case[key], str) for key in expected - {"row"}), path
        row = case["row"]
        assert isinstance(row, dict) and {"mdsCd", "itmNm"} <= row.keys(), path
        assert row.keys() <= REPOSITORY_FIXTURE_FIELDS[CATALOGUE], path
        assert all(isinstance(value, str) for value in row.values()), path


GENERIC_CATALOGUE_KEYS = frozenset({"unit"})


def reject_undeclared_catalogue_fields(path, payload):
    if isinstance(payload, dict):
        catalogue_fields = REPOSITORY_SNAPSHOT_FIELDS[CATALOGUE].intersection(payload)
        if catalogue_fields <= GENERIC_CATALOGUE_KEYS:
            catalogue_fields = frozenset()
        assert not catalogue_fields, path
        for value in payload.values():
            reject_undeclared_catalogue_fields(path, value)
    if isinstance(payload, list):
        for value in payload:
            reject_undeclared_catalogue_fields(path, value)


def validate_api_fixture(path, document):
    allowed = REPOSITORY_API_FIXTURE_FIELDS.get(path.relative_to(ALL_FIXTURES).as_posix(), frozenset())
    if not allowed:
        catalogue_fields = REPOSITORY_SNAPSHOT_FIELDS[CATALOGUE]
        for element in document.iter():
            assert not catalogue_fields.intersection({element.tag, *element.attrib}), path
        return

    envelope = {
        "response": {"header", "body"}, "header": {"resultCode", "resultMsg"},
        "body": {"items", "numOfRows", "pageNo", "totalCount"},
    }
    assert document.tag == "response", path
    assert not any(element.attrib for element in document.iter()), path
    assert [element.tag for element in document] == ["header", "body"], path
    for element in document:
        tags = [child.tag for child in element]
        assert set(tags) == envelope[element.tag] and len(tags) == len(set(tags)), path
    for field in document.findall("./header/*") + document.findall("./body/*"):
        assert field.tag == "items" or not len(field), path
    rows = document.find("./body/items")
    assert len(rows), path
    for row in rows:
        tags = [field.tag for field in row]
        assert row.tag == "item" and {"mdsCd", "itmNm"} <= set(tags) <= allowed, path
        assert len(tags) == len(set(tags)) and not any(len(field) for field in row), path


def test_all_fixture_files_carry_only_granted_catalogue_fields():
    assert SOURCE_POLICY[CATALOGUE]["reuse"].startswith("공공누리 제1유형")
    for path in sorted(ALL_FIXTURES.rglob("*")):
        if path.suffix == ".json":
            payload = json.loads(path.read_bytes())
            if path.parent == FIXTURES:
                validate_identity_fixture(path, payload)
            elif path.parent == ALL_FIXTURES / "permit_links" and isinstance(payload, dict):
                assert payload.keys() == {"row", "permit_seq"}, path
                validate_identity_fixture(path, [{"row": payload["row"]}])
                assert isinstance(payload["permit_seq"], str) and payload["permit_seq"].isdigit(), path
            else:
                reject_undeclared_catalogue_fields(path, payload)
        if path.suffix == ".xml":
            validate_api_fixture(path, ElementTree.parse(path).getroot())


@pytest.mark.parametrize("case", [
    {"row": {"mdsCd": "1", "itmNm": "name", "mxCprc": "1"}},
    {"row": {"mdsCd": "1", "itmNm": "name"}, "mxCprc": "1"},
    {"row": {"mdsCd": "1", "itmNm": {"mxCprc": "1"}}},
    {"row": None},
])
def test_ungranted_catalogue_field_or_missing_row_is_rejected(case):
    with pytest.raises(AssertionError):
        validate_identity_fixture(FIXTURES / "other.json", [case])


def test_catalogue_fields_in_unregistered_json_are_rejected():
    with pytest.raises(AssertionError):
        reject_undeclared_catalogue_fields(ALL_FIXTURES / "other.json", {"outer": [{"mdsCd": "1"}]})
    with pytest.raises(AssertionError):
        reject_undeclared_catalogue_fields(ALL_FIXTURES / "other.json", {"outer": [{"mdsCd": "1", "unit": "정"}]})
    reject_undeclared_catalogue_fields(ALL_FIXTURES / "other.json", {"quantity": {"count": "8", "unit": "개"}})


@pytest.mark.parametrize("attribute", [False, True])
def test_ungranted_api_xml_fields_are_rejected(attribute):
    path = ALL_FIXTURES / "hira-products/lipitor.xml"
    document = ElementTree.parse(path).getroot()
    row = document.find("./body/items/item")
    if attribute:
        row.set("lprcEssAddcCuprc", "1")
    else:
        row.append(ElementTree.Element("lprcEssAddcCuprc"))
    with pytest.raises(AssertionError):
        validate_api_fixture(path, document)


def test_catalogue_xml_attributes_are_rejected_in_unregistered_fixtures():
    with pytest.raises(AssertionError):
        validate_api_fixture(ALL_FIXTURES / "other.xml", ElementTree.fromstring('<outer><row mdsCd="1"/></outer>'))


@pytest.mark.parametrize(("code", "amount", "per"), [
    ("050400011", "100", "10 mL"), ("654400091", "100", "1 mL"),
    ("641606311", "150", "1 병"), ("670800431", "100", "1 mL"), ("670800441", "100", "1 mL"),
])
def test_agreeing_catalogue_amounts(code, amount, per):
    strength, = identity(code)["strengths"]
    assert (strength["amount"], strength["per"]) == (amount, per)


@pytest.mark.parametrize(("code", "amount", "per"), [
    ("651601741", "20", "2 mL"), ("643502642", "3750", "150 mL"), ("649806421", "50", "1 mL"),
])
def test_suffix_and_name_annotation_do_not_assign_salt_basis(code, amount, per):
    result = identity(code)
    assert result["strengths"] == "unknown"
    assert result["strength_review"] == "moiety_amount_unresolved"
    suffix, = result["strength_evidence"]
    assert (suffix["amount"], suffix["per"], suffix["basis"]) == (amount, per, "unknown")
    assert result["raw"]["name"] == ROWS[code]["itmNm"]


@pytest.mark.parametrize(("code", "total", "fill"), [
    ("644307891", "300", "30 mL"), ("644307901", "400", "40 mL"),
])
def test_equal_folinate_amounts_keep_both_readings_with_unknown_basis(code, total, fill):
    result = identity(code)
    label, = result["strengths"]
    suffix, = result["strength_evidence"]
    assert (label["amount"], label["per"], label["basis"]) == ("10", "1 mL", "unknown")
    assert (suffix["amount"], suffix["per"], suffix["basis"]) == (total, fill, "unknown")


def test_percent_label_remains_raw_when_its_basis_is_unresolved():
    assert "5%" in identity("649806421")["raw"]["name"]


def test_explicit_base_qualifier_overrides_salt_name_annotation():
    row = dict(ROWS["651601741"], itmNm="제품주(히알루론산나트륨)_(20mg/2mL:유리염기 기준)")
    result = normalize_product_identity(row, catalogue_codes=ROWS, moieties=MOIETIES["651601741"])
    assert result["strengths"] != "unknown"
    strength, = result["strengths"]
    assert (strength["amount"], strength["basis"]) == ("20", "base")


def test_explicit_substance_basis_is_retained_as_evidence():
    row = dict(ROWS["651601741"], itmNm="제품주10mg/mL_(히알루론산나트륨으로서 20mg/2mL)")
    result = normalize_product_identity(row, catalogue_codes=ROWS, moieties=MOIETIES["651601741"],
                                        moiety_aliases={"히알루론산나트륨": "sodium hyaluronate"})
    assert "strength_evidence" in result
    label, = result["strengths"]
    suffix, = result["strength_evidence"]
    assert (label["basis"], suffix["basis"], suffix["substance"]) == ("unknown", "salt", "히알루론산나트륨")


@pytest.mark.parametrize(("code", "package"), [
    ("A01101332", "150 mL"), ("A12651481", "250 mL"), ("643200051", "500 mL/병"),
    ("050800030", None), ("050800031", "50 mL/병"), ("653100910", None),
    ("664001672", None), ("051600131", "15 g/개"), ("664000601", None),
    ("644914051", None), ("A06900101", None), ("057000511", "30 g/개"), ("628900841", "5 g/포"),
    ("650100640", "10 mL"), ("A02101241", "500 mL"), ("A02101251", "500 mL"),
    ("A02101261", "500 mL"), ("A11640321", "500 mL"), ("644904470", "1000 mL"),
    ("643703770", "0.4 mL"),
])
def test_package_excludes_price_and_active_amounts(code, package):
    result = identity(code)
    assert result.get("package") == package
    if result["strengths"] != "unknown":
        assert all(strength.get("package") == package for strength in result["strengths"])


def test_injection_billing_excludes_mass_on_other_forms():
    row = dict(ROWS["057000511"], injcPthNm="주사")
    assert "package" not in normalize_product_identity(row, catalogue_codes=ROWS)


def test_explicit_mass_and_concentration_are_distinct_package_evidence():
    row = dict(ROWS["628900841"], itmNm="제품과립(폴리스티렌설폰산칼슘)_(폴리스티렌설폰산칼슘 5g)")
    assert "package" not in normalize_product_identity(row, catalogue_codes=ROWS)
    row["itmNm"] = row["itmNm"].replace("5g)", "5g/5g)")
    assert normalize_product_identity(row, catalogue_codes=ROWS)["package"] == "5 g/포"
    row["itmNm"] = "제품과립(폴리스티렌설폰산칼슘)_(포장량 5g)"
    assert normalize_product_identity(row, catalogue_codes=ROWS)["package"] == "5 g/포"


def test_implausible_salt_ratio_checks_both_directions():
    row = dict(ROWS["651601741"], itmNm="제품주80mg(히알루론산나트륨)_(20mg/1병)")
    result = normalize_product_identity(row, catalogue_codes=ROWS, moieties=MOIETIES["651601741"])
    assert result["strength_review"] == "implausible_salt_ratio"
    assert {value["amount"] for value in result["strength_evidence"]} == {"20", "80"}


@pytest.mark.parametrize(("code", "route"), [
    ("645101492", "irrigation"), ("640001711", "irrigation"), ("691700010", "hemodialysis"),
    ("691700011", "hemodialysis"), ("691700021", "hemodialysis"), ("666800560", "unknown"),
    ("E00310221", "unknown"), ("W01120031", "unknown"), ("W01120032", "unknown"),
    ("A05001411", "unknown"),
])
def test_fluid_routes_and_lookalikes(code, route):
    assert identity(code)["clinical_route"] == route


@pytest.mark.parametrize("code", ["651903970", "655602711"])
def test_annotation_alone_does_not_assign_a_salt_amount(code):
    result = identity(code)
    assert result["strengths"] == "unknown"
    label, suffix = result["strength_evidence"]
    assert label["basis"] == suffix["basis"] == "unknown"
    assert "substance" not in suffix


def test_coherent_cefaclor_potency_is_not_hydrate_mass():
    result = identity("662503691")
    label, = result["strengths"]
    suffix, = result["strength_evidence"]
    assert (label["amount"], label["per"]) == ("125", "5 mL")
    assert (suffix["amount"], suffix["per"], suffix["basis"]) == ("3750", "150 mL", "unknown")
    assert "substance" not in suffix


def test_snapshot_has_a_repository_grant():
    assert SOURCE_POLICY[CATALOGUE]["reuse"].startswith("공공누리 제1유형")
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "data/hira_products/*.json.gz"], cwd=ROOT,
    ).decode().split("\0")
    paths = [ROOT / path for path in tracked if path]
    assert paths
    actual = set()
    for path in paths:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            actual.update(field for row in json.load(stream) for field in row["source_fields"])
    assert actual == REPOSITORY_SNAPSHOT_FIELDS[CATALOGUE]


def _pinned_catalogue(receipt, source_data, pinned_data):
    digest = receipt["catalogue_sha256"]
    count = receipt["catalogue_row_count"]
    manifest = {
        "schema_version": CATALOGUE_SCHEMA_VERSION, "fetched_on": receipt["catalogue_fetched_on"],
        "endpoint": API_BASE, "operation": OPERATION, "query": {}, "transport": CATALOGUE_TRANSPORT,
        "totalCount": count, "insurance_codes": count, "sha256": digest,
    }
    path = product_snapshot_path(source_data, manifest)
    assert path.is_file(), f"Pinned HIRA catalogue snapshot SHA-256 {digest} is missing"
    pinned = product_snapshot_path(pinned_data, manifest)
    pinned.parent.mkdir(parents=True)
    pinned.symlink_to(path)
    atomic_json(pinned_data / "hira_products.manifest.json", manifest)
    return manifest, read_products(pinned_data, required=True)


@pytest.fixture(scope="module")
def committed_permits():
    return rebuild.permit_evidence(ROOT / "data", revision="HEAD")


def _moved_inputs(receipt, source_data, committed_permits):
    moved = []
    if committed_permits[1] != receipt["moiety_evidence"]["permit_fields_sha256"]:
        moved.append("MFDS permit fields")
    manifest = {
        "schema_version": CATALOGUE_SCHEMA_VERSION, "fetched_on": receipt["catalogue_fetched_on"],
        "endpoint": API_BASE, "operation": OPERATION, "query": {}, "transport": CATALOGUE_TRANSPORT,
        "totalCount": receipt["catalogue_row_count"], "insurance_codes": receipt["catalogue_row_count"],
        "sha256": receipt["catalogue_sha256"],
    }
    if not product_snapshot_path(source_data, manifest).is_file():
        moved.append("HIRA catalogue snapshot")
    return moved


def _assert_pinned_coverage_bytes(tmp_path, source_data, committed_permits):
    expected = (ROOT / "eval/product_identity_coverage.json").read_bytes()
    moved = _moved_inputs(json.loads(expected), source_data, committed_permits)
    if moved:
        pytest.skip("coverage receipt pinned to earlier inputs (" + ", ".join(moved)
                    + "); regenerate with scripts/rebuild_product_identity_coverage.py")
    pinned_data = tmp_path / "pinned"
    manifest, products = _pinned_catalogue(json.loads(expected), source_data, pinned_data)
    output = tmp_path / "coverage.json"
    atomic_json(output, rebuild.coverage_receipt(pinned_data, manifest, products, *committed_permits))
    assert output.read_bytes() == expected


def test_rebuilt_coverage_receipt_is_byte_identical(tmp_path, committed_permits):
    _assert_pinned_coverage_bytes(tmp_path, ROOT / "data", committed_permits)


def test_rebuilt_coverage_ignores_newer_catalogue(tmp_path, committed_permits):
    receipt = json.loads((ROOT / "eval/product_identity_coverage.json").read_bytes())
    moved = _moved_inputs(receipt, ROOT / "data", committed_permits)
    if moved:
        pytest.skip("coverage receipt pinned to earlier inputs (" + ", ".join(moved) + ")")
    data = tmp_path / "data"
    manifest, _ = _pinned_catalogue(receipt, ROOT / "data", data)
    newer = gzip.compress(gzip.decompress(product_snapshot_path(data, manifest).read_bytes()) + b"\n", mtime=0)
    changed_manifest = dict(manifest, fetched_on="20991231", sha256=sha256(newer).hexdigest())
    assert changed_manifest["sha256"] != receipt["catalogue_sha256"]
    product_snapshot_path(data, changed_manifest).write_bytes(newer)
    atomic_json(data / "hira_products.manifest.json", changed_manifest)
    _assert_pinned_coverage_bytes(tmp_path, data, committed_permits)


def test_pinned_catalogue_missing_error_names_digest(tmp_path):
    receipt = json.loads((ROOT / "eval/product_identity_coverage.json").read_bytes())
    with pytest.raises(AssertionError, match=receipt["catalogue_sha256"]):
        _pinned_catalogue(receipt, tmp_path / "data", tmp_path / "pinned")


def test_coverage_permits_ignore_untracked_duplicate(tmp_path, monkeypatch):
    from shutil import copyfile

    from drug_criteria.cli import rebuild_product_identity_coverage as rebuild

    permits = tmp_path / "mfds/items"
    permits.mkdir(parents=True)
    permit = permits / "200101307.json"
    copyfile(ROOT / "data/mfds/items/200101307.json", permit)

    def tracked_files(command, **_):
        assert command == ["git", "-C", str(tmp_path), "ls-files", "--cached", "-z", "--",
                           ":(glob)mfds/items/*.json"]
        return subprocess.CompletedProcess(command, 0, stdout=b"mfds/items/200101307.json\0")

    monkeypatch.setattr(rebuild, "run", tracked_files)
    expected = rebuild.permit_evidence(tmp_path)
    copyfile(permit, permits / "duplicate.json")
    assert len(expected[0]) == 1
    assert rebuild.permit_evidence(tmp_path) == expected


def test_review_tokens_require_form_and_billing():
    assert _clinical_route("제품관류액", "주사", "IS", "", PRODUCT_FORMS) == "irrigation"
    assert _clinical_route("제품관류액", "외용", "OS", "", PRODUCT_FORMS) == "irrigation"
    assert _clinical_route("제품혈액투석액", "주사", "IJ", "", PRODUCT_FORMS) == "injection"
    assert _clinical_route("포리스타질연질캡슐", "내복", "CS", "", PRODUCT_FORMS) == "oral"
    assert _clinical_route("포리스타질연질캡슐", "외용", "CS", "", PRODUCT_FORMS) == "vaginal"
    assert _clinical_route("바이오캅지", "외용", "IS", "", PRODUCT_FORMS) == "unknown"
    assert _clinical_route("바이오캅지유사품", "주사", "IS", "", PRODUCT_FORMS) == "unknown"


def test_dialysate_is_excluded_from_strength_comparison():
    result = identity("641902121")
    assert result["clinical_route"] == "hemodialysis"
    assert result["strengths"] == "unknown"
    assert "strength_evidence" not in result


def test_preparation_takes_precedence_over_salt_marker():
    for code in ("694003780", "648200310"):
        result = identity(code)
        labelled, = result["strengths"]
        suffix, = result["strength_evidence"]
        assert labelled["role"] == "labelled_amount"
        assert "per" not in labelled
        assert suffix["basis"] == "unknown"
        assert "과립" in suffix["substance"]


def test_equal_numbers_keep_separate_annotated_evidence():
    result = identity("051700030")
    labelled, = result["strengths"]
    suffix, = result["strength_evidence"]
    assert labelled["amount"] == suffix["amount"] == "9.96"


def test_unlisted_units_remain_distinct():
    row = ROWS["654400091"]
    result = normalize_product_identity(row, catalogue_codes=ROWS, moieties=("unreviewed protein",))
    assert result["strengths"] == "unknown"
    assert {amount["unit"] for amount in result["strength_evidence"]} == {"IU", "units"}


def test_equal_numerators_do_not_hide_different_container_totals():
    row = dict(ROWS["050400011"], itmNm=ROWS["050400011"]["itmNm"].replace("/10mL", "/1mL"))
    result = normalize_product_identity(row, catalogue_codes=ROWS, moieties=MOIETIES["050400011"])
    assert result["strength_review"] == "amount_basis_unresolved"


def test_equivalent_units_do_not_make_different_amounts_equal():
    result = identity("652001241")
    assert result["strength_review"] == "amount_basis_unresolved"
    assert {value["amount"] for value in result["strength_evidence"]} == {"400", "424"}


def test_reviewed_denominator_does_not_apply_to_a_different_brand():
    row = dict(ROWS["670800431"], itmNm=ROWS["670800431"]["itmNm"].replace("휴물린알주", "검토전제품주"))
    result = normalize_product_identity(row, catalogue_codes=ROWS, moieties=MOIETIES["670800431"])
    assert result["strength_review"] == "amount_basis_unresolved"


def test_parenthesized_count_preserves_fill_per_container():
    row = dict(ROWS["643200051"], nomNm="500(2)")
    assert normalize_product_identity(row, catalogue_codes=ROWS)["package"] == "500 mL/병 × 2"
    row["nomNm"] = "500(0)"
    assert "package" not in normalize_product_identity(row, catalogue_codes=ROWS)


def test_bare_volume_pricing_needs_independent_fill_evidence():
    row = dict(ROWS["A12651481"], itmNm="파마할로탄")
    assert "package" not in normalize_product_identity(row, catalogue_codes=ROWS)


def test_salt_annotation_does_not_replace_a_different_moiety():
    row = ROWS["651601741"]
    result = normalize_product_identity(row, catalogue_codes=ROWS, moieties=("hyaluronate",),
                                        moiety_aliases={"히알루론산나트륨": "hyaluronate"})
    assert result["strength_review"] == "moiety_amount_unresolved"


def test_named_salt_with_two_different_amounts_keeps_label_basis_unknown():
    row = dict(ROWS["651601741"], itmNm="제품주15mg(히알루론산나트륨)_(20mg/2mL)")
    result = normalize_product_identity(row, catalogue_codes=ROWS,
                                        moieties=MOIETIES["651601741"])
    assert result["strength_review"] == "amount_basis_unresolved"
    assert all(value["basis"] == "unknown" for value in result["strength_evidence"])


@pytest.mark.parametrize("code", ["642401450", "670305130"])
def test_additional_salt_markers_keep_label_and_unassigned_suffix(code):
    result = identity(code)
    label, = result["strengths"]
    suffix, = result["strength_evidence"]
    assert label["role"] == "labelled_amount"
    assert suffix["basis"] == "unknown"
    assert "substance" not in suffix


@pytest.mark.parametrize("code", ["075000050", "079300010"])
def test_reviewed_zinc_equivalence_is_documented(code):
    result = identity(code)
    label, = result["strengths"]
    suffix, = result["strength_evidence"]
    assert (label["amount"], label["basis"], label["certainty"]) == ("25", "base", "reviewed")
    assert (suffix["amount"], suffix["basis"]) == ("84", "salt")


def test_reviewed_equivalent_does_not_apply_to_another_amount():
    row = dict(ROWS["664600111"], itmNm=ROWS["664600111"]["itmNm"].replace("8mg", "9mg"))
    result = normalize_product_identity(row, catalogue_codes=ROWS, moieties=MOIETIES["664600111"])
    assert result["strength_review"] == "moiety_amount_unresolved"
    assert result["strength_evidence"][0]["amount"] == "9"


def test_moved_inputs_are_named(tmp_path, committed_permits):
    receipt = json.loads((ROOT / "eval/product_identity_coverage.json").read_bytes())
    stale = (committed_permits[0], "0" * 64)
    assert _moved_inputs(receipt, tmp_path / "data", stale) == ["MFDS permit fields", "HIRA catalogue snapshot"]
