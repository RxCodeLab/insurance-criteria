from drug_criteria.parsing.printed_tables import placed_tables, printed_tables


def table(rows, cols, cells, header=1):
    return {"index": 0, "rows": rows, "cols": cols, "cellCount": len(cells), "cells": [
        {"row": r, "col": c, "rowSpan": height, "colSpan": width, "text": text, "isHeader": r < header, **more}
        for r, c, height, width, text, *rest in cells for more in [rest[0] if rest else {}]]}


# The last cell of the second row is empty and the first column is merged, so the text alone does not give the columns.
VISITS = table(3, 3, [(0, 0, 1, 1, "행위명"), (0, 1, 1, 1, "주수"), (0, 2, 1, 1, "횟수"),
                      (1, 0, 2, 1, "제1 삼분기"), (1, 1, 1, 1, "임신 13주 이하"), (1, 2, 1, 1, ""),
                      (2, 1, 1, 1, "임신 11-13주"), (2, 2, 1, 1, "1회")])
TEXT = "[표]\n행위명 | 주수 | 횟수\n제1 삼분기 | 임신 13주 이하\n제1 삼분기 | 임신 11-13주 | 1회"


def test_a_table_is_shown_where_its_whole_text_stands():
    printed = printed_tables([VISITS])
    assert [*printed] == [TEXT]
    body = f"가. 횟수\n{TEXT}\n나. 다음\n{TEXT}"
    placed = placed_tables(body, printed)
    assert [body[t["view"]["start"]:t["view"]["end"]] for t in placed] == [TEXT, TEXT]
    assert [t["index"] for t in placed] == [0, 1] and len(placed[0]["cells"]) == 8 and placed[0]["header_rows"] == [0]


def test_text_that_differs_from_the_table_stays_text():
    printed = printed_tables([VISITS])
    assert placed_tables(TEXT.replace("1회", "2회"), printed) == []
    assert placed_tables(TEXT + " 이상", printed) == []


def test_a_table_inside_a_cell_is_found_and_the_one_around_it_is_not():
    around = table(2, 2, [(0, 0, 1, 1, "항목"), (0, 1, 1, 1, "기준"), (1, 0, 1, 1, "초음파"), (1, 1, 1, 1, "다음", {"nested": [VISITS]})])
    assert [*printed_tables([around])] == [TEXT]


def test_a_box_with_one_cell_is_not_a_table():
    assert printed_tables([table(1, 1, [(0, 0, 1, 1, "※ 정의")], header=0)]) == {}
