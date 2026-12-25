import json

from drug_criteria.search.finder import FINDER_ROOT, find, finder_files, joined, pieces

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


def test_the_everyday_name_of_a_title_term_and_an_ingredient_reading_count():
    assert find("뼈 검사", finder())[0] != 3
    assert find("뼈검", finder({"골밀도검사": ["뼈검사"]})) == [3]
    assert find("맙테라주", finder(), also="rituximab")[0] == 2


def test_a_checked_word_comes_first_in_its_own_order():
    assert find("검사", finder(answers={"검사": [3, 0]}))[:2] == [3, 0]


def test_nothing_known_finds_nothing_and_files_are_stable():
    assert find("!!", finder()) == [] and find("쿄", finder()) == []
    assert finder_files(CRITERIA, {}, {}, "a") == finder_files(CRITERIA, {}, {}, "a")
