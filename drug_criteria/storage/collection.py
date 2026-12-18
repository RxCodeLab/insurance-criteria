import json
from pathlib import Path

from drug_criteria.contracts.collection import SOURCES
from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.infra.common import atomic_json


COLLECTION_PATH = Path("data/collection.json")


def read_collection(path: Path = COLLECTION_PATH) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(record, dict):
        raise ValueError("수집 상태 파일 형식이 올바르지 않습니다")
    if "source_dates" in record:
        dates = record["source_dates"]
        if not isinstance(dates, dict) or not dates.keys() <= SOURCES.keys():
            raise ValueError("출처별 수집 날짜 형식이 올바르지 않습니다")
        for source in SOURCES:
            day = source_date(record, source)
            if day != "":
                parse_date(day)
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


def record_collection(path: Path, day: str, succeeded: set[str], *, fallback_dates: dict[str, str] | None = None) -> None:
    parse_date(day)
    if not succeeded or not succeeded <= SOURCES.keys():
        raise ValueError("성공한 수집 출처를 확인할 수 없습니다")
    previous = read_collection(path)
    fallback_dates = fallback_dates or {}
    if not fallback_dates.keys() <= SOURCES.keys() - succeeded:
        raise ValueError("이전 자료를 사용한 출처를 확인할 수 없습니다")
    for value in fallback_dates.values():
        parse_date(value)
    dates = {source: day if source in succeeded else fallback_dates.get(source, source_date(previous, source))
             for source in SOURCES}
    for value in dates.values():
        if value:
            parse_date(value)
    if succeeded == SOURCES.keys():
        previous["last_success_date"] = day
    atomic_json(path, {**previous, "source_dates": dates})
