"""Shapes of real comparison tables and annexes that the notice reader once skipped, cut short or left in force."""
from xml.sax.saxutils import escape
from zipfile import ZipFile

import pytest

from drug_criteria.l1.benefit_effective import effective_plan
from drug_criteria.l1.benefit_patch import (
    annex_completes,
    fill_by_clause_number,
    fill_remainder,
    replace_changed_lines,
    replace_shown_part,
)
from drug_criteria.l1.mohw_benefit import consolidate
from drug_criteria.ontology.relations import PUBLISHERS, source_evidence
from drug_criteria.parsing.benefit import (
    annex_entries,
    annex_rows,
    attach_operative_text,
    common_heading,
    instruction_targets,
    parse_comparison,
    withdraws,
)
from drug_criteria.parsing.documents import ExtractionError
from drug_criteria.parsing.sheet_tables import sheet_tables
from drug_criteria.site.source_manifest import typed_locator


HEADER = [(0, "현 행", 1, 3), (3, "개 정", 1, 3)]
LABELS = [(i, label, 1, 1) for i, label in enumerate(["항목", "제목", "세부인정사항"] * 2)]
SECTION = [(0, "Ⅰ. 행위\n제2장 검사료", 1, 6)]
LONG = "진료상 필요하여 의사의 처방에 따라 실시한 경우에 요양급여를 인정하고 그 밖의 경우에는 비급여로 함"
NOTHING = ("", "", "")


def grid(rows, cols=6):
    cells = [{"row": row, "col": column, "text": value, "rowSpan": vertical, "colSpan": horizontal}
             for row, anchors in enumerate(rows) for column, value, vertical, horizontal in anchors]
    return {"index": 0, "rows": len(rows), "cols": cols, "cells": cells}


def pair(old, new, height=1):
    return [(column, value, height, 1) for column, value in enumerate([*old, *new])]


def read(*rows, **options):
    entries, failures, _, _ = parse_comparison(grid([HEADER, LABELS, SECTION, *rows]), **options)
    assert not failures
    return entries


def notice(number, date, entries, *, instructions=()):
    source = {"url": "https://www.law.go.kr/admRulInfoP.do?admRulSeq=1", "notice_no": number, "attachment_ordinal": 1}
    return {"version": {"시행일자": date, "발령일자": date, "발령번호": number, "행정규칙일련번호": number.replace("-", "")},
            "entries": [dict(entry, source=source) for entry in entries], "unplaced": [],
            "instructions": [{"ordinal": number, "text": text} for number, text in enumerate(instructions, 1)]}


def amended(old, new, **change):
    before = {"item": "검사 A", "title": "검사 A의 급여기준", "body": old}
    after = {**before, "body": new, **change}
    return read(pair(before.values(), after.values()))


def in_force(revisions):
    return [row for row in revisions if row["valid_from"] and row["valid_to"] is None and row["status"] == "in_force"]


# --- rows of a comparison table ---

def test_a_new_criterion_marked_with_dashes_or_left_blank_is_read():
    body = ("가10-2 임종실", "가10-2 임종실 입원료의 급여기준", LONG)
    for marker in ("- 신 설 -", "<신설>", "〈신 설〉"):
        entry, = read([(0, marker, 1, 3), *[(3 + n, text, 1, 1) for n, text in enumerate(body)]])
        assert (entry["action"], entry["제목"], entry["new_text"]) == ("신설", body[1], LONG)
    entry, = read(pair(("", "", ""), body))
    assert (entry["action"], entry["old_text"], entry["new_text"]) == ("신설", "", LONG)


def test_a_new_marker_ends_where_the_next_criterion_starts():
    entries = read(
        [(0, "<신설>", 2, 1), (1, "<신설>", 1, 1), (2, "<신설>", 1, 1),
         (3, "검사 A", 1, 1), (4, "검사 A의 급여기준", 1, 1), (5, "가 본문", 1, 1)],
        [(1, "검사 B의 급여기준", 1, 1), (2, "종전 본문", 1, 1),
         (3, "검사 B", 1, 1), (4, "검사 B의 급여기준", 1, 1), (5, "나 본문", 1, 1)])
    assert [(entry["action"], entry["제목"], entry["old_text"], entry["new_text"]) for entry in entries] == [
        ("신설", "검사 A의 급여기준", "", "가 본문"), ("변경", "검사 B의 급여기준", "종전 본문", "나 본문")]


def test_a_body_of_deletion_marks_ends_the_criterion():
    entry, = amended(LONG, "<삭제>\n< 삭 제 >")
    assert (entry["action"], entry["new_text"], entry["old_text"]) == ("삭제", "", LONG)
    kept, = amended(LONG, LONG + "\n나. <삭제>")
    assert kept["action"] == "변경"


def test_a_table_left_with_its_headings_alone_ends_the_criterion():
    old = "[표]\n분류항목 | 세부검사 항목명\n라. 분변잠혈 | (01) 정량 (02) 화학적촉매발색법"
    assert withdraws(old, "[표]\n분류항목 | 세부검사 항목명\n<삭제>")
    assert not withdraws(old, "[표]\n분류항목 | 세부검사 항목명\n라. 분변잠혈 | <삭제>")
    assert not withdraws(old, "[표]\n검사명 | 급여기준\n<삭제>")


def test_a_cell_across_the_middle_line_opens_the_new_side():
    rows = [HEADER, LABELS, SECTION,
            [(0, "검사 A", 1, 1), (1, "검사 A의 급여기준", 1, 1), (2, "종전 본문", 1, 1),
             (3, "검사 A", 1, 1), (4, "검사 A의 급여기준", 1, 1), (5, "개정 본문", 1, 1)]]
    table = grid(rows)
    for cell in table["cells"]:
        if cell["row"] == 0:
            cell.update({"col": 0, "colSpan": 4} if cell["col"] == 0 else {"col": 4, "colSpan": 4})
        elif cell["row"] == 1:
            cell["col"] += cell["col"] >= 3
        elif cell["row"] == 2:
            cell["colSpan"] = 8
        else:
            cell.update({3: {"col": 3, "colSpan": 2}, 4: {"col": 5}, 5: {"col": 6, "colSpan": 2}}.get(cell["col"], {}))
    for cell in table["cells"]:
        if cell["row"] == 1 and cell["col"] == 6:
            cell["colSpan"] = 2
    table["cols"] = 8
    entries = parse_comparison(table)[0]
    assert [(entry["old_text"], entry["항목"], entry["new_text"]) for entry in entries] == [("종전 본문", "검사 A", "개정 본문")]


def test_the_instructions_give_the_heading_a_table_leaves_out():
    instructions = [{"ordinal": 1, "text": "Ⅰ. 행위 제2장 검사료 중 검사 A란을 다음과 같이 한다."}]
    table = grid([HEADER, LABELS, pair(("검사 A", "검사 A의 급여기준", "종전 본문"), ("검사 A", "검사 A의 급여기준", "개정 본문"))])
    assert not parse_comparison(table)[0]
    entry, = parse_comparison(table, heading=common_heading(instructions))[0]
    assert entry["path"] == ["Ⅰ. 행위", "제2장 검사료"]
    assert not common_heading([*instructions, {"ordinal": 2, "text": "Ⅰ. 행위 제5장 주사료 중 검사 B란을 다음과 같이 한다."}])


def merged_table():
    return read(
        [(0, "가7", 1, 1), (1, "신생아실 격리료", 1, 1), (2, "가. 신생아실 " + LONG, 1, 1),
         (3, "가7", 2, 1), (4, "신생아 입원료의 산정기준", 2, 1), (5, "신생아 입원료는 하나로 산정함. " + LONG, 2, 1)],
        [(0, "가9", 1, 1), (1, "신생아중환자실 격리료", 1, 1), (2, "나. 중환자실 " + LONG, 1, 1)])


def test_merged_criteria_name_the_one_that_replaces_them():
    entries = merged_table()
    assert sorted(entry["action"] for entry in entries) == ["변경", "삭제"]
    ended, = (entry for entry in entries if entry["action"] == "삭제")
    kept, = (entry for entry in entries if entry["action"] == "변경")
    assert ended["old_identity"]["제목"] == "신생아중환자실 격리료"
    assert ended["moved_to"] == [kept["locator"]["new"]]

    first = read(pair(("가7", "신생아실 격리료", "x"), ("가7", "신생아실 격리료", "가. 신생아실 " + LONG)),
                 pair(("가9", "신생아중환자실 격리료", "y"), ("가9", "신생아중환자실 격리료", "나. 중환자실 " + LONG)))
    revisions, _ = consolidate([notice("2022-1", "20220101", first), notice("2023-1", "20230101", entries)])
    old = [row for row in revisions if "중환자실" in row["title"]]
    assert [(row["status"], row["valid_from"]) for row in old if row["valid_from"]] == [
        ("in_force", "20220101"), ("deleted", "20230101")]
    current, = in_force(revisions)
    assert current["title"] == "신생아 입원료의 산정기준"
    assert old[-1]["source"]["moved_to"] == [current["item_id"]]


def test_a_divided_criterion_ends_and_names_both_parts():
    entries = read(
        [(0, "자93", 2, 1), (1, "견봉성형술 산정기준", 2, 1), (2, LONG, 2, 1),
         (3, "자93-1", 1, 1), (4, "회전근개수술 산정기준", 1, 1), (5, "가 본문", 1, 1)],
        [(3, "자93-2", 1, 1), (4, "관절와순수술 산정기준", 1, 1), (5, "나 본문", 1, 1)])
    assert sorted(entry["action"] for entry in entries) == ["삭제", "신설", "신설"]
    ended, = (entry for entry in entries if entry["action"] == "삭제")
    assert ended["moved_to"] == [entry["locator"]["new"] for entry in entries if entry["action"] == "신설"]


def test_rows_of_one_title_stay_together_when_the_two_sides_break_at_different_lines():
    # 2018-302: the old side starts its second criterion a line below the new side.
    entries = read(
        [(0, "가25 관리료", 2, 1), (1, "관리료 산정기준", 2, 1), (2, "산정 " + LONG, 1, 1),
         (3, "가25 관리료", 1, 1), (4, "관리료 산정기준", 1, 1), (5, "새 산정 " + LONG, 1, 1)],
        [(2, "인력 " + LONG, 2, 1), (3, "", 2, 1), (4, "관리료 인력기준", 2, 1), (5, "새 인력 " + LONG, 2, 1)],
        [(0, "", 1, 1), (1, "관리료 인력기준", 1, 1)])
    assert [(entry["제목"], entry["action"], entry["old_text"], entry["new_text"]) for entry in entries] == [
        ("관리료 산정기준", "변경", "산정 " + LONG, "새 산정 " + LONG),
        ("관리료 인력기준", "변경", "인력 " + LONG, "새 인력 " + LONG)]


