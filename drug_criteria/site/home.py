from __future__ import annotations

import json
from hashlib import sha256
from html import escape as html_escape

from drug_criteria.contracts.everyday_names import ALSO_WRITTEN, EVERYDAY_NAMES
from drug_criteria.contracts.hira_products import PRODUCT_INDEX_FILE, SOURCE_CREDIT, SOURCE_PAGE
from drug_criteria.contracts.source_authorization import REVIEWED_CLAIMS_PATH
from drug_criteria.contracts.stage4b import MANIFEST_PATH
from drug_criteria.search.drug_targets import TARGET_INDEX
from drug_criteria.contracts.criteria_constants import ACTION_LABELS, FORM_SUFFIX, ROLE_ORDER
from drug_criteria.search.names import PRODUCT_STRIPPED, iso_date, title_head
from drug_criteria.site.assets import ASSETS, TABLE_SCRIPT, compact_css, icon_links, inline_script, search_script
from drug_criteria.site.catalog import catalog_links, catalog_sections
from drug_criteria.site.coverage import coverage_style, date_control, date_script, scope_markup
from drug_criteria.site.metadata import FOOTER_LABEL_PLACEHOLDER, json_ld, latest_effective_date, social_meta
from drug_criteria.site.urls import DB_DOWNLOAD_URL, SITE_NAME, SITE_URL


