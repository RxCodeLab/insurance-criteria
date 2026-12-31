import json
import re
import subprocess
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from drug_criteria.cli import build_site, search as command
from drug_criteria.cli.ingest import main as run_ingest
from drug_criteria.contracts.coverage_dates import stands_on
from drug_criteria.contracts.everyday_names import EVERYDAY_NAMES, ROWS, everyday_names, official_phrase
from drug_criteria.contracts.ingredient_keys import sound_key
from drug_criteria.contracts.lookup_scoring import packed_lookup
from drug_criteria.contracts.procedure_names import procedure_map
from drug_criteria.contracts.site_series import hira_attribution
from drug_criteria.ingest import drug as ingest
from drug_criteria.search import local as search
from drug_criteria.search.products import coded_names
from drug_criteria.search.query_shape import beside_cancer, brand_query, cancer_part, criteria_phrase, criterion_facets, facet_matches, parse_query, phrase_in, prose_in, solid_cancer, spaced_in, typed_name, with_ingredients, writes_name
from drug_criteria.site.home import render_index_page
from drug_criteria.site.presentation import search_report
from drug_criteria.storage import search_records
from drug_criteria.verify.series import series_document


ASSETS = Path(__file__).resolve().parents[1] / "drug_criteria" / "site" / "assets"


def browser_criterion_groups(public, phrase, pin=None):
    result = subprocess.run(
        ["node", "-e", """
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const [helpers, publicDir, phrase, pinJson] = process.argv.slice(1);
const {page} = require(helpers);
const pin = JSON.parse(pinJson);
const coverage = pin ? {
  pin,
  fetch: async () => ({
    ok: true, arrayBuffer: async () => new Uint8Array(readFileSync(join(publicDir, pin.content))).buffer,
  }),
} : {};
const {run} = page('', url => url === 'search-index.json' ? JSON.parse(readFileSync(join(publicDir, url))) : [], coverage);
async function results() {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (run("data.criteria.state !== 'loading' && data.coverage.state !== 'loading'")) {
      if (run("data.criteria.state") !== 'ready') throw new Error('기준 색인을 읽을 수 없습니다.');
      const groups = run(`filteredCriteria(searchTerms(${JSON.stringify(phrase)}))`);
      console.log(JSON.stringify(groups.map(group => group.map(row => [row.key, row.sequence]))));
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  throw new Error('검색 결과를 불러오는 시간이 초과되었습니다.');
}
results().catch(error => { console.error(error); process.exitCode = 1; });
""", str(Path(__file__).with_name("search-ui-helpers.js")), str(public), phrase, json.dumps(pin)],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def criterion_group_ids(records, phrase):
    matches = search.query([phrase], records)
    groups = search.group_criteria(matches, search.search_phrase([phrase]))
    return [[[row["key"], row["sequence"]] for row in group] for group in groups]


def test_criterion_phrase_fields_match_browser_contract():
    record = {
        "title": "기준 표제", "body": "기준 본문", "class_header": "원래 분류",
        "effective_date": "20250203", "notice_number": "2025-7", "aliases": "제품 별칭",
        "series_label": "고시 계열", "baseline_date": "20241001", "classDisplay": "개정 분류",
    }
    fields = [
        "기준 표제", "기준 본문", "원래 분류", "2025-02-03", "20250203", "고시 제2025-7호",
        "제품 별칭", "고시 계열", "20241001", "2024-10-01", "개정 분류",
    ]
    result = subprocess.run(
        ["node", "-e", """
const core = require(process.argv[1]);
const record = JSON.parse(process.argv[2]);
console.log(JSON.stringify(core.searchableCriterion(record).searchFields));
""", str(ASSETS / "search-core.js"), json.dumps(record)], check=True, capture_output=True, text=True,
    )
    assert list(search.phrase_fields(record)) == json.loads(result.stdout) == fields
    assert all(search.matches(record, phrase) for phrase in fields)


@pytest.mark.parametrize("case", ("class-only", "reordered-pin", "shared-body-match", "invalid-digest"))
def test_class_display_matches_and_ranks_in_browser_and_cli(tmp_path, monkeypatch, capsys, case):
    class_phrase = "정규화 분류"
    cover = {
        "item_id": "classified", "revision_id": "new", "path_display": ["행위", class_phrase],
        "title_display": "분류 일치 기준",
    }
    coverage_path = tmp_path / "coverage" / "phase1.json"
    coverage_path.parent.mkdir()
    coverage = {"schema_version": 1, "benefit_members": [cover], "sources": []}
    contents = json.dumps(coverage).encode()
    digest = sha256(contents).hexdigest()
    coverage_path.write_bytes(contents + b"\n" if case == "invalid-digest" else contents)
    html = render_index_page([], "", coverage=coverage, coverage_bytes=contents)
    if case == "reordered-pin":
        original_pin = f'<meta name="coverage-phase1" content="coverage/phase1.json" data-sha256="{digest}">'
        assert original_pin in html
        html = html.replace(
            original_pin,
            f"<meta data-sha256='{digest}'\n  content='coverage/phase1.json' name='coverage-phase1'>",
        )
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    base = {"action": "변경", "notice_number": "2025-1", "series": "mohw_benefit", "series_label": "보험급여",
            "body": "기준 본문", "title": "분류 일치 기준", "class_header": "원래 분류", "effective_date": "20250101"}
    classified_body = class_phrase if case == "shared-body-match" else base["body"]
    rows = [
        dict(base, key="classified", sequence="500:new", body=classified_body),
        dict(base, key="classified", sequence="499:old"),
        dict(base, key="title", sequence="498:title", title=class_phrase, effective_date="20240101"),
        dict(base, key="body", sequence="501:body", title="최신 본문 일치 기준", body=class_phrase,
             effective_date="20260101"),
    ]
    (tmp_path / "search-index.json").write_text(json.dumps(rows), encoding="utf-8")
    (tmp_path / "documents-index.json").write_text("[]", encoding="utf-8")
    expected = [[["title", "498:title"]], [["classified", "500:new"]], [["body", "501:body"]]]
    expected_titles = [class_phrase, "분류 일치 기준", "최신 본문 일치 기준"]
    if case == "invalid-digest":
        del expected[1]
        del expected_titles[1]
    pin = {"content": "coverage/phase1.json", "dataset": {"sha256": digest}}
    assert browser_criterion_groups(tmp_path, class_phrase, pin) == expected
    records, _ = search_records.read_published_indexes(tmp_path)
    assert criterion_group_ids(records, class_phrase) == expected

    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(search_records, "DB_PATH", tmp_path / "criteria.db")
    monkeypatch.setattr("sys.argv", ["search.py", "--site", str(tmp_path), "--no-open", class_phrase])
    command.main()
    assert [line[3:] for line in capsys.readouterr().out.splitlines() if line.startswith("== ")] == expected_titles


def test_non_string_class_display_preserves_published_body_matches(tmp_path, monkeypatch, capsys):
    phrase = "기준 본문"
    rows = [
        {"key": f"기준 {index}", "title": f"기준 {index}", "body": phrase, "action": "변경",
         "classDisplay": value, "effective_date": "20250101", "notice_number": "2025-1", "sequence": str(index)}
        for index, value in enumerate((False, None, 12345), 1)
    ]
    (tmp_path / "search-index.json").write_text(json.dumps(rows), encoding="utf-8")
    (tmp_path / "documents-index.json").write_text("[]", encoding="utf-8")
    records, _ = search_records.read_published_indexes(tmp_path)
    expected = [[[row["key"], row["sequence"]]] for row in reversed(rows)]
    assert criterion_group_ids(records, phrase) == browser_criterion_groups(tmp_path, phrase) == expected
    assert criterion_group_ids(records, "12345") == browser_criterion_groups(tmp_path, "12345") == []

    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(search_records, "DB_PATH", tmp_path / "criteria.db")
    monkeypatch.setattr("sys.argv", ["search.py", "--site", str(tmp_path), "--no-open", phrase])
    command.main()
    assert "급여기준 3개" in capsys.readouterr().out


@pytest.mark.parametrize("body_mode", (False, True))
def test_cli_and_browser_criteria_search_share_phrase_results(tmp_path, monkeypatch, capsys, site_class_names, body_mode):
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    database = tmp_path / "criteria.db"
    public = tmp_path / ("preview" if body_mode else "public")
    monkeypatch.setattr(ingest, "DATA", tmp_path)
    monkeypatch.setattr(ingest, "DB_PATH", database)
    monkeypatch.setattr(ingest, "NORMALIZED", normalized)
    monkeypatch.setattr(search_records, "DB_PATH", database)
    monkeypatch.setattr(command, "DATA", tmp_path)
    monkeypatch.setattr(search_records, "PUBLIC", public)
    documents = []
    cases = [
        ("alpha", "Dapagliflozin\t경구제", "급여 기준", "20250101"),
        ("alpha", "이전 고시의 성분명", "Dapagliflozin\n   경구제", "20240101"),
        ("beta", "Dapagliflozin\t경구제", "급여 기준", "20250101"),
        ("alias", "Dapagliflozin 경구제 (품명: 포시가정)", "변경 이력", "20250101"),
        ("recent", "최근 항목", "Dapagliflozin\n경구제  포시가정", "20260101"),
        ("split", "Dapagliflozin", "경구제", "20260101"),
        ("empagliflozin", "Empagliflozin", "급여 기준", "20260801"),
        ("dapagliflozin", "Dapagliflozin", "급여 기준", "20250701"),
        ("aflibercept", "Aflibercept", "당뇨병성 황반부종", "20261101"),
        ("ranibizumab", "Ranibizumab", "당뇨병성 황반부종", "20261101"),
        ("diabetes", "당뇨병용제", "급여 기준", "20240101"),
        ("number", "기타 약제", "고시번호 396", "20261201"),
        ("antithrombotic", "경구용 항혈전제", "허가사항 범위 내에서 급여를 인정함.\n위험인자: 당뇨병", "20261001"),
        ("empty", "분류명 없음", "당뇨병", "20260901"),
        ("hypertension", "고혈압약제", "1. 동반질환 및 합병증이 없는 고혈압\n환자에게 투여하는 혈압강하제는 허가사항 범위 내에서 급여를 인정함.", "20230101"),
        ("hypertension-drug", "혈압약 성분", "급여 기준", "20260101"),
        ("hypertension-other", "다른 약제", "동반질환 및 합병증이 없는 고혈압 환자에게 투여하는 혈압강하제는 허가사항 범위 내에서 급여를 인정함.", "20270101"),
        ("cancer", "암환자 약제의 범위 및 비용부담", (
            "1. 약제의 범위\n○ 가. 항암요법제 사용 관련\n"
            "○ 245 부신호르몬제, 313 비타민B제（비타민B1, 396 당뇨병용제는 제외）, 392 해독제, "
            "399 따로 분류되지 않는 대사성 의약품 421\n항악성종양제, 429 기타의 종양치료제, "
            "431 방사성\n의약품, 항암면역요법제\n나. 항구토제 사용 관련\n○ 235최토제·진토제\n"
            "다. 암성통증치료제 사용 관련\n○ 117 정신신경용제\n2. 비용부담\n○ 218 동맥경화용제"
        ), "20250101"),
        ("cancer-drug", "항암 성분", "급여 기준", "20240101"),
        ("tumor-drug", "종양 약제 성분", "급여 기준", "20240101"),
        ("mental-drug", "루라시돈", "급여 기준", "20240101"),
        ("mental-other", "다른 약제의 기준", "정신신경용제", "20260101"),
        ("later-class", "지질강하 성분", "급여 기준", "20240101"),
        ("cancer-other", "다른 약제의 원칙", "1. 투여 기준\n○ 421 항악성종양제, 429 기타의 종양치료제, 245 부신호르몬제, 392 해독제, 235 최토제·진토제, 431 방사성 의약품", "20260101"),
    ]
    headers = {
        "empagliflozin": ("396", "[396] 당뇨병용제"),
        "dapagliflozin": ("396", "[396] 당뇨병용제"),
        "diabetes": ("일반원칙", "[일반원칙] 당뇨병용제"),
        "antithrombotic": ("일반원칙", "[일반원칙] 경구용 항혈전제"),
        "empty": ("219", ""),
        "hypertension": ("일반원칙", "[일반원칙] 고혈압약제"),
        "hypertension-drug": ("214", "[214] 혈압강하제"),
        "cancer": ("일반원칙", "[일반원칙]"),
        "cancer-drug": ("421", "[421] 항악성종양제"),
        "tumor-drug": ("429", "[429] 기타의 종양치료제"),
        "mental-drug": ("117", "[117] 정신신경용제"),
        "cancer-other": ("일반원칙", "[일반원칙]"),
        "later-class": ("218", "[218] 동맥경화용제"),
    }
    for index, (key, title, body, effective) in enumerate(cases, 1):
        sequence = "501" if index in (1, 3, 4) else str(500 + index)
        if index in (3, 4):
            document = documents[0]
        else:
            document = {
                "complete": True,
                "version": {"시행일자": effective, "발령일자": effective, "발령번호": f"{effective[:4]}-1",
                            "행정규칙일련번호": sequence, "행정규칙명": "약제"},
                "attachments": [{"ordinal": 1, "sha256": "a" * 64, "original_name": "별지.hwpx",
                                 "stored_name": "별지.hwpx", "source_url": "https://www.law.go.kr/",
                                 "role": "annex", "format": "hwpx", "size": 0,
                                 "parser_version": "test", "parser_status": "complete"}],
                "entries": [],
            }
            documents.append(document)
        class_no, class_header = headers.get(key, ("219", "[219] 기타"))
        document["entries"].append({
            "block_identity": key, "title": title, "body": body, "action": "변경", "class_no": class_no,
            "class_header": class_header, "attachment_ordinal": 1, "attachment_sha256": "a" * 64,
        })
    documents[0]["attachments"].append({
        **documents[0]["attachments"][0], "ordinal": 2, "sha256": "b" * 64,
        "role": "notice", "original_name": "고시문.hwpx",
    })
    documents[0]["entries"].append({
        "block_identity": "__notice__1", "title": "고시문.hwpx", "body": "Dapagliflozin 경구제",
        "action": "notice", "class_no": "", "class_header": "", "attachment_ordinal": 2,
        "attachment_sha256": "b" * 64,
    })
    for document in documents:
        sequence = document["version"]["행정규칙일련번호"]
        (normalized / f"{sequence}.json").write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(ingest, "parse_notices", lambda: documents)
    run_ingest()

    product = {
        "complete": True, "item_seq": "202600001", "item_name": "포시가정10밀리그램",
        "entp_name": "시험제약", "main_item_ingr": "다파글리플로진", "main_item_ingr_eng": "Dapagliflozin",
        "permit_date": "20200101", "source_url": "https://nedrug.mfds.go.kr/",
        "revisions": [{"ee_text": "시험", "content_sha256": "a" * 64}],
    }
    permits = normalized.parent / "mfds" / "items"
    permits.mkdir(parents=True)
    (permits / "202600001.json").write_text(json.dumps(product), encoding="utf-8")
    url = "https://www.hira.or.kr/ebooksc/test.pdf"
    series = "hira_onc"
    row = {
        "item_id": "onc-test", "revision_id": "b" * 16, "title": "시험 항암요법",
        "path": ["시험 분류"], "text": "시험 서식의 문구", "action": "baseline",
        "aliases": "편람 본문 표제",
        "status": "snapshot", "valid_from": "20240101", "valid_to": None,
        "source": {"url": url, "locator": {"page": 50}, "notice_no": None,
                   "attachment_sha256": "c" * 64, "baseline_date": "20251001",
                   "attribution": hira_attribution("2025", "시험 책자", url), "end_unknown": True, "partial": True},
    }
    note = dict(unplaced=0, unclassified=0, start_unknown=1, end_unknown=1, partial=0, published_end_unknown=1)
    monkeypatch.setattr(build_site, "load_series", lambda data, name, **kwargs: ([series_document(row, name, **kwargs)], note))
    settings = {"hira_book_mode": "body", "replace_output": False} if body_mode else {}
    build_site.publish(normalized.parent, public, include_series=(series,), **settings)
    if body_mode:
        assert not (tmp_path / "site-build.json").exists()
        database.rename(tmp_path / "preview.db")

    series_row = next(row for row in json.loads((public / "search-index.json").read_text()) if row.get("series"))
    criterion = (public / series_row["page_path"]).read_text()
    assert "2025-10-01 기준 수록" in criterion
    report = search_report.build_html_report(["항암요법"], [series_row])
    for output in (criterion, report):
        assert "2024-01-01 시행" in output
        assert "2025-10-01 기준 수록" in output
        assert "종료일 미확인" in output and "본문 일부만 확인" in output
        assert url + "#page=50" in output
        assert ("공공누리 제4유형" in output) == body_mode
        assert ("시험 서식의 문구" in output) == body_mode
    assert series_row["book_pages"] == [17, 17]
    assert bool(series_row.get("link_only")) != body_mode
    assert bool(series_row["body"]) == body_mode

    queries = [
        ["\ufeffDAPAGLIFLOZIN", "\t경구제\u00a0"], ["다파글리플로진"], ["포시가정"], ["2025-01-01"],
        ["dapagliflozin", "없는말"], ["경구제", "급여"], ["당뇨병"], ["396"],
        ["혈압강하"], ["항악성종양제"], ["일반원칙"],
        ["종양치료제"], ["부신호르몬제"], ["해독제"], ["최토제·진토제"], ["동맥경화용제"],
        ["방사성 의약품"], ["정신"], ["정신신경용제"], ["당뇨병용제"],
        ["종양치료"], ["기타의 종양치료제"],
        ["편람 본문 표제"], ["시험 서식의 문구"], ["2025-10-01"], ["HIRA 항암요법"],
    ]
    result = subprocess.run(
        ["node", "-e", """
const {readFileSync} = require('node:fs');
const [corePath, index, documentsIndex, productsIndex, queries] = process.argv.slice(1);
const core = require(corePath);
const rows = JSON.parse(readFileSync(index, 'utf8')).map(core.searchableCriterion);
const documents = JSON.parse(readFileSync(documentsIndex, 'utf8')).map(core.searchableCriterion);
const results = JSON.parse(queries).map(args => {
  const terms = core.searchTerms(args.join(' '));
  const matching = row => terms.some(term => row.searchFields.some(field => field.includes(term)));
  return {
    criteria: core.groupCriteria(rows.filter(matching), terms)
      .map(group => group.map(row => [row.key, row.sequence])),
    documents: documents.filter(matching).map(row => [row.title, row.sequence]),
  };
});
const products = core.buildMfdsIndex(JSON.parse(readFileSync(productsIndex, 'utf8')));
const manufacturerMatches = core.matchMfds(products, core.searchTerms('시험제약'));
console.log(JSON.stringify({results, products: manufacturerMatches.map(([_, row]) => products.seqs[row])}));
""", str(ASSETS / "search-core.js"), str(public / "search-index.json"), str(public / "documents-index.json"),
         str(public / "mfds" / "search-index.json"), json.dumps(queries)],
        check=True, capture_output=True, text=True,
    )
    browser_output = json.loads(result.stdout)
    browser = browser_output["results"]
    assert browser_output["products"] == [202600001]
    assert search.query(["시험제약"]) == []
    assert browser[0]["criteria"] == [[["alpha", "501"], ["alpha", "502"]], [["beta", "501"]],
                                      [["alias", "501"]], [["recent", "505"]]]
    assert browser[1]["criteria"] and browser[2]["criteria"]
    assert browser[-4]["criteria"][0][0][0] == "hira_onc:onc-test"
    assert bool(browser[-3]["criteria"]) == body_mode
    assert all(result["criteria"][0][0][0] == "hira_onc:onc-test" for result in browser[-2:])
    assert browser[0]["documents"] == [["고시문.hwpx", "501"]]
    assert [group[0][0] for group in browser[6]["criteria"]] == [
        "diabetes", "empagliflozin", "dapagliflozin", "ranibizumab", "aflibercept", "antithrombotic", "empty", "cancer",
    ]
    assert browser[7]["criteria"][0][0][0] == "number"
    assert [group[0][0] for group in browser[8]["criteria"]] == ["hypertension-drug", "hypertension", "hypertension-other"]
    assert [group[0][0] for group in browser[9]["criteria"]] == ["cancer", "cancer-drug", "cancer-other"]
    assert [group[0][0] for group in browser[10]["criteria"]] == [
        "antithrombotic", "cancer-other", "cancer", "diabetes", "hypertension",
    ]
    for index in (11, 20, 21):
        assert [group[0][0] for group in browser[index]["criteria"]] == ["cancer", "tumor-drug", "cancer-other"]
    for index in (12, 13, 16):
        assert [group[0][0] for group in browser[index]["criteria"]] == ["cancer", "cancer-other"]
    assert [group[0][0] for group in browser[14]["criteria"]] == ["cancer-other", "cancer"]
    assert [group[0][0] for group in browser[15]["criteria"]] == ["later-class", "cancer"]
    for index in (17, 18):
        assert [group[0][0] for group in browser[index]["criteria"]] == ["mental-drug", "mental-other", "cancer"]
    assert [group[0][0] for group in browser[19]["criteria"]] == ["diabetes", "empagliflozin", "dapagliflozin", "cancer"]
    for args, expected in zip(queries, browser, strict=True):
        records = search.query(args)
        criteria = [row for row in records if "key" in row]
        documents = [row for row in records if row.get("role")]
        groups = search.group_criteria(criteria, search.search_phrase(args))
        assert [[[row["key"], row["sequence"]] for row in group] for group in groups] == expected["criteria"]
        assert [[row["title"], row["sequence"]] for row in documents] == expected["documents"]

    monkeypatch.setattr("sys.argv", ["search.py", *queries[0], "--no-open"])
    capsys.readouterr()
    command.main()
    console = capsys.readouterr().out
    assert console.splitlines()[0] == "검색 출처: 게시 색인"
    assert "급여기준 4개 · 개정 이력 5건 · 관련 문서 1건" in console
    assert [line[3:] for line in console.splitlines() if line.startswith("== ")] == [
        "Dapagliflozin\t경구제", "Dapagliflozin\t경구제", "Dapagliflozin 경구제 (품명: 포시가정)", "최근 항목",
    ]

    database.unlink(missing_ok=True)
    assert search.query(["다파글리플로진"])
    assert not database.exists()


ROOT = Path(__file__).resolve().parents[1]
LOOKUP_FIXTURE = Path(__file__).with_name("fixtures") / "lookup_tiers.json"
SCORING_CONTRACT = Path(search.__file__).parents[1] / "contracts" / "lookup_scoring.json"


def write_lookup(public, lookup, *, digest=None):
    content = json.dumps(lookup, ensure_ascii=False).encode()
    digest = digest or sha256(content).hexdigest()
    (public / "search-lookup.json").write_bytes(content)
    (public / "index.html").write_text(
        f'<meta name="search-lookup" content="search-lookup.json" data-sha256="{digest}">', encoding="utf-8")
    return {"content": "search-lookup.json", "dataset": {"sha256": digest}}


def lookup_site(tmp_path, *, bound=True):
    fixture = json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))
    index = json.dumps(fixture["rows"], ensure_ascii=False).encode()
    (tmp_path / "search-index.json").write_bytes(index)
    (tmp_path / "documents-index.json").write_text("[]", encoding="utf-8")
    fixture["lookup"]["index_sha256"] = sha256(index).hexdigest() if bound else "f" * 64
    return fixture, write_lookup(tmp_path, fixture["lookup"])