# --- annex text ---

def annex(*rows):
    return grid([[(n, label, 1, 1) for n, label in enumerate(["항목", "제목", "세부인정사항"])],
                 *[[(n, text, 1, 1) for n, text in enumerate(row)] for row in rows]], cols=3)


def test_the_annex_supplies_what_the_table_shortens():
    full = "검사 A는 다음과 같이 인정함.\n- 다 음 -\n가. " + LONG + "\n나. 소아"
    result = parse_comparison(grid([HEADER, LABELS, SECTION, pair(
        ("사람유전자 분자유전자-나580 유전성 유전자검사", "검사 A의 급여기준", full.replace("는 다음", "은 다음")),
        ("사람유전자 분자유전자-나580 유전성 유전자검사", "검사 A<삭제>의 급여기준", "검사 A는 다음과 같이 인정함.\n- 다 음 -\n<현행과 같음>"))]))
    attach_operative_text([result], annex_rows([annex(("사람유전자 분자유전검사-나580 유전성 유전자검사", "검사 A의 급여기준", full))], 1))
    entry, = result[0]
    assert entry["operative_text"] == full and annex_completes(entry, full)
    before, after = consolidate([notice("2023-1", "20230101", [entry])])[0]
    assert (after["text"], after["title"]) == (full, "검사 A의 급여기준")
    assert after["source"]["patch_method"] == "operative_annex"


@pytest.mark.parametrize("printed, side", [("<현행과 같음>", "old"), ("검사 A의 급여기준", "new")])
def test_a_title_is_cited_from_the_column_that_prints_it(printed, side):
    entry, = amended(LONG, LONG + ".\n나. 소아", title=printed)
    entry["source"] = {}
    row = consolidate([notice("2023-1", "20230101", [entry])])[0][-1]
    row["source"].update(locator=entry["locator"], sequence="20231", attachment_sha256="a" * 64, publisher="보건복지부")
    assert row["title"] == "검사 A의 급여기준" and typed_locator(entry["locator"])
    cited = {field: source_evidence(row, "subject", "인용", field=field) for field in ("title", "text")}
    assert [cited[field]["side"] for field in ("title", "text")] == [side, "new"]
    assert cited["title"]["locator"]["cells"] == entry["locator"][side]["cells"]


def test_a_criterion_printed_only_in_the_annex_is_read():
    rows = annex_rows([annex(("누999", "누999 새 검사의 급여기준", LONG))], 1)
    text = "Ⅰ. 행위 제2장 검사료 중 누999 새 검사의 급여기준란을 다음과 같이 신설한다."
    entry, = annex_entries([{"ordinal": 1, "text": text}], [], rows, set())
    assert (entry["action"], entry["new_text"], entry["annex_only"]) == ("신설", LONG, True)
    assert set(entry["locator"]) == {"comparison", "new"} and typed_locator(entry["locator"])
    revision, = consolidate([notice("2023-1", "20230101", [entry])])[0]
    assert (revision["valid_from"], revision["text"]) == ("20230101", LONG)


def workbook(path, rows, merged=()):
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    texts = [text for row in rows for _, text in row]
    order = iter(range(len(texts)))
    cells = "".join("<row>" + "".join(f'<c r="{column}{number}" t="s"><v>{next(order)}</v></c>' for column, _ in row) + "</row>"
                    for number, row in enumerate(rows, 1))
    strings = "".join(f"<si><r><t xml:space='preserve'>{escape(text)}</t></r><rPh sb='0' eb='1'><t>발음</t></rPh></si>" for text in texts)
    with ZipFile(path, "w") as archive:
        archive.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{office}"><sheets>'
                                            '<sheet name="대비표" sheetId="1" r:id="rId1"/></sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels",
                         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        archive.writestr("xl/sharedStrings.xml", f'<sst xmlns="{main}">{strings}</sst>')
        archive.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{main}"><sheetData>{cells}</sheetData><mergeCells>'
                         + "".join(f'<mergeCell ref="{area}"/>' for area in merged) + "</mergeCells></worksheet>")


def test_a_comparison_published_as_a_spreadsheet_is_read(tmp_path):
    path = tmp_path / "대비표.xlsx"
    labels = [(column, label) for column, label in zip("ABCDEF", ["항목", "제목", "세부인정사항"] * 2)]
    workbook(path, [[("A", "현행"), ("D", "변경(안)")], [("A", "Ⅰ. 행위 제9장 처치 및 수술료 등")], labels,
                    list(zip("ABCDEF", ["<신 설>", "<신 설>", "<신 설>", "자350", "체외충격파쇄석술의 급여기준", LONG]))],
             merged=("A1:C1", "D1:F1", "A2:F2"))
    table, = sheet_tables(path)
    assert (table["rows"], table["cols"], table["cells"][0]["colSpan"]) == (4, 6, 3)
    entry, = parse_comparison(table)[0]
    assert (entry["action"], entry["제목"], entry["new_text"]) == ("신설", "체외충격파쇄석술의 급여기준", LONG)
    path.write_bytes(b"PK damaged")
    with pytest.raises(ExtractionError):
        sheet_tables(path)


# --- clauses a notice leaves out ---

HELD = "검사 A는 다음과 같이 인정함.\n- 다 음 -\n가. 첫째 조건\n나. 둘째 조건\n다. 셋째 조건\n라. 넷째 조건"


@pytest.mark.parametrize(("old", "new", "expected"), [
    (HELD.replace("나. 둘째 조건\n다. 셋째 조건", "나. ~ 다. <생략>"),
     HELD.replace("나. 둘째 조건\n다. 셋째 조건", "나. ~ 다. <현행과 같음>").replace("넷째", "바뀐"),
     HELD.replace("넷째", "바뀐")),
    (HELD.replace("가. 첫째 조건", "가. <생략>"),
     HELD.replace("가. 첫째 조건", "가. <현행과 같음>").replace("- 다 음 -", "다 음 -").replace("넷째", "바뀐"),
     HELD.replace("- 다 음 -", "다 음 -").replace("넷째", "바뀐")),
])
def test_left_out_clauses_come_from_the_held_edition(old, new, expected):
    def words(text):
        return "".join(text.split())

    assert words(fill_by_clause_number(old, new, HELD)) == words(expected)
    assert fill_by_clause_number(old.replace("인정함", "인정하지 아니하고 전액 본인이 부담함"), new, HELD) is None
    assert fill_by_clause_number(old, new, HELD.replace("나. 둘째 조건\n", "").replace("가. 첫째 조건\n", "")) is None


def test_the_rest_below_a_line_comes_from_the_held_edition():
    old, new = "검사 A는 다음과 같이 인정함.\n- 다 음 -\n가. 첫째 조건\n<이하 생략>", "검사 A는 다음과 같이 인정함.\n- 다 음 -\n가. 바뀐 조건\n<이하 현행과 같음>"
    assert fill_remainder(old, new, HELD).split("\n")[-4:] == ["가. 바뀐 조건", "나. 둘째 조건", "다. 셋째 조건", "라. 넷째 조건"]
    assert fill_remainder(old.replace("첫째", "없는"), new, HELD) is None


# --- one criterion under two spellings ---

def test_an_amendment_that_respells_the_title_ends_the_old_edition():
    first = amended("종전 " + LONG, LONG)
    entry, = read(pair(("검사 A", "검사A 급여 기준", LONG), ("검사 A", "검사A 급여 기준", LONG + ". 단, 소아는 제외")))
    revisions, _ = consolidate([notice("2022-1", "20220101", first), notice("2023-1", "20230101", [entry])])
    assert len({row["item_id"] for row in revisions}) == 1
    assert [row["text"] for row in in_force(revisions)] == [LONG + ". 단, 소아는 제외"]

    other, = read(pair(("검사 A", "검사A 급여 기준", "전혀 다른 검사의 산정 방법과 횟수를 정한 문장으로 위 내용과 겹치지 않음" * 2),
                       ("검사 A", "검사A 급여 기준", "바뀐 본문")))
    revisions, _ = consolidate([notice("2022-1", "20220101", first), notice("2023-1", "20230101", [other])])
    assert len({row["item_id"] for row in revisions}) == 2


def test_a_notice_of_the_same_day_replaces_the_respelled_one():
    first, second = amended("종전 " + LONG, LONG), read(
        pair(("검사 A", "검사A 급여 기준", LONG), ("검사 A", "검사A 급여 기준", LONG + ". 단, 소아는 제외")))
    revisions, _ = consolidate([notice("2023-1", "20230101", first), notice("2023-2", "20230101", second)])
    assert [row["text"] for row in in_force(revisions)] == [LONG + ". 단, 소아는 제외"]


def test_a_change_that_could_not_be_read_leaves_the_held_text_unconfirmed():
    document = notice("2023-1", "20230101", [], instructions=["Ⅰ. 행위 제2장 검사료 중 검사 A의 급여기준란을 별지와 같이 한다."])
    revisions, issues = consolidate([notice("2022-1", "20220101", amended("종전 " + LONG, LONG)), document])
    held, = in_force(revisions)
    assert held["source"]["unverified_from"] == "20230101" and held["source"]["end_unknown"]
    assert [issue["reason"] for issue in issues if issue.get("notice_no") == "2023-1"] == ["고시가 바꾼 본문을 읽지 못함"]


def test_item_and_title_cells_moved_by_one_column_still_name_their_criterion():
    header = [(0, "현   행", 1, 4), (4, "개   정", 1, 6)]
    labels = [(0, "항목", 1, 1), (1, "제목", 1, 1), (2, "세부인정사항", 1, 2),
              (4, "항목", 1, 2), (6, "제목", 1, 2), (8, "세부인정사항", 1, 2)]
    section = [(0, "Ⅰ. 행위\n제2장 검사료", 1, 4), (4, "Ⅰ. 행위\n제2장 검사료", 1, 6)]

    def rows(title, *clauses):
        size = len(clauses)
        first, *rest = clauses
        return [[(0, "누662", size, 1), (1, title, size, 1), (2, first[0], 1, 3),
                 (5, "누662", size, 2), (7, title, size, 1), (8, first[1], 1, 2)],
                *([(2, old, 1, 3), (8, new, 1, 2)] for old, new in rest)]

    entries, failures, _, _ = parse_comparison(grid([
        header, labels, section,
        *rows("항원검사의 급여기준", ("1. 감염이 의심되는 경우", "1. 감염이 의심되는 경우"), ("2. 확진검사를 실시함", "<삭제>"),
              ("3. 비급여로 함", "2. 비급여로 함")),
        *rows("항원 동시검사의 급여기준", ("1. 의사가 인정한 경우", "1. 의사가 인정한 경우"), ("2. 추가 실시 가능", "<삭제>"))], cols=10))
    assert not failures
    assert [(entry["action"], entry["제목"]) for entry in entries] == [
        ("변경", "항원검사의 급여기준"), ("변경", "항원 동시검사의 급여기준")]
    assert entries[0]["new_text"].splitlines() == ["1. 감염이 의심되는 경우", "<삭제>", "2. 비급여로 함"]


