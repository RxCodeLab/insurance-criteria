import re

SERIES_LABELS = {
    "mohw_benefit": "보험급여",
    "hira_onc": "HIRA 항암요법",
    "hira_guideline": "HIRA 심사지침",
}

# An amendment may print only what changed ("<이하 현행과 같음>"), and a rule laid out over several table rows may stop at "다음과 같이 산정함".
TEXT_GAP = re.compile(r"[생중후]\s*략\s*[>)〉》\]]|이하\s*생략|현행과\s*(?:같음|동일)|(?:- 다\s*음 -|다음과 같이 산정함\.|다음과 같은 경우에 (?:시행 시 )?요양급여(?:로 인정)?함\.)\s*$")
TEXT_GAP_NOTE = "이 본문에는 빠진 부분이 있습니다. 이전 개정이나 고시 원문에서 확인하세요."


def series_name(label):
    """The stored label names the source as HIRA; pages use its Korean short name."""
    return label.replace("HIRA", "심평원")


SERIES_FIELDS = (
    "series", "series_label", "source_url", "notice_label", "valid_to", "end_unknown",
    "unverified_from", "partial", "status", "page_path", "baseline_date", "attribution",
    "link_only", "book_pages", "attachment_name", "attachment_ordinal", "source_position",
    "notice_url", "notice_history", "notice_checked_through", "notice_earlier_unknown", "notice_deleted",
    "notice_intervals",
    "date_note", "notice_issued", "stay", "enacted_by", "addendum",
)
STAY_ACTIONS = {"stayed": "집행정지", "lifted": "집행정지 해제", "resumed": "변경 전 기준 적용"}
HIRA_TERMS = "공공누리 제4유형 (출처 표시 · 상업적 이용금지 · 변경금지)"


def notice_heading(record):
    if record.get("series") and not record["notice_number"]:
        return ""
    return f"{record.get('notice_label', '고시')} 제{record['notice_number']}호"


def hira_attribution(year, title, url):
    return {"credit": f"{year}년 · 건강보험심사평가원 · {title}", "url": url, "terms": HIRA_TERMS}


def notice_attribution(notice_number, url):
    return {"credit": f"건강보험심사평가원 보험인정기준 · 관련근거 보건복지부 고시 제{notice_number}호(약제)", "url": url, "terms": ""}


def series_revision_date(record, date_label):
    if record["effective_date"]:
        effective = f'{date_label(record["effective_date"])} 시행'
    elif record.get("notice_deleted"):
        effective = f'{date_label(record["notice_deleted"])} 삭제'
    else:
        effective = "해당일 확인 불가" if record.get("date_note") else "시행일 미상"
    baseline = record.get("baseline_date")
    return f"{date_label(baseline)} 기준 수록 · {effective}" if baseline and not record.get("notice_url") else effective


def notice_member(record):
    if record.get("notice_deleted") and not record.get("effective_date"):
        return {"kind": "deletion", "valid_from": record["notice_deleted"], "valid_to": None,
                "unverified_from": None,
                "proof": [{"checked_through": record["notice_checked_through"]}]
                if record.get("notice_checked_through") else []}
    if not record.get("notice_checked_through") or not record.get("effective_date"):
        return None
    return {"kind": "operative", "valid_from": record["effective_date"], "valid_to": record.get("valid_to") or None,
            "unverified_from": record.get("unverified_from"),
            "proof": [{"checked_through": record["notice_checked_through"]}],
            **({"earlier_unknown": True} if record.get("notice_earlier_unknown") else {}),
            **({"intervals": record["notice_intervals"]} if record.get("notice_intervals") else {}),
            **({"steps": notice_steps(record), "notice_label": record.get("notice_label", "공고")}
               if notice_steps(record) else {})}


WORDING_STEPS = frozenset({"최초 수록", "문구 시행", "전부개정 문구 시행", "변경", "삭제"})


def notice_steps(record):
    return [{"effective_date": step["effective_date"], "notice": step["notice"], "url": step["url"],
             **({"kind": "삭제"} if step["kind"] == "삭제" else {})}
            for step in record.get("notice_history") or () if step["kind"] in WORDING_STEPS]


def notice_on_day(steps, day):
    if not steps or not day:
        return None
    ordered = sorted(steps, key=lambda step: step["effective_date"])
    return next((step for step in reversed(ordered) if step["effective_date"] <= day), ordered[0])