def browser_lookup_groups(public, pin, queries):
    result = subprocess.run(
        ["node", "-e", """
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const [helpers, publicDir, pinJson, queriesJson] = process.argv.slice(1);
const {page, settled} = require(helpers);
const pin = JSON.parse(pinJson);
const lookup = {pin, fetch: async () => ({ok: true, arrayBuffer: async () => new Uint8Array(readFileSync(join(publicDir, pin.content))).buffer})};
const respond = url => url === 'search-index.json' ? JSON.parse(readFileSync(join(publicDir, url))) : [];
(async () => {
  const output = [];
  for (const query of JSON.parse(queriesJson)) {
    const {run} = page('?q=' + encodeURIComponent(query), respond, {}, {lookup});
    for (let attempt = 0; attempt < 200 && !run("data.criteria.state==='ready'&&data.lookup.state==='ready'"); attempt++) {
      await settled();
    }
    if (run("data.lookup.state") !== 'ready') throw new Error('유사 기준 자료를 읽을 수 없습니다.');
    output.push(JSON.parse(run("JSON.stringify(view.criteria.map(group=>[group.tier,group[0].key]))")));
  }
  console.log(JSON.stringify(output));
})().catch(error => { console.error(error); process.exitCode = 1; });
""", str(Path(__file__).with_name("search-ui-helpers.js")), str(public), json.dumps(pin), json.dumps(queries)],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def cli_lookup_groups(public, query):
    records, _ = search_records.read_published_indexes(public)
    value, problem = search_records.read_published_lookup(public)
    assert problem is None
    lookup = search.checked_lookup(value)
    phrase = search.search_phrase([query])
    by_key = {}
    for record in records:
        by_key.setdefault(record["key"], []).append(record)
    hits = [record for record in records if search.matches(record, phrase)]
    groups = search.rank_criteria(hits, phrase, search.lookup_candidates(lookup, phrase), lambda key: by_key.get(key, []))
    return [[group.tier, group.records[0]["key"]] for group in groups]


def run_cli(monkeypatch, capsys, public, query, *, site=True):
    monkeypatch.setattr(command, "DATA", public)
    monkeypatch.setattr(search_records, "DB_PATH", public / "criteria.db")
    monkeypatch.setattr("sys.argv", ["search.py", *(["--site", str(public)] if site else []), "--no-open", query])
    command.main()
    return capsys.readouterr()


def test_lookup_tiers_match_in_browser_and_cli(tmp_path, monkeypatch, capsys):
    fixture, pin = lookup_site(tmp_path)
    queries = [query for query, _ in fixture["queries"]]
    expected = [groups for _, groups in fixture["queries"]]
    assert any(tier == "semantic" for groups in expected for tier, _ in groups)
    assert browser_lookup_groups(tmp_path, pin, queries) == expected
    assert [cli_lookup_groups(tmp_path, query) for query in queries] == expected

    titles = {row["key"]: row["title"] for row in fixture["rows"]}
    for query, groups in fixture["queries"]:
        output = run_cli(monkeypatch, capsys, tmp_path, query)
        lines = output.out.splitlines()
        assert [line[3:] for line in lines if line.startswith("== ")] == [
            titles[key] + (" · 유사 기준" if tier == "semantic" else "") for tier, key in groups]
        similar = sum(tier == "semantic" for tier, _ in groups)
        header = next(line for line in lines if line.startswith("검색어:"))
        assert f"급여기준 {len(groups) - similar}개" in header
        assert ("유사 기준" in header) == bool(similar)
        assert lines.count(search.SIMILAR_NOTE) == bool(similar)
        report = next(tmp_path.glob("report_*.html")).read_text(encoding="utf-8")
        for path in tmp_path.glob("report_*.html"):
            path.unlink()
        assert report.count("<span class='tier'>유사 기준</span>") == similar
        assert report.count(search.SIMILAR_NOTE) == bool(similar)
        if similar:
            first_similar = titles[next(key for tier, key in groups if tier == "semantic")]
            assert report.index(search.SIMILAR_NOTE) < report.index(first_similar)


def test_lookup_words_and_tier_order_are_shared(tmp_path):
    texts = ["Ｅliquis 5㎎, 엘리퀴스", "당뇨 SGLT2 병용 급여", "엔트레스토 박출률 40% 심부전", "Ⅱ형 ＤＭ", "İstanbul ß",
             "B형간염 C형 ab형 2형"]
    result = subprocess.run(
        ["node", "-e", """
const core = require(process.argv[1]);
console.log(JSON.stringify({words: JSON.parse(process.argv[2]).map(core.lookupWords), tiers: core.MATCH_TIERS,
  label: core.TIER_LABELS.semantic, note: core.SIMILAR_NOTE, limit: core.LOOKUP_LIMIT}));
""", str(ASSETS / "search-core.js"), json.dumps(texts)], check=True, capture_output=True, text=True,
    )
    browser = json.loads(result.stdout)
    assert browser == {"words": [search.lookup_words(text) for text in texts], "tiers": list(search.MATCH_TIERS),
                       "label": search.TIER_LABELS["semantic"], "note": search.SIMILAR_NOTE,
                       "limit": search.LOOKUP_LIMIT}


def test_python_rejects_the_same_malformed_lookups_as_the_browser():
    valid = json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))["lookup"]
    scoring = valid["scoring"]
    assert search.checked_lookup(valid) is valid
    for broken in (
        {**valid, "version": 2}, {**valid, "targets": [["a", "2026-01-01"]]}, {**valid, "targets": [["a", 20260101]]},
        {**valid, "forms": {"injection": [99]}}, {**valid, "forms": {"unknown": [0]}}, {**valid, "generic": [1]},
        {key: value for key, value in valid.items() if key != "formless"},
        {**valid, "scoring": {**scoring, "terms": {**scoring["terms"], "expand_length": 0}}},
        {**valid, "scoring": {**scoring, "forms": {"injection": {"query": [], "title": [], "brand_suffix": []}}}},
        {**valid, "scoring": {**scoring, "classes": {"ending": ""}}},
        {**valid, "response_spec": {}}, {**valid, "quantity_terms": {}}, {**valid, "response_origins_sha256": "a" * 64},
        {**valid, "response_feed_runs": [[0, 1]]}, {**valid, "response_index_sha256": "a" * 64},
    ):
        with pytest.raises(ValueError, match="유사 기준 자료 형식"):
            search.checked_lookup(broken)


