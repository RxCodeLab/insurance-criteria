import json
import re
from dataclasses import dataclass
from pathlib import Path

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.contracts.stage4b import DIRECTORY, FEE_LOOKUP, OPERATIONS, RIGHTS, digest
from drug_criteria.infra.common import validate_credential_urls
from drug_criteria.storage.material_observation import (
    approved_gzip, load_material_observation, read_pinned, require_fields, strict_json,
)


PROCEDURE_MANIFEST = "procedure-manifest.json"
HISTORY_MANIFEST = "material-mohw-manifest.json"
SOURCE_FILES = {
    PROCEDURE_MANIFEST, HISTORY_MANIFEST, "fee-observation-receipt.json", "fee-lookup-sample.json.gz",
    "fee-statistical-navigation.json.gz", "fee-notice-witnesses.json.gz", "fee-block2-observation.json.gz",
    "material-mohw-28658.json.gz",
}
FEE_RECEIPT_FIELDS = {
    "kind", "dataset", "fetched_on_kst", "transport", "page_count", "source_row_count", "projected_row_count",
    "operations", "ordered_page_receipts_sha256", "raw_snapshot_gzip_sha256", "source", "official_lookup",
    "rights", "provider_fields", "projection_format", "projection",
}
FEE_ENDPOINTS = {
    "diagnosis": "getDiagnossMdfeeList",
    "pharmacy": "getPharmacyMdfeeList",
    "korean_medicine": "getCmdcMdfeeList",
}
FEE_TRANSPORT = {
    "method": "GET", "filter": {"mdfeeCd": "%"}, "page_parameter": "pageNo",
    "page_size_parameter": "numOfRows", "page_size": 10000, "operation_order": list(FEE_ENDPOINTS),
}


@dataclass(frozen=True)
class Stage4bInputs:
    observed_materials: list
    material_receipt: dict
    historical_materials: dict
    december_materials: dict
    material_locators: list
    december_checked: str
    fee_rows: list
    fee_receipt: dict
    statistics: dict
    statistic_rows: list
    witness_rows: list
    selective_classes: dict
    special: dict
    fee_sources: tuple


def checked_json(directory, reference):
    raw = read_pinned(directory, reference)
    if reference["name"].endswith(".gz"):
        raw = approved_gzip(raw)
    text = raw.decode()
    validate_credential_urls(text, direct=True)
    return strict_json(text)


def read_manifest(directory, name):
    path = directory / name
    if path.is_symlink():
        raise ValueError("대상 자료 매니페스트는 심볼릭 링크를 사용할 수 없습니다.")
    value = strict_json(path.read_bytes())
    if value["schema_version"] != 1:
        raise ValueError("대상 자료 매니페스트 형식이 올바르지 않습니다.")
    return value


def source_blob(directory, reference, name):
    if reference.get("name") != name:
        raise ValueError("4b 게시 입력 파일명이 허용 목록과 다릅니다.")
    return checked_json(directory, reference)


def hex_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def fee_observation(directory, reference):
    receipt = source_blob(directory, reference, "fee-observation-receipt.json")
    require_fields(receipt, FEE_RECEIPT_FIELDS)
    parse_date(receipt["fetched_on_kst"])
    if (receipt["kind"] != "observation" or receipt["dataset"] != "15021028"
            or receipt["provider_fields"] != ["mdfeeCd"] or receipt["transport"] != FEE_TRANSPORT
            or receipt["source"] != "건강보험심사평가원" or receipt["official_lookup"] != FEE_LOOKUP
            or receipt["rights"] != RIGHTS
            or receipt["projection_format"] != "compact UTF-8 JSON operation/code pairs with source metadata; gzip-9 mtime=0"
            or any(not hex_digest(receipt[key]) for key in ("ordered_page_receipts_sha256", "raw_snapshot_gzip_sha256"))
            or any(type(receipt[key]) is not int for key in ("page_count", "source_row_count", "projected_row_count"))):
        raise ValueError("수가 코드 관측판 형식이 올바르지 않습니다.")
    operations = receipt["operations"]
    if not isinstance(operations, list) or len(operations) != len(FEE_ENDPOINTS):
        raise ValueError("수가 코드 관측판 운영 구분이 올바르지 않습니다.")
    for operation, (scope, method) in zip(operations, FEE_ENDPOINTS.items(), strict=True):
        require_fields(operation, {"scope", "endpoint", "page_count", "row_count", "ordered_page_receipts_sha256"})
        if (operation["scope"] != scope
                or operation["endpoint"] != f"https://apis.data.go.kr/B551182/mdfeeCrtrInfoService/{method}"
                or not hex_digest(operation["ordered_page_receipts_sha256"])
                or any(type(operation[field]) is not int or operation[field] < 1 for field in ("page_count", "row_count"))):
            raise ValueError("수가 코드 관측판 운영 구분이 올바르지 않습니다.")
    if (sum(row["page_count"] for row in operations) != receipt["page_count"]
            or sum(row["row_count"] for row in operations) != receipt["source_row_count"]):
        raise ValueError("수가 코드 관측판 집계가 일치하지 않습니다.")
    projection = source_blob(directory, receipt["projection"], "fee-block2-observation.json.gz")
    require_fields(projection, {"source", "fetch_date", "official_lookup", "rights", "rows"})
    if (projection["source"] != "HIRA 15021028" or projection["fetch_date"] != receipt["fetched_on_kst"]
            or projection["official_lookup"] != FEE_LOOKUP or projection["rights"] != RIGHTS):
        raise ValueError("수가 코드 투영 자료의 출처가 일치하지 않습니다.")
    rows = projection["rows"]
    if not isinstance(rows, list) or len(rows) != receipt["projected_row_count"] or any(
            not isinstance(row, list) or len(row) != 2 or not all(isinstance(field, str) for field in row)
            or row[0] not in OPERATIONS or re.fullmatch(r"[A-Z0-9]{5}", row[1]) is None for row in rows):
        raise ValueError("수가 코드 관측 자료가 다릅니다.")
    return receipt, rows


