import json
from collections import Counter
from hashlib import sha256

import pytest

from drug_criteria.contracts.benefit_rules import BENEFIT_RULES, DEVICES, HOME_CARE, TRANSPLANT, annex_division
from drug_criteria.contracts.coverage_display import BENEFIT_DOMAINS, benefit_path
from drug_criteria.l1 import benefit_rules as reader
from drug_criteria.l1.benefit_rules import (
    annex_articles, annex_number, build_rows, later_start, own_addendum, parts_without_heading, renamed_parts,
)
from drug_criteria.parsing.benefit_rules import annex_letters, differing_letters, divided, tidy_name
from drug_criteria.parsing.documents import ExtractionError
from drug_criteria.site.source_manifest import typed_locator
from drug_criteria.sources.law import benefit_rules as collector
from drug_criteria.verify.source_artifacts import coverage_locator


def table(rows, **fields):
    cells = [{"row": r, "col": c, "rowSpan": span, "colSpan": 1, "text": text, "isHeader": r == 0}
             for r, c, span, text in rows]
    return {"index": 0, "section": 0, "paragraph": 1, "rows": max(r + span for r, _, span, _ in rows),
            "cols": 1 + max(c for _, c, _, _ in rows), "cells": cells, "cellCount": len(cells), **fields}


def edition(day, number, *annexes, supplement=""):
    return ({"시행일자": day, "발령일자": day, "발령번호": number, "행정규칙일련번호": "21000000" + day[2:]}, supplement, {
        index: ({"ordinal": index + 1, "sha256": "a" * 64}, {"key": key, "title": title}, parts, 0)
        for index, key, title, parts in annexes})


TARGETS = (0, "000500", "요양비 지급 대상자(제8조 관련)")
WORDS = "다음 요건을 모두 충족하고 공단에 신청하여 등록한 사람으로서 전문의가 치료가 필요하다고 인정한 사람 가운데 "


def test_annexes_with_criteria_are_named_once_and_divide_by_their_kind():
    assert annex_division(HOME_CARE, "요양비 지급 대상자(제8조 관련)") == (0, "rows")
    assert annex_division(DEVICES, "보험급여 지급 대상자 기준(제3조제1항 관련)")[1] == "headings"
    assert annex_division(TRANSPLANT, "조혈모세포이식 실시기관 기준") is None
    titles = "조혈모세포이식 요양급여 대상자 일반기준", "조혈모세포이식 요양급여 대상자 질병별 기준", "선별급여대상자 요양급여비용 산정방법"
    assert len({annex_division(TRANSPLANT, title)[0] for title in titles}) == 3


def test_every_rule_stands_under_a_domain_of_the_catalogue():
    for _, path, _ in BENEFIT_RULES.values():
        domain, shown = benefit_path("mohw_benefit", path)
        assert domain in BENEFIT_DOMAINS and shown[0] == domain


def test_a_table_of_targets_gives_one_criterion_for_each_row():
    blocks = [table([(0, 0, 1, "구  분"), (0, 1, 1, "대상자"), (1, 0, 1, "산소치료"), (1, 1, 1, "산소포화도 88% 이하"),
                     (2, 0, 1, "양압기\n치료 서비스"), (2, 1, 1, "무호흡 지수 15 이상")])]
    assert [(name, text) for name, text, _ in divided(blocks, "rows")] == [
        ("산소치료", "산소포화도 88% 이하"), ("양압기 치료 서비스", "무호흡 지수 15 이상")]