def test_a_part_without_its_own_header_splits_the_title_column_into_item_and_title():
    header = [(0, "현 행", 1, 4), (4, "개 정", 1, 4)]
    labels = [(column, label, 1, 2) for column, label in enumerate(["제  목", "세부인정사항"] * 2)]
    labels = [(column * 2, label, 1, 2) for column, label, _, _ in labels]
    material = [(0, "Ⅲ. 치료재료\n제2장 검사료", 1, 4), (4, "Ⅲ. 치료재료\n제2장 검사료", 1, 4)]
    other = [(0, "Ⅳ. 신의료기술로 신청된 항목", 1, 4), (4, "Ⅳ. 신의료기술로 신청된 항목", 1, 4)]
    entries, failures, _, _ = parse_comparison(grid([
        header, labels, material,
        [(0, "풍선카테터의 급여기준", 1, 2), (2, "1개 인정", 1, 2), (4, "풍선카테터의 급여기준", 1, 2), (6, "2개 인정", 1, 2)],
        other,
        [(0, "나683 눈물분비검사", 1, 1), (1, "<신 설>", 1, 1), (2, "<신 설>", 1, 2),
         (4, "나683 눈물분비검사", 1, 1), (5, "비침습적 눈물띠높이검사", 1, 1), (6, "나683의 소정점수를 산정함.", 1, 2)]], cols=8))
    assert not failures
    assert [(entry["action"], entry["항목"], entry["제목"], entry["new_text"]) for entry in entries] == [
        ("변경", "", "풍선카테터의 급여기준", "2개 인정"),
        ("신설", "나683 눈물분비검사", "비침습적 눈물띠높이검사", "나683의 소정점수를 산정함.")]


def test_an_instruction_may_leave_out_the_bracketed_explanation_of_a_title():
    entries = [{"항목": "", "제목": title, "old_identity": None, "action": "신설"}
               for title in ("동공부등검사-구심성동공장애검사\n(동공이 광원에 반응하는지 확인하는 경우)", "수술 중 이용료의 급여기준")]
    named = "Ⅳ. 제1장 기본진료료 중 상기도 근기능운동란 다음에 동공부등검사-구심성동공장애검사란을 신설한다."
    assert instruction_targets({"text": named}, entries) == [0]
    assert instruction_targets({"text": "Ⅳ. 제1장 기본진료료 중 다른 검사란을 신설한다."}, entries) == []


# --- the day a notice applies from ---

def test_a_supplement_article_sets_the_first_day():
    from drug_criteria.parsing.benefit import effective_rules

    def rules(clauses):
        return effective_rules("고시 일부를 다음과 같이 개정한다.\n검사 A란을 다음과 같이 한다.\n부   칙\n" + clauses)

    def first_day(clauses, title="검사 A의 급여기준", item="검사 A", path=("Ⅰ. 행위", "제2장 검사료")):
        entry = {"path": list(path), "항목": item, "제목": title, "old_identity": None, "action": "변경"}
        found = rules(clauses)
        return effective_plan({"version": {"시행일자": "20251001"}, "effective_rules": found,
                               "explicit_start_dates": sorted({rule["effective"] for rule in found})}, entry)[0]

    issued = "제1조(시행일) 이 고시는 2025년 10월 1일부터 시행한다.\n"
    special = issued + ("제2조(검사료에 관한 특례) 제1조에도 불구하고 Ⅰ. 행위 제2장 검사료 나799 진정내시경 환자관리료 급여기준의 "
                        "개정 규정은 2024년 2월 1일 이후에 실시하는 요양급여부터 적용한다.")
    assert first_day(special, "나799 진정내시경 환자관리료 급여기준") == "20240201"
    assert first_day(special) == "20251001"
    corrected = "제1조(시행일) 이 고시는 발령한 날부터 시행한다.\n제2조(적용례) 이 고시는 2023년 3월 29일 이후 진료분부터 적용한다."
    assert first_day(corrected) == "20230329"
    material = issued + "제2조(적용례) Ⅲ. 치료재료 ‘자동봉합기 분리형몸체 (Idrive Ultra Powered)’의 급여기준은 2024년 6월 1일부터 적용한다."
    assert first_day(material, "자동봉합기 분리형몸체 (Idrive Ultra Powered Handle) 급여기준", "") == "20240601"
    chapter = "제2조(특례) 제1조에도 불구하고 Ⅲ. 치료재료 제 4장의 개정 규정은 2025년 9월 1일 이후에 실시하는 요양급여부터 적용한다."
    assert first_day(chapter, path=("Ⅲ. 치료재료", "제4장 처치 및 수술료 등")) == "20250901"
    assert first_day(chapter) == "20251001"
    later = "이 고시는 2025년 10월 1일부터 시행한다. 다만 가2 입원료 개정규정은 2026년 1월 1일 이후 시행한다."
    assert first_day(later, "질병군의 산정방법", "가2 입원료") == "20260101"
    assert first_day("이 고시는 2025년 10월 1일부터 시행한다. 다만 가2 입원료 개정규정은 ’26년 1월 1일부터 시행한다.",
                     "질병군의 산정방법", "가2 입원료") == "20260101"
    wrapped = issued + "제2조(적용례) 일반사항 중 「국민건강보험법 시행령」 제19조제1항 \n[별표2] 제3호 타목에 따른 본인부담 면제 개정규정은 2025년 9월 1일 진료분부터 적용한다."
    assert first_day(wrapped, "「국민건강보험법 시행령」 제19조제1항 [별표2] 제3호 타목에 따른 본인부담 면제", "일반사항") == "20250901"
    form = issued + "[별지 제1호 서식]\n가2 입원료 개정규정은 2026년 1월 1일부터 시행한다."
    assert first_day(form, "질병군의 산정방법", "가2 입원료") == "20251001", "a form after the last sentence is no addendum"
    part, = rules("제2조(적용례) 요55 안전관리료란 중 「환자안전법」관련 일부 조항 변경은 2020년 7월 30일부터 소급 적용한다.")
    assert (part["effective"], part["partial"]) == ("20200730", "「환자안전법」 관련")
    clause = rules("다만 「중환자실 급여기준의 1. 다. 1) 인력기준」의 개정규정은 2027년 1월 1일부터 시행한다.")
    assert "1. 다. 1) 인력기준" in clause[0]["scope"]


def test_a_correction_notice_with_one_table_per_edition_is_read():
    from drug_criteria.parsing.benefit import side_by_side

    def edition(body):
        return {"rows": 2, "cols": 3, "cells": [
            {"row": 0, "col": n, "rowSpan": 1, "colSpan": 1, "text": label}
            for n, label in enumerate(("항목", "제목", "세부인정사항"))] + [
            {"row": 1, "col": n, "rowSpan": 1, "colSpan": 1, "text": text}
            for n, text in enumerate(("가21-1 치과 안전관찰료", "치과 안전관찰료 산정방법", body))]}

    table = {"index": 0, "rows": 2, "cols": 3, "cells": [
        *[{"row": 0, "col": n, "rowSpan": 1, "colSpan": 1, "text": text}
          for n, text in enumerate(("정정 전(前)", "정정 후(後)", "정정사항"))],
        {"row": 1, "col": 0, "rowSpan": 1, "colSpan": 1, "text": "", "nested": [edition("치과병원 외래")]},
        {"row": 1, "col": 1, "rowSpan": 1, "colSpan": 1, "text": "", "nested": [edition("치과병원 외래, 장애인 구강진료센터")]},
        {"row": 1, "col": 2, "rowSpan": 1, "colSpan": 1, "text": "문구 누락 정정"}]}
    entry, = parse_comparison(side_by_side(table), heading=common_heading(
        [{"ordinal": 1, "text": "Ⅰ. 행위 제1장 기본진료료 중 가21-1 치과 안전관찰료 산정방법란을 다음과 같이 정정한다."}]))[0]
    assert (entry["old_text"], entry["new_text"]) == ("치과병원 외래", "치과병원 외래, 장애인 구강진료센터")
    assert side_by_side(grid([HEADER, LABELS])) is None


def test_a_note_line_and_a_dropped_first_number_are_filled():
    held = "시술료는 혈관별로 산정함.\n가. 혈관의 분류\n다. 두 혈관에 실시한 경우\n 1) 좌측 : 전액\n 2) 우측 : 70%\n  * 주4를 적용하지 않음\n라. 병원별 산정"
    old = held.replace("* 주4를 적용하지 않음", "* <생략>").replace("라. 병원별 산정", "라. <생략>")
    new = old.replace("70%", "80%").replace("생략", "현행과 같음")
    assert fill_by_clause_number(old, new, held).split() == held.replace("70%", "80%").split()
    held = "1. 주사침은 시술당 1개 인정함.\n 가. 절제술\n 나. 지혈\n2. 본인부담률은 시술과 같음"
    old = "주사침은 시술당 1개 인정함.\n 가.~나. <생략>\n <신설>\n2. 본인부담률은 시술과 같음"
    new = "1. 주사침은 시술당 1개 인정함.\n 가.~나. <생략>\n 다. 조영술\n2. 본인부담률은 시술과 같음"
    assert fill_by_clause_number(old, new, held).split() == held.replace("2. 본인", "다. 조영술\n2. 본인").split()


def test_a_comparison_that_prints_one_part_without_a_mark_keeps_the_rest():
    first, second = "가. 진료 대상은 다음에 해당하는 환자로 함", "나. 산정 횟수는 1일 1회로 하고 그 밖의 경우에는 산정하지 아니함"
    changed = first.replace("환자로", "18세 이상 환자로")
    entry, = amended(f"{LONG}\n{first}", f"{LONG}\n{changed}")
    whole, = amended("<신설>\n종전 본문임", f"{LONG}\n{first}\n{second}")
    rows, _ = consolidate([notice("2020-1", "20200201", [whole]), notice("2020-2", "20200301", [entry])])
    assert in_force(rows)[0]["text"] == f"{LONG}\n{changed}\n{second}"
    assert replace_shown_part(LONG, f"{LONG}\n{second}", f"{LONG}\n{second}") is None