def test_lookup_scores_match_the_golden_file_and_the_contract():
    from tests import lookup_golden

    contract = json.loads(SCORING_CONTRACT.read_text(encoding="utf-8"))
    assert lookup_golden.GOLDEN_PATH.read_text(encoding="utf-8") == lookup_golden.content()
    assert json.loads(lookup_golden.content())["cases"][0]["lookup"]["scoring"] == contract
    assert json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))["lookup"]["scoring"] == contract


DIRECT_ONLY = ["Metformin 경구제", "당뇨병", "당뇨병용제 병용", "기준 본문", "기타 기준"]


@pytest.mark.parametrize("case, warning", (
    ("unpinned", None),
    ("malformed", "유사 기준 자료 형식을 확인할 수 없어"),
    ("checksum", "유사 기준 자료의 체크섬이 게시 페이지와 달라"),
    ("unbound", "검색에 사용한 색인과 같은 빌드가 아니어서"),
))
def test_cli_without_a_usable_lookup_keeps_direct_tiers(tmp_path, monkeypatch, capsys, case, warning):
    fixture, _ = lookup_site(tmp_path, bound=case != "unbound")
    if case == "unpinned":
        (tmp_path / "index.html").write_text("<title>검색</title>", encoding="utf-8")
    elif case == "malformed":
        write_lookup(tmp_path, {"version": 2})
    elif case == "checksum":
        write_lookup(tmp_path, fixture["lookup"], digest="0" * 64)
    output = run_cli(monkeypatch, capsys, tmp_path, "당뇨병")
    assert [line[3:] for line in output.out.splitlines() if line.startswith("== ")] == DIRECT_ONLY
    assert output.err.count("경고:") == (warning is not None)
    if warning:
        assert warning in output.err


def test_cli_never_pairs_the_public_lookup_with_database_records(tmp_path, monkeypatch, capsys):
    fixture, _ = lookup_site(tmp_path)
    monkeypatch.setattr(search_records, "PUBLIC", tmp_path)
    monkeypatch.setattr(search_records, "search_records",
                        lambda: search_records.SearchSnapshot(fixture["rows"], published=False))
    output = run_cli(monkeypatch, capsys, tmp_path, "당뇨병", site=False)
    assert [line[3:] for line in output.out.splitlines() if line.startswith("== ")] == DIRECT_ONLY
    assert "검색에 사용한 색인과 같은 빌드가 아니어서" in output.err


def test_benefit_candidates_need_specific_evidence_in_one_active_edition():
    from drug_criteria.search.local import Candidates, benefit_candidates

    lookup = json.loads(LOOKUP_FIXTURE.read_bytes())["lookup"]
    lookup["generic"] = ["일반"]
    base = Candidates(semantic=("mohw_benefit:old",))
    common = dict(series="mohw_benefit", key="mohw_benefit:other", title="검사", body="시술", care_state="시행 중")
    row = dict(common, key="mohw_benefit:pair", title="특수 장치", body="시술")
    filler = [common] * 99

    def run(query, item=row, original=base):
        return benefit_candidates(lookup, query, original, [*filler, item]).semantic

    assert run("특수장치 시술 추가") == ("mohw_benefit:pair", *base.semantic)
    assert run("특수장치 시술 추가 다른") == base.semantic
    assert run("시술 검사") == base.semantic
    assert run("특수장치 장치") == base.semantic
    assert run("특수장치 일반") == base.semantic
    assert run("특수장치 시술", dict(row, care_state="해당일 확인 불가")) == base.semantic
    assert run("특수장치 시술", dict(row, body="")) == base.semantic
    assert run("특수장치 시술", dict(row, series="hira_drug")) == base.semantic
    assert run("특수장치 시술", original=Candidates(codes=("x",))) == ()


def test_every_everyday_word_is_given_with_its_official_name_in_its_source():
    """A row rests on the permit that explains one word with the other, or on a public page."""
    assert len(ROWS) == len(EVERYDAY_NAMES) and not EVERYDAY_NAMES.keys() & set(EVERYDAY_NAMES.values())
    for row in ROWS:
        assert re.fullmatch("[가-힣]{2,}|[A-Z][0-9A-Z]{1,4}(-[A-Z]{2})?", row["word"])
        assert row.keys() - {"also_written"} in ({"word", "official", "permit"}, {"word", "official", "source"})
        if "source" in row:
            assert row["source"].startswith("https://")
            continue
        text = re.sub(r"\\s|\s", "", (ROOT / "data/mfds/items" / f"{row['permit']}.json").read_text(encoding="utf-8"))
        word, official = row["word"], row["official"].replace(" ", "")
        if word.isascii():
            assert re.search(rf"{official}(?:환자)?[(（][^)）]{{0,40}}(?<![A-Za-z]){word}(?![A-Za-z])", text), row
        else:
            assert any(re.search(rf"{a}[(（][가-힣,，、]*{b}", text) for a, b in ((word, official), (official, word))), row


READINGS = {"충치": "우식", "충치 치료": "우식", "충치치료비": "우식", "독감약": "인플루엔자 약", "독감 검사": "인플루엔자 검사", "허리 디스크": "요추부 추간판", "사랑니발치": "제3대구치 발치",
            "콩팥 이식": "신장 이식", "콩팥이식": "신장 이식", "간질": "뇌전증", "간질 치료제": "뇌전증 치료제", "간질성 폐질환": "간질성 폐질환",
            "손무좀": "손무좀", "손 무좀": "손 백선", "시험관 아기 시술": "보조생식 시술", "치질 수술": "치핵 수술",
            "중증난치질환": "중증난치질환", "당뇨병": "당뇨병", "중풍 재활": "뇌졸중 재활",
            "COPD": "만성폐쇄성폐질환", "copd 환자": "만성폐쇄성폐질환", "PET검사": "양전자방출단층촬영 검사", "전립선암 PET": "전립선암 양전자방출단층촬영",
            "FDG-PET": "FDG-PET", "PET/CT": "양전자방출단층촬영", "pet ct 검사": "양전자방출단층촬영 검사", "PET-CT 촬영": "양전자방출단층촬영", "PETCT": "양전자방출단층촬영",
            "양전자방출단층촬영(PET/CT)": "양전자방출단층촬영", "FDG-PET/CT": "FDG-PET/CT", "PET-CTA": "PET-CTA", "T2DM": "제2형 당뇨병", "뇌 CT": "뇌 CT", "무릎 인공관절": "슬관절 인공관절", "어깨수술": "견관절 수술", "허리디스크 수술": "요추부 추간판 수술", "허리통증": "요통", "PETER": "PETER", "NSCLC 1차": "비소세포폐암 1차",
            "유전성 혈관부종(HAE)": "유전성 혈관부종", "관상동맥중재술 (PCI)": "관상동맥중재술", "난포자극호르몬 (FSH) 주사제": "난포자극호르몬 (FSH) 주사제",
            "HRT 요법": "호르몬대체요법", "ITI요법": "면역관용요법", "PCI 시술": "관상동맥중재술", "PET촬영": "양전자방출단층촬영", "ICU입원료": "중환자실 입원료",
            "COPD 약": "만성폐쇄성폐질환 약", "tenofovir AF": "tenofovir AF", "CAD CAM": "CAD CAM", "ıcu": "ıcu",
            "HBV 검사": "b형간염 바이러스 검사", "백혈병(AML)": "급성골수성백혈병", "소아 백혈병(CML)": "소아 백혈병(만성골수성백혈병)", "폐질환 (COPD)": "만성폐쇄성폐질환",
            "MS Contin": "MS Contin", "PE tube": "PE tube", "ESRD": "말기 신부전", "B형간염 (HBV)": "B형간염", "DM 약": "당뇨병 약", "T1DM": "T1DM",
            "당뇨(T2DM)": "당뇨", "2형 당뇨 (T2DM)": "2형 당뇨", "SCLC": "소세포폐암", "폐암(SCLC)": "소세포폐암"}