def test_rows_under_one_first_cell_stay_together_with_the_heading_and_the_note():
    blocks = [table([(0, 0, 1, "분류"), (0, 1, 1, "기준액"), (1, 0, 2, "가. 팔 의지"), (1, 1, 1, "930,000"), (2, 1, 1, "1,530,000"),
                     (3, 0, 1, "나. 다리 의지"), (3, 1, 1, "2,260,000"), (4, 0, 1, "비고: 부가세 포함")])]
    arm, leg = divided(blocks, "groups")
    assert arm[0] == "팔 의지" and "930,000" in arm[1] and "1,530,000" in arm[1] and "2,260,000" not in arm[1]
    assert typed_locator(arm[2]) == {"table": 0, "rows": [1, 2]}
    assert leg[0] == "다리 의지" and "분류 | 기준액" in leg[1] and leg[1].endswith("비고: 부가세 포함")


def test_numbered_headings_divide_an_annex_and_other_text_before_them_stops_the_build():
    blocks = ["1-1. 가군 전동휠체어", "보행이 어려운 사람", "4. 전지(이하 이 호에서 “전지”라 한다)", " 가. 1년 6개월이 지난 후"]
    assert [name for name, _, _ in divided(blocks, "headings")] == ["가군 전동휠체어", "전지"]
    assert [typed_locator(place) for _, _, place in divided(blocks, "headings")] == [{"occurrence": 1}, {"occurrence": 2}]
    with pytest.raises(ExtractionError):
        divided(["머리말이 있는 별표", *blocks], "headings")
    assert tidy_name("바.  다리  보조기") == "다리 보조기"


def test_letters_are_counted_whatever_the_order_of_a_drawn_table():
    blocks = ["요양비", table([(0, 0, 1, "산소"), (0, 1, 1, "88% 이하")])]
    assert annex_letters(blocks) == Counter("요양비산소88이하")
    assert differing_letters(blocks, "┌요양비┐ 88% 산│이하 소") == 0
    assert differing_letters(blocks, "요양비 산소 89% 이하") == 2


def test_the_likest_name_in_the_place_of_another_is_its_new_name():
    assert renamed_parts(["전동휠체어", "전동스쿠터", "보청기"], ["가군 전동휠체어", "나군 전동휠체어", "의료용 스쿠터", "보청기"]) == {
        "가군 전동휠체어": "전동휠체어", "의료용 스쿠터": "전동스쿠터"}
    assert renamed_parts(["전방지지워커", "후방지지워커"], ["전방보행보조차", "후방보행보조차"]) == {
        "전방보행보조차": "전방지지워커", "후방보행보조차": "후방지지워커"}
    assert renamed_parts(["전동휠체어 및 전동스쿠터용 전지"], ["이동식전동리프트"]) == {}


def test_a_part_whose_heading_the_notice_left_out_is_still_itself():
    body = WORDS + "일반형 휠체어가 필요한 사람"
    parts = parts_without_heading([("후방보행차", "강직이 있는 사람\n" + body, {})], {"수동휠체어": body, "후방보행차": "강직이 있는 사람"})
    assert [(name, text) for name, text, _ in parts] == [("후방보행차", "강직이 있는 사람"), ("수동휠체어", body)]


ADDENDUM = ("부칙 <제2020-1호, 2020. 1. 1.>제1조(시행일) 이 고시는 2020년 1월 1일부터 시행한다. 부칙 <제2023-123호, 2023. 7. 1.>"
            "제1조(시행일) 이 고시는 공포한 날부터 시행한다. 다만, 제7조제2항제5호나목, 별표 5, 별표 6 제4호아목 2), 별지 제2호의7서식 "
            "개정규정은 2024년 1월 1일부터 시행한다.제2조(적용례) 별표 6의 개정규정은 이 고시 시행 이후 발급된 처방전부터 적용한다.")


def test_an_annex_with_its_own_first_day_starts_then_and_a_part_of_one_is_noted():
    own = own_addendum(ADDENDUM, "2023-123")
    assert own.startswith("부칙 <제2023-123호")
    assert later_start(own, "5") == ("20240101", "")
    day, words = later_start(own, "6")
    assert day is None and "2024년 1월 1일부터 시행" in words
    assert later_start(own, "4의2") == (None, "")
    assert annex_articles(own, "6") == ["제2조(적용례) 별표 6의 개정규정은 이 고시 시행 이후 발급된 처방전부터 적용한다."]
    assert annex_number("000402") == "4의2" and annex_number("000500") == "5"