HTML = r'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__MAIN_TITLE__ - 건강보험 급여기준·식약처 허가사항 조회</title>
__HEAD_META__
<script>__EARLY_JS__</script>
<style>
__BASE_CSS__
__SEARCH_CSS__
</style>__COVERAGE_STYLE__</head><body>
<h1>__MAIN_TITLE__</h1>
<div class="bar"><div class="bar-input" role="search" aria-label="급여기준 검색"><input id="q" type="search" autocomplete="off" placeholder="__PLACEHOLDER__" aria-label="검색어" aria-describedby="search-scope query-help" enterkeyhint="search"></div>__SCOPE__<p id="query-help">보험코드__STAGE4B_CODES__, 시행일(<span>YYYY-MM-DD</span>)로도 찾습니다__STAGE4B_LINK__</p>__DATE_CONTROL__<nav class="result-navigation" aria-label="검색 결과 바로가기"><p id="result-counts" role="status"></p></nav></div>
__INTRO__
<div id="search-recovery" aria-live="polite"></div>
<main><div id="status" class="meta" aria-live="polite"><p>급여기준 검색 자료를 불러오는 중…</p></div>
<section id="search-filters" aria-label="검색 결과 필터" hidden></section>
<div id="results"></div><div id="section-recovery"></div></main>
<aside id="search-resources">__CATALOG_LINKS____HIRA_PRODUCT_SOURCE__<p id="catalog-stats" class="meta"></p></aside>
<footer>__FOOTER_LABEL__<a href="https://github.com/RxCodeLab/insurance-criteria">데이터 수집·검증 과정 보기</a>__CHANGE_LINKS__</footer>
__COVERAGE_SCRIPT__<script>
__SEARCH_JS__
</script></body></html>'''


def search_chips(examples: list[tuple[str, str]]) -> str:
    return "".join(
        f'<button type="button" data-q="{html_escape(query)}">{html_escape(label)}</button>' for query, label in examples
    )


# What a first visitor may type: an everyday word, a body part with a test, a product name, a disease.
EXAMPLE_SEARCHES = ("충치", "척추 MRI", "키트루다", "당뇨약")


def intro_html(documents: list[dict], *, examples: bool = False) -> str:
    latest_effective = latest_effective_date(documents)
    if not latest_effective:
        chips = [("다파글리플로진", "다파글리플로진"), ("자렐토", "자렐토")]
        return f'<section id="intro" class="intro"><p class="examples">예시 {search_chips(chips)}</p></section>'
    entries = [entry for document in documents if str(document["version"]["시행일자"]) == latest_effective
               for entry in document["entries"] if entry["class_no"] and entry["class_no"] != "일반원칙"]
    ingredients = {}
    for action in ("신설", "변경"):
        for entry in entries:
            ingredient = FORM_SUFFIX.sub("", title_head(entry["title"])) if entry["action"] == action else ""
            if ingredient:
                ingredients.setdefault(" ".join(ingredient.lower().split()), ingredient)
    date = iso_date(latest_effective)
    chips = [(name, name) for name in list(ingredients.values())[:4]] + [(date, f"{date} 시행분")]
    words = f'<p class="examples">검색 예 {search_chips([(word, word) for word in EXAMPLE_SEARCHES])}</p>' if examples else ""
    return f'<section id="intro" class="intro">{words}<p class="examples">최근 바뀐 기준 {search_chips(chips)}</p></section>'


INDEX_DESCRIPTION = ("건강보험 급여기준이 언제 어떻게 바뀌었는지 시행일별로 찾아봅니다. "
                     "보건복지부 고시(약제·보험급여)와 심평원 항암요법·심사지침을 성분명, 제품명, 보험코드, 고시번호로 검색하고 "
                     "진료일에 시행 중이던 기준과 직전 개정과의 차이를 볼 수 있습니다. "
                     "식약처 허가 효능·효과와 심평원 약가기준 품목 정보도 함께 보여 줍니다.")


def index_head(latest_notice: str) -> str:
    website = {"@type": "WebSite", "@id": SITE_URL + "#website", "name": SITE_NAME, "url": SITE_URL,
               "description": INDEX_DESCRIPTION, "inLanguage": "ko"}
    dataset = {
        "@type": "Dataset", "name": "약제 급여기준 변경 이력 데이터", "url": SITE_URL, "inLanguage": "ko",
        "description": ("보건복지부 고시 「요양급여의 적용기준 및 방법에 관한 세부사항(약제)」의 시행일별 급여기준 "
                        "원문과 신설·변경·삭제 이력. 국가법령정보센터 Open API에서 수집해 검증한 SQLite 파일입니다."),
        "isBasedOn": "https://www.law.go.kr/",
        "distribution": {"@type": "DataDownload", "encodingFormat": "application/vnd.sqlite3", "contentUrl": DB_DOWNLOAD_URL},
        **({"dateModified": latest_notice} if latest_notice else {}),
    }
    return chr(10).join([
        f'<meta name="description" content="{INDEX_DESCRIPTION}">',
        '<meta name="robots" content="index,follow">',
        icon_links(""),
        *social_meta(SITE_NAME, INDEX_DESCRIPTION, SITE_URL, "website"),
        f'<link rel="canonical" href="{SITE_URL}">',
        json_ld({"@context": "https://schema.org", "@graph": [website, dataset]}),
    ])


def render_index_page(catalog: list[dict], footer_label: str, documents: list[dict] | None = None,
                      latest_notice: str = "", mfds_build: str = "", *, product_suffixes: tuple[str, ...] = PRODUCT_STRIPPED,
                      lookup_bytes: bytes | None = None, series_notes: dict[str, dict] | None = None,
                      coverage: dict | None = None, coverage_bytes: bytes | None = None, product_digest: str = "",
                      target_digest: str = "", stage4b_digest: str = "", notice_grams: str = "", collected: str = "", newest_notices: dict | None = None,
                      claims_pin: dict | None = None, response_meta: str = "") -> str:
    notes = series_notes or {}
    role_ranks = {role: rank for rank, role in enumerate(ROLE_ORDER)}
    head = index_head(latest_notice)
    scope = ('<p id="search-scope">보건복지부 고시·심평원 보험인정기준과 식약처 허가사항을 찾습니다. '
             '심평원 책자 기준은 제목·분류·날짜로 찾습니다.</p>')
    if coverage is not None:
        digest = sha256(coverage_bytes).hexdigest()
        head += f'\n<meta name="coverage-phase1" content="coverage/phase1.json" data-sha256="{digest}">'
        scope = scope_markup(coverage, brief=bool(stage4b_digest))
    head += '\n<link rel="alternate" type="application/atom+xml" title="월별 급여기준 변경" href="changes/atom.xml">'
    if lookup_bytes is not None:
        digest = sha256(lookup_bytes).hexdigest()
        head += f'\n<meta name="search-lookup" content="search-lookup.json" data-sha256="{digest}">'
        if response_meta:
            head += "\n" + response_meta
    if claims_pin:
        revisions = " ".join(claims_pin["revisions"])
        head += (f'\n<meta name="reviewed-claims" content="{REVIEWED_CLAIMS_PATH}" '
                 f'data-sha256="{claims_pin["sha256"]}" data-revisions="{revisions}">')
    if product_digest:
        head += f'\n<meta name="search-products" content="{PRODUCT_INDEX_FILE}" data-sha256="{product_digest}">'
    if stage4b_digest:
        head += f'\n<meta name="search-stage4b" content="{MANIFEST_PATH}" data-sha256="{stage4b_digest}">'
    if target_digest:
        head += f'\n<meta name="search-targets" content="{TARGET_INDEX}" data-sha256="{target_digest}">'
    if notice_grams:
        head += f'\n<meta name="document-grams" content="{notice_grams}">'
    head += f'\n<meta name="everyday-names" content="{html_escape(json.dumps(EVERYDAY_NAMES, ensure_ascii=False, separators=(",", ":")))}" data-written="{" ".join(ALSO_WRITTEN)}">'
    if newest_notices:
        head += f'\n<meta name="newest-notices" content="{html_escape(json.dumps(newest_notices, separators=(",", ":")))}">'
    return (
        HTML.replace("__HEAD_META__", head)
        .replace("__SCOPE__", scope)
        .replace("__HIRA_PRODUCT_SOURCE__", (f'<p class="meta">약가기준 출처 <a href="{SOURCE_PAGE}">'
                                             f'{SOURCE_CREDIT}</a></p>') if product_digest else "")
        .replace("__STAGE4B_CODES__", "·행위 코드·<span>산정특례 V코드</span>" if stage4b_digest else "")
        .replace("__STAGE4B_LINK__", ' · <a href="targets/material.html?mode=all" data-coverage-link>치료재료 품명 찾기</a>'
                 if stage4b_digest else "")
        .replace("__DATE_CONTROL__", date_control(search=True, collected=collected) if coverage is not None else "")
        .replace("__COVERAGE_STYLE__", coverage_style() if coverage is not None else "")
        .replace("__COVERAGE_SCRIPT__", date_script() if coverage is not None else "")
        .replace("__MAIN_TITLE__", "급여기준 변경 이력 검색" if notes else SITE_NAME)
        .replace("__PLACEHOLDER__", "약·행위·치료재료 이름, 코드, 고시번호" if notes else "성분명·제품명·시행일")
        .replace("__BASE_CSS__", compact_css("site.css") + compact_css("notice.css"))
        .replace("__SEARCH_CSS__", (ASSETS / "search.css").read_text(encoding="utf-8").rstrip("\n"))
        .replace("__INTRO__", intro_html(documents or [], examples=bool(notes)))
        .replace("__EARLY_JS__", inline_script((ASSETS / "early.js").read_text(encoding="utf-8")))
        .replace("__SEARCH_JS__", search_script())
        .replace("__TABLE_SCRIPT__", f"{TABLE_SCRIPT}?v={sha256((ASSETS / TABLE_SCRIPT).read_bytes()).hexdigest()[:12]}")
        .replace("__ACTION_LABELS__", json.dumps(ACTION_LABELS, ensure_ascii=False, separators=(",", ":")))
        .replace("__ROLE_RANKS__", json.dumps(role_ranks, ensure_ascii=False, separators=(",", ":")))
        .replace("__MFDS_BUILD__", json.dumps(mfds_build))
        .replace("__PRODUCT_SUFFIXES__", json.dumps(product_suffixes, ensure_ascii=False, separators=(",", ":")))
        .replace(FOOTER_LABEL_PLACEHOLDER, footer_label)
        .replace("__CHANGE_LINKS__", ' <a href="changes/index.html" data-coverage-link>월별 급여기준 변경</a>'
                 ' <a href="changes/atom.xml">Atom 피드</a>')
        .replace("__CATALOG_LINKS__", catalog_links(catalog_sections(catalog, notes, coverage)))
    )