SPACED = [("환자에게 실시하는 검사", "게실", False), ("대장 게실 수술", "게실", True), ("인공관절 치환술", "관절치환술", True),
          ("전산화 단층영상진단(CT)", "전산화단층", True), ("견관절,\n슬관절", "슬 관절", True), ("구순 구개열", "순구개열", False),
          ("수면 무호흡", "수면무호흡", True), ("검사 시", "검사시", True), ("입원 중인 환자", "입원중", True), ("복합 제제", "복합제", True),
          ("간 질환", "간질", False), ("간 질", "간질", True), ("치석\n\ufeff제거", "치석제거", True), ("게 실", "게실", True),
          ("희귀질환자", "귀 질환", False), ("귀질환 검사", "귀 질환", True), ("신장이식", "장 이식", False), ("자궁경부암검사", "암 검사", True), ("등 통증", "등 통증", True), ("검사 등 통증", "등통증", False),
          ("비소세포 폐암", "소세포폐암", False), ("비소세포폐암 / 소세포폐암", "소세포 폐암", True), ("비 호지킨림프종", "호지킨림프종", False), ("마비환자", "비환자", True), ("마비환자", "환자", True)]
# A criterion's text, already normalized to lower case and single spaces.
PROSE = [("만성폐쇄성폐질환 환자", "만성 폐쇄성 폐질환", True), ("인한 유전성 혈관부종(hae)이", "유전성혈관부종", True), ("동종 조혈모세포 이식수술", "조혈모세포이식", True),
         ("수술 후에도 반드시", "에도반", False), ("고혈압 약제", "고혈압약", False), ("고혈압약제", "고혈압약", True), ("고혈압 약", "고혈압약", True),
         ("환자에게 실시", "게실", False), ("간 이식 환자", "간이식", True), ("시간 이식", "간이식", False), ("injection", "ct", False), ("ct 검사", "ct", True),
         ("비타민d 검사", "비타민 d", True), ("비타민 d 검사", "비타민d검사", True), ("제2형 당뇨병", "제2형당뇨병", True), ("c형간염", "c형 간염", True),
         ("제12형당뇨병", "2형 당뇨병", False), ("direct검사", "ct 검사", False), ("pd-l1 발현", "pd-l1발현", True), ("pd l1 발현", "pdl1 발현", False),
         ("활성도가 1% 미만", "1%미만", True), ("5 fu(정맥)", "5 fu (정맥)", False),
         ("비소세포폐암 환자", "소세포폐암", False), ("비소세포폐암 또는 소세포 폐암", "소세포폐암", True), ("전이성비소세포폐암", "소세포폐암", False), ("비호지킨 림프종", "호지킨림프종", False), ("비중격만곡증 수술", "중격만곡증", True), ("비점막유발시험", "점막유발시험", True), ("비출혈성", "출혈성", False),
         ("비급여대상", "급여대상", False), ("하지마비 환자", "환자", True), ("non-small cell lung cancer", "small cell lung cancer", False), ("비소세포폐암", "폐암", True),
         ("희귀질환자", "귀 질환", False), ("귀질환 검사", "귀 질환", True), ("동종간이식", "간이식", True), ("동종간이식", "간 이식", False), ("울혈성심부전", "심 부전", True), ("울혈성 심 부전", "심 부전", True), ("만성심 부전", "심 부전", True),
         ("3시간 이상 장시간 수술", "간 수술", False), ("장시간 수술 또는 간 수술", "간 수술", True), ("관상동맥 문합부위 수술", "위 수술", False), ("염증성 장 질환", "장 질환", True),
         ("심장 질환", "장 질환", False), ("자궁경부암검사", "암 검사", True), ("말기 암환자", "암 환자", True), ("직장암 수술", "암 수술", True),
         ("6항목 중 환자가", "중환자", False), ("중환자실", "중환자", True), ("병용 시 각 약제", "시각", False), ("손 등 부위", "손등", False), ("손등 부위", "손등", True),
         ("다발경화증 환자", "다발성 경화증", True), ("다발성 경화증 환자", "다발경화증", True), ("재발 다발성경화증", "다발 경화증", True), ("급성 골수성 백혈병", "급성골수백혈병", True),
         ("불안정 협심증", "안정성 협심증", False), ("불안정성 협심증", "안정 협심증", False), ("소아 성교육", "소아교육", False), ("양성자 치료", "양자 치료", False),
         ("만성 신장병 환자", "만성신질환", True), ("만성신질환", "만성 콩팥병", True), ("골수이형성 증후군", "골수형성이상증후군", True), ("이식편대숙주병", "이식편대숙주질환", True),
         ("수술 후 통증", "후 통증", True), ("폐암" * 300, "폐 암" * 300, False)]


def test_everyday_words_and_spacing_read_the_same_in_both_runtimes():
    script = """
const fs=require('fs'),core=require(process.argv[1]),{names,phrases,spaced,prose}=JSON.parse(fs.readFileSync(0));
console.log(JSON.stringify([phrases.map(p=>[core.officialPhrase(names,p),core.criteriaPhrase(p,{},null,names),core.everydayNames(names,p)]),
  spaced.map(([text,phrase])=>core.spacedIn(text,phrase)),prose.map(([text,phrase])=>core.proseIn(text,phrase))]));"""
    read, held, written = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"names": EVERYDAY_NAMES, "phrases": list(READINGS), "spaced": SPACED, "prose": PROSE})).stdout)
    for (phrase, official), shown in zip(READINGS.items(), read):
        assert official_phrase(phrase) == criteria_phrase(phrase, {}, None) == official, phrase
        assert shown == [official, official, everyday_names(phrase)]
    assert held == [spaced_in(text, phrase) for text, phrase, _ in SPACED] == [found for _, _, found in SPACED]
    assert written == [prose_in(text, phrase) for text, phrase, _ in PROSE] == [found for _, _, found in PROSE]


CANCERS = {"유방암 항암제": "유방암", "폐암 치료제": "폐암", "백혈병 약": "백혈병", "대장암": "직결장암", "대장암 항암제": "직결장암",
           "대장암 검사": "대장암 검사", "암 치료제": "암 치료제", "골수종 치료제": "골수종", "constructor": "constructor", "__proto__": "__proto__", "면역항암제": "면역항암제", "위암 면역항암제": "위암", "폐암 표적치료제": "폐암", "대장암 치료": "직결장암"}


def test_the_criterion_a_query_names_leads_in_both_runtimes():
    """A cancer leads with the drugs filed under it, a title holding every word leads a text that holds the phrase,
    and a title where the phrase starts a word leads one where it is the end of another word."""
    def row(key, title, body="", state="시행 중", **more):
        return {"key": key, "title": title, "body": body, "aliases": "", "class_header": "", "class_no": "", "sequence": "1",
                "effective_date": "20250101", "notice_number": "1", "care_state": state, "series": key.split(":")[0], **more}

    def chapter(number, name, **more):
        return row(f"hira_onc:{number}", f"regimen {number}", class_header=f"항암요법 › 주요 암종별 항암요법 › {name}", **more)

    rows = [row("mohw_benefit:dye", "조영술 급여기준", "유방암 환자와 폐암 환자, 뇌 MRI 검사"), row("mohw_benefit:brain", "뇌, 뇌혈관 자기공명영상진단(MRI) 급여기준"),
            row("mohw_benefit:a-lung", "폐동맥고혈압 약제"), row("mohw_benefit:high", "고혈압약제"),
            row("mohw_benefit:old", "자동유방 초음파", state="종료"), row("mohw_benefit:new", "유방·액와부 초음파 검사의 급여기준"),
            row("mohw_benefit:apart", "척추 고정 수술"), row("mohw_benefit:whole", "척추 수술 재료대 별도 산정 급여기준"),
            row("mohw_benefit:ray", "골수종 반신조사 급여기준"), chapter("30", "30. 다발골수종(Multiple Myeloma)"),
            row("mohw_benefit:knee", "무릎 자기공명영상진단(MRI)", state="해당일 확인 불가", rank_state="시행 중"), row("mohw_benefit:a-knee", "무릎 MRI view", state="종료"),
            row("mohw_benefit:seen", "환자 관리", "무릎 mri 검사"),
            chapter("9", "9. 유방암(Breast Cancer)"), chapter("8", "8. 직결장암(Colon and Rectal Cancer)"), chapter("2", "2. 비소세포폐암(NSCLC)"), chapter("3", "3. 소세포폐암(SCLC)", state="종료"), chapter("28", "28. 비호지킨림프종(NHL)"), chapter("29", "29. 호지킨림프종(HL)", state="종료"), chapter("7", "7-1. 간암(HCC)"), chapter("10", "10. 난소암 / 난관암(Ovarian)")]
    wanted = {"유방암": "hira_onc:9", "폐암": "hira_onc:2", "간암": "hira_onc:7", "난소암": "hira_onc:10", "뇌 mri": "mohw_benefit:brain", "다발 골수종": "hira_onc:30", "비소세포 폐암": "hira_onc:2",
              "고혈압약": "mohw_benefit:high", "유방 초음파": "mohw_benefit:new", "척추 수술": "mohw_benefit:whole", "골수종": "hira_onc:30", "무릎 mri": "mohw_benefit:knee",
              "유방암 regimen": "hira_onc:9", "난관암 regimen": "hira_onc:10", "대장암 regimen": "hira_onc:8",
              "소세포폐암": "hira_onc:3", "소세포폐암 regimen": "hira_onc:3", "호지킨 림프종": "hira_onc:29", "호지킨림프종 regimen": "hira_onc:29", "비호지킨림프종": "hira_onc:28"}
    script = """
const fs=require('fs'),core=require(process.argv[1]),{rows,wanted,cancers}=JSON.parse(fs.readFileSync(0)),state=row=>row.care_state;
const ranked=phrase=>{
  const records=rows.filter(row=>[row.title,row.body,row.class_header].some(text=>core.phraseIn(text.toLowerCase(),phrase)));
  let candidates={codes:[],relations:[],semantic:[]};
  if(!records.some(row=>core.namedInForce(row,phrase,state)))candidates=core.titleCandidates(null,phrase,candidates,rows,state);
  return core.rankPublished(records,phrase,candidates,key=>rows.filter(row=>row.key===key),
    {brand:null,assignments:new Map(),qualifies:()=>true,code:'',state:row=>row.rank_state??row.care_state}).map(group=>[group[0].key,group.matchType]);
};
console.log(JSON.stringify([Object.keys(wanted).map(ranked),cancers.map(phrase=>core.criteriaPhrase(phrase,{},null,{})),
  core.chapterNames('대장암 항암제'),core.parseQuery('대장암 1차').filters]));"""
    shown, read, chapters, filters = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True,
        capture_output=True, input=json.dumps({"rows": rows, "wanted": wanted, "cancers": list(CANCERS)})).stdout)
    for (phrase, first), browser in zip(wanted.items(), shown):
        records = [row for row in rows if any(phrase_in(row[field], phrase) for field in ("title", "body", "class_header"))]
        candidates = search.Candidates()
        if not any(search.named_in_force(row, phrase) for row in records):
            candidates = search.title_candidates(None, phrase, candidates, rows)
        groups = search.rank_published(records, phrase, candidates, lambda key: [row for row in rows if row["key"] == key], brand=None,
                                       assignments={}, qualifies=lambda row: True, code="")
        assert browser == [[group.records[0]["key"], group.match_type] for group in groups]
        assert browser[0][0] == first, phrase
    assert read == [criteria_phrase(phrase, {}, None) for phrase in CANCERS] == list(CANCERS.values())
    assert chapters == [["대장암", "직결장암"]]
    assert filters == parse_query("대장암 1차")["filters"] == {"cancer": "직결장암", "line": "1차"}


