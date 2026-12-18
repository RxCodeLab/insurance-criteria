import json
from pathlib import Path

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.infra.common import atomic_json


SOURCES = {
    "law": "법제처 고시",
    "mfds": "식약처 허가정보",
    "benefit": "보건복지부 보험급여",
    "hira": "심평원 항암요법·심사지침",
    "hira_products": "심평원 약가기준",
}
COLLECTION_PATH = Path("data/collection.json")


def read_collection(path: Path = COLLECTION_PATH) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(record, dict):
        raise ValueError("수집 상태 파일 형식이 올바르지 않습니다")
    return record


def source_date(record: dict, source: str) -> str:
    return record.get("source_dates", {}).get(source, record.get("last_success_date", ""))


def stale_source_dates(record: dict) -> dict[str, str]:
    if "source_dates" not in record:
        return {}
    dates = {source: source_date(record, source) for source in SOURCES}
    for day in dates.values():
        if day:
            parse_date(day)
    latest = max(dates.values())
    return {source: day for source, day in dates.items() if day and day < latest}


def record_collection(path: Path, day: str, succeeded: set[str]) -> None:
    parse_date(day)
    if not succeeded or not succeeded <= SOURCES.keys():
        raise ValueError("성공한 수집 출처를 확인할 수 없습니다")
    previous = read_collection(path)
    dates = {source: day if source in succeeded else source_date(previous, source) for source in SOURCES}
    for value in dates.values():
        if value:
            parse_date(value)
    if succeeded == SOURCES.keys():
        previous["last_success_date"] = day
    atomic_json(path, {**previous, "source_dates": dates})
