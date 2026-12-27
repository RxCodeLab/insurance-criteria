"""The page that lists every published criterion, and the home links to it."""
import collections
from html import escape as html_escape
from typing import NamedTuple

from drug_criteria.contracts.coverage_display import BENEFIT_DOMAINS
from drug_criteria.contracts.site_series import SERIES_LABELS, series_name
from drug_criteria.site.assets import REVEAL_SCRIPT, compact_css, icon_links
from drug_criteria.site.coverage import coverage_style, date_control, date_script, state_markup
from drug_criteria.site.urls import REPO_URL, SITE_URL

CATALOG_PAGE = "catalog/index.html"
TITLE = "수록 기준 목록"
STYLE = ("details{border-top:1px solid var(--line)}summary{min-height:44px;padding-block:.6rem}"
         "summary h2{font-size:1.125rem;margin:0}h3,h4{font-size:1rem;font-weight:600;margin:1rem 0 .25rem}"
         ".catalog ul{columns:2;column-gap:2.5rem;margin:.25rem 0 1rem;padding-inline-start:1.2rem}"
         ".catalog li{padding:.25rem 0;break-inside:avoid;word-break:keep-all;overflow-wrap:anywhere}"
         "#mohw_benefit .meta{white-space:nowrap}details>div{scroll-margin-top:3.5rem}@media(max-width:600px){.catalog ul{columns:1}"
         ".catalog li a{display:inline-flex;align-items:center;min-height:44px}}")


class Section(NamedTuple):
    id: str
    label: str
    body: str


def _href(path: str) -> str:
    return html_escape("../" + path)


def class_sort_key(class_no: str) -> tuple:
    if class_no == "미상":
        return (2, 0)
    return (0, 0) if not class_no.isdigit() else (1, int(class_no))


def _drug_section(catalog: list[dict], label: str, link_attribute: str) -> Section:
    by_class: dict[str, list[dict]] = collections.defaultdict(list)
    for entry in catalog:
        by_class[entry["class_no"]].append(entry)
    body = "".join(
        f'<h3>{html_escape(by_class[class_no][0]["class_header"])}</h3><ul>'
        + "".join(f'<li><a href="{_href(entry["path"])}"{link_attribute}>{html_escape(entry["title"])}</a></li>'
                  for entry in by_class[class_no])
        + "</ul>"
        for class_no in sorted(by_class, key=class_sort_key)
    )
    return Section("drug", f"{label} {len(catalog):,}개", body)


def _benefit_section(members: list[dict]) -> Section:
    domains = collections.defaultdict(lambda: collections.defaultdict(list))
    for member in members:
        path = tuple(member["path_display"])
        chapter = path if member["domain"] == "미분류" else path[1:]
        domains[member["domain"]][chapter].append(member)
    sections = []
    for domain in BENEFIT_DOMAINS:
        if domain not in domains:
            continue
        chapters = []
        for path, rows in sorted(domains[domain].items()):
            title = f'<h4>{html_escape(" › ".join(path))}</h4>' if path else ""
            items = []
            for member in sorted(rows, key=lambda row: (row["title_display"], row["valid_from"] or "")):
                original = _href(member["page_path"])
                start = member["valid_from"]
                date = f'{start[:4]}-{start[4:6]}-{start[6:]} 시행' if start else "시행일 미상"
                items.append(
                    f'<li><a href="{original}#revision-{member["revision_id"]}" data-coverage-link>{html_escape(member["title_display"])}</a> '
                    f'<span class="meta">{date}</span> {state_markup(member)}</li>'
                )
            chapters.append(title + "<ul>" + "".join(items) + "</ul>")
        sections.append(f'<section><h3>{domain}</h3>{"".join(chapters)}</section>')
    return Section("mohw_benefit", f"보험급여 기준 이력 {len(members):,}건", "".join(sections))


def catalog_sections(catalog: list[dict], notes: dict[str, dict], coverage: dict | None) -> list[Section]:
    link_attribute = " data-coverage-link" if coverage is not None else ""
    drugs = [entry for entry in catalog if not entry.get("series")]
    sections = [_drug_section(drugs, "약제 기준 목록" if notes else "전체 수록 기준 목록", link_attribute)] if drugs else []
    for series, label in SERIES_LABELS.items():
        if series not in notes:
            continue
        if series == "mohw_benefit" and coverage is not None:
            sections.append(_benefit_section(coverage["benefit_members"]))
            continue
        entries = [entry for entry in catalog if entry.get("series") == series]
        count = notes[series]
        links = "".join(
            f'<li><a href="{_href(entry["path"])}"{link_attribute}>{html_escape(entry["title"])}</a>'
            + (f' <span class="meta">{html_escape(entry["class_header"])}</span>' if entry["class_header"] else "")
            + "</li>"
            for entry in entries
        )
        sections.append(Section(
            series, f"{series_name(label)} {len(entries):,}개",
            f'<p class="meta">수집 원장 집계 · 미배치 {count["unplaced"]:,}건 · 미분류 {count["unclassified"]:,}건 · '
            f'시행일 미상 {count["start_unknown"]:,}건 · 종료일 미확인 {count["end_unknown"]:,}건 · '
            f'일부만 확인 {count["partial"]:,}건 · 검토에만 사용 {count.get("review_only", 0):,}건</p>'
            + (f'<p class="meta">공개 책자 · 책자 미배치 {count.get("book_unplaced", 0):,}건 · '
               f'수록 후 종료일 미확인 {count["published_end_unknown"]:,}건</p>' if series.startswith("hira_") else "")
            + f"<ul>{links}</ul>"))
    return sections


def catalog_links(sections: list[Section]) -> str:
    """Each item keeps the id its list had on the home page, so older addresses still land on it."""
    if not sections:
        return ""
    items = "".join(f'<li id="{section.id}"><a href="{CATALOG_PAGE}#{section.id}" data-coverage-link>'
                    f"{html_escape(section.label)}</a></li>" for section in sections)
    return f'<nav aria-label="{TITLE}"><ul class="catalog-links">{items}</ul></nav>'


def catalog_page(sections: list[Section], footer: str, *, coverage: bool, collected: str = "") -> bytes:
    # The id sits inside the closed list, so a browser opens the list when an address points to it.
    body = "".join(f'<details class="catalog"><summary><h2>{html_escape(section.label)}</h2></summary>'
                   f'<div id="{section.id}">{section.body}</div></details>' for section in sections)
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{TITLE}</title>{icon_links("../")}<link rel="canonical" href="{SITE_URL}{CATALOG_PAGE}">'
        f'<style>{compact_css("site.css")}{STYLE}</style>{coverage_style() if coverage else ""}</head><body>'
        '<nav aria-label="탐색"><a href="../" data-coverage-link>급여기준 검색</a></nav>'
        f'<main><h1>{TITLE}</h1>{date_control(collected=collected) if coverage else ""}{body}</main>'
        f'<footer>{footer}<a href="{REPO_URL}">데이터 수집·검증 과정 보기</a></footer>'
        f'{date_script() if coverage else ""}{REVEAL_SCRIPT}</body></html>\n'
    ).encode()
