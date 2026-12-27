import json
from pathlib import Path

from drug_criteria.contracts.carried_criteria import SEQUENCES
from drug_criteria.contracts.collection import FEED_HISTORY_FILES, FEED_SOURCES, SOURCES
from drug_criteria.contracts.coverage_dates import parse_date, valid_feed_window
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
    if not isinstance(record.get("feeds", {}), dict):
        raise ValueError("기준 자료별 확인 범위 형식이 올바르지 않습니다")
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
    prior = previous["feeds"] if "feeds" in previous else derived_feed_windows(path.parent, previous)[0]
    if succeeded == SOURCES.keys():
        previous["last_success_date"] = day
    feeds = feed_windows(path.parent, day, succeeded, prior)
    atomic_json(path, {**previous, "source_dates": dates, "feeds": feeds})


def collected_versions(folder: Path) -> set[str]:
    collected = set()
    for meta in folder.glob("*/meta.json"):
        try:
            record = json.loads(meta.read_text(encoding="utf-8"))
            if record.get("complete") is True:
                collected.add(record["version"]["행정규칙일련번호"])
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return collected


def history_start(data: Path, feed: str, day: str) -> str | None:
    if feed not in FEED_HISTORY_FILES:
        return None
    name, raw = FEED_HISTORY_FILES[feed]
    try:
        versions = json.loads((data / name).read_text(encoding="utf-8"))
        listed = sorted((version["시행일자"], version["행정규칙일련번호"]) for version in versions
                        if version["행정규칙일련번호"] not in SEQUENCES)
        for start, _ in listed:
            parse_date(start)
    except (OSError, KeyError, TypeError, ValueError):
        return None
    listed = [(start, sequence) for start, sequence in listed if start <= day]
    collected = collected_versions(data / raw)
    missing = [start for start, sequence in listed if sequence not in collected]
    following = [start for start, _ in listed if not missing or start > max(missing)]
    return following[0] if following else None


def feed_window(data: Path, feed: str, day: str, prior: dict | None) -> dict | None:
    scope = SOURCES[FEED_SOURCES[feed]]
    if feed in FEED_HISTORY_FILES:
        first = history_start(data, feed, day)
        if first is None:
            return None
        window = {"feed": feed, "scope": scope, "first_covered": first, "verified_through": day,
                  "last_success": day, "holes": [], "historical": "verified"}
    else:
        seen = prior["observed_days"] if valid_feed_window(feed, prior) and prior["historical"] == "unknown" else []
        observed = sorted({*(value for value in seen if value < day), day})
        window = {"feed": feed, "scope": scope, "first_covered": observed[0], "verified_through": day,
                  "last_success": day, "holes": [], "historical": "unknown", "observed_days": observed}
    if not valid_feed_window(feed, window):
        raise ValueError("기준 자료별 확인 범위를 기록할 수 없습니다")
    return window


def feed_windows(data: Path, day: str, succeeded: set[str], previous: dict) -> dict:
    windows = {}
    for feed, source in FEED_SOURCES.items():
        prior = previous.get(feed)
        if source not in succeeded:
            if valid_feed_window(feed, prior):
                windows[feed] = prior
            continue
        window = feed_window(data, feed, day, prior)
        if window is not None:
            windows[feed] = window
    return windows


def derived_feed_windows(data: Path, record: dict) -> tuple[dict, set[str]]:
    cached = record.get("feeds")
    windows, mismatched = {}, set()
    for feed, source in FEED_SOURCES.items():
        marker = source_date(record, source)
        prior = cached.get(feed) if cached is not None else None
        if cached is not None and prior is None:
            continue
        if not marker:
            if prior is not None:
                mismatched.add(feed)
            continue
        parse_date(marker)
        if prior is None:
            window = feed_window(data, feed, marker, None)
        elif not valid_feed_window(feed, prior) or prior["verified_through"] > marker:
            mismatched.add(feed)
            continue
        else:
            window = feed_window(data, feed, prior["verified_through"], prior)
            if window != prior:
                mismatched.add(feed)
                continue
        if window is not None:
            windows[feed] = window
    return windows, mismatched