def test_an_annex_that_stops_before_a_clause_listed_as_unchanged_is_not_the_whole_text():
    before, after = (f"{LONG}\n가. 상담 대상은 {who} 환자로 함\n나. " for who in ("입원", "외래"))
    entry, = amended(before + "<생략>", after + "<현행과 같음>")
    entry.update(operative_text=after.removesuffix("\n나. "), operative_locator={"table": 0})
    full, = amended("종전 본문임", before + "상담 시간은 60분 이상으로 함")
    rows, _ = consolidate([notice("2020-1", "20200201", [full]), notice("2020-2", "20200301", [entry])])
    assert in_force(rows)[0]["text"] == after + "상담 시간은 60분 이상으로 함"
    entry, = amended(before + "<생략>", after + "<현행과 같음>")
    annex = after.replace("가. ", "가.").replace("나. ", "나.") + "상담 시간은 30분 이상으로 함"
    entry.update(operative_text=annex, operative_locator={"table": 0})
    rows, _ = consolidate([notice("2020-1", "20200201", [full]), notice("2020-2", "20200301", [entry])])
    assert in_force(rows)[0]["text"] == annex


def test_an_annex_title_without_the_item_code_belongs_to_the_same_item():
    entry, = read(pair(("가25 관리료", "관리료 산정기준", "종전 본문임"), ("가25 관리료", "가25 관리료 산정기준", LONG)))
    table = grid([[(0, "항목", 1, 1), (1, "제목", 1, 1), (2, "세부인정사항", 1, 1)],
                  [(0, "가25 관리료", 1, 1), (1, "관리료 산정기준", 1, 1), (2, LONG, 1, 1)]], cols=3)
    attach_operative_text([([entry], [], 1, 1)], annex_rows([table], 1))
    assert entry["operative_text"] == LONG


def test_a_correction_that_repeats_a_deletion_of_the_same_day_changes_nothing():
    gone, = amended(LONG, "<삭제>")
    rows, issues = consolidate([notice("2020-1", "20200201", [gone]), notice("2020-2", "20200201", [dict(gone)])])
    assert [(row["action"], row["valid_from"]) for row in rows] == [("baseline", None), ("삭제", "20200201")]
    assert not issues


def test_clause_numbers_are_read_before_a_bracket_and_after_an_odd_space():
    held = "1.「산정특례 기준」의 대상은 급여로 인정함\n 가. 첫째 대상 환자\n 나. 둘째 대상 환자\n2. 그 밖의 경우는 전액 본인부담"
    old = "1. 「산정특례 기준」의 대상은 급여로 인정함\n \u2007가. ~ 나. (생략)\n2. (생략)"
    new = old.replace("급여로 인정함", "급여로 인정함(잠복결핵 제외)").replace("생략", "현행과 같음")
    assert fill_by_clause_number(old, new, held).split() == (
        held.replace("1.「", "1. 「").replace("급여로 인정함", "급여로 인정함(잠복결핵 제외)").split())


def test_a_clause_may_take_the_text_of_another_current_number():
    held = "다음 중 하나에 해당하는 경우 인정함\n가. 심박기 교환술\n나. 심율동 전환 제세동기 교환술"
    old = "다음 중 하나에 해당하는 경우 인정함\n가. <생략>\n<신설>\n나. <생략>"
    new = "다음 중 하나에 해당하는 경우 인정함\n가. <현행과 같음>\n나. 제세동기 기능향상\n다. <현행 나.와 같음>"
    assert fill_by_clause_number(old, new, held).split() == (
        held.replace("나. 심율동", "나. 제세동기 기능향상\n다. 심율동").split())


def test_a_last_clause_left_out_by_both_columns_stands_for_the_clauses_after_it():
    held = "재료별로 다음의 경우에 인정함\n1. 급여대상\n 가. 담낭\n2. 급여개수\n 가. 스텐트: 1개\n3. 초과 사용은 사례별로 인정함"
    old = "재료별로 다음의 경우에 인정함\n1. 급여대상\n 가. 담낭\n2. <생략>"
    new = "재료별로 다음의 경우에 인정함\n1. 급여대상\n 가. 담낭\n 나. 췌관\n2. <현행과 같음>"
    assert fill_by_clause_number(old, new, held).split() == held.replace("2. 급여", "나. 췌관\n2. 급여").split()
    # A column that goes on after the clause shows the ones it kept.
    assert fill_by_clause_number(old + "\n4. 넷째", new, held) is None


def test_a_clause_number_printed_with_a_space_before_its_dot_can_be_left_out():
    held = "가. 상담 대상은 입원 환자로 함\n나 . 상담 시간은 60분 이상으로 함"
    assert fill_by_clause_number("가. 상담 대상은 입원 환자로 함\n나. <생략>", "가. 상담 대상은 외래 환자로 함\n나. <현행과 같음>",
                                 held) == "가. 상담 대상은 외래 환자로 함\n나. 상담 시간은 60분 이상으로 함"


def test_a_delayed_clause_of_one_criterion_does_not_delay_the_others_of_its_item():
    from drug_criteria.l1.benefit_effective import scope_covers
    item, path = "가9 중환자실 입원료", ["Ⅰ. 행위", "제1장 기본진료료"]
    named, other = ({"항목": item, "제목": title, "path": path, "old_identity": None}
                    for title in ("중환자실 전담의· 전담전문의 급여기준", "신생아 중환자실 전담전문의의 급여기준"))
    clause = "다만, 「가9 중환자실 입원료 중환자실 전담의･전담전문의 급여기준의 1. 다. 1) 인력기준」의 개정규정은"
    assert scope_covers(clause, named, []) == [("1.", "다.", "1)")] and scope_covers(clause, other, []) is None
    assert all(scope_covers("다만 가9 중환자실 입원료 개정규정은", entry, []) == [] for entry in (named, other))
    assert scope_covers("가9 중환자실 입원료, 가15 다학제 통합진료료 항목의 급여기준은", other, []) == []


def test_the_relation_check_reads_a_table_where_the_notice_reader_found_it(tmp_path, monkeypatch):
    from hashlib import sha256
    from drug_criteria.verify import relations
    sheet = tmp_path / "001_대비표.xlsx"
    workbook(sheet, [[("A", "누999 검사의 급여기준"), ("B", LONG)]])
    sources = relations.Sources(tmp_path)
    digest = sha256(sheet.read_bytes()).hexdigest()
    assert [cell["text"] for cell in sources.tables(str(sheet), digest)[0]["cells"]] == ["누999 검사의 급여기준", LONG]

    def edition(body):
        return [{"rows": 1, "cols": 2, "cells": [
            {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "text": "제목"},
            {"row": 0, "col": 1, "rowSpan": 1, "colSpan": 1, "text": body}]}]

    correction = {"index": 0, "rows": 2, "cols": 2, "cells": [
        {"row": 0, "col": 0, "rowSpan": 1, "colSpan": 1, "text": "정정 전"},
        {"row": 0, "col": 1, "rowSpan": 1, "colSpan": 1, "text": "정정 후"},
        {"row": 1, "col": 0, "rowSpan": 1, "colSpan": 1, "text": "", "nested": edition("1회 인정")},
        {"row": 1, "col": 1, "rowSpan": 1, "colSpan": 1, "text": "", "nested": edition("2회 인정")}]}
    monkeypatch.setattr(relations, "checked_hwp_tables", lambda path, expected: [correction])
    table, = sources.tables(str(tmp_path / "정정.hwp"), "0" * 64)
    assert {(cell["row"], cell["col"]): cell["text"] for cell in table["cells"]}[1, 3] == "2회 인정"


def test_marks_and_lists_that_leave_out_part_of_a_criterion_are_recognised():
    from drug_criteria.parsing.benefit import LIST_FROM_MIDDLE, OMISSION, opens_at_later_group
    for text in ("가. <후 략>", "(중략)", "(01)~(09) 현행과 같음\n(10) NAGLU", "나. 정성그룹2 | (01~10) 현행과 같음", "3)~4) 생략"):
        assert OMISSION.search(text), text
    # "좌동" is a printed value: the same fee as the column to its left. "생략" inside a sentence is wording.
    for text in ("피부이식술 | 자17 식피술의 소정점수로 산정 | 좌동", "성별, 요양기관명은 기재 생략 가능함.", "(단, 세부분류 이하 명시는 생략함)"):
        assert not OMISSION.search(text), text
    assert LIST_FROM_MIDDLE.search("다(4). 정밀분광-질량분석 | (B1) Adalimumab")
    assert not LIST_FROM_MIDDLE.search("가. 정밀면역검사 | (01) Free T4")
    listed = "각 분류항목별 세부 검사항목"
    assert opens_at_later_group(listed, "라. 다종그룹4 | (01) 호흡기 병원체")
    assert opens_at_later_group(listed, "분류항목 | 유전자명\n나(1)주. 바이러스항체 | (01) Rubella")
    assert not opens_at_later_group(listed, "가. 정밀면역검사 | (01) AMA")
    assert not opens_at_later_group(listed, "주. 핵의학적 방법 | (01) IgE")
    assert not opens_at_later_group("검사 A의 급여기준", "나. 횟수 | 1회")


def detail(*rows, width=1):
    """A "(별첨) 세부기준" cell with its own 구분 | 세부기준 table, as in 2024-58."""
    texts = [("구분", "세부기준"), *rows]
    return {"text": "(별첨) 세부기준", "nested": [{"index": 0, "rows": len(texts), "cols": 1 + width, "cells": [
        {"row": row, "col": col, "rowSpan": 1, "colSpan": width if col else 1, "text": text}
        for row, pair in enumerate(texts) for col, text in enumerate(pair)]}]}