def notice_history_lines(record, date_label, *, successor=True):
    return [f'{date_label(step["effective_date"])} {step["kind"]} · 공고 제{step["notice"]}호'
            + (f' · {step["disposition"]}' if step.get("disposition") else "")
            + (f' ({successor_label(step)})' if successor and step.get("successor_title") else "")
            for step in record.get("notice_history") or ()]


def successor_label(step):
    scope = f' · {step["successor_scope"]}' if step.get("successor_scope") else ""
    return f'대체 요법: {step["successor_title"]}{scope}'


def stay_line(stay, date_label):
    """What a court's stay means for this edition, in the words of the Ministry's notice."""
    notice, day = f'고시 제{stay["notice_no"]}호', date_label(stay["from"])
    if stay["state"] == "lifted":
        return f'{day}부터 집행정지되었다가 {date_label(stay["until"])} 해제되어 다시 적용됨'
    if stay["state"] == "delayed":
        return f'{notice}가 {day}부터 집행정지되었다가 {date_label(stay["until"])}부터 적용됨'
    effect = f' ({stay["effect"]})' if stay.get("effect") else ""
    lasting = f'. {date_label(stay["checked"])}까지 해제 안내 없음' if stay.get("checked") else ""
    if stay["state"] == "stayed":
        return f"{notice} 중 이 기준이 집행정지되어 {day}부터 적용되지 않음{effect}{lasting}"
    return f"{notice}의 변경이 집행정지({day} 결정)되어 변경 전 기준이 적용됨{effect}{lasting}"


def addendum_heading(record):
    """The addendum articles that hold for this edition, by the names the notice gives them."""
    return "함께 적용되는 부칙: " + ", ".join(article[:article.index(")") + 1] for article in record["addendum"])


def series_evidence(record, date_label):
    evidence = [stay_line(record["stay"], date_label)] if record.get("stay") else []
    if record.get("enacted_by"):
        evidence.append(f'고시 제{record["enacted_by"]}호로 정한 내용을 제{record["notice_number"]}호 전문에서 확인')
    if record.get("notice_issued"):
        evidence.append(f'고시 발령일 {date_label(record["notice_issued"])}, '
                        f'{date_label(record["effective_date"])}부터 소급 적용')
    if record.get("valid_to"):
        evidence.append(f'{date_label(record["valid_to"])} 종료 (해당일 제외)')
    if record.get("end_unknown"):
        evidence.append("종료일 미확인")
    if record.get("unverified_from"):
        evidence.append(f'{date_label(record["unverified_from"])} 이후 적용 미확인')
    if record.get("partial"):
        evidence.append("본문 일부만 확인")
    if record.get("date_note"):
        evidence.append(record["date_note"])
    return evidence


ONC_BOOK = "onc/compilation-2025-210.pdf"
ONC_BOOK_URL = "https://www.hira.or.kr/ebooksc/2026/01/BZ202601052750163.pdf"
GUIDELINE_BOOK = "books/guideline-2026.pdf"
GUIDELINE_URL = "https://www.hira.or.kr/ebooksc/2026/08/BZ202608113877543.pdf"
HIRA_BOOK_URLS = {ONC_BOOK: ONC_BOOK_URL, GUIDELINE_BOOK: GUIDELINE_URL}
BOOK_PAGE_OFFSETS = {"hira_onc": 33, "hira_guideline": 8}


def printed_pages(series, page, last_page=None):
    offset = BOOK_PAGE_OFFSETS[series]
    return [page - offset, (last_page or page) - offset]


def older_book(record):
    """The regimen changed after the booklet was made, so the notice prints its conditions, not the booklet."""
    return bool(record.get("series") == "hira_onc" and record.get("link_only") and record.get("notice_url")
                and record.get("baseline_date") and (record.get("effective_date") or "") > record["baseline_date"])


def book_page_label(record):
    first, last = record["book_pages"]
    return f"책자 {first}쪽" if last == first else f"책자 {first}~{last}쪽"


def source_position(locator):
    """The table and rows a reader can look up. The cells of the locator are for the checks only."""
    span = locator.get("comparison", locator)
    return {key: span[key] for key in ("table", "rows") if key in span}


def attachment_label(record):
    span = record["source_position"]
    rows = span.get("rows", [])
    parts = [f'첨부 {record["attachment_ordinal"]}번 · {record["attachment_name"]}']
    if "table" in span:
        parts.append(f'표 {span["table"]}')
    if rows:
        parts.append(f"행 {rows[0]}" if rows[0] == rows[-1] else f"행 {rows[0]}~{rows[-1]}")
    return " · ".join(parts)