def test_a_history_follows_letters_not_spaces_and_a_later_day_of_the_annex():
    rows, _ = build_rows(HOME_CARE, [
        edition("20200101", "2020-1", (*TARGETS, [("산소치료", WORDS + "가", {})])),
        edition("20210101", "2021-1", (*TARGETS, [("산소 치료", WORDS + " 가", {}), ("기도흡인기", WORDS + "나", {})])),
        edition("20230701", "2023-123", (*TARGETS, [("산소치료", WORDS + "다", {})]), supplement=ADDENDUM)])
    assert [(row["title"], row["valid_from"], row["valid_to"], row["action"]) for row in rows] == [
        ("산소치료 (요양비 지급 대상자)", "20200101", "20240101", "baseline"),
        ("기도흡인기 (요양비 지급 대상자)", "20210101", "20240101", "신설"),
        ("산소치료 (요양비 지급 대상자)", "20240101", None, "변경")]
    assert rows[0]["item_id"] == rows[2]["item_id"] and rows[2]["supersedes"] == rows[0]["revision_id"]


def test_an_edition_whose_list_lacks_the_annex_leaves_its_text_unverified():
    rows, _ = build_rows(HOME_CARE, [
        edition("20190701", "2019-1", (*TARGETS, [("산소치료", WORDS, {})])),
        edition("20200101", "2020-1"),
        edition("20201201", "2020-2", (*TARGETS, [("산소치료", WORDS, {})]))])
    first, second = rows
    assert first["source"]["unverified_from"] == "20200101" and first["valid_to"] == "20201201"
    assert second["item_id"] == first["item_id"] and "unverified_from" not in second["source"]


def test_the_collector_keeps_the_annexes_with_criteria_and_reads_an_edition_once(tmp_path, monkeypatch):
    listed = {"행정규칙일련번호": "2100000000001", "발령번호": "2020-1", "발령일자": "20200101", "시행일자": "20200101", "행정규칙ID": HOME_CARE,
              "행정규칙명": BENEFIT_RULES[HOME_CARE][0]}
    asked, versions = [], [listed]
    annex = lambda key, title, kind="별표": {"별표키": key, "별표제목": title, "별표구분": kind, "별표내용": [["산소치료"]],
                                       "별표서식파일링크": "/LSW/flDownload.do?flSeq=1"}

    def download(folder, ordinal, url, name, **_):
        temporary = folder / "part"
        temporary.write_bytes(b"annex")
        return ({"ordinal": ordinal, "source_url": url, "original_name": name, "stored_name": f"{ordinal:03}.hwp", "format": "hwp",
                 "role": "annex", "size": 5, "sha256": sha256(b"annex").hexdigest(), "status": "complete"}, temporary)

    def detail(url, params):
        asked.append(params["ID"])
        return {"AdmRulService": {"부칙": {"부칙내용": "부칙"}, "별표": {"별표단위": [
            annex("000100", "요양비 지급 대상자(제8조 관련)"), annex("000200", "요양비 청구서 서식", "서식"), annex("000300", "등록 업소의 기준")]}}}

    monkeypatch.setattr(collector, "rule_versions", lambda: versions)
    monkeypatch.setattr(collector, "require_oc", lambda: "fixture")
    monkeypatch.setattr(collector, "api_json", detail)
    monkeypatch.setattr(collector, "validate_detail_version", lambda *_: None)
    monkeypatch.setattr(collector, "attachment_pairs", lambda *_: [("별표.hwp", "https://www.law.go.kr/flDownload.do?flSeq=1", "")])
    monkeypatch.setattr(collector, "download_attachment", download)
    monkeypatch.setattr(collector, "cached_attachments", lambda manifest, _: json.loads(manifest.read_text())["attachments"])
    listing = tmp_path / "list.json"
    assert collector.collect_rules(tmp_path / "raw", listing) == (versions, 1)
    meta = json.loads((collector.rule_folder(listed, tmp_path / "raw") / "meta.json").read_text())
    assert [annex["title"] for annex in meta["annexes"].values()] == ["요양비 지급 대상자(제8조 관련)"]
    assert collector.collect_rules(tmp_path / "raw", listing) == (versions, 0) and len(asked) == 1
    versions.clear()
    with pytest.raises(ValueError, match="빠진 판"):
        collector.collect_rules(tmp_path / "raw", listing)
    assert json.loads(listing.read_text()) == [listed]