def test_similar_rows_leave_out_the_opposite_cancer_in_both_runtimes():
    from drug_criteria.search import local as search

    keys = {"2": "2. 비소세포폐암(NSCLC)", "3": "3. 소세포폐암(SCLC)", "28": "28. 비호지킨림프종(NHL)", "29": "29. 호지킨림프종(HL)", "9": "9. 유방암(Breast Cancer)"}
    rows = [{"key": f"hira_onc:{key}", "title": "regimen", "body": "", "class_header": f"II. 항암요법 › 주요 암종별 항암요법 › {header}", "class_no": None, "series": "hira_onc", "product_codes": [],
             "rank_state": "시행 중", "care_state": "시행 중", "state": "", "effective_date": "20260101", "sequence": "1", "ordinal": 0, "block_index": 0} for key, header in keys.items()]
    rows.append({**rows[0], "key": "mohw_benefit:x", "series": "mohw_benefit", "class_header": "", "coverageMember": {"domain": "행위"}})
    wanted = {"소세포폐암 키트루다": ["3", "28", "29", "9", "x"], "비소세포폐암 키트루다": ["2", "28", "29", "9", "x"], "호지킨림프종 면역항암제": ["2", "3", "29", "9", "x"],
              "비호지킨림프종 면역항암제": ["2", "3", "28", "9", "x"], "소세포폐암 비소세포폐암 키트루다": ["2", "3", "28", "29", "9", "x"], "비만 수술": ["2", "3", "28", "29", "9", "x"]}
    script = """
const fs=require('fs'),core=require(process.argv[1]),{rows,wanted}=JSON.parse(fs.readFileSync(0)),semantic=rows.map(row=>row.key);
console.log(JSON.stringify(wanted.map(phrase=>core.rankPublished([],phrase,{codes:[],relations:[],semantic},key=>rows.filter(row=>row.key===key),
  {brand:null,assignments:new Map(),qualifies:()=>true,code:'',state:row=>row.rank_state}).map(group=>group[0].key.split(':')[1]))));"""
    browser = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
                                        input=json.dumps({"rows": rows, "wanted": list(wanted)})).stdout)
    candidates = search.Candidates(semantic=[row["key"] for row in rows])
    python = [[group.records[0]["key"].split(":")[1] for group in search.rank_published(
        [], phrase, candidates, lambda key: [row for row in rows if row["key"] == key], brand=None, assignments={}, qualifies=lambda row: True, code="")]
        for phrase in wanted]
    assert browser == python == list(wanted.values())


SPELLINGS = [("이매티닙", "이마티닙"), ("메토트렉세이트", "메토트렉사트"), ("세마글루티드", "세마글루타이드"), ("시클로스포린", "사이클로스포린"), ("히드로클로로티아지드", "하이드로클로로티아자이드"),
             ("도세탁셀", "독세탁셀"), ("로사르탄", "로살탄"), ("설트랄린", "서트랄린"), ("발라시클로버", "발라시클로비르"), ("오셀타미비르", "오셀타미비어"), ("인플릭시맵", "인플릭시맙"), ("티오트로퓸", "티오트로피움"),
             ("졸레드론산", "졸레드로네이트"), ("레비티라세탐", "레베티라세탐"), ("에스시탈로프람", "에스씨탈로프람"), ("로수바스타틴", "로수바스타친"), ("유파다시티닙", "우파다시티닙"), ("카르보플라틴", "카보플라틴")]
OTHER_DRUGS = [("일산화탄소", "이산화탄소"), ("발간시클로비르", "발라시클로비르"), ("이소소르비드일질산염", "이소소르비드이질산염"), ("에베로리무스", "시롤리무스"), ("답사글리플로진", "엠파글리플로진"), ("니페디핀", "니모디핀"),
               ("로페라미드", "로라타딘"), ("세프트리악손", "세프타지딤"), ("클로르프로마진", "클로미프라민"), ("프레드니솔론", "프레드니손"), ("에르타페넴", "메로페넴"), ("리팜피신", "리파부틴")]


def test_the_spellings_of_one_drug_share_a_key_and_two_drugs_never_do_in_both_runtimes():
    names = [name for pair in [*SPELLINGS, *OTHER_DRUGS] for name in pair] + ["키트루다", "imatinib", "암", "무릎 주사", "10mg", ""]
    script = "const fs=require('fs'),core=require(process.argv[1]);console.log(JSON.stringify(JSON.parse(fs.readFileSync(0)).map(core.soundKey)))"
    browser = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True, input=json.dumps(names)).stdout)
    assert browser == [sound_key(name) for name in names]
    assert all(sound_key(one) == sound_key(other) for one, other in SPELLINGS)
    assert not any(sound_key(one) == sound_key(other) for one, other in OTHER_DRUGS)
    assert [sound_key(name) for name in ("imatinib", "암", "무릎 주사", "10mg", "")] == [""] * 5


def test_a_drug_beside_a_cancer_is_read_as_its_ingredient_in_both_runtimes():
    drugs = {"키트루다": "pembrolizumab", "허셉틴": "trastuzumab", "퍼제타": "pertuzumab"}
    phrases = {"폐암 키트루다": (["키트루다"], "폐암 pembrolizumab"), "키트루다 폐암 급여기준": (["키트루다"], "pembrolizumab 폐암"),
               "유방암 허셉틴 퍼제타": (["허셉틴", "퍼제타"], "유방암 trastuzumab pertuzumab"), "nsclc 키트루다": (["키트루다"], "비소세포폐암 pembrolizumab"),
               "키트루다": ([], "pembrolizumab"), "당뇨 포시가": ([], "당뇨 포시가"), "폐암": ([], "폐암")}
    script = """
const fs=require('fs'),core=require(process.argv[1]),{names,drugs,phrases}=JSON.parse(fs.readFileSync(0)),read=new Map(Object.entries(drugs));
console.log(JSON.stringify(phrases.map(phrase=>[core.besideCancer(names,phrase),core.withIngredients(names,phrase,read)])));"""
    browser = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"names": EVERYDAY_NAMES, "drugs": drugs, "phrases": list(phrases)})).stdout)
    for (phrase, (words, read)), shown in zip(phrases.items(), browser, strict=True):
        assert shown == [words, read] == [beside_cancer(phrase), with_ingredients(phrase, drugs)], phrase


def test_after_the_last_check_a_criterion_counts_by_what_was_known_then_in_both_runtimes():
    """A care date later than the last check has no state of its own. A known end or later start still decides which edition applies."""
    proof = [{"checked_through": "20261224"}]
    member = {"kind": "operative", "valid_from": "20260101", "valid_to": None, "unverified_from": None, "proof": proof}
    cases = {
        "open": (member, ["20261224", "20261225", "20300101"], [True, True, True]),
        "not started": (member, ["20251231"], [False]),
        "ended": ({**member, "valid_to": "20260601"}, ["20260531", "20261225"], [True, False]),
        # The next edition was already announced: the old one ends on 2027-01-01 and the new one takes over.
        "ends later": ({**member, "intervals": [["20260101", "20270101"]]}, ["20261225", "20270101", "20270115"], [True, False, False]),
        "ends later, dated": ({**member, "valid_to": "20270101"}, ["20261231", "20270101"], [True, False]),
        "starts later": ({**member, "valid_from": "20270101"}, ["20261225", "20270101", "20270115"], [False, True, True]),
        # A notice after 2026-01-31 changed this regimen and is not in its row.
        "check stopped": ({**member, "proof": [{"checked_through": "20260131"}], "unverified_from": "20260201"},
                          ["20260131", "20260201", "20261225"], [True, False, False]),
        "disputed": ({**member, "conflicts": [["20261001", None]]}, ["20260930", "20261225"], [True, False]),
        "snapshot": ({**member, "kind": "snapshot", "proof": [{"checked_through": "20261203"}]}, ["20261203", "20261224"], [True, True]),
        # The site gives an edition no check date while it starts after the last check.
        "announced": ({**member, "valid_from": "20270101", "proof": []}, ["20261231", "20270101", "20270115"], [False, True, True]),
        "never checked": ({**member, "kind": "snapshot", "proof": []}, ["20261224"], [False]),
        "earlier unknown": ({**member, "earlier_unknown": True, "proof": []}, ["20261224"], [False]),
        "deleted": ({**member, "kind": "deletion"}, ["20261224", "20261225"], [False, False]),
    }
    source = f"""const dates=require('./drug_criteria/site/assets/coverage-date.js');
console.log(JSON.stringify({json.dumps([[member, days] for member, days, _ in cases.values()])}.map(([member,days])=>days.map(day=>dates.stands(member,day)))))"""
    browser = json.loads(subprocess.run(["node", "-e", source], check=True, capture_output=True, text=True).stdout)
    for (name, (member, days, expected)), found in zip(cases.items(), browser, strict=True):
        assert found == expected == [stands_on(member, day) for day in days], name
    row = {"title": "척추 MRI", "care_state": "해당일 확인 불가"}
    assert search.named_in_force({**row, "standing": "시행 중"}, "척추 mri") and not search.named_in_force(row, "척추 mri")


def test_a_cancer_name_typed_apart_or_shortened_is_the_same_cancer_in_both_runtimes():
    """유방 암 showed a dye test first, and NSCLC 1차 ignored the treatment line."""
    asked = {"유방 암": ("유방암", {}), "비소세포 폐암": ("비소세포폐암", {}), "비소세포 폐 암 1차": ("", {"cancer": "비소세포폐암", "line": "1차"}),
             "소세포성 폐암": ("소세포폐암", {}), "소세포성폐암 1차": ("", {"cancer": "소세포폐암", "line": "1차"}), "비소세포성 폐 암": ("비소세포폐암", {}),
             "양성자 암 치료": ("양성자 암 치료", {}), "건강검진 암 검사": ("건강검진 암 검사", {}), "로봇 암 수술": ("로봇 암 수술", {}), "전이성 유방 암": ("전이성 유방암", {}), "간 암": ("간암", {}),
             "위 암 치료제": ("위암 치료제", {}), "대장 암 2차": ("", {"cancer": "직결장암", "line": "2차"}), "유방 암 급여기준": ("유방암", {}),
             "NSCLC 1차": ("", {"cancer": "비소세포폐암", "line": "1차"}), "SCLC 2차 이상": ("", {"cancer": "소세포폐암", "line": "2차 이상"}),
             "항암 암환자": ("항암 암환자", {}), "암 검진": ("암 검진", {}), "소세포 폐렴": ("소세포 폐렴", {})}
    source = f"""const search=require('./drug_criteria/site/assets/search-core.js');
console.log(JSON.stringify([{json.dumps(list(asked))}.map(text=>search.parseQuery(text)).map(q=>[q.literal,q.filters]),
  search.removeQueryFilters('NSCLC 1차 유지',['cancer','line']),search.removeQueryFilters('유방 암 1차',['cancer'])]))"""
    browser, *left = json.loads(subprocess.run(["node", "-e", source], check=True, capture_output=True, text=True).stdout)
    parsed = [parse_query(text) for text in asked]
    assert browser == [[query["literal"], query["filters"]] for query in parsed] == [list(expected) for expected in asked.values()]
    assert left == ["유지", "1차"]


def test_every_cancer_with_treatment_lines_is_read_from_the_query():
    """신장암 1차 was read as two loose words, so it listed second-line regimens as similar criteria."""
    names = ["비소세포폐암", "소세포폐암", "폐암", "유방암", "위암", "직결장암", "간암", "췌장암", "담도암", "식도암", "신장암", "요로상피암", "갑상선암", "자궁암"]
    source = f"""const search=require('./drug_criteria/site/assets/search-core.js');
console.log(JSON.stringify({json.dumps(names)}.map(name=>search.parseQuery(name+' 1차').filters)))"""
    browser = json.loads(subprocess.run(["node", "-e", source], check=True, capture_output=True, text=True).stdout)
    assert browser == [parse_query(name + " 1차")["filters"] for name in names] == [{"cancer": name, "line": "1차"} for name in names]
    assert [name for name in names if facet_matches({"cancer": name}, "cancer", "폐암")] == names[:3]
    header = "Ⅰ. 항암요법 › 주요 암종별 항암요법 › 12. 자궁암(Uterine Cancer) › 2. 고식적요법(palliative) › 다. 투여단계: 2차 아상"
    assert criterion_facets({"series": "hira_onc", "class_header": header})["line"] == "2차 이상"


def test_a_treatment_line_finds_every_regimen_open_at_that_line_in_both_runtimes():
    lines = ["1차", "1차 이상", "1차 또는 1차 이상", "2차", "2차 이상", "3차 이상", None]
    expected = {"1차": [0, 1, 2], "2차": [1, 2, 3, 4], "3차": [1, 2, 4, 5], "1차 이상": [0, 1, 2, 3, 4, 5], "2차 이상": [1, 2, 3, 4, 5]}
    script = Path("drug_criteria/site/assets/search-ui/filters.js").read_text(encoding="utf-8")
    script = "const lastLine=" + script.split("const lastLine=", 1)[1].split("const filterMatches", 1)[0]
    source = f"""{script};const lines={json.dumps(lines)};
console.log(JSON.stringify({json.dumps(list(expected))}.map(asked=>lines.flatMap((line,i)=>lineCovers(line??undefined,asked)?[i]:[]))))"""
    browser = json.loads(subprocess.run(["node", "-e", source], check=True, capture_output=True, text=True).stdout)
    for asked, found in zip(expected, browser):
        assert found == expected[asked] == [i for i, line in enumerate(lines) if facet_matches({"line": line}, "line", asked)]