def test_criteria_printed_inside_an_attachment_cell_are_read_one_by_one():
    fdopa = "F-18 에프도파 양전자방출단층촬영의 급여기준"
    table = grid([HEADER, LABELS, SECTION,
                  [(0, "다339 양전자방출단층촬영(PET)", 1, 1), (1, "각 분류항목별 방사성 동위원소", 1, 1), (2, "(6) <신설>", 1, 1),
                   (3, "다339 양전자방출단층촬영(PET)", 1, 1), (4, "각 분류항목별 방사성 동위원소", 1, 1), (5, "(6) F-18 에프도파", 1, 1)],
                  [(0, "", 1, 3), (3, "", 1, 3)],
                  [(0, "다340 다른 촬영", 1, 1), (1, "다른 촬영의 급여기준", 1, 1), (2, "1회", 1, 1),
                   (3, "다340 다른 촬영", 1, 1), (4, "다른 촬영의 급여기준", 1, 1), (5, "2회", 1, 1)]])
    old, new = (cell for cell in table["cells"] if cell["row"] == 4)
    old.update(detail((fdopa, "가. 뇌종양\n나. <생략>"), ("<신설>", "<신설>"), width=2))
    new.update(detail((fdopa, "가. 뇌종양: 재발이 의심되는 경우\n나. <현행과 같음>"), ("F-18 플루시클로빈 촬영의 급여기준", LONG), width=2))
    entries, issues, rows, parsed = parse_comparison(table)
    assert not issues and rows == parsed == 4
    assert [(entry["제목"], entry["action"]) for entry in entries] == [
        ("각 분류항목별 방사성 동위원소", "변경"), ("다른 촬영의 급여기준", "변경"), (fdopa, "변경"), ("F-18 플루시클로빈 촬영의 급여기준", "신설")]
    changed, added = entries[2:]
    assert changed["path"] == added["path"] == entries[0]["path"] == ["Ⅰ. 행위", "제2장 검사료"]
    assert (changed["old_text"], added["new_text"], added["old_identity"]) == ("가. 뇌종양\n나. <생략>", LONG, None)
    # The place is the cell of the notice's own table, and the row inside it.
    assert changed["locator"]["comparison"] == {"table": 0, "rows": [4, 4], "detail_rows": [2, 2], "cells": [(4, 0), (4, 3)]}
    assert added["locator"]["new"] == {"table": 0, "rows": [4, 4], "detail_rows": [3, 3], "cells": [(4, 3)]}

    # The full text stands in the notice's main part, in a cell of its own or as a table of its own.
    whole = "가. 뇌종양: 재발이 의심되는 경우\n나. 갈색세포종"
    printed = grid([[(0, "", 1, 1)]], cols=1)
    printed["cells"][0].update(detail((fdopa, whole)))
    alone = grid([[(0, "구분", 1, 1), (1, "세부기준", 1, 1)], [(0, "F-18 플루시클로빈 촬영의 급여기준", 1, 1), (1, LONG, 1, 1)]], cols=2)
    annex = annex_rows([printed, alone], 2)
    attach_operative_text([(entries, issues, rows, parsed)], annex)
    assert (changed["operative_text"], added["operative_text"]) == (whole, LONG)
    assert changed["operative_locator"]["cells"] == [(0, 0)] and added["operative_locator"]["cells"] == [(1, 0), (1, 1)]


def test_a_table_that_belongs_to_a_criterion_stays_in_its_text():
    table = grid([HEADER, LABELS, SECTION,
                  [(0, "누001 검사", 1, 1), (1, "검사의 급여기준", 1, 1), (2, "1회", 1, 1),
                   (3, "누001 검사", 1, 1), (4, "검사의 급여기준", 1, 1), (5, "", 1, 1)]])
    table["cells"][-1].update(detail(("성인", "2회"), ("소아", "3회")), text="다음과 같이 함")
    (entry,), issues, _, _ = parse_comparison(table)
    assert not issues and "소아" in entry["new_text"]


# --- shapes found in the notices that only the Ministry's board has ---

def test_a_heading_without_its_dot_or_number_word_is_still_a_heading():
    body = [*pair(("검사 A", "검사 A의 급여기준", "종전"), ("검사 A", "검사 A의 급여기준", "변경"))]
    for printed, path in ((("Ⅲ, 치료재료\n제2장 검사료",), ["Ⅲ. 치료재료", "제2장 검사료"]),
                          (("Ⅲ 치료재료\n2장 검사료",), ["Ⅲ. 치료재료", "제2장 검사료"]),
                          (("Ⅵ. 요양병원 제2부 환자군", "제3부 행위"), ["Ⅵ. 요양병원 제3부 행위"])):
        table = grid([HEADER, LABELS, *([(0, text, 1, 6)] for text in printed), body])
        entry, = parse_comparison(table)[0]
        assert entry["path"] == path


def test_a_heading_printed_on_the_old_side_alone_holds_for_both():
    table = grid([HEADER, LABELS, [(0, "Ⅰ. 행위\n제2장 검사료", 1, 3), (3, "", 1, 3)],
                  pair(("검사 A", "검사 A의 급여기준", "종전"), ("검사 A", "검사 A의 급여기준", "변경"))])
    (entry,), failures, _, _ = parse_comparison(table)
    assert not failures and entry["path"] == entry["old_identity"]["path"] == ["Ⅰ. 행위", "제2장 검사료"]


def test_a_mark_printed_once_per_line_or_over_several_rows_is_one_mark():
    first, second = (("검사 A", "검사 A의 급여기준", LONG), ("검사 B", "검사 B의 급여기준", LONG))
    entry, = read([(0, "<신설>\n<신설>", 1, 3), *[(3 + n, text, 1, 1) for n, text in enumerate(first)]])
    assert entry["action"] == "신설"
    entries = read([(0, "<신설>", 2, 1), (1, "<신설>", 1, 2), *[(3 + n, text, 1, 1) for n, text in enumerate(first)]],
                   [(1, "<신설>", 1, 2), *[(3 + n, text, 1, 1) for n, text in enumerate(second)]])
    assert [(entry["action"], entry["제목"]) for entry in entries] == [("신설", first[1]), ("신설", second[1])]


def test_an_attachment_printed_in_one_cell_gives_its_title_and_text():
    entry, = read([(0, "(별첨 1)", 1, 3), (3, "(별첨 1)", 1, 3)],
                  [(0, "초음파 검사 범위\n가. 상복부", 1, 3), (3, "초음파 검사 범위\n가. 상복부\n나. 하복부", 1, 3)])
    assert (entry["제목"], entry["old_text"], entry["new_text"]) == ("초음파 검사 범위", "가. 상복부", "가. 상복부\n나. 하복부")


def test_a_row_that_only_says_the_rest_is_left_out_is_no_criterion():
    entries = read(pair(("검사 A", "검사 A의 급여기준", "종전"), ("검사 A", "검사 A의 급여기준", "변경")),
                   [(0, "<이하 생략>", 1, 3), (3, "<이하 현행과 같음>", 1, 3)])
    assert [entry["제목"] for entry in entries] == ["검사 A의 급여기준"]


def test_a_header_printed_again_is_no_criterion():
    again = ("항목", "제목", "분류항목")
    entries = read(pair(again, again), pair(("검사 A", "검사 A의 급여기준", "종전"), ("검사 A", "검사 A의 급여기준", "변경")))
    assert [entry["제목"] for entry in entries] == ["검사 A의 급여기준"]
    material = grid([[(0, "현행", 1, 2), (2, "개정", 1, 2)], [(0, "Ⅲ. 치료재료\n1. 일반사항", 1, 2), (2, "Ⅲ. 치료재료\n1. 일반사항", 1, 2)],
                     [(0, "제 목", 1, 1), (1, "내 용", 1, 1), (2, "제 목", 1, 1), (3, "내 용", 1, 1)],
                     [(0, "봉합사 급여기준", 1, 1), (1, "종전", 1, 1), (2, "봉합사 급여기준", 1, 1), (3, "변경", 1, 1)]], cols=4)
    assert [entry["제목"] for entry in parse_comparison(material)[0]] == ["봉합사 급여기준"]


def nested(*rows, height=1, width=3):
    cells = [{"row": row, "col": column, "text": text, "rowSpan": 1, "colSpan": 1} for row, texts in enumerate(rows)
             for column, text in enumerate(texts)]
    return {"text": "", "rowSpan": height, "colSpan": width, "nested": [{"rows": len(rows), "cols": 2, "cells": cells}]}


def test_criteria_set_in_a_plain_table_on_each_side_are_read():
    table = grid([[(0, "현 행", 1, 1), (1, "개 정", 1, 1)], [(0, "Ⅲ. 치료재료\n제4장 처치", 1, 1), (1, "Ⅲ. 치료재료\n제4장 처치", 1, 1)]], cols=2)
    head = ("제목", "세부인정사항")
    table["cells"] += [{"row": 2, "col": side, **nested(head, ("수술기구 급여기준", text), width=1)}
                       for side, text in enumerate(("복강경에 인정함", "복강경·흉강경에 인정함"))]
    table["rows"] = 3
    entry, = parse_comparison(table)[0]
    assert (entry["제목"], entry["old_text"], entry["new_text"]) == ("수술기구 급여기준", "복강경에 인정함", "복강경·흉강경에 인정함")
    assert entry["path"] == ["Ⅲ. 치료재료", "제4장 처치"]


def test_criteria_in_one_tall_new_cell_follow_the_old_rows_beside_it():
    old = [("다335 촬영", "FDG 산정기준", "종전 FDG"), ("다335-2 촬영", "FP-CIT 및 I-123", "종전 뇌")]
    table = grid([HEADER, LABELS, SECTION, pair(old[1], ("다329 촬영", "I-123 급여기준", "새 I-123")),
                  LABELS[:3], *([(n, text, 1, 1) for n, text in enumerate(row)] for row in old)])
    table["cells"].append({"row": 4, "col": 3, **nested(("구분", "세부기준"), ("FDG 급여기준", "새 FDG"), ("FP-CIT 급여기준", "새 뇌"), height=3)})
    entries, failures, _, _ = parse_comparison(table)
    assert not failures
    assert [(e["action"], (e["old_identity"] or {}).get("제목"), e["제목"], e["new_text"]) for e in entries] == [
        ("변경", "FP-CIT 및 I-123", "I-123 급여기준", "새 I-123"), ("변경", "FDG 산정기준", "FDG 급여기준", "새 FDG"),
        ("신설", None, "FP-CIT 급여기준", "새 뇌")]
    assert entries[1]["locator"]["new"] == {"table": 0, "rows": [5, 5], "detail_rows": [1, 1], "cells": [(4, 3)]}


def test_a_range_of_clauses_printed_without_a_dot_is_left_out():
    held = held_since("20240101", "2024-1", "검사 A의 급여기준",
                      "1. 적응증: 척추측만증\n2. 횟수: 1회\n3. 치료재료: 금속봉(MAGEC ROD)은 별도 산정함.")
    change = amended("1~2. <생략>\n3. 치료재료: 금속봉(MAGEC ROD)은 별도 산정함.", "1~2. <현행과 같음>\n3. 치료재료: 금속봉은 별도 산정함.")
    last, = in_force(consolidate([held, notice("2026-1", "20260101", change)])[0])
    assert last["text"].replace("\n ", "\n") == "1. 적응증: 척추측만증\n2. 횟수: 1회\n3. 치료재료: 금속봉은 별도 산정함."


# --- which criterion an amendment belongs to ---

def held_since(date, number, title, text, item="검사 A"):
    entry, = read([(0, "<신설>", 1, 3), *[(3 + n, value, 1, 1) for n, value in enumerate((item, title, text))]])
    return notice(number, date, [entry])


def sourced(document):
    for entry in document["entries"]:
        entry["source"] = dict(entry["source"], publisher="보건복지부", issued="20190101", attachment_sha256="0" * 64)
    for instruction in document["instructions"]:
        instruction["attachment_ordinal"] = 1
    return document


@pytest.mark.parametrize("words", [
    "Ⅰ. 행위 제2장 검사료 중 자100 비중격 교정술란을 삭제한다.", "Ⅰ. 행위 제2장 검사료 중 비중격 교정술 관련 비성형 술의 산정방법란을 삭제한다."])