def reviewed_sources(directory):
    procedure = read_manifest(directory, PROCEDURE_MANIFEST)
    require_fields(procedure, {"schema_version", "fee_observation", "statistics", "statutory_witnesses"})
    require_fields(procedure["statistics"], {"dataset", "review_year", "released_on", "blob"})
    require_fields(procedure["statutory_witnesses"], {"scheme", "blob"})
    fee_receipt, fee = fee_observation(directory, procedure["fee_observation"])
    if procedure["statistics"]["dataset"] != "15077713" or procedure["statutory_witnesses"]["scheme"] != "36723":
        raise ValueError("행위 대상 공식 출처가 일치하지 않습니다.")
    parse_date(procedure["statistics"]["released_on"])

    statistics = source_blob(directory, procedure["statistics"]["blob"], "fee-statistical-navigation.json.gz")
    pairs = {tuple(pair) for pair in fee}
    if len(fee) != len(pairs) or any((op, code) not in pairs for op, code, *_ in statistics):
        raise ValueError("통계 분류와 수가 코드 관측 자료가 일치하지 않습니다.")
    witnesses = source_blob(directory, procedure["statutory_witnesses"]["blob"], "fee-notice-witnesses.json.gz")
    historical = read_manifest(directory, HISTORY_MANIFEST)
    require_fields(historical, {"schema_version", "december_checked_through", "history", "fee_lookup_sample"})
    history = source_blob(directory, historical["history"], "material-mohw-28658.json.gz")
    require_fields(history, {"history", "december", "locations"})
    sample = source_blob(directory, historical["fee_lookup_sample"], "fee-lookup-sample.json.gz")
    if sorted(sample) != [["diagnosis", "10100"], ["korean_medicine", "10100"]]:
        raise ValueError("수가 코드 충돌 표본이 다릅니다.")
    parse_date(historical["december_checked_through"])
    return (history["history"], history["december"], history["locations"], historical["december_checked_through"],
            sorted(pairs | set(map(tuple, sample))), fee_receipt, procedure["statistics"], statistics, witnesses,
            ((fee, fee_receipt["projection"]["sha256"], fee_receipt["fetched_on_kst"]),
             (sample, historical["fee_lookup_sample"]["sha256"], "검토 표본")))


def stage4b_source_paths(directory):
    present = {directory / name for name in SOURCE_FILES if (directory / name).exists()
               or (directory / name).is_symlink()}
    if present:
        reviewed_sources(directory)
    return present


def load_stage4b(data_root, selective_classes, special):
    directory = data_root / DIRECTORY
    material_receipt, observed = load_material_observation(directory)
    *sources, fee_sources = reviewed_sources(directory)
    return Stage4bInputs(observed, material_receipt, *sources, selective_classes, special, fee_sources)


def read_asset(site: Path, reference: list):
    relative, checksum, *selector = reference
    if not relative.startswith("targets/") or not re.fullmatch(r"[a-z0-9/-]+\.json", relative):
        raise ValueError("대상 자료 경로가 올바르지 않습니다.")
    path = site / relative
    if path.is_symlink():
        raise ValueError("대상 자료는 심볼릭 링크를 사용할 수 없습니다.")
    content = path.read_bytes()
    if digest(content) != checksum:
        raise ValueError("대상 자료 해시가 일치하지 않습니다.")
    value = json.loads(content)
    if selector:
        key, = selector
        if key not in value:
            raise ValueError("대상 자료에 선택한 항목이 없습니다.")
        return value[key]
    return value