def test_criteria_that_write_the_typed_name_are_kept_in_both_runtimes():
    """와파린 is searched as warfarin. A text that writes 와파린 stays, 로사 does not reach 칼로사, and an ended alias leads nothing."""
    names = {"와파린": "warfarin", "로사": "losartan", "도네페질": "donepezil", "키트루다": "키트루다"}
    asked = {"와파린": "와파린", "와파린 5mg": "와파린", "로사": "로사", "키트루다": "", "warfarin": "", "constructor": "", "없음": "",
             "cystostomy": "cystostomy", "root-planing": "root planing", "cystostomy tube": "", "pah": "pah", "pah clearance": "pah clearance", "pet/ct": "pet/ct", "우식": "", "충치": ""}
    lookup = dict(json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))["lookup"], procedure_names=[["Cystostomy", "방광루설치술"], ["Root Planing", "치근활택술"]])
    def row(key, title, body="", aliases="", state="시행 중"):
        return {"key": key, "title": title, "body": body, "aliases": aliases, "class_header": "", "class_no": "", "sequence": "1", "series": "",
                "effective_date": "20250101", "notice_number": "1", "care_state": state}
    rows = [row("text", "항혈전제", "와파린 투여 환자"), row("title", "와 파린 검사"), row("inside", "칼로사 검사", "항와파린제"), row("english", "Warfarin 경구제"),
            row("ended", "Donepezil 패취제", aliases="도네페질", state="종료"), row("now", "Donepezil 경구제"),
            row("foley", "Cystostomy Foley Change 시 수기료"), row("korean", "방광루 설치술 급여기준"), row("other", "Nephrocystostomy"),
            row("clearance", "PAH Clearance 검사"), row("disease", "폐동맥고혈압 약제"), row("gene", "유전자검사", "PAH Gene"), row("longer", "PAHX 검사", "spahn"),
            row("repair", "의치수리 급여기준"), row("denture", "틀니의 인정기준과 산정방법 안내")]
    wanted = {("warfarin", "와파린"): ["english", "title", "text"], ("losartan", "로사"): [], ("donepezil", "도네페질"): ["now", "ended"],
              ("방광루설치술", "cystostomy"): ["korean", "foley"], ("의치", "틀니"): ["denture", "repair"],
              ("폐동맥고혈압", "pah"): ["disease", "clearance", "gene"], ("폐동맥고혈압 clearance", "pah clearance"): ["clearance"]}
    script = """
const fs=require('fs'),core=require(process.argv[1]),{names,asked,rows,wanted,lookup,everyday}=JSON.parse(fs.readFileSync(0)),state=row=>row.care_state,checked=core.checkedLookup(lookup);
console.log(JSON.stringify([asked.map(text=>core.typedName(text,names,checked,everyday)),wanted.map(([phrase,typed])=>{
  const records=rows.map(row=>core.searchableCriterion(row)).filter(row=>core.phraseIn(row.searchFields[0],phrase)||core.writesName(row,typed));
  return core.rankPublished(records,phrase,{codes:[],relations:[],semantic:[]},key=>records.filter(row=>row.key===key),
    {brand:null,assignments:new Map(),qualifies:()=>true,code:'',state,typed}).map(group=>group[0].key);
})]));"""
    read, shown = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"names": names, "asked": list(asked), "rows": rows, "wanted": list(wanted), "lookup": lookup, "everyday": EVERYDAY_NAMES})).stdout)
    assert read == [typed_name(text, names, search.checked_lookup(lookup)) for text in asked] == list(asked.values())
    for (phrase, typed), browser in zip(wanted, shown):
        records = [row for row in rows if phrase_in(row["title"], phrase) or writes_name(row, typed)]
        groups = search.rank_published(records, phrase, search.Candidates(), lambda key: [row for row in records if row["key"] == key], brand=None,
                                       assignments={}, qualifies=lambda row: True, code="", typed=typed)
        assert browser == [group.records[0]["key"] for group in groups] == wanted[phrase, typed]


def test_a_group_of_drugs_the_notices_do_not_set_apart_is_named_in_both_runtimes():
    asked = {"폐암 표적치료제": ["폐암", "표적치료제"], "위암 면역항암제": ["위암", "면역항암제"], "폐암 항암제": [], "면역항암제": [], "NSCLC 면역항암제": ["비소세포폐암", "면역항암제"]}
    script = "const core=require(process.argv[1]),[names,asked]=JSON.parse(process.argv[2]);console.log(JSON.stringify(asked.map(text=>core.cancerPart(names,text))))"
    browser = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js"), json.dumps([EVERYDAY_NAMES, list(asked)])],
                                        check=True, capture_output=True, text=True).stdout)
    assert browser == [cancer_part(text) for text in asked] == list(asked.values())


WORDS_TOGETHER = {
    # The official reading and what was typed: both are looked for, and the words may stand in either order. The closer pair leads.
    ("슬관절 인공관절", "무릎 인공관절"): ["title", "typed", "near", "ended"],
    # 3제 is not 2제 or 13제.
    ("3제 헬리코박터",): ["three"],
    # A lone syllable stands for grammar in most texts: "진료과 간", "위 가.".
    ("뇌 조영제",): [],
    # The tablet stays out of a search for an injection.
    ("당뇨병 혈당 주사",): ["shot"],
    # One word, an exact code or a related criterion has its own way to be found.
    ("인공관절",): [], ("급여 인공관절",): [],
}


def test_words_close_together_in_a_text_are_found_in_both_runtimes():
    """무릎 인공관절 found nothing: no text writes the two words side by side."""
    def row(key, title, body, state="시행 중", date="20250101"):
        return {"key": key, "title": title, "body": body, "aliases": "", "class_header": "", "class_no": "", "sequence": "1", "series": "",
                "effective_date": date, "notice_number": "1", "care_state": state}
    rows = [row("near", "치료재료 급여기준", "인공관절을 넣는 경우 슬관절 통증이 있어야 함"), row("title", "인공관절 치환술", "슬관절에 시행한 경우"),
            row("typed", "재활 급여기준", "무릎 수술 뒤 인공관절 환자"), row("ended", "인공관절 치환술", "슬관절", state="종료"),
            row("far", "그 밖의 기준", "인공관절" + " 다른 말" * 20 + " 슬관절"), row("one", "인공관절 재료", "고관절"),
            row("three", "제균요법", "헬리코박터 감염에 3제 요법"), row("two", "제균요법", "헬리코박터 감염에 2제 요법 또는 13제"),
            row("brain", "조영제 급여기준", "뇌 촬영"), row("vessel", "조영제 급여기준", "뇌혈관 촬영"),
            row("shot", "Alpha 주사제", "당뇨병 환자의 혈당"), row("tablet", "Beta 경구제", "당뇨병 환자의 혈당")]
    fixture = json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))["lookup"]
    keys = [item["key"] for item in rows]
    lookup = packed_lookup({**fixture, "targets": [[item["key"], item["effective_date"]] for item in rows], "codes": {}, "relations": {}, "aliases": {},
                            "terms": {"당뇨병": [1200, [keys.index("shot")]], "혈당": [1200, [keys.index("shot")]]}, "title_terms": {}, "generic": ["급여", "기준"],
                            "forms": {"injection": [keys.index("shot")]}, "formless": [at for at, key in enumerate(keys) if key not in ("shot", "tablet")]})
    script = """
const fs=require('fs'),core=require(process.argv[1]),{lookup,rows,asked}=JSON.parse(fs.readFileSync(0)),checked=core.checkedLookup(lookup);
const records=rows.map(row=>core.searchableCriterion(row)),none={codes:[],relations:[],semantic:[]};
const read=(phrases,candidates=none)=>(core.textCandidates(checked,phrases,candidates,records,row=>row.care_state).texts||[]).map(({row})=>row.key);
console.log(JSON.stringify([asked.map(phrases=>read(phrases)),read(asked[0],{...none,codes:['one']})]))"""
    browser, coded = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"lookup": lookup, "rows": rows, "asked": list(WORDS_TOGETHER)})).stdout)
    read = search.checked_lookup(lookup)
    assert browser == [[item["key"] for item in search.text_candidates(read, phrases, search.Candidates(), rows).texts] for phrases in WORDS_TOGETHER]
    assert browser == list(WORDS_TOGETHER.values())
    first, *_ = WORDS_TOGETHER
    assert coded == [] and not search.text_candidates(read, first, search.Candidates(codes=("one",)), rows).texts
    # The finder's list is put in order by the same words, with and without the lookup. What it does not list comes after it.
    listed, places = ["far", "ended", "near", "title", "one"], {key: at for at, key in enumerate(keys)}
    rules = {"scoring": read["scoring"], "generic": read["generic"], "forms": {"injection": [places["shot"]]},
             "formless": [places[key] for key in keys if key not in ("shot", "tablet")]}
    script = """
const fs=require('fs'),core=require(process.argv[1]),{lookup,rows,phrases,listed,rules,places}=JSON.parse(fs.readFileSync(0)),checked=core.checkedLookup(lookup);
const records=rows.map(row=>core.searchableCriterion(row)),state=row=>row.care_state,at=new Map(listed.map(key=>[key,places[key]]));
const order=(lookup,held)=>{const found=core.nearCandidates(rules,at,lookup,phrases,{codes:[],relations:[],semantic:[]},held,state);
  return core.rankPublished([],phrases[0],{...found,found:listed},key=>held.filter(row=>row.key===key),{brand:null,assignments:new Map(),qualifies:()=>true,code:'',state}).map(([row])=>row.key)};
console.log(JSON.stringify([order(null,records.filter(({key})=>listed.includes(key))),order(checked,records)]))"""
    early, late = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"lookup": lookup, "rows": rows, "phrases": first, "listed": listed, "rules": rules, "places": places})).stdout)
    near = replace(search.near_candidates(read, listed, first, search.Candidates(), rows), found=tuple(listed))
    ranked = search.rank_published([], first[0], near, lambda key: [item for item in rows if item["key"] == key], brand=None,
                                   assignments={}, qualifies=lambda item: True, code="")
    assert early == ["title", "ended", "far", "near", "one"]
    assert late == [group.records[0]["key"] for group in ranked] == [*early, "typed"]
    # A title that holds every typed word leads, although the finder does not list it: 유방암 paclitaxel.
    seen = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"lookup": lookup, "rows": rows, "phrases": ["치환술 인공관절"], "listed": ["one"], "rules": rules, "places": places})).stdout)[1]
    near = replace(search.near_candidates(read, ["one"], ["치환술 인공관절"], search.Candidates(), rows), found=("one",))
    assert seen == ["title", "ended", "one"] == [group.records[0]["key"] for group in search.rank_published([], "치환술 인공관절", near,
        lambda key: [item for item in rows if item["key"] == key], brand=None, assignments={}, qualifies=lambda item: True, code="")]
    # "무릎인공관절" is read apart from what the listed criteria write, before and after the lookup has arrived.
    joined = ("무릎인공관절",)
    seen = json.loads(subprocess.run(["node", "-e", script.replace("held,state)", "held,state,JSON.parse(process.argv[2]))"), str(ASSETS / "search-core.js"),
        json.dumps(EVERYDAY_NAMES)], check=True, text=True, capture_output=True,
        input=json.dumps({"lookup": lookup, "rows": rows, "phrases": joined, "listed": listed, "rules": rules, "places": places})).stdout)[0]
    near = search.near_candidates(read, listed, joined, search.Candidates(), rows)
    assert seen == [group.records[0]["key"] for group in search.rank_published([], joined[0], replace(near, found=tuple(listed)),
        lambda key: [item for item in rows if item["key"] == key], brand=None, assignments={}, qualifies=lambda item: True, code="")][:len(seen)]
    assert seen[0] == "title"
    # They come after a text that holds the phrase and before the similar ones, and say how they were found.
    # A title that says none of the words is only similar, after a similar one whose title does.
    found = search.text_candidates(read, first, search.Candidates(semantic=("far", "one")), rows)
    groups = search.rank_published([], first[0], found, lambda key: [item for item in rows if item["key"] == key], brand=None,
                                   assignments={}, qualifies=lambda item: True, code="")
    assert [(group.records[0]["key"], group.tier, group.match_type) for group in groups] == [
        *((key, "whole_phrase", search.TEXT_WORDS) for key in ("title", "ended")),
        *((key, "semantic", groups[-1].match_type) for key in ("one", "typed", "near", "far"))]
    # 폐암 검사 asks for the test: a regimen that is only filed under the cancer comes after a text that says both words.
    drugs = [dict(row("[hira]drug", "alpha", ""), key="hira_onc:폐암|alpha", class_header="폐암"), row("test", "Gene 검사", "폐암 환자에게 시행한 검사"),
             row("named", "폐암 수술", "수술")]
    asked = search.Candidates(semantic=("hira_onc:폐암|alpha", "named"), texts=(drugs[1],), telling=("폐암",))
    ranked = search.rank_published([], "폐암 검사", asked, lambda key: [item for item in drugs if item["key"] == key], brand=None,
                                   assignments={}, qualifies=lambda item: True, code="")
    listed = subprocess.run(["node", "-e", """const core=require(process.argv[1]),rows=JSON.parse(process.argv[2]).map(row=>core.searchableCriterion(row));
console.log(JSON.stringify(core.rankPublished([],'폐암 검사',{codes:[],relations:[],semantic:['hira_onc:폐암|alpha','named'],texts:[{row:rows[1],words:[]}],telling:['폐암']},
  key=>rows.filter(row=>row.key===key),{brand:null,assignments:new Map(),qualifies:()=>true,code:'',state:row=>row.care_state}).map(group=>group[0].key)))""",
                             str(ASSETS / "search-core.js"), json.dumps(drugs)], check=True, text=True, capture_output=True)
    assert json.loads(listed.stdout) == [group.records[0]["key"] for group in ranked] == ["named", "test", "hira_onc:폐암|alpha"]