def test_a_criterion_withdrawn_by_the_instruction_alone_ends(words):
    first = held_since("20180101", "2018-1", "비중격 교정술 관련 비성형술의 산정방법", LONG, item="자100 비중격 교정술")
    other = amended("종전", "변경")
    after = sourced(notice("2019-1", "20190101", other, instructions=["Ⅰ. 행위 제2장 검사료 중 검사 A란을 다음과 같이 한다.", words]))
    rows = [row for row in consolidate([first, after])[0] if row["title"].startswith("비중격")]
    assert [(row["valid_from"], row["valid_to"], row["status"]) for row in rows] == [
        ("20180101", "20190101", "in_force"), ("20190101", None, "deleted")]
    assert rows[1]["source"]["locator"] == {"instruction": 2} and rows[1]["source"]["notice_no"] == "2019-1"


def test_an_instruction_that_also_adds_or_quotes_withdraws_nothing():
    first = held_since("20180101", "2018-1", "비중격 교정술의 산정방법", LONG, item="자100 비중격 교정술")
    for words in ("Ⅰ. 행위 제2장 검사료 중 자99 고정술란을 신설하고 자100 비중격 교정술란을 삭제한다.",
                  "Ⅳ. 신의료기술 제2장 검사료 중 자100 비중격 교정술란을 삭제한다."):
        after = sourced(notice("2019-1", "20190101", amended("종전", "변경"), instructions=[words]))
        assert [row["status"] for row in consolidate([first, after])[0] if row["title"].startswith("비중격")] == ["in_force"]


def test_an_edition_with_the_english_name_added_is_the_same_criterion():
    first = held_since("20180101", "2018-1", "산전 진찰의 해석적 보고 Interpretative Report", "검사료에 포함됨", item="")
    entry, = amended("<생략>", "<현행과 같음>", title="산전 진찰의 해석적 보고")
    entry["old_identity"]["제목"] = "산전 진찰의 해석적 보고"
    last, = in_force(consolidate([first, notice("2020-1", "20200101", [entry])])[0])
    assert (last["valid_from"], last["text"]) == ("20200101", "검사료에 포함됨")


def test_a_change_the_same_notice_prints_twice_is_applied_once():
    body = "가. 대상: 강박장애\n나. 연령: 18세 이상"
    first = held_since("20180101", "2018-1", "신경자극기 설치술의 급여기준", body.replace("18세", "만 18세"))
    whole, = amended("종전", body, title="신경자극기 설치술의 급여기준")
    whole.update(old_text=body.replace("18세", "만 18세"), old_identity=dict(whole["old_identity"], 제목="신경자극기 설치술의 급여기준"))
    again, = amended("가. <생략>\n나. 연령: 만 18세 이상", "가. <현행과 같음>\n나. 연령: 18세 이상", title="신경자극기 설치술의 급여기준정술 급여여부")
    again["old_identity"]["제목"] = "신경자극기 설치술의 급여기준정술 급여여부"
    revisions, issues = consolidate([first, notice("2024-1", "20240101", [whole, again])])
    assert [(row["valid_from"], row["text"]) for row in revisions][-1] == ("20240101", body)
    assert len({row["item_id"] for row in revisions}) == 1 and not issues


@pytest.mark.parametrize("scope, first_days", [
    ("다만, Ⅵ. 요양병원 제3부 요51 요양병원 입원료란과 [별지 제6호 서식]의 개정규정은", ["20270701", "20270701", "20270101"]),
    ("다만, Ⅵ. 요양병원과 별지 제8호 서식의 개정규정은", ["20270701"] * 3),
    ("다만, 제3부 요54 격리실 입원료란 중 나. 1)의 개정규정은", ["20270101"] * 3),
    ("다만, [별지 제1호서식]과 [별지 제1호의2서식]의 개정사항은", ["20270101"] * 3),
])
def test_an_addendum_exception_reaches_the_criteria_it_names(scope, first_days):
    path, instruction = ["Ⅵ. 요양병원 제3부 행위 급여목록"], "Ⅵ. 요양병원 제3부 요51 요양병원 입원료 중 {}란과 {}란을 각각 다음과 같이 한다."
    titles = ["의사인력 차등적용 관련 기준", "필요인력 별도보상제 관련 기준", "요양병원 격리실 입원료 급여기준"]
    entries = [{"항목": item, "제목": title, "path": path, "old_identity": None, "new_text": "가. 대상\n나. 산정\n 1) 횟수"}
               for item, title in zip(("요51\n요양병원 입원료", "", "요54\n격리실 입원료"), titles)]
    document = {"version": {"시행일자": "20270101"}, "entries": entries, "instructions": [{"text": instruction.format(*titles)}],
                "effective_rules": [{"scope": "이 고시는", "effective": "20270101", "default": True},
                                    {"scope": scope, "effective": "20270701", "default": False}]}
    plans = [effective_plan(document, entry) for entry in entries]
    assert [plan[0] for plan in plans] == first_days and not any(plan[2] for plan in plans)
    if "나. 1)" in scope:
        assert [plan[1] and plan[1][0][1] for plan in plans] == [None, None, ("나.", "1)")]
        entries[2]["new_text"] = "나. 산정\n 1) 횟수 (’27.7.1.부터 적용)"
        assert effective_plan(document, entries[2])[1] is None, "the clause prints its own first day"


def test_an_addendum_exception_that_names_nothing_leaves_the_days_open():
    entry = {"항목": "나1 검사", "제목": "나1 검사의 급여기준", "path": ["Ⅰ. 행위"], "old_identity": None, "new_text": LONG}
    document = {"version": {"시행일자": "20270101"}, "entries": [entry], "effective_rules": [
        {"scope": "이 고시는", "effective": "20270101", "default": True},
        {"scope": "다만, 초음파 관련 개정규정은", "effective": "20270701", "default": False}]}
    assert effective_plan(document, entry)[2] == ["20270101", "20270701"]


def dated_by(clauses, *entries, date="20181001"):
    from drug_criteria.parsing.benefit import effective_rules

    rules = effective_rules("고시 일부를 다음과 같이 개정한다.\n검사 A란을 다음과 같이 한다.\n부   칙\n" + clauses)
    document = {"version": {"시행일자": date}, "entries": list(entries), "effective_rules": rules,
                "explicit_start_dates": sorted({rule["effective"] for rule in rules})}
    return [effective_plan(document, entry) for entry in entries]


def named_entry(title, item="", path=("Ⅰ. 행위", "제1장 기본진료료"), text=LONG):
    return {"항목": item, "제목": title, "path": list(path), "old_identity": None, "new_text": text}


def test_an_exception_from_the_day_of_issue_starts_before_the_rest():
    from drug_criteria.l1.benefit_effective import parts_dated
    from drug_criteria.parsing.benefit import effective_rules

    def notice(clauses, *entries):
        rules = effective_rules("고시 일부를 다음과 같이 개정한다.\n검사 A란을 다음과 같이 한다.\n부   칙\n" + clauses)
        rules = [dict(rule, effective="20191227") if rule.get("on_issue") else rule for rule in rules]
        return {"version": {"시행일자": "20200101", "발령일자": "20191227"}, "entries": list(entries), "effective_rules": rules,
                "explicit_start_dates": sorted({rule["effective"] for rule in rules})}

    chapter = named_entry("일반원칙", path=("VIII. 신의료기술 평가 유예 감염병 체외진단검사",))
    other = named_entry("나1 검사의 급여기준")
    clauses = "이 고시는 2020년 1월 1일부터 시행한다. 다만, VIII. 신의료기술 평가 유예 감염병 체외진단검사는 발령한 날부터 시행한다."
    assert effective_plan(notice(clauses, chapter), chapter)[0] == "20191227"
    assert effective_plan(notice(clauses, chapter, other), other)[:3] == ("20200101", None, [])
    assert parts_dated(notice(clauses, chapter), chapter) == []

    clause = named_entry("간호관리료 차등제 적용 기준", "가2\n입원료")
    clauses = "이 고시는 2020년 1월 1일부터 시행한다. 다만, 제1장 기본진료료 가2 입원료 중 마목은 발령일로부터 시행한다."
    assert effective_plan(notice(clauses, clause), clause)[:3] == ("20200101", None, [])
    assert parts_dated(notice(clauses, clause), clause) == [("20191227", ["마."], "20200101")]

    forms = named_entry("응급의료 관리료 산정기준", "응1\n응급의료\n관리료", path=("Ⅰ. 행위", "제19장 응급의료수가"))
    clauses = ("이 고시는 2020년 1월 1일부터 시행한다. 다만, 가29 입원환자 안전 관리료의 산정기준 및 응-1 응급 의료관리료 산정기준의 "
               "별지서식 관련 개정규정은 발령한 날부터 시행한다.")
    assert effective_plan(notice(clauses, forms), forms)[:3] == ("20200101", None, [])
    assert parts_dated(notice(clauses, forms), forms) == [("20191227", ["별지서식"], "20200101")]


def test_an_addendum_article_that_gives_no_day_keeps_its_wording():
    from drug_criteria.parsing.benefit import addendum_articles, effective_rules

    head = "고시 일부를 다음과 같이 개정한다.\n검사 A란을 다음과 같이 한다.\n부   칙\n"
    text = head + ("제1조(시행일) 이 고시는 2018년 1월 1일부터 시행한다.\n"
                   "제2조(횟수 적용례) 보조생식술 급여기준란에도 불구하고 지원받은 \n대상자에게는 다음 각 호에 따라 추가로 제공하며, 본인부담률\n은 종전과 같다.\n"
                   "  1. 신선배아 : 2회\n인 경우 1회\n  2. 동결배아 : 1회\n"
                   "제3조(적용례) 나1 검사란의 개정규정은 2018년 3월 1일부터 적용한다.\n"
                   "제4조(연령 적용례) 제2조에 따른 대상자는 2018년 6월 30일까지 시작하는 경우 급여대상으로 한다.\n\n"
                   "요양급여의 적용기준 및 방법에 관한 세부사항\n현   행\n개   정\n제5조(다른 문서) 표 안의 글\n")
    assert [rule["article"] for rule in addendum_articles(text)] == [
        "제2조(횟수 적용례) 보조생식술 급여기준란에도 불구하고 지원받은 대상자에게는 다음 각 호에 따라 추가로 제공하며, 본인부담률은 종전과 같다.\n"
        "  1. 신선배아 : 2회인 경우 1회\n  2. 동결배아 : 1회",
        "제4조(연령 적용례) 제2조에 따른 대상자는 2018년 6월 30일까지 시작하는 경우 급여대상으로 한다."]
    assert [rule["effective"] for rule in effective_rules(text)] == ["20180101", "20180301"]
    filing = "제2조(적용례) 인력기준 나.5) 개정규정은 1년 유예하며, ’24년 9월 20일까지 별지 서식을 제출하여 ’24년 10월 1일부터 적용한다."
    assert [rule["article"] for rule in addendum_articles(head + f"제1조(시행일) 이 고시는 2023년 7월 1일부터 시행한다.\n{filing}\n - 5 -\n")] == [filing]
    assert addendum_articles(head + "이 고시는 2018년 1월 1일부터 시행한다.") == []


