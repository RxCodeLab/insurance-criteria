from collections import defaultdict

import pytest

from drug_criteria.contracts.site_series import series_evidence
from drug_criteria.l1.benefit_records import item_id, item_key, make_revision
from drug_criteria.l1.benefit_rulebook import apply_rulebook, claimed_ids
from drug_criteria.l1.mohw_benefit import consolidate
from drug_criteria.parsing import benefit_rulebook as reader

SOURCE = {"publisher": "보건복지부", "notice_no": "2018-135", "issued": "20180629", "attachment_ordinal": 2, "sequence": "1",
          "url": "https://www.law.go.kr/admRulInfoP.do?admRulSeq=1", "attachment_sha256": "0" * 64}
PATH = ["Ⅰ. 행위", "제9장 처치 및 수술료 등"]


def table(index, paragraph, rows):
    cells = [{"row": at, "col": column, "rowSpan": 1, "colSpan": 1, "text": text}
             for at, row in enumerate([("항  목", "제    목", "세 부 인 정 사 항"), *rows]) for column, text in enumerate(row)]
    return {"index": index, "section": 0, "paragraph": paragraph, "rows": len(rows) + 1, "cols": 3, "cells": cells}


@pytest.fixture
def printed(monkeypatch):
    def show(tables, paragraphs, lines=()):
        monkeypatch.setattr(reader, "CHAPTER_TABLES", 1)
        monkeypatch.setattr(reader, "rhwp_paragraphs", lambda path: paragraphs)
        monkeypatch.setattr(reader, "_rhwp_json", lambda path, command: (
            {"tables": tables} if command == "export-tables" else {"structure": {"preamble": list(lines)}}))
        return reader.rulebook("rule.hwp")
    return show


def test_a_criterion_takes_the_notice_and_day_its_cell_cites(printed):
    rows = printed([table(0, 5, [
        ("자275 충수절제술", "충수절제술의 급여기준", "소정점수로 산정함.\n(고시 제2016-204호, ’16.11.1. 시행)"),
        ("", "봉합사의 인정 여부", "별도 산정할 수 없음.\n(고시 제2000-73호)"),
        ("", "수술포의 인정 여부", "소정점수에 포함됨.\n(고시 제2016-224호, '12.12.1. 시행)"),
        ("", "빈 줄", ""), ("", "근거 없는 줄", "산정함.")])],
        {(0, 1): "2000.12.30. 고시 제2000- 73호(2001. 1. 1. 시행)", (0, 3): "Ⅰ. 행   위", (0, 4): "제9장  처치 및 수술료 등"})
    assert [(row["제목"], row["notice"], row["start"], row["text"]) for row in rows] == [
        ("충수절제술의 급여기준", "2016-204", "20161101", "소정점수로 산정함."),
        ("봉합사의 인정 여부", "2000-73", "20010101", "별도 산정할 수 없음."),
        ("수술포의 인정 여부", "2016-224", None, "소정점수에 포함됨.")]
    assert rows[0]["path"] == PATH and rows[0]["locator"]["table"] == 0


def test_a_table_of_the_fields_of_one_criterion_is_not_read_as_criteria(printed):
    fields = [("", f"항목 {n}", "기재함.") for n in range(5)] + [("", "영양 섭취방법", "기재함.\n(고시 제2008-40호, ’08.6.1. 시행)")]
    assert printed([table(0, 5, fields)], {(0, 3): "Ⅰ. 행위"}) == []


def test_a_heading_cut_short_is_completed_from_the_outline(printed):
    whole = "Ⅳ. 요양급여의 기준에 관한 규칙 제10조에 의거 신청된 항목"
    rows = printed([table(0, 5, [("", "수술포의 인정 여부", "포함됨.\n(고시 제2000-73호)")])],
                   {(0, 1): "Ⅰ. 행위", (0, 3): whole[:20] + "..."}, [whole, whole + " 665"])
    assert rows[0]["path"] == [whole]


def row(title, text, notice="2016-204", start="20161101", **more):
    return {"path": PATH, "항목": "", "제목": title, "text": text, "notice": notice, "start": start,
            "locator": {"table": 1, "rows": [1, 2], "cells": [[1, 1]]}, **more}


def applied(rows, *held, events=()):
    histories, aliases, issues = defaultdict(list), {}, []
    for revision in held:
        histories[revision["item_id"]].append(revision)
    apply_rulebook({"effective": "20180701", "source": SOURCE, "rows": rows}, histories, aliases, claimed_ids(events), issues)
    return histories, aliases, [issue["reason"] for issue in issues]


def edition(title, start, text, **source):
    entry = {"path": PATH, "항목": "", "제목": title}
    return make_revision(item_id(item_key(entry)), entry, start, text, "변경", {"notice_no": "2018-1", **source})


def test_a_criterion_only_the_rule_prints_is_added_with_its_own_day():
    histories, aliases, issues = applied([row("충수절제술", "산정함."), row("곧 시행", "산정함.", start="20181001")])
    (history,), = histories.values()
    assert (history["valid_from"], history["valid_to"], history["action"]) == ("20161101", None, "baseline")
    assert history["source"]["enacted_by"] == "2016-204" and not issues
    assert list(aliases.values()) == [history["item_id"]]


