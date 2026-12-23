import json
import re
from html import escape

from drug_criteria.search.names import iso_date
from drug_criteria.site.assets import ASSETS, compact_css, icon_links


MODE_LABELS = {"full": "본문", "link": "공식 링크", "audit": "검증 전용", "uncollected": "미수록"}
DATE_CONTROL = (
    '<div class="coverage-date" id="care-date-control" data-collected="__COLLECTED__" hidden>'
    '<button id="care-date-toggle" type="button" aria-controls="care-date-editor" '
    'aria-expanded="false" aria-describedby="care-date-scope"></button>'
    '<span id="care-date-scope">__CARE_DATE_SCOPE__</span>'
    '__IN_FORCE_ONLY__'
    '<div id="care-date-editor" hidden><label for="care-date">진료일</label> '
    '<input id="care-date" type="date" min="0001-01-01" max="9999-12-31" '
    'aria-describedby="care-date-scope care-date-error"> '
    '<button id="care-date-done" type="button">완료</button> '
    '<button id="care-date-cancel" type="button">취소</button>'
    '<p id="care-date-error" role="status"></p></div>__STALE__</div>'
)
STALE_NOTICE = ('<p id="care-date-stale" hidden>자료는 __COLLECTED_ISO__까지 확인 · '
                '<span id="care-date-unchecked"></span>'
                '<button id="care-date-today" type="button" hidden>오늘로 보기</button></p>')
IN_FORCE_ONLY = ('<label class="care-date-filter"><input id="in-force-only" type="checkbox" '
                 'aria-describedby="care-date-scope"> 시행 중만</label>')
REGISTRY_FIELDS = ("단계", "게시 방식", "이력 범위", "원장·게시 수")
REFERENCE_FREQUENCY = re.compile(r" · (\d+)/(\d+)/(\d+)$")


def coverage_style() -> str:
    return f"<style>{compact_css('coverage.css')}</style>"


def date_script() -> str:
    return "<script>" + (ASSETS / "coverage-date.js").read_text(encoding="utf-8") + "</script>"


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
              "conflicts": json.dumps(member.get("conflicts", []), separators=(",", ":")),
              "intervals": json.dumps(member.get("intervals", []), separators=(",", ":"))}
    if member.get("earlier_unknown"):
        fields["earlier-unknown"] = "true"
    if member.get("steps"):
        fields["steps"] = json.dumps(member["steps"], ensure_ascii=False, separators=(",", ":"))
        fields["notice-label"] = member["notice_label"]
    if member["kind"] == "snapshot":
        fields["points"] = ",".join(item["checked_through"] for item in member["proof"])
    attributes = " ".join(f'data-{name}="{escape(value or "")}"' for name, value in fields.items())
    return f'<span class="coverage-state" data-coverage-state {attributes} hidden></span>'


def coverage_page(view: dict) -> str:
    rows, cards = [], []
    for source in view["sources"]:
        label = escape(source["label"])
        links = []
        for feed in source["feeds"]:
            if feed["role"] == "verification":
                continue
            links.append(f'<a href="{escape(feed["official_url"])}">{escape(feed["label"])}</a>')
        if source.get("edition_url"):
            links.insert(0, f'<a href="{escape(source["edition_url"])}">확인한 책자 원문</a>')
        history = escape(source["history"])
        reference = REFERENCE_FREQUENCY.sub(
            r" · 2024년 \1건, 2025년 \2건, 2026년(조사일까지) \3건",
            source["reference_history"],
        )
        edition = source["edition"]
        if edition:
            history = f"{escape(edition)} · {history}"
        if source.get("baseline_date"):
            history += f' · 기준일 {escape(source["baseline_date"])}'
        if reference:
            history += f'<br><span class="meta">출처 이력 {escape(reference)}</span>'
        counts = []
        for field, name in (("ledger", "원장"), ("published", "게시")):
            count = source[f"{field}_count"]
            counts.append(f'{name} {count:,}{escape(source[f"{field}_unit"])}' if count is not None else f"{name} 미확인")
        source_links = f'<div class="coverage-links">{" · ".join(links)}</div>' if links else ""
        values = (
            f'{escape(source["phase"])} <span class="meta coverage-regime">{escape(source["regime"])}</span>',
            MODE_LABELS[source["publish_mode"]], history, "<br>".join(counts),
        )
        cells = "".join(f"<td>{value}</td>" for value in values)
        rows.append(f'<tr><th scope="row">{label}{source_links}</th>{cells}</tr>')
        fields = "".join(f"<div><dt>{field}</dt><dd>{value}</dd></div>"
                         for field, value in zip(REGISTRY_FIELDS, values, strict=True))
        cards.append(f"<li><h2>{label}</h2>{source_links}<dl>{fields}</dl></li>")
    headings = "".join(f'<th scope="col">{field}</th>' for field in ("자료", *REGISTRY_FIELDS))
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>수록 범위</title>{icon_links("../")}<style>{compact_css("site.css")}</style>{coverage_style()}'
        '</head><body><nav aria-label="탐색"><a href="../" data-coverage-link>급여기준 검색</a></nav>'
        f'<main><h1>수록 범위</h1><p class="meta">게시 자료 기준일 {iso_date(view["as_of"])} (한국 시간)</p>'
        '<div class="coverage-legend">'
        '<p><strong>수록 계획 단계</strong> A 기본 건강보험 자료 · B 건강보험 추가 자료 · C 의료급여 자료</p>'
        '<p><strong>출처 이력</strong> 판은 출처에서 확인한 전체 판 수, 연혁은 그중 출처가 연혁으로 분류한 판 수입니다. '
        '연도별 건수는 해당 연도에 발행된 판 수입니다.</p></div>'
        f'<table class="coverage-table"><thead><tr>{headings}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
        f'<ul class="coverage-list" role="list">{"".join(cards)}</ul></main>{date_script()}</body></html>\n'
    )