def first_article(words):
    return f"부칙 <제2027-1호, 2027. 1. 1.>제1조(시행일) 이 고시는 2027년 1월 1일부터 시행한다. 다만, {words}제2조(적용례) 별표 6은 이후 처방부터 적용한다."


@pytest.mark.parametrize("words, five, six", [
    ("별표 5의 개정규정은 2027년 3월 1일부터 시행하고, 별표 6의 개정규정은 2027년 7월 1일부터 시행한다.", "20270301", "20270701"),
    ("별표 5 및 별표 6의 개정규정은 2027년 3월 1일부터 시행한다.", "20270301", "20270301"),
    ("별표 5 양압기치료 서비스란의 개정규정은 2027년 3월 1일부터 시행한다.", "note", None),
    ("별표 6의 제2호의 개정규정은 2027년 3월 1일부터 시행한다.", None, "note"),
    ("별표 5·6의 개정규정은 2027년 3월 1일부터 시행한다.", "20270301", "20270301"),
    ("별표 5, 6의 개정규정은 2027년 3월 1일부터 시행한다.", "20270301", "20270301"),
    ("별표 5·별표 6의 개정규정은 2027년 3월 1일부터 시행한다.", "20270301", "20270301"),
    ("[별표 5]의 개정규정은 2027년 3월 1일부터 시행한다.", "20270301", None),
    ("별표 5(요양비 지급 대상자)의 개정규정은 2027년 3월 1일부터 시행한다.", "20270301", None),
    ("제7조(요양비의 지급) 및 별표 5의 개정규정은 2027년 3월 1일부터 시행한다.", "20270301", None),
    ("별표 5는 2027년 3월 1일부터 시행하되, 별표 6은 2027년 7월 1일부터 시행한다.", "20270301", "20270701"),
    ("별표 6의 개정규정은 이 고시 시행 이후 발급된 처방전부터 적용한다.", None, None),
    ("제7조의 개정규정은 고시 후 3개월이 경과한 날부터 시행한다.", None, None),
])
def test_each_annex_gets_the_day_of_its_own_clause(words, five, six):
    for number, expected in (("5", five), ("6", six)):
        day, note = later_start(first_article(words), number)
        assert (day, bool(note)) == ((None, True) if expected == "note" else (expected, False))


@pytest.mark.parametrize("words", [
    "별표 5의 개정규정은 고시 후 3개월이 경과한 날부터 시행한다.",
    "별표 5의 개정규정은 따로 고시하는 날에 시행한다.",
    "별표 4부터 별표 6까지의 개정규정은 2027년 3월 1일부터 시행한다.",
])
def test_a_later_day_that_cannot_be_read_stops_the_collection(words):
    with pytest.raises(ValueError, match="시행일을"):
        later_start(first_article(words), "5")