def test_asking_for_a_drug_leads_with_drugs_in_both_runtimes():
    """치매약 asks for a drug, not a test. Aspirin mentions 비만 but shares its efficacy class with no other match."""
    lookup = json.loads(LOOKUP_FIXTURE.read_text())["lookup"]
    names = ["mohw_benefit:test", "[119]donepezil경구제", "[119]memantine경구제", "[일반원칙]골다공증치료제", "[219]aspirin경구제", "[241]somatropin주사제",
             "[396]당뇨병용제+고지혈증복합경구제", "[일반원칙]당뇨병용제"]
    lookup = {**lookup, "targets": [[name, "20250101"] for name in names], "codes": {}, "relations": {}, "aliases": {}, "forms": {},
              "formless": list(range(len(names))), "generic": [], "title_terms": {},
              "terms": {"치매": [900, [0, 1, 2]], "골다공증": [900, [0, 1, 3]], "비만": [900, [0, 4, 5]], "당뇨": [900, [0, 6, 7]]}}
    asked = {"치매약": names[1], "치매 치료제": names[1], "치매": names[0], "골다공증약": names[3], "비만약": names[0], "당뇨약": names[7]}
    script = """
const fs=require('fs'),core=require(process.argv[1]),{lookup,asked}=JSON.parse(fs.readFileSync(0));
console.log(JSON.stringify(asked.map(q=>core.lookupCandidates(lookup,[q]).semantic)));"""
    shown = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"lookup": lookup, "asked": list(asked)})).stdout)
    assert shown == [list(search.lookup_candidates(lookup, phrase).semantic) for phrase in asked]
    assert dict(zip(asked, (found[0] for found in shown))) == asked


def test_a_compound_no_criterion_writes_is_read_as_its_two_halves_in_both_runtimes():
    """뇌색전필터 is in no text, but one criterion holds both 뇌색전 and 필터. One half alone is not enough."""
    lookup = json.loads(LOOKUP_FIXTURE.read_text())["lookup"]
    names = ["mohw_benefit:valve", "mohw_benefit:filter", "mohw_benefit:bowel", "mohw_benefit:embolism"]
    lookup = {**lookup, "targets": [[name, "20250101"] for name in names], "codes": {}, "relations": {}, "aliases": {}, "forms": {},
              "formless": list(range(len(names))), "generic": [], "title_terms": {},
              "terms": {"뇌색전": [900, [3, 1]], "필터": [700, [2, 1]], "심장통합진료팀": [900, [0, 1]], "대장": [600, [2]], "입원료": [500, [0]]}}
    asked = {"뇌색전필터": [names[1]], "뇌색전필터 심장통합진료팀": [names[1]], "심장통합진료팀": [names[0], names[1]],
             "대장입원료": [], "필터대": []}
    script = """
const fs=require('fs'),core=require(process.argv[1]),{lookup,asked}=JSON.parse(fs.readFileSync(0));
console.log(JSON.stringify(asked.map(q=>core.termScores(lookup,core.lookupWords(q)).map(([target,score])=>[target,[...score]]))));"""
    shown = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"lookup": lookup, "asked": list(asked)})).stdout)
    assert shown == [[[target, list(score)] for target, score in search.term_scores(lookup, search.lookup_words(phrase))] for phrase in asked]
    assert {phrase: [names[target] for target, _ in found] for phrase, found in zip(asked, shown)} == asked


def test_everyday_questions_are_read_the_same_way_in_both_runtimes():
    """Endings such as 약 come off an unknown word, a title holding every word leads, and shorter searches are offered."""
    lookup = json.loads(LOOKUP_FIXTURE.read_text())["lookup"]
    lookup = {**lookup, "codes": {}, "relations": {}, "aliases": {}, "forms": {}, "formless": list(range(10)), "generic": ["급여", "기준"],
              "terms": {"치매": [1200, [6]], "척추": [900, [7, 3]], "mri": [800, [7, 2]], "병용": [700, [2]], "표적치료제": [900, [1]]}}
    questions = {"치매약": ["치매"], "치매약 기준": ["치매"], "척추 mri": ["척추", "mri"], "mri 급여": ["mri"],
                 "당뇨약 3제 병용": ["당뇨 병용", "당뇨", "병용"], "표적치료제": [], "약": [], "치매 주사": ["치매"], "척추 mri 주사": ["척추 mri", "척추", "mri"], "기준": []}
    rows = [{"key": key, "title": title, "care_state": state} for key, title, state in (
        ("long", "척추 및 관절의 자기공명영상진단(MRI) 급여기준", "시행 중"), ("short", "척추 자기공명영상진단(MRI)", "시행 중"),
        ("ended", "척추 MRI", "종료"), ("other", "척추 수술", "시행 중"), ("inside", "척추 Fractmrix", "시행 중"))]
    script = """
const fs=require('fs'),core=require(process.argv[1]),{lookup,rows,questions}=JSON.parse(fs.readFileSync(0));
console.log(JSON.stringify(questions.map(q=>[core.searchWords(lookup,q),core.lookupCandidates(lookup,[q]).semantic,
  core.titleCandidates(lookup,q,core.lookupCandidates(lookup,[q]),rows,row=>row.care_state).titles?.map(row=>row.key)||[],
  core.offeredWords([['a',0],['b',6],['c',5],['d',1],['e',2],['f',3]],100)])));"""
    browser = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True, input=json.dumps(
        {"lookup": lookup, "rows": rows, "questions": list(questions)})).stdout)
    for (question, words), shown in zip(questions.items(), browser):
        found = search.lookup_candidates(lookup, question)
        assert search.search_words(lookup, question) == words
        assert shown == [words, list(found.semantic), [row["key"] for row in search.title_candidates(lookup, question, found, rows).titles],
                         [list(row) for row in search.offered_words([("a", 0), ("b", 6), ("c", 5), ("d", 1), ("e", 2), ("f", 3)], 100)]]
    assert search.lookup_candidates(lookup, "치매약").semantic == search.lookup_candidates(lookup, "치매").semantic != ()
    led = search.title_candidates(lookup, "척추 mri", search.lookup_candidates(lookup, "척추 mri"), rows).titles
    assert [row["key"] for row in led] == ["short", "long", "ended"]
    # The small files answer before the related-criteria data arrives, so what they show first has to stay first.
    flu = [{"key": "test", "title": "인플루엔자 A·B 항원 동시검사", "care_state": "시행 중"}, {"key": "both", "title": "경구 고혈압치료제", "care_state": "시행 중"}]
    for question, first in {"인플루엔자 검사": "test", "고혈압 경구": "both"}.items():
        for known in (None, lookup):
            assert [found["key"] for found in search.title_candidates(known, question, search.Candidates(), flu).titles] == [first]
    foot = [{"key": "foot", "title": "당뇨병발 처치 급여기준", "care_state": "시행 중"}]
    for question in ("당뇨 약 급여 기준", "당뇨 급여 기준"):
        assert not search.title_candidates(None, question, search.Candidates(), foot).titles
    letters = [{"key": key, "title": title, "care_state": "시행 중"} for key, title in (
        ("d", "누490라 비타민 D 간이검사의 급여기준"), ("c", "C형간염 항체검사의 급여기준"), ("a", "A형 간염 항체검사"), ("own", "당뇨 처치 약 기준"))]
    asked = {"비타민 D 검사 급여 기준": ["d"], "A 형 간염 항체 검사": ["a"], "간염 항체 검사": ["a", "c"], "당뇨 처치 약": ["own"], "비타민 검사 보험": ["d"]}
    assert {question: [found["key"] for found in search.title_candidates(None, question, search.Candidates(), letters).titles] for question in asked} == asked
    script = """
const fs=require('fs'),core=require(process.argv[1]),{rows,questions}=JSON.parse(fs.readFileSync(0));
console.log(JSON.stringify(questions.map(q=>core.titleCandidates(null,q,{codes:[],relations:[],semantic:[]},rows,row=>row.care_state).titles.map(row=>row.key))));"""
    assert json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True,
        input=json.dumps({"rows": letters, "questions": list(asked)})).stdout) == list(asked.values())
    row = {"key": "two", "title": "당뇨병용제 2제 병용투여", "care_state": "시행 중"}
    therapies = [row, *({**row, "key": f"n{n}", "title": f"당뇨병용제 {n}제 병용투여"} for n in (3, 13))]
    asked = {"당뇨 2제 병용": ["two"], "당뇨 3제 병용": ["n3"], "당뇨 (3제) 병용": ["n3"], "당뇨 13제 병용": ["n13"], "당뇨 3-13 병용": [], "당뇨 4제 병용": []}
    assert {question: [found["key"] for found in search.title_candidates(lookup, question, search.Candidates(), therapies).titles]
            for question in asked} == asked
    script = """
const fs=require('fs'),core=require(process.argv[1]),{lookup,rows,questions}=JSON.parse(fs.readFileSync(0));
console.log(JSON.stringify(questions.map(q=>core.titleCandidates(lookup,q,{codes:[],relations:[],semantic:[]},rows,row=>row.care_state).titles.map(row=>row.key))));"""
    assert json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True, input=json.dumps(
        {"lookup": lookup, "rows": therapies, "questions": list(asked)})).stdout) == list(asked.values())
    was = {"key": "one", "sequence": "1", "title": "척추 MRI", "effective_date": "20200101", "care_state": "종료"}
    now = {**was, "sequence": "2", "title": "MRI", "effective_date": "20240101", "care_state": "시행 중"}
    def ranked(qualifies):
        found = search.title_candidates(lookup, "척추 mri", search.Candidates(), list(filter(qualifies, (was, now))))
        return search.rank_published([], "척추 mri", found, lambda key: [was, now], brand=None, assignments={},
                                     qualifies=qualifies, code="", navigational={})
    assert ranked(lambda row: row["care_state"] == "시행 중") == []
    group, = ranked(lambda row: True)
    assert (group.matched, group.representative, group.match_type) == (was, now, search.TITLE_WORDS)
    assert search.offered_words([("a", 0), ("b", 6), ("c", 5)], 100) == [("c", 5)]
    form = "척추 mri 주사"
    assert search.title_candidates(lookup, form, search.lookup_candidates(lookup, form), rows) == search.lookup_candidates(lookup, form)


