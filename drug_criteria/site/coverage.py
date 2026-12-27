import json
import re
from html import escape

from drug_criteria.search.names import iso_date
from drug_criteria.site.assets import compact_css, icon_links, page_script


MODE_LABELS = {"full": "내용 수록", "link": "공식 자료 링크"}
SITE_LISTS = {
    "37382": ("../catalog/index.html#drug", "약제 기준 목록 보기"),
    "2105208": ("../catalog/index.html#mohw_benefit", "보험급여 기준 이력 보기"),
    "hira-oncology": ("../catalog/index.html#hira_onc", "심평원 항암요법 목록 보기"),
    "hira-guideline": ("../catalog/index.html#hira_guideline", "심평원 심사지침 목록 보기"),
    "3074384": ("../targets/material.html?mode=all", "치료재료 품명 찾기"),
}
DATE_CONTROL = (
    '<div class="coverage-date" id="care-date-control" data-collected="__COLLECTED__" hidden>'
    '<button id="care-date-toggle" type="button" aria-controls="care-date-editor" '
    'aria-expanded="false" aria-describedby="care-date-scope"></button>'
    '<span id="care-date-scope">__CARE_DATE_SCOPE__</span>'
    '<button id="care-date-latest" type="button" hidden>최신으로</button>'
    '__IN_FORCE_ONLY__'
    '<div id="care-date-editor" hidden><label for="care-date">진료일</label> '
    '<input id="care-date" type="date" min="0001-01-01" max="9999-12-31" '
    'aria-describedby="care-date-scope care-date-error"> '
    '<button id="care-date-today" type="button" hidden>오늘로 보기</button> '
    '<button id="care-date-done" type="button">완료</button> '
    '<button id="care-date-cancel" type="button">취소</button>'
    '<p id="care-date-error" role="status"></p></div>__STALE__</div>'
)
STALE_NOTICE = ('<p id="care-date-stale" hidden><span id="care-date-collected">자료는 __COLLECTED_ISO__까지 확인 · </span>'
                '<span id="care-date-unchecked"></span></p>')
IN_FORCE_ONLY = ('<label class="care-date-filter"><input id="in-force-only" type="checkbox" '
                 'aria-describedby="care-date-scope"> 시행 중만</label>')
REGISTRY_FIELDS = ("수록 방식", "수록 건수", "확인한 범위")
COMPACT_DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(?!\d)")


def coverage_style() -> str:
    return f"<style>{compact_css('coverage.css')}</style>"


def date_script() -> str:
    return "<script>" + page_script("coverage-date.js") + "</script>"


def date_control(*, search=False, collected: str = "") -> str:
    scope = "이 날짜 기준으로 시행 여부 표시"
    collected = collected if re.fullmatch(r"\d{8}", collected or "") else ""
    stale = STALE_NOTICE.replace("__COLLECTED_ISO__", f"{collected[:4]}-{collected[4:6]}-{collected[6:]}") if collected else ""
    return (DATE_CONTROL.replace("__CARE_DATE_SCOPE__", scope).replace("__IN_FORCE_ONLY__", IN_FORCE_ONLY if search else "")
            .replace("__COLLECTED__", collected).replace("__STALE__", stale))


def scope_markup(view: dict, *, brief=False) -> str:
    if brief:
        return ('<p id="search-scope">약제·행위·치료재료 급여기준과 관련 자료 일부 수록 '
                '<a href="coverage/index.html" data-coverage-link>수록 범위</a></p>')
    labels = [source["scope_label"] for source in view["sources"]
              if source.get("scope_label") and source["published_count"]]
    partial = any(" 일부" in label for label in labels)
    labels = [label.replace(" 일부", "") for label in labels]
    text = ("일부 수록: " if partial else "") + " · ".join(labels) if labels else "수록된 검색 자료 없음"
    return (f'<p id="search-scope">{escape(text)} '
            '<a href="coverage/index.html" data-coverage-link>수록 범위</a></p>')


def state_markup(member: dict) -> str:
    proof = max((item["checked_through"] for item in member["proof"]), default="")
    fields = {"kind": member["kind"], "start": member["valid_from"], "end": member["valid_to"],
              "unverified": member["unverified_from"], "known-from": member.get("known_from"), "checked": proof,
              "conflicts": member.get("conflicts") and json.dumps(member["conflicts"], separators=(",", ":")),
              "intervals": member.get("intervals") and json.dumps(member["intervals"], separators=(",", ":"))}
    if member.get("earlier_unknown"):
        fields["earlier-unknown"] = "true"
    if member.get("steps"):
        fields["steps"] = json.dumps(member["steps"], ensure_ascii=False, separators=(",", ":"))
        fields["notice-label"] = member["notice_label"]
    if member["kind"] == "snapshot":
        fields["points"] = ",".join(item["checked_through"] for item in member["proof"])
    # coverage-date.js reads a missing field as an empty one.
    attributes = " ".join(f'data-{name}="{escape(value)}"' for name, value in fields.items() if value)
    return f'<span class="coverage-state" data-coverage-state {attributes} hidden></span>'