def test_the_addendum_of_a_joint_amendment_and_of_a_notice_with_one_annex_is_read():
    text = ("부칙 <제2014-171호,2014. 9. 30.>제1조(시행일) 이 고시는 2014년 10월 1일부터 시행한다.제2조(적용례) 별표의 개정규정은 이후 결정부터 적용한다."
            "부칙 (『위생용품의 규격 등 고시（26개）』일부개정)<제2014-201호,2014. 11. 19.>이 고시는 2015년 1월 1일부터 시행한다.")
    assert own_addendum(text, "2014-201").startswith("부칙 (『위생용품")
    assert annex_articles(own_addendum(text, "2014-171"), annex_number("000000")) == ["제2조(적용례) 별표의 개정규정은 이후 결정부터 적용한다."]
    with pytest.raises(ValueError, match="부칙을 찾을 수 없습니다"):
        own_addendum(text, "2015-1")


def test_an_annex_missing_from_the_newest_edition_ends_only_when_reviewed(monkeypatch):
    editions = [edition("20190701", "2019-1", (*TARGETS, [("산소치료", WORDS, {})])), edition("20200101", "2020-1")]
    with pytest.raises(ValueError, match="폐지되었는지"):
        build_rows(HOME_CARE, editions)
    monkeypatch.setitem(reader.ENDED_ANNEXES, (HOME_CARE, 0), "2020-1")
    assert build_rows(HOME_CARE, editions)[0][0]["valid_to"] == "20200101"


def test_every_part_of_an_annex_has_a_place_that_proves_its_day():
    for how in ("whole", "headings"):
        for _, _, place in divided(["1. 전동휠체어", "다음 사람"], how):
            assert place and coverage_locator(place)
    for _, _, place in divided([table([(0, 0, 1, "구분"), (0, 1, 1, "대상"), (1, 0, 1, "산소치료"), (1, 1, 1, "다음 사람")])], "rows"):
        assert place and coverage_locator(place)
    assert not coverage_locator({"occurrence": "1"}) and not coverage_locator({"table": 0, "rows": []})


@pytest.mark.parametrize("text", [
    "이 고시는 2027년 1월 1일부터 시행하되, 별표 5의 개정규정은 2027년 3월 1일부터 시행한다.",
    "제1조(시행일) 이 고시는 2027년 1월 1일부터 시행한다. 다만 별표 5의 개정규정은 2027년 3월 1일부터 시행한다.",
    "제1조(시행일) ① 이 고시는 2027년 1월 1일부터 시행한다. ② 제1항에도 불구하고 별표 5의 개정규정은 2027년 3월 1일부터 시행한다.",
    "제1조(시행일) 이 고시는 2027년 1월 1일부터 시행한다.제2조(시행일에 관한 특례) 별표 5의 개정규정은 2027년 3월 1일부터 시행한다.",
])
def test_a_later_day_is_read_wherever_the_addendum_gives_it(text):
    assert later_start("부칙 <제2027-1호, 2027. 1. 1.>" + text, "5") == ("20270301", "")


def test_a_part_with_a_day_of_its_own_is_noted_beside_the_day_of_the_annex():
    day, note = later_start(first_article("별표 5는 2027년 3월 1일부터 시행하고, 별표 5 제2호는 2027년 7월 1일부터 시행한다."), "5")
    assert day == "20270301" and note == "별표 5 제2호는 2027년 7월 1일부터 시행"


def test_who_a_new_rule_applies_to_is_shown_and_paperwork_is_not():
    text = ("부칙 <제2022-1호, 2022. 1. 1.>제1조(시행일) 이 고시는 2022년 1월 1일부터 시행한다. 다만, 별표 6은 이 고시 시행 이후 발급된 처방전부터 적용한다."
            "제2조(경과조치) 시행일 전에 제3조에 따라 사전승인 없이 이식한 경우에는 종전 규정을 따른다.제3조(서식 변경에 따른 경과조치) 종전 서식을 쓸 수 있다.")
    assert [article[:9] for article in annex_articles(text, "1", one_subject=True)] == ["제2조(경과조치)"]
    assert annex_articles(text, "1") == []
    assert [article[:8] for article in annex_articles(text, "6")] == ["제1조(시행일)"]