def test_the_rule_completes_a_text_we_hold_in_part_and_keeps_its_notice():
    partial = edition("충수절제술", "20161101", "가. <생략>", partial=True, unresolved=["생략"])
    histories, _, issues = applied([row("충수절제술", "가. 산정함.")], partial)
    (completed,), = histories.values()
    assert completed["text"] == "가. 산정함." and completed["source"]["notice_no"] == "2018-1"
    assert not completed["source"].get("partial") and completed["source"]["completed_from"]["notice_no"] == "2018-135"
    assert issues == ["전문으로 기준 본문을 보완함"]


def test_an_amendment_seen_only_in_the_rule_ends_the_edition_before_it():
    histories, _, issues = applied([row("충수절제술", "새로 산정함.", start="20180101")], edition("충수절제술", "20171001", "산정함."))
    (before, after), = histories.values()
    assert (before["valid_to"], after["valid_from"], after["supersedes"]) == ("20180101", "20180101", before["revision_id"])
    assert issues == ["전문에서만 확인한 개정"]


def test_words_that_differ_are_reported_and_neither_side_is_overwritten():
    held = edition("충수절제술", "20161101", "산정하지 아니함.")
    histories, _, issues = applied([row("충수절제술", "산정함.")], held)
    assert list(histories.values()) == [[held]] and issues == ["전문과 기준 본문의 문구가 다름"]
    assert applied([row("충수절제술", "산정하지  아니함")], held)[2] == []


def test_a_held_criterion_the_rule_no_longer_prints_is_reported():
    assert applied([], edition("충수절제술", "20161101", "산정함."))[2] == ["전문에서 찾지 못한 기준"]


def test_a_later_rule_that_retitles_a_criterion_continues_it():
    text = "가. 산정 대상: 충수절제술을 시행한 경우\n나. 횟수: 입원 기간 중 1회"
    held = edition("충수절제술의 산정여부", "20161101", text)
    histories, aliases, issues = applied([row("충수절제술 급여기준", text.replace("1회", "1회."))], held)
    assert list(histories.values()) == [[held]] and not issues
    assert aliases[item_key(row("충수절제술 급여기준", ""))] == held["item_id"]
    # Another criterion of that day with other words, and one the rule still prints itself, are not taken for it.
    assert len(applied([row("충수절제술 급여기준", "전혀 다른 내용")], held)[0]) == 2
    assert len(applied([row("충수절제술 급여기준", text), row("충수절제술의 산정여부", text)], held)[0]) == 2


def test_a_criterion_the_earlier_rule_printed_under_two_titles_is_held_once():
    words = "유방재건은 유방암으로 유방전절제술을 시행한 경우에 요양급여를 인정하며, 그 외 실시한 경우는 비급여대상임."
    printed, twin = edition("자714 유방재건의 급여기준", "20171001", words), edition("유방재건", "20150401", words, baseline_origin="rulebook")
    histories, aliases, _ = applied([row("자714 유방재건의 급여기준", words, start="20171001")], printed, twin)
    assert list(histories) == [printed["item_id"]] and twin["item_id"] not in aliases.values()
    short = [edition("가 검사", "20171001", "포함됨."), edition("나 검사", "20150401", "포함됨.", baseline_origin="rulebook")]
    assert len(applied([row("가 검사", "포함됨.", start="20171001")], *short)[0]) == 2


def test_a_criterion_of_an_earlier_rule_that_the_later_one_leaves_out_is_unconfirmed_from_then():
    held = edition("충수절제술", "20161101", "산정함.", baseline_origin="rulebook")
    applied([], held)
    assert held["source"]["unverified_from"] == "20180701" and held["valid_to"] is None


def test_an_amendment_continues_the_criterion_of_the_rule():
    version = {"행정규칙일련번호": "2", "발령번호": "2019-1", "발령일자": "20181220", "시행일자": "20190101", "행정규칙명": ""}
    rule = {"version": dict(version, 행정규칙일련번호="1", 발령번호="2018-135", 발령일자="20180629", 시행일자="20180701"),
            "entries": [], "unplaced": [], "instructions": [],
            "rulebook": {"source": SOURCE, "rows": [row("충수절제술", "가. 산정함.\n나. 별도 산정함.")]}}
    place = {"table": 0, "rows": [1, 2], "cells": [[1, 0]]}
    old = {"path": PATH, "항목": "", "제목": "충수절제술"}
    change = {**old, "action": "변경", "old_identity": old, "old_text": "가. 산정함.\n나. <생략>", "new_text": "가. 산정하지 아니함.\n나. <현행과 같음>",
              "locator": {"comparison": place, "old": place, "new": place},
              "source": dict(SOURCE, notice_no="2019-1", sequence="2", attachment_ordinal=1, locator=place)}
    revisions = consolidate([rule, {"version": version, "entries": [change], "unplaced": [], "instructions": []}])[0]
    assert [(r["valid_from"], r["valid_to"], r["text"]) for r in revisions] == [
        ("20161101", "20190101", "가. 산정함.\n나. 별도 산정함."), ("20190101", None, "가. 산정하지 아니함.\n나. 별도 산정함.")]
    assert revisions[0]["item_id"] == item_id(item_key(old))


def test_the_page_names_the_notice_that_set_the_text():
    record = {"enacted_by": "2000-73", "notice_number": "2018-135", "effective_date": "20010101"}
    assert series_evidence(record, str) == ["고시 제2000-73호로 정한 내용을 제2018-135호 전문에서 확인"]
