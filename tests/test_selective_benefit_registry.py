from dataclasses import fields, is_dataclass
from hashlib import sha256
import json

import pytest

from drug_criteria.l1 import selective_benefit_sources as registry


BASELINE_DIGESTS = {
    "SOURCES": "5ac30881ab39f88978f67464a9658f481347b462cdf8defed981aee8d2077d9b",
    "EXCLUDED": "8cfeb7fa8c5b731273b01c470930a379a12a45e1561eafd81d441a8b34bbdb9b",
    "MISSING_NOTICES": "a4d0fee78b2337975cb0f31fd773edd750fe0e3acdb1efa214ab8b3cd32fea38",
    "REMARKS": "1100fdaf4228529194b56be4bd25e49bbecce58d51a108cab0e1674faca8fc8a",
    "UNSOURCED_LISTINGS": "d7b7f7176e1c2822320312a5d3c76233d1ad52ceabac9a140af548bb4cee4788",
    "INCOMPLETE_ROWS": "a4d0fee78b2337975cb0f31fd773edd750fe0e3acdb1efa214ab8b3cd32fea38",
    "TEXT_DIFFERENCES": "4bb7dcc107ba9dd18dcdc5a246cd2f53a0e3f857d2cf461a7dc1bd16954066a6",
    "REVIEWED_EXCEPTIONS": "6330f77f1fd6d7c4354bfcccfabb0daaa74c2049ec1a324ed5944ce6346464e7",
    "REVIEWED_CHECKS": "281fe6565f9242cedbae8e07f2110c5de648bb421bcdf31aaaf22d21d04b5f2a",
}


def canonical(value):
    if is_dataclass(value):
        return [type(value).__name__, {field.name: canonical(getattr(value, field.name)) for field in fields(value)}]
    if isinstance(value, dict):
        return ["dict", [[canonical(key), canonical(item)] for key, item in value.items()]]
    if isinstance(value, frozenset):
        return ["frozenset", [canonical(item) for item in sorted(value)]]
    if isinstance(value, (tuple, list)):
        return [type(value).__name__, [canonical(item) for item in value]]
    return value


@pytest.mark.parametrize("name, expected", BASELINE_DIGESTS.items())
def test_registry_table_matches_baseline(name, expected):
    payload = json.dumps(canonical(getattr(registry, name)), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert sha256(payload.encode("utf-8")).hexdigest() == expected


@pytest.fixture
def registry_data():
    return json.loads(registry._REGISTRY_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("table", ["SOURCES", "REVIEWED_CHECKS"])
def test_registry_rejects_unknown_record_property(tmp_path, registry_data, table):
    path = tmp_path / "registry.json"
    registry_data[table][0]["unknown"] = True
    path.write_text(json.dumps(registry_data), encoding="utf-8")
    with pytest.raises(ValueError, match=r"unknown properties \['unknown'\]"):
        registry._load_registry(path)


@pytest.mark.parametrize(
    "field, replacement, error",
    [("rows", True, "expected integer"), ("attachments", {}, "expected array"), ("proviso", [], "expected object")],
)
def test_registry_rejects_wrong_field_type(tmp_path, registry_data, field, replacement, error):
    path = tmp_path / "registry.json"
    registry_data["SOURCES"][0][field] = replacement
    path.write_text(json.dumps(registry_data), encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        registry._load_registry(path)


def test_registry_rejects_missing_nullable_field(tmp_path, registry_data):
    path = tmp_path / "registry.json"
    del registry_data["SOURCES"][0]["attachments"][0]["board"]
    path.write_text(json.dumps(registry_data), encoding="utf-8")
    with pytest.raises(ValueError, match=r"missing properties \['board'\]"):
        registry._load_registry(path)


@pytest.mark.parametrize(("table", "error"), [
    ("TEXT_DIFFERENCES", "duplicate record key"),
    ("REVIEWED_CHECKS", "duplicate record"),
])
def test_registry_rejects_duplicate_records(tmp_path, registry_data, table, error):
    path = tmp_path / "registry.json"
    registry_data[table].append(registry_data[table][0])
    path.write_text(json.dumps(registry_data), encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        registry._load_registry(path)


def test_registry_rejects_duplicate_json_properties(tmp_path):
    path = tmp_path / "registry.json"
    path.write_text('{"SOURCES": [], "SOURCES": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON property"):
        registry._load_registry(path)