def source_links(source: dict) -> list[str]:
    links = [f'<a href="{escape(feed["official_url"])}">{escape(feed["label"])}</a>'
             for feed in source["feeds"] if feed["role"] != "verification"]
    if source.get("edition_url"):
        links.insert(0, f'<a href="{escape(source["edition_url"])}">확인한 책자 원문</a>')
    return links


def published_count(source: dict) -> str:
    if not source["published_count"]:
        return "링크만 제공"
    unit = source["published_unit"]
    return f'{escape(unit)} {source["published_count"]:,}{"개" if unit in ("코드", "과거 코드", "행위 코드", "기준", "품목") else "건"}'


def coverage_page(view: dict, *, products: bool = False) -> str:
    """List what the site holds first, then name the sources it does not hold.

    Collection phases, ledger counts and edition counts stay in coverage/phase1.json.
    """
    rows, cards, absent = [], [], {}
    for source in view["sources"]:
        label = escape(source["label"])
        links = source_links(source)
        if not source["published_count"] and source["publish_mode"] != "link":
            note = " · 고시 목록 대신 심평원 약가기준 품목을 약제 정보 페이지에 표시" if products and source["id"] == "26307" else ""
            absent.setdefault(source["regime"], []).append(
                f'<li>{label}{note} <span class="coverage-links">{" ".join(links)}</span></li>')
            continue
        if source["id"] in SITE_LISTS and source["published_count"]:
            href, text = SITE_LISTS[source["id"]]
            links.insert(0, f'<a href="{href}" data-coverage-link>{text}</a>')
        history = COMPACT_DATE.sub(r'<span class="coverage-day">\1-\2-\3</span>', escape(source["history"]).replace("–", " ~ "))
        if source["edition"]:
            history = f'{escape(source["edition"])} · {history}'
        if source.get("baseline_date"):
            history += f' · 기준일 {iso_date(source["baseline_date"])}'
        linked = f'<div class="coverage-links">{" ".join(links)}</div>' if links else ""
        values = (MODE_LABELS[source["publish_mode"]], published_count(source), history)
        cells = "".join(f"<td>{value}</td>" for value in values)
        rows.append(f'<tr><th scope="row">{label}{linked}</th>{cells}</tr>')
        fields = "".join(f"<div><dt>{field}</dt><dd>{value}</dd></div>"
                         for field, value in zip(REGISTRY_FIELDS, values, strict=True))
        cards.append(f"<li><h3>{label}</h3>{linked}<dl>{fields}</dl></li>")
    headings = "".join(f'<th scope="col">{field}</th>' for field in ("자료", *REGISTRY_FIELDS))
    included = (f'<h2 id="included">수록한 자료 {len(rows)}종</h2>'
                f'<table class="coverage-table"><thead><tr>{headings}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
                f'<ul class="coverage-list" role="list">{"".join(cards)}</ul>') if rows else ""
    missing = "".join(f"<h3>{escape(regime)}</h3><ul>{''.join(items)}</ul>" for regime, items in absent.items())
    count = sum(map(len, absent.values()))
    excluded = (f'<section class="coverage-absent"><h2 id="not-included">수록하지 않은 자료 {count}종</h2>'
                f'<p class="meta">원문이 이 사이트에 없습니다. 공식 사이트에서 확인하세요.</p>{missing}</section>') if count else ""
    summary = (f'<p>{len(rows)}종은 내용이나 공식 링크를 수록했고, <a href="#not-included">{count}종은 수록하지 않았습니다</a>.</p>'
               if rows and count else "")
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>수록 범위</title>{icon_links("../")}<style>{compact_css("site.css")}</style>{coverage_style()}'
        '</head><body><nav aria-label="탐색"><a href="../" data-coverage-link>급여기준 검색</a></nav>'
        f'<main><h1>수록 범위</h1><p class="meta">게시 자료 기준일 {iso_date(view["as_of"])} (한국 시간)</p>'
        f'{summary}{included}{excluded}</main>{date_script()}</body></html>\n'
    )