def test_an_addendum_article_stays_with_the_edition_it_speaks_of():
    from drug_criteria.l1.mohw_benefit import attach_articles

    named, other = named_entry("보조생식술 급여기준"), named_entry("나1 검사의 급여기준")
    article = "제2조(횟수 적용례) 보조생식술 급여기준란에도 불구하고 1회 추가 제공한다."
    document = {"version": {"행정규칙일련번호": "7"}, "entries": [named, other], "addendum_articles": [article]}
    histories = {key: [{"source": {"sequence": "6"}}, {"source": {"sequence": "7"}}] for key in "ab"}
    outcomes = {id(named): {"outcome": "applied", "item_id": "a"}, id(other): {"outcome": "applied", "item_id": "b"}}
    attach_articles(histories, [document], outcomes)
    assert [[row["source"].get("addendum") for row in histories[key]] for key in "ab"] == [[None, [article]], [None, None]]
    short = named_entry("코로나바이러스감염증-19[실시간역전사중합효소연쇄반응법]검사의 급여기준")
    screening = named_entry("코로나바이러스감염증-19[핵산증폭법]응급용 선별검사의 급여기준")
    from drug_criteria.l1.benefit_effective import speaks_of
    until = "제2조(유효기간) 코로나바이러스감염증-19 검사의 급여기준은 별도 안내시까지 한시적으로 적용한다."
    assert [speaks_of(until, entry, []) for entry in (short, screening)] == [True, True]
    other_test = named_entry("코로나바이러스감염증-19 치료제의 급여기준")
    assert not speaks_of(until, other_test, [])
    array = named_entry("염색체 마이크로어레이검사의 급여기준", "나600\n염색체검사")
    assert speaks_of("제2조(적용례) 나600 염색체 마이크로어레이검사 세부인정사항 라. 기타 규정에도 불구하고", array, [])
    # A notice of one criterion may call it by another name.
    alone = dict(document, entries=[other])
    attach_articles(histories, [alone], outcomes)
    assert histories["b"][1]["source"]["addendum"] == [article]


def test_an_addendum_sentence_reaches_every_criterion_it_lists():
    heart, teaching = named_entry("심장통합진료료 인정기준"), named_entry("교육ㆍ상담료 급여 기준")
    other = named_entry("협의진찰료의 산정기준")
    listed = ("이 고시는 2018년 10월 1일부터 시행한다. 다만, Ⅰ. 행위 제1장 기본진료료 중 심장통합진료료 인정기준란 및 {}란은 "
              "2018년 9월 28일부터 시행한다.")
    plans = dated_by(listed.format("교육·상담료 급여기준"), heart, teaching, other)
    assert [plan[0] for plan in plans] == ["20180928", "20180928", "20181001"] and not any(plan[2] for plan in plans)
    # One of the two names is nowhere in the notice, so the day may belong to any criterion the sentence does not reach.
    assert dated_by(listed.format("진료의뢰료 급여기준"), heart, teaching, other)[1][2] == ["20180928", "20181001"]
    assert dated_by("이 고시는 2018년 10월 1일부터 시행한다. 다만, 심장통합진료료 인정기준을 제외한 개정규정은 2019년 1월 1일부터 시행한다.",
                    heart, other)[0][2] == ["20181001", "20190101"]


def test_an_addendum_that_lists_its_items_with_their_days_is_read():
    heart = named_entry("심장재활 급여기준", "사45\n심장재활", ("Ⅰ. 행위", "제7장 이학요법료"))
    emergency = named_entry("응급의료기관 평가 결과 적용방법", "", ("Ⅰ. 행위", "제19장 응급의료수가"))
    other = named_entry("캡슐내시경검사의 급여기준", "", ("Ⅰ. 행위", "제2장 검사료"))
    plans = dated_by("이 고시는 2018년 10월 1일부터 시행한다. 다만, 다음 각 호의 개정항목은 각 호에 기재된 날부터 시행한다.\n"
                     "1. Ⅰ. 행위 제2장 검사료 [별표1] 누591 핵산증폭 나. 정성그룹2 : 2018년 11월 1일\n"
                     "2. Ⅰ. 행위 제7장 이학요법료 사45 심장재활 급여기준 : 2018년 9월 28일\n"
                     "3. Ⅰ. 행위 제19장의 개정항목 : 2019년 1월 1일\n", heart, emergency, other)
    assert [plan[0] for plan in plans] == ["20180928", "20190101", "20181001"]
    assert not any(plan[2] for plan in plans), "a row of an annex table is no criterion of the comparison"


def test_a_part_with_a_day_of_its_own_is_said_on_the_editions_of_the_days_between():
    title, body = ("요55\n안전관리료", "요양병원 입원환자 안전관리료의 산정기준"), f"{LONG}\n가. 인력\n 1) 전담자\n나. 횟수"
    first, = read(pair(NOTHING, (*title, body)))
    second, = read(pair((*title, body), (*title, body.replace("횟수", "산정 횟수"))))
    third, = read(pair((*title, body.replace("횟수", "산정 횟수")), (*title, body.replace("횟수", "산정하는 횟수"))))

    def history(rule):
        changed = notice("2021-2", "20210504", [second])
        changed["effective_rules"] = [{"scope": "이 고시는", "effective": "20210504", "default": True},
                                      dict(rule, default=False, applies=True)]
        rows, issues = consolidate([notice("2019-1", "20190101", [first]), changed, notice("2022-3", "20220101", [third])])
        assert not issues and not any(row["source"].get("end_unknown") for row in rows)
        return [(row["valid_from"], row["source"].get("date_note", "")) for row in rows]

    scope = "Ⅰ. 요55 요양병원 입원환자 안전관리료의 산정기준란 중 "
    note = "고시 제2021-2호 중 「환자안전법」 관련 부분은 2020-07-30부터 적용"
    assert history({"scope": scope + "「환자안전법」 관련 일부 조항 변경은", "effective": "20200730", "partial": "「환자안전법」 관련"}) == [
        ("20190101", note), ("20210504", note), ("20220101", "")]
    note = "고시 제2021-2호 중 가.1) 부분은 2022-10-01부터 적용"
    assert history({"scope": scope + "가.1) 개정규정은 1년 유예하며", "effective": "20221001", "postponed": True}) == [
        ("20190101", ""), ("20210504", note), ("20220101", note)]


def test_a_clause_that_starts_later_is_left_out_when_the_text_before_has_it_under_another_number():
    form = "시설ㆍ장비를 갖추지 못한 경우는 입원료를 산정할 수 없으며, 통보서를 매분기말 16일부터 20일까지 제출하여야 하고 미제출기관은 최저등급을 적용함"
    old = f"검사 A는 다음과 같이 함.\n다. 신청방법\n (1) 반올림하여 계산함\n (2) 병상별로 산정함\n (3) {form}."
    new = f"검사 A는 다음과 같이 함.\n다. 신청방법\n 1) 반올림하여 계산함\n 2) 병상별로 산정함\n 3) 재직일수의 합으로 적용함.\n 4) {form}."
    entry, = amended(old, new)
    first, = read(pair(NOTHING, ("검사 A", "검사 A의 급여기준", old)))
    later = notice("2019-2", "20191001", [entry])
    later["effective_rules"] = [{"scope": "이 고시는", "effective": "20191001", "default": True},
                                {"scope": "검사 A의 급여기준 중 다목 3)의 개정사항은", "effective": "20200701", "default": False}]
    history, issues = consolidate([notice("2018-1", "20180101", [first]), later])
    assert [(row["valid_from"], "재직일수" in row["text"], row["text"].count("시설ㆍ장비")) for row in history] == [
        ("20180101", False, 1), ("20191001", False, 1), ("20200701", True, 1)] and not issues
    assert history[-1]["text"].split() == new.split()


def test_two_clauses_of_one_criterion_may_start_on_days_of_their_own():
    old = "검사 A는 다음과 같이 함.\n가. " + LONG + "\n나. 7등급으로 산정함\n다. 한 달마다 산정함"
    new = old.replace("7등급", "4등급").replace("한 달", "15일").replace("비급여로 함", "전액본인부담으로 함")
    entry, = amended(old, new)
    first, = read(pair(NOTHING, ("검사 A", "검사 A의 급여기준", old)))
    later = notice("2023-2", "20230101", [entry])
    later["effective_rules"] = [{"scope": "이 고시는", "effective": "20230101", "default": True},
                                {"scope": "검사 A의 급여기준 중 나목의 개정사항은", "effective": "20230401", "default": False},
                                {"scope": "검사 A의 급여기준 중 다목의 개정사항은", "effective": "20230701", "default": False}]
    history = consolidate([notice("2022-1", "20220101", [first]), later])[0]
    assert [(row["valid_from"], "4등급" in row["text"], "15일" in row["text"], "전액본인부담" in row["text"]) for row in history] == [
        ("20220101", False, False, False), ("20230101", False, False, True), ("20230401", True, False, True),
        ("20230701", True, True, True)]
    assert history[-1]["text"] == new


def test_a_correction_without_a_table_changes_the_phrase_it_names():
    first, = read(pair(NOTHING, ("누758-1\n항ENA 검사", "누758-1\n항ENA 검사의 급여기준", "누758-1 항ENA 검사는 " + LONG)))
    fixed = notice("2023-2", "20230101", [])
    fixed["instructions"] = [{"ordinal": 1, "text": "Ⅰ. 행위 제2장 검사료 중 누758-1 항ENA 검사란 중 “누758-1 항ENA 검사”를 “누786-1 항ENA 검사”로 한다."}]
    fixed["unplaced"] = [{"reason": "", "source": {"notice_no": "2023-2", "attachment_ordinal": 1, "locator": {"instruction": 1}}}]
    row, = consolidate([notice("2023-1", "20230101", [first]), fixed])[0]
    assert (row["title"], row["text"][:15]) == ("누786-1 항ENA 검사의 급여기준", "누786-1 항ENA 검사는")
    assert row["source"]["notice_no"] == "2023-2"


