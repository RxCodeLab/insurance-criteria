import json
import subprocess
from pathlib import Path

from drug_criteria.search.finder import FINDER_ROOT, find, finder_files, joined, pieces
from drug_criteria.search.query_shape import finder_phrase

CRITERIA = [
    {"titles": ["수면다원검사 급여기준"], "typed": ["코골이 검사", "잠잘 때 숨 멈추는 검사"], "filed": "", "body": "수면무호흡증이 의심되는 경우"},
    {"titles": ["근전도검사의 인정기준"], "typed": ["손 저림 검사", "EMG"], "filed": "", "body": "신경병증"},
    {"titles": ["rituximab + CHOP"], "typed": ["R-CHOP", "맙테라"], "filed": "비호지킨림프종", "body": ""},
    {"titles": ["골밀도검사의 급여기준"], "typed": [], "filed": "", "body": "골다공증"},
]


def finder(names=None, answers=None):
    files = finder_files(CRITERIA, names or {}, answers or {}, "build")
    return lambda number: json.loads(files[f"{FINDER_ROOT}{number}.json"])


def test_pieces_read_korean_pairs_and_whole_latin_words():
    assert pieces("R-CHOP 1차 손저림") == {"=r", "=chop", "=1", "^차", "손저", "저림"}
    assert joined("뼈 주사 (Ｂone)") == "뼈주사bone"


def test_a_typed_word_finds_the_criterion_it_was_written_for():
    load = finder()
    assert find("코골이", load)[0] == 0
    assert find("손저림 검사 보험 되나요", load)[0] == 1
    assert find("emg", load) == [1]
    assert find("비호지킨 림프종", load)[0] == 2


def test_the_everyday_name_of_a_title_term_and_a_product_name_count():
    assert find("뼈 검사", finder())[0] != 3
    assert find("뼈검", finder({"골밀도검사": ["뼈검사"]})) == [3]
    assert find("맙테라주", finder())[0] == 2


def test_a_checked_word_comes_first_in_its_own_order():
    assert find("검사", finder(answers={"검사": [3, 0]}))[:2] == [3, 0]


def test_nothing_known_finds_nothing_and_files_are_stable():
    assert find("!!", finder()) == [] and find("쿄", finder()) == []
    assert finder_files(CRITERIA, {}, {}, "a") == finder_files(CRITERIA, {}, {}, "a")


def test_the_browser_finds_the_same_criteria_in_the_same_order(tmp_path):
    names, answers = {"골밀도검사": ["뼈검사"]}, {"검사": [3, 0], "뼈주사": [3]}
    files = finder_files(CRITERIA, names, answers, "build")
    (tmp_path / "files.json").write_text(json.dumps({path.removeprefix("search-slices/"): json.loads(body) for path, body in files.items()}))
    queries = ["코골이", "손저림 검사 보험 되나요", "ＥＭＧ", "R-CHOP 1차", "맙테라주", "검사", "뼈 주사", "뼈검", "쿄", "!!", "constructor", "차", "𠀋검사 İ", "38049 2026 환산지수 검사", "환산지수 검사", "수면 검사 병원 추천"]
    (tmp_path / "queries.json").write_text(json.dumps(queries))
    core = Path(__file__).resolve().parents[1] / "drug_criteria/site/assets/search-core.js"
    script = ("const fs=require('node:fs'),core=require(process.argv[1]),files=JSON.parse(fs.readFileSync(process.argv[2])),"
              "queries=JSON.parse(fs.readFileSync(process.argv[3]));"
              "Promise.all(queries.map(async query=>{const scored=await core.finderScores(query,async path=>files[path]);"
              "return [core.finderRanked(scored),core.finderRanked(scored,position=>position%2===1)]}))"
              ".then(found=>console.log(JSON.stringify(found)))")
    shown = subprocess.run(["node", "-e", script, str(core), str(tmp_path / "files.json"), str(tmp_path / "queries.json")],
                           capture_output=True, text=True, check=True)
    load = lambda number: json.loads(files[f"{FINDER_ROOT}{number}.json"])
    assert json.loads(shown.stdout) == [[find(query, load), find(query, load, passes=lambda position: position % 2 == 1)] for query in queries]


def test_criteria_that_only_share_common_letters_are_left_out():
    assert find("EMG 검사", finder()) == [1]


def test_a_query_that_no_criterion_answers_finds_nothing():
    """One common ending is not an answer: 지수 of 환산지수."""
    assert find("38049 2026 환산지수 검사", finder()) == []
    assert find("환산지수 검사", finder(answers={"환산지수검사": [2]})) == [2]


def test_both_runtimes_ask_for_what_was_typed_besides_the_filters():
    typed = ["위암 2차 면역치료", "유방암 1차 머리 빠짐", "유방암", "임플란트 가격", "키트루다 폐암 1차"]
    core = Path(__file__).resolve().parents[1] / "drug_criteria/site/assets/search-core.js"
    shown = subprocess.run(["node", "-e", "const core=require(process.argv[1]);console.log(JSON.stringify(JSON.parse(process.argv[2]).map(core.finderPhrase)))",
                            str(core), json.dumps(typed)], capture_output=True, text=True, check=True).stdout
    assert json.loads(shown) == [finder_phrase(text) for text in typed]
    assert finder_phrase("위암 2차 면역치료") == "면역치료"


def test_under_a_filter_only_the_criteria_that_pass_it_are_ranked():
    """A criterion that ranks low among all of them can be the best of those the filter leaves."""
    assert find("코골이 손저림", finder(), limit=1) == [0]
    assert find("코골이 손저림", finder(), limit=1, passes=lambda position: position == 1) == [1]
    assert find("검사", finder(answers={"검사": [3, 0]}), passes=lambda position: position == 0) == [0]