def test_a_name_followed_by_criteria_asks_for_the_name_in_both_runtimes():
    asked = {"키트루다 급여기준": "키트루다", "키트루다 급여 기준": "키트루다", "Keytruda 보험 급여기준": "keytruda", "키트루다 요양급여 인정기준": "키트루다",
             "키트루다 급여": "키트루다", "MRI 기준": "mri", "비소세포폐암 1차 pembrolizumab 급여": "pembrolizumab",
             "급여 기준": "급여 기준", "비급여 기준": "비급여 기준", "보험 급여기준": "보험 급여기준", "급여기준": "급여기준",
             "척추 자기공명영상진단 급여기준": "척추 자기공명영상진단 급여기준", "2026 기준": "2026 기준", "키트루다급여기준": "키트루다급여기준"}

    script = "const c=require(process.argv[1]);console.log(JSON.stringify(JSON.parse(process.argv[2]).map(q=>c.parseQuery(q).literal)))"
    browser = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js"), json.dumps(list(asked))],
                                        check=True, text=True, capture_output=True).stdout)
    assert browser == [parse_query(text)["literal"] for text in asked] == list(asked.values())


READ_AS = {
    # A code typed with other separators, and the note of a code, which is not a sub-item.
    "자71가3": "자71가(3)", "자-71-가-(3)": "자71가(3)", "자658주1": "자658주1",
    # What is asked about a criterion is no part of its name; 비급여 is.
    "임플란트 가격": "임플란트", "성장호르몬 보험 되나요": "성장호르몬", "인공관절 건강보험 적용": "인공관절", "성장호르몬 비급여": "성장호르몬 비급여",
    "임플란트 가격?": "임플란트", "임플란트 몇개까지 보험": "임플란트", "골밀도 검사 몇년마다": "골밀도 검사", "스케일링 1년에 몇번": "치석제거", "성장호르몬 보험 되나요?": "성장호르몬", "?": "?",
    # 비용 and 보험 belong to these names.
    "요양급여 비용": "요양급여 비용", "국민 건강보험": "국민 건강보험",
    # A word typed against a cancer or another word, only where every part is a word that criteria use.
    "폐암인공관절": "폐암 인공관절", "슬관절인공관절": "슬관절 인공관절", "슬관절모름": "슬관절모름", "폐암종": "폐암종", "골다공증약": "골다공증약",
    # The official English name finds what the Korean name finds.
    "knee arthroplasty": "슬관절 인공관절",
}


def test_searches_typed_joined_or_as_questions_are_read_the_same_in_both_runtimes():
    fixture = json.loads(LOOKUP_FIXTURE.read_text(encoding="utf-8"))["lookup"]
    names = ["snoring", "test", "knee", "both", "wide", "remark", "ended", "ome", "eso", "coded", "cites", "bill", "cover", "middle", "bracket", "plain"]
    lookup = {**fixture, "targets": [[name, "20250101"] for name in names], "codes": {}, "relations": {}, "aliases": {}, "forms": {},
              "formless": list(range(len(names))), "generic": ["급여", "기준"], "title_terms": {},
              "terms": {word: [900, [2]] for word in ("슬관절", "인공관절", "골다공증", "코골이", "수술")},
              "procedure_names": [["Knee Arthroplasty", "슬관절인공관절"]]}
    filed = [("snoring", "수면다원검사", "코골이 환자", "시행 중"), ("test", "조직검사", "수술 뒤", "시행 중"), ("knee", "슬관절 치환", "수술", "시행 중"),
             ("both", "고혈압치료제 + 고지혈증 치료제 복합제", "", "시행 중"), ("wide", "고혈압약제", "", "시행 중"),
             ("remark", "혈압계(고혈압 환자용)의 급여기준", "", "시행 중"), ("ended", "고혈압", "", "종료"),
             ("ome", "프로톤 펌프 억제 경구제 Omeprazole 제제", "", "시행 중"), ("eso", "Esomeprazole 주사제", "", "시행 중"),
             ("coded", "누100 일반혈액검사의 급여기준과 산정방법 안내", "", "시행 중"), ("cites", "혈액검사 누100", "", "시행 중"),
             ("bill", "의치 수가 산정방법", "", "시행 중"), ("cover", "차152 의치수리와 조정의 급여기준", "", "시행 중"), ("middle", "모의치료 계획", "", "시행 중"),
             ("bracket", "자기공명영상진단 (MRI) 급여기준", "", "시행 중"), ("plain", "MRI 촬영을 한 환자의 이송 시 기준", "", "시행 중")]
    rows = [{"key": key, "title": title, "body": body, "aliases": "", "class_header": "", "class_no": "", "sequence": "1", "series": "",
             "effective_date": "20250101", "notice_number": "1", "care_state": state} for key, title, body, state in filed]
    products = {"rows": [["680900180", "", "", "643602ATB", *[""] * 5, "edoxaban"], ["645100001", "", "", "111ATB", *[""] * 5, "alpha"],
                         ["645100002", "", "", "111ATB", *[""] * 5, "beta"], ["645100003", "", "", "222ATB", *[""] * 5, ""]]}
    solid = {"유방암 촬영": "고형종양 촬영", "유방암": "", "혈액암 촬영": ""}
    # The last word that a title has says what is near, then another one a title has, then a rare word of a text.
    # Two of 30 texts say 수술, too many to say what is near. One says 코골이.
    share = {"코골이 수술": ["코골이", ["snoring"]], "없는말 수술": ["", []], "없는말": ["", []], "코골이 조직검사": ["조직검사", ["test"]],
             "슬관절 인공관절": ["슬관절", ["knee"]]}
    # A name that starts a word precedes one inside another name, a code its own criterion, coverage billing.
    order = {"고혈압": ["ended", "wide", "remark", "both"], "omeprazole": ["ome", "eso"], "누100": ["coded", "cites"],
             "의치": ["cover", "bill", "middle"], "mri": ["bracket", "plain"]}
    script = """
const fs=require('fs'),core=require(process.argv[1]),{lookup,rows,products,read,solid,share,order,everyday}=JSON.parse(fs.readFileSync(0));
const records=rows.map(row=>core.searchableCriterion(row)),none={codes:[],relations:[],semantic:[]};
const named={...lookup,procedureMap:new Map(lookup.procedure_names.map(([english,korean])=>[core.nameKey(english),[english,korean]]))};
console.log(JSON.stringify([read.map(q=>core.criteriaPhrase(core.parseQuery(q).literal,{},named,everyday)),solid.map(core.solidCancer),
  share.map(q=>{const {near,semantic}=core.textCandidates({...lookup,targets:Array(30).fill(lookup.targets[0])},[q],none,records,row=>row.care_state);return [near||'',semantic]}),
  order.map(q=>core.rankPublished(records.filter(row=>row.title.toLowerCase().includes(q)),q,none,key=>records.filter(row=>row.key===key),
    {brand:null,assignments:new Map(),qualifies:()=>true,code:'',state:row=>row.care_state}).map(group=>group[0].key)),core.codedNames(products),
  core.rankPublished([],'mri',{...none,near:'mri',semantic:['test']},key=>records.filter(row=>row.key===key),
    {brand:null,assignments:new Map(),qualifies:()=>true,code:'',state:row=>row.care_state}).map(group=>group.matchType)]));"""
    browser = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True, input=json.dumps(
        {"lookup": lookup, "rows": rows, "products": products, "read": list(READ_AS), "solid": list(solid), "share": list(share), "order": list(order), "everyday": EVERYDAY_NAMES})).stdout)
    many = {**lookup, "targets": lookup["targets"][:1] * 30}

    def ranked(phrase, found, candidates):
        return search.rank_published(found, phrase, candidates, lambda key: [row for row in rows if row["key"] == key],
                                     brand=None, assignments={}, qualifies=lambda row: True, code="")
    near = [search.text_candidates(many, [text], search.Candidates(), rows) for text in share]
    named = {**lookup, "procedure_map": procedure_map(lookup["procedure_names"])}
    assert browser == [[criteria_phrase(parse_query(text)["literal"], {}, named) for text in READ_AS], [solid_cancer(text) for text in solid],
                       [[found.near, list(found.semantic)] for found in near],
                       [[group.records[0]["key"] for group in ranked(text, [row for row in rows if text in row["title"].lower()], search.Candidates())]
                        for text in order], coded_names(products),
                       [group.match_type for group in ranked("mri", [], search.Candidates(near="mri", semantic=("test",)))]]
    assert browser == [list(READ_AS.values()), list(solid.values()), list(share.values()), list(order.values()),
                       {"680900180": "edoxaban", "643602atb": "edoxaban", "645100001": "alpha", "645100002": "beta"}, ["‘MRI’ 관련"]]


def test_a_row_found_by_one_word_keeps_the_label_the_page_shows():
    from drug_criteria.cli.search import rendered_group
    row = {"key": "a", "title": "뇌 MRI", "sequence": "1", "effective_date": "20240801", "care_state": "시행 중",
           "page_path": "criteria/a.html", "class_header": "", "class_no": ""}
    group = search.CriterionGroup("semantic", [row], "‘MRI’ 관련", row, row)
    assert rendered_group(group, "어깨 mri", {})["match"] == "유사 기준"


def test_a_confirmed_product_name_gets_no_similar_criteria_in_both_runtimes():
    """Beside the criteria of a product, what is merely similar is another drug. Without a product name the list stays as it was."""
    def row(key, title, body="", aliases="", cited=()):
        return {"key": key, "title": title, "body": body, "aliases": aliases, "class_header": "", "class_no": "219" if key == "named" else "114", "sequence": "1",
                "series": "", "effective_date": "20250101", "notice_number": "1", "care_state": "시행 중", "cited_codes": list(cited)}
    direct = [row("named", "Alphanib 경구제 (품명: 알파정)"), row("titled", "Alphanib 병용 요법"), row("aliased", "Beta 경구제", aliases="alphanib 외"),
              row("body", "Gamma 경구제", "alphanib 투여 후")]
    rows = [*direct, row("coded", "코드 기준", cited=("a1234",)), row("related", "관련 약제"), row("similar", "Delta 경구제"), row("found", "Epsilon 경구제"), row("more", "Zeta 경구제")]
    index = {"aliases": {"알파정": "alphanib"}, "names": {"알파정": ["1"]},
             "rows": [["1", "알파정10밀리그램", "", "", "급여", "", "", "", "", "alphanib", "", "219"]]}
    held = {"codes": ["coded"], "relations": ["related"], "semantic": ["similar", "body", "related"]}
    cases = [[query, found] for query in ("알파정", "alphanib", "없는정") for found in (None, [], ["found", "named"])]
    script = """
const fs=require('fs'),core=require(process.argv[1]),{rows,direct,index,held,cases}=JSON.parse(fs.readFileSync(0));
const records=rows.map(core.searchableCriterion),recordsOf=key=>records.filter(row=>row.key===key),matched=()=>records.filter(row=>direct.includes(row.key));
console.log(JSON.stringify(cases.map(([query,found])=>{
  const brand=core.brandQuery(index,query),candidates={...held,found,more:recordsOf('more')};
  return [Boolean(brand),core.rankPublished(matched(),'alphanib',candidates,recordsOf,
    {brand,assignments:new Map([['coded','1']]),qualifies:()=>true,code:'',state:row=>row.care_state}).map(group=>[group[0].key,group.tier]),
    core.groupCriteria(matched(),['alphanib'],candidates,recordsOf,brand).map(group=>[group[0].key,group.tier])]})))"""
    browser = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js")], check=True, text=True, capture_output=True, input=json.dumps(
        {"rows": rows, "direct": [item["key"] for item in direct], "index": index, "held": held, "cases": cases})).stdout)
    records_of = lambda key: [item for item in rows if item["key"] == key]
    python = []
    for query, found in cases:
        brand = brand_query(index, query)
        candidates = search.Candidates(**{name: tuple(keys) for name, keys in held.items()}, found=None if found is None else tuple(found), more=tuple(records_of("more")))
        published = search.rank_published(direct, "alphanib", candidates, records_of, brand=brand, assignments={"coded": "1"}, qualifies=lambda item: True, code="")
        python.append([bool(brand), *([[group.records[0]["key"], group.tier] for group in groups]
                                      for groups in (published, search.rank_criteria(direct, "alphanib", candidates, records_of, brand=brand)))])
    assert browser == python
    for (query, found), (brand, published, grouped) in zip(cases, python):
        assert brand == (query == "알파정")
        kept = {"coded", "related", *(item["key"] for item in direct)}
        for groups in (published, grouped):
            assert groups[0] == ["coded", "exact_code"] and groups[len(kept) - 1] == ["related", "related"]
            assert {key for key, _ in groups[:len(kept)]} == kept
        shown = ["similar"] if found is None else [key for key in found if key == "found"]
        assert [key for key, _ in published[len(kept):]] == ([] if brand else [*shown, "more"])
        assert [key for key, _ in grouped[len(kept):]] == ([] if brand else ["similar"])
        assert brand == all(tier != "semantic" for _, tier in [*published, *grouped])