def test_a_correction_may_take_the_former_title_back():
    def table(old_title, new_title, old, new):
        return read(pair(("누300 검사", old_title, old), ("누300 검사", new_title, new)))
    plain, longer = "누300 미량알부민 검사의 급여기준", "누300나 미량알부민-정밀면역검사(정량)의 급여기준"
    first = read(pair(NOTHING, ("누300 검사", plain, LONG)))
    renamed = table(plain, longer, LONG, LONG + ".")
    history = consolidate([notice("2023-1", "20230101", first), notice("2023-2", "20230401", renamed),
                           notice("2023-3", "20230401", table(plain, plain, LONG + ".", LONG + ". 다만, 소아는 제외함"))])[0]
    assert len({row["item_id"] for row in history}) == 1 and [row["title"] for row in in_force(history)] == [plain]


def test_criteria_that_share_their_wording_are_told_apart_by_the_title():
    def material(name, dot="·"):
        return "", f"희소{dot}필수 치료재료({name})의 급여기준", f"풍선팽창형 STENT GRAFT인 {name}은 희소·필수 치료재료로 {LONG}"
    printed = [read(pair(NOTHING, material(name, "ㆍ")))[0] for name in ("BEGRAFT AORTIC", "BEGRAFT PERIPHERAL")]
    change, = read(pair(material("BEGRAFT PERIPHERAL"), material("BEGRAFT")))
    history = consolidate([notice("2023-1", "20230101", printed), notice("2023-2", "20230401", [change])])[0]
    assert sorted(row["title"] for row in in_force(history)) == ["희소·필수 치료재료(BEGRAFT)의 급여기준", "희소ㆍ필수 치료재료(BEGRAFT AORTIC)의 급여기준"]


def test_a_stay_nobody_has_read_marks_the_criteria_of_its_notice():
    first = read(pair(NOTHING, ("검사 A", "검사 A의 급여기준", LONG)))
    documents = [notice("2023-1", "20230101", first)]
    row, = consolidate(documents, waiting=[{"registered": "20230301", "stay_of": ["2023-1"]}])[0]
    assert row["source"]["unverified_from"] == "20230301"
    row, = consolidate(documents, waiting=[{"registered": "20230301", "stay_of": ["2023-9"]}])[0]
    assert "unverified_from" not in row["source"]


def test_the_lines_that_differ_between_the_columns_are_the_only_change():
    head = "교육·상담료는 다음의 요건을 모두 충족한 경우 인정함"
    clause = "   (1) 암환자 : 의료법 제78조에 따른 종양전문간호사 또는 실무경력 3년 이상인 자"
    held = f"{head}\n가. 대상\n  1) 암환자\n나. 교육팀\n  나) 간호사\n{clause}\n   (2) 심장질환 : 실무경력 3년 이상인 자\n다. 총 80분 이상"
    old = f"{head}\n가. <생략>\n나. 교육팀\n  나) 간호사\n{clause}\n   (2) <생략>\n다. <생략>"
    new = old.replace("생략", "현행과 같음").replace("의료법 제78조", "전문간호사 규칙 제2조")
    assert replace_changed_lines(old, new, held) == held.replace("의료법 제78조", "전문간호사 규칙 제2조")
    added = old.replace("생략", "현행과 같음").replace(clause, clause + "\n   (1-1) 신설한 줄")
    assert replace_changed_lines(old, added, held) == held.replace(clause, clause + "\n   (1-1) 신설한 줄")
    assert replace_changed_lines(old.replace("3년", "5년"), new, held) is None, "another edition stands behind the old column"
    assert replace_changed_lines(old, new.replace("다. <현행과 같음>", "다. 총 90분 이상"), held) is None
    assert replace_changed_lines(old, new, held + "\n" + clause) is None, "the line stands in two places"
    longer, shorter = "가. 심정지\n나. 심실빈맥\n다. 다른 방법으로 조절되지 않음", "가. 심정지\n나. 심실빈맥이 발생함"
    assert replace_changed_lines(longer + "\n(이하생략)", shorter + "\n(좌   동)", longer + "\n라. 실신") is None


def test_the_enacted_wording_is_kept_where_the_comparison_shortens_or_annotates_it():
    from drug_criteria.l1.benefit_patch import enacted_text

    def enacted(printed, annex):
        return enacted_text({"new_text": printed, "old_text": "", "operative_text": annex})

    # The word processor makes the numbers of a list, and the annex reader does not see the first of them.
    printed = f"1. {LONG}\n<조기시행 관련 라.에 반영>\n2. 혈중 PSA 수치가 0.2ng/mL 이상인 경우"
    annex = f"{LONG}\n2. 혈중 PSA 수치가 전립선절제술 후 0.2ng/mL 이상인 경우"
    assert enacted(printed, annex) == "1. " + annex
    assert enacted(f"1. {LONG}\n<삭 제>", f"1. {LONG}") == f"1. {LONG}"
    assert enacted(f"1. {LONG}\n2. 횟수", f"{LONG}\n횟수") is None, "only the numbers differ"
    assert enacted(f"1. {LONG}\n2. {LONG[::-1]}", f"1. {LONG}") is None, "the annex stops early"
    assert enacted(f"가. {LONG}\n나. 횟수", f"가. {LONG} 횟수를 초과함") is None, "the annex lacks a main clause"
    # What the comparison leaves out as unchanged stands in the annex. The text we hold tells whether it is all there.
    kept, left_out = "나. 산정기준\n1) 외래에서 30분 이상 관찰한 경우 1일 1회 산정하고 입원료를 산정하는 날에는 따로 산정하지 아니함", "나. (현행과 같음)"
    held = f"가. 등록하지 않은 환자\n{kept}"
    entry = {"new_text": f"가. 등록하지 않은 환자\n{left_out}", "old_text": f"가. 등록한 환자\n{left_out}", "operative_text": f"가. 등록하지 않은 암환자\n{kept}"}
    assert enacted_text(entry, held) == entry["operative_text"]
    assert enacted_text(entry, held + "\n다. 전액 본인부담으로 하되 별표에서 정한 대상자는 요양급여를 적용하고 그 비용은 기관이 부담함") is None, "a clause is lost"
    assert enacted_text(dict(entry, operative_text=held), held) is None, "nothing differs"
    assert enacted_text(entry) is None, "nothing to compare with"
    assert enacted_text(entry, held + "\n다. 야간에는 제외함") is None, "a short clause is lost"
    # The same line stands under two clauses, once with a number and once without. Neither lends its number to the other.
    twice = f"가. 준수사항\n전담인력을 지정함\n나. 신고\n1) 전담인력을 지정함\n{LONG}"
    assert enacted(twice.replace("신고", "신고 (변경)"), twice) == twice
    entry, = amended("종전 본문임", printed)
    row = consolidate([notice("2024-2", "20240101", [dict(entry, operative_text=annex, operative_locator={"table": 0, "rows": [1, 1]})])])[0][-1]
    assert (row["text"], row["source"]["patch_method"]) == ("1. " + annex, "enacted_annex")


def test_the_whole_text_counts_from_the_day_its_last_clause_starts():
    """When the text before a later clause cannot be told, only the days before that clause stay open."""
    from drug_criteria.l1.benefit_effective import apply_deferred

    operation = {"open_from": "20240101", "full_text": "새 본문", "initial_revision_id": None}
    held = {"status": "in_force", "text": "옛 본문", "source": {"unverified_from": "20240101", "end_unknown": True}}
    assert apply_deferred(operation, held) == "새 본문"
    assert apply_deferred(operation, {**held, "text": "새 본문", "source": {}}) == "새 본문"
    assert apply_deferred(operation, {**held, "source": {"unverified_from": "20230101"}}) is None, "open for another reason"


def test_a_table_printed_in_the_instruction_replaces_the_one_we_hold():
    from drug_criteria.parsing.benefit import printed_table

    title, foot = "추나요법 요양급여 대상 질환 및 본인부담률", "* 통계청 고시에 따른 분류기호"
    first = {"path": ["I. 행위", "제14장 한방 시술 및 처치료"], "항목": "", "제목": title, "action": "신설", "old_identity": None, "old_text": "",
             "new_text": f"[표]\n상병기호* | 본인부담률\nM501 | 50%\nM480, S0034 | 80%\n{foot}",
             "locator": {"comparison": {"table": 0, "rows": [1, 1], "cells": [(1, 0)]}, "new": {"table": 0, "rows": [1, 1], "cells": [(1, 0)]}}}
    text = ("고시 일부를 다음과 같이 개정한다.\n\nⅠ. 행위 제13장·제14장 한방 검사·시술 및 처치료의 [별첨3] " + title
            + "을 아래와 같이 한다\n부      칙\n이 고시는 발령한 날부터 시행한다.")
    table = grid([[(0, "상병기호*", 1, 1), (1, "본인부담률", 1, 1)], [(0, "M501", 1, 1), (1, "50%", 1, 1)],
                  [(0, "G905,\nM480, S003", 1, 1), (1, "80%", 1, 1)]], 2)
    table.update(cellCount=len(table["cells"]), cells=[dict(cell, isHeader=False, nested=[]) for cell in table["cells"]])
    entries = printed_table(text, [table])
    rows, issues = consolidate([notice("2019-64", "20190408", [first]), notice("2021-10", "20210114", entries)])
    assert [(row["valid_from"], row["valid_to"], row["path"]) for row in rows] == [
        ("20190408", "20210114", first["path"]), ("20210114", None, first["path"])] and not issues
    assert rows[1]["text"] == f"[표]\n상병기호* | 본인부담률\nM501 | 50%\nG905, M480, S003 | 80%\n{foot}"
    assert printed_table(text.replace("아래와 같이 한다", "삭제한다."), [table]) == [] == printed_table(text, [])


def test_a_correction_that_reaches_no_criterion_is_reported():
    fixed = notice("2023-2", "20230101", [])
    fixed["instructions"] = [{"ordinal": 1, "text": "Ⅰ. 행위 제2장 검사료 중 누758-1 항ENA 검사란 중 “항ENA 검사”를 “항핵항체 검사”로 한다."}]
    fixed["unplaced"] = [{"reason": "", "source": {"notice_no": "2023-2", "attachment_ordinal": 1, "locator": {"instruction": 1}}}]
    assert "정정한 문구가 있는 기준을 찾지 못함" in [issue["reason"] for issue in consolidate([fixed])[1]]


def test_a_new_criterion_that_one_notice_prints_twice_is_held_once():
    def new(title, body):
        return read(pair(NOTHING, ("나598 유전자 패널검사", title, body)))[0]
    level, other = "나598 유전자 패널검사(NGS)-Level I의 급여기준", "나598 유전자 패널검사-Level I의 급여기준"
    assert len(consolidate([notice("2023-1", "20230101", [new(level, LONG), new(other, LONG)])])[0]) == 1
    assert len(consolidate([notice("2023-1", "20230101", [new(level, "포함됨."), new(other, "포함됨.")])])[0]) == 2
