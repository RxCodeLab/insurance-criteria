import re
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256


KST = timezone(timedelta(hours=9))


def parse_date(value: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}", value):
        raise ValueError("진료일은 YYYYMMDD 형식의 실제 날짜여야 합니다.")
    return date.fromisoformat(value)


def valid_feed_window(feed, entry):
    try:
        if entry["feed"] != feed:
            return False
        first = parse_date(entry["first_covered"])
        checked = parse_date(entry["verified_through"])
        history = entry["historical"]
        holes = entry["holes"]
        observed = entry.get("observed_days", ())
        if "last_success" in entry and parse_date(entry["last_success"]) < checked:
            return False
        unplaced = entry.get("unplaced", 0)
        if unplaced is not None and (type(unplaced) is not int or unplaced < 0):
            return False
        return (first <= checked and history in {"verified", "unknown"}
                and isinstance(holes, (list, tuple))
                and all(first <= parse_date(hole["from"]) <= parse_date(hole["until"]) <= checked
                        for hole in holes)
                and isinstance(observed, (list, tuple))
                and (history == "verified" or bool(observed))
                and all(first <= parse_date(day) <= checked for day in observed))
    except (KeyError, TypeError, ValueError):
        return False


def feed_horizon(entry):
    holes = [(hole["from"], hole["until"]) for hole in entry["holes"]]
    if entry["historical"] != "verified":
        return max((day for day in entry.get("observed_days", ())
                    if entry["first_covered"] <= day <= entry["verified_through"]
                    and not any(first <= day <= last for first, last in holes)), default=None)
    day = entry["verified_through"]
    while hole := next(((first, last) for first, last in holes if first <= day <= last), None):
        day = serialize_date(parse_date(hole[0]) - timedelta(days=1))
    return day if day >= entry["first_covered"] else None


def serialize_date(value: date) -> str:
    return value.isoformat().replace("-", "")


def today_kst(now: datetime | None = None) -> str:
    return serialize_date((now if now is not None else datetime.now(KST)).astimezone(KST).date())


def within(span, value):
    return span[0] <= value and (not span[1] or value < span[1])


def member_state(member: dict, value: str) -> str:
    parse_date(value)
    start, end = member["valid_from"], member["valid_to"]
    runs = member.get("intervals")
    horizon = max((evidence["checked_through"] for evidence in member["proof"]), default=None)
    if (runs or member["kind"] == "deletion") and horizon and horizon < value:
        return "해당일 확인 불가"
    if member["kind"] == "snapshot":
        return "시행 중" if any(
            value == evidence["checked_through"] for evidence in member["proof"]) else "해당일 확인 불가"
    if member["kind"] == "deletion":
        return "종료" if horizon and start and within((start, end), value) and (
            not member["unverified_from"] or value < member["unverified_from"]) else "해당일 확인 불가"
    if runs:
        active = [span for span in runs if len(span) == 2]
        if not any(within(span, value) for span in active):
            if any(within(span, value) for span in runs if len(span) > 2):
                return "종료"
            if value < min(span[0] for span in runs):
                return "해당일 확인 불가" if member.get("earlier_unknown") else "시행 전"
            return "해당일 확인 불가"
        start = min(span[0] for span in active)
    if end and end <= value and not runs:
        return "종료"
    if member["kind"] != "operative" or not start:
        return "해당일 확인 불가"
    if value < start:
        return "해당일 확인 불가" if member.get("earlier_unknown") or value < (member.get("known_from") or "") else "시행 전"
    if any(first <= value and (last is None or value < last) for first, last in member.get("conflicts", ())):
        return "이력 상충"
    if member["unverified_from"] and member["unverified_from"] <= value:
        return "해당일 확인 불가"
    if any(start <= value <= evidence["checked_through"] for evidence in member["proof"]):
        return "시행 중"
    return "해당일 확인 불가"


def proven_state(member: dict, value: str):
    if member_state(member, value) != "해당일 확인 불가":
        return None
    checks = sorted(evidence["checked_through"] for evidence in member["proof"])
    if not checks or checks[-1] >= value or member.get("unverified_from") and member["unverified_from"] <= value:
        return None
    day = checks[-1]
    if any(first <= value and (last is None or value < last) for first, last in member.get("conflicts", ())):
        return None
    state = member_state(member, day)
    return (state, day) if state in ("시행 중", "종료") else None


def state_label(member: dict, value: str) -> str:
    proven = proven_state(member, value)
    if proven:
        return f"{proven[1][:4]}-{proven[1][4:6]}-{proven[1][6:]}까지 {proven[0]} 확인"
    return member_state(member, value)


def stands_on(member: dict, value: str) -> bool:
    """Whether the edition applies on a day, by what was known at the last check when the day is later than that.

    A known end or a known later start counts. A check that stopped early or a disputed period does not carry forward.
    An edition announced before it starts has no check of its own yet: its notice is the evidence for the start.
    """
    state = member_state(member, value)
    if state != "해당일 확인 불가":
        return state == "시행 중"
    checked = max((evidence["checked_through"] for evidence in member["proof"]), default="")
    announced = member["kind"] == "operative" and not member.get("earlier_unknown")
    if (member["kind"] not in ("operative", "snapshot") or checked >= value or not checked and not announced
            or member.get("unverified_from") and member["unverified_from"] <= value
            or any(within(conflict, value) for conflict in member.get("conflicts", ()))):
        return False
    return any(within((span[0] or "", span[1]), value)
               for span in member.get("intervals") or [(member["valid_from"], member["valid_to"])] if len(span) == 2)


def revision_member(record, members):
    sequence = record["sequence"]
    if record.get("series") == "mohw_benefit":
        sequence = sequence.rsplit(":", 1)[-1]
    key = (record.get("identity", record.get("key")), sequence)
    return members.get((*key, record.get("attachment_ordinal")), members.get(key))


def revision_fragment(record, member=None):
    if member and member.get("ledger_revision_id"):
        return "revision-" + member["ledger_revision_id"]
    sequence = str(record["sequence"])
    if record.get("series") and re.fullmatch(r"[0-9a-f]{16}", sequence.rsplit(":", 1)[-1]):
        return "revision-" + sequence.rsplit(":", 1)[-1]
    locator = f'{sequence}:{record.get("attachment_ordinal") or ""}:{record.get("attachment_sha256") or ""}'
    return "revision-" + sha256(locator.encode()).hexdigest()[:20]


def notice_fragment(step):
    source = "|".join(step[field] for field in ("effective_date", "notice", "url", "kind"))
    return "onc-notice-" + sha256(source.encode()).hexdigest()[:20]
