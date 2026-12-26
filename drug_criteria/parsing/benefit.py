import re
from collections import Counter
from datetime import date
from difflib import SequenceMatcher

from drug_criteria.contracts.text_normalization import normalize_punctuation, without_marks
from drug_criteria.parsing.documents import (
    ExtractionError,
    _extract_text_payload,
    _rhwp_json,
    extract_document,
)
from drug_criteria.parsing.sheet_tables import sheet_tables
from drug_criteria.parsing.table_placement import _nested_cell_lines


PARSER_VERSION = "benefit-tables-19"


SHADOW_PARSER_VERSION = "benefit-tables-9-shadow"


FIELDS = {"항목": "item", "제목": "title", "세부인정사항": "body",
          "세부인정기준": "body", "인정기준": "body", "세부기준": "body"}


OLD_HEADER = re.compile(r"현행(?:안|기준|\(안\))?|정정전(?:\(前\))?")


NEW_HEADER = re.compile(r"(?:개정|변경|개선)(?:안|기준|\(안\))?|정정후(?:\(後\))?")


TOP = re.compile(r"^(?:[Ⅰ-Ⅻ]+|[IVX]+)\s*[.．]\s*\S")
# 2019-80 prints "Ⅲ, 치료재료" and 2019-111 "Ⅲ 치료재료".
UNDOTTED_TOP = re.compile(r"^([Ⅰ-Ⅻ]+)(?:\s*,|\s)\s*(?=\S)")
DIVISION = re.compile(r"^제\s*\d+\s*부\s*\S")
# "2장 검사료" is printed for "제2장 검사료".
BARE_CHAPTER = re.compile(r"^(\d+)\s*장(?=\s*\S)")
# The number of an attachment, alone on the line above it.
ATTACHED = re.compile(r"[(\[<]\s*별첨\s*\d*\s*[)\]>](?:\s*세부기준)?")


CHAPTER = re.compile(r"^제\s*\d+(?:[·ㆍ]\d+)?\s*(장|절|관)\s*\S")


ANNEX = re.compile(r"^[\[<]?(?:별표|별지|별첨)\s*(?:제?\s*\d|[\]>])")


NUMBERED = re.compile(r"^\d+\s*[.．]\s*\S")


MARK = re.compile(r"(?:[-<〈《\[(]?(?:신설|삭제)[->〉》\])]?)+")
# The whole body of a criterion that a notice withdraws, in one or more columns.
WITHDRAWN = re.compile(r"(?:[<〈《\[(]\s*삭\s*제\s*[>〉》\])][\s|]*)+")


SAME = r"(?:현\s*행\s*과\s*(?:같\s*음|동\s*일)|현\s*행\s*유\s*지|변\s*[경동]\s*없\s*음|좌\s*동)"


OMISSION = re.compile(rf"[<〈《【〔『\[(]\s*(?:이\s*하\s*)?(?:생\s*략|[중전후]\s*략|{SAME})\s*[>〉》】〕』\])]"
                      rf"|(?m:^[^\S\n]*(?:생\s*략|{SAME})[^\S\n]*$)"
                      rf"|(?m:(?<=\))[^\S\n]*(?:생\s*략|{SAME})[^\S\n]*$)")
# A table column that opens at (04) or (B1) prints only the changed rows of a longer list.
LIST_FROM_MIDDLE = re.compile(r"\|\s*\((?!0*1\))(?:[0-9]+|[A-Za-z]|[A-Z][0-9])\)")


# A list of the tests under an item that opens at a later group, such as 라., leaves out whether the earlier groups have one.
LATER_GROUP = re.compile(r"(?:\[표\]\n)?(?:분류항목\s*\|[^\n]*\n)?\s*[나다라마바사아자차카타파하](?:\(\d+\))?\s*[.주(]")
# 2020-166 and 2020-332 print 감염예방·관리료 in their instructions and misprint it in their comparison tables.
MISPRINTED = {"감염병예방·관리료": "감염예방·관리료"}


SAME_LABEL = re.compile(rf"[<〈《\[(]?\s*{SAME}\s*[>〉》\])]?")


INSTRUCTION = re.compile(r"(?:으로\s*한다|[과와]\s*같이\s*한다|로\s*한다|(?:신설|삭제|변경|개정|정정|대체|수정)\s*한다)\s*\.")


INSTRUCTION_HEADING = re.compile(r"([Ⅰ-ⅫIVX]+\s*[.．]\s*[^\s]+)(?:\s+(제\s*\d+\s*[장부]\s*.*?)(?=\s*(?:중(?:에서)?\s|란|[가-힣]{1,2}-?\d)))?")


AMENDMENT = re.compile(r"(?:일부를\s*)?다음\s*과\s*같이\s*(?:개정|정정|변경)\s*한다\s*\.")


COMPARISON = re.compile(r"신\s*[·․ㆍ]?\s*구\s*조\s*문\s*대\s*비\s*표")


ADDENDUM = re.compile(r"(?m)^\s*부\s*칙\s*$")


# "부터 시행", "이후 시행", "진료분부터 적용" and "이후에 실시하는 요양급여부터 적용" all set a first day. 2024 may be printed ’24.
DAY = r"(?<!\d)(\d{4}|[’‘']\d{2})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일"
EXPLICIT_START = re.compile(
    DAY + r"\s*(?=이\s*후|부\s*터|진\s*료\s*분)(?:이\s*후\s*)?"
    r"(?:에\s*실\s*시\s*하\s*는\s*[가-힣]+(?:\s[가-힣]+)?\s*|진\s*료\s*분\s*)?(?:부\s*터\s*)?(?:소\s*급\s*)?(시\s*행|적\s*용)"
    r"|(?:발\s*령|고\s*시|공\s*포)\s*(?:한\s*날|일)\s*(?:로\s*)?부\s*터\s*시\s*행")
# "다음 각 호의 개정항목은 각 호에 기재된 날부터 시행한다. 1. … : 2018년 9월 28일"
DAYS_BY_ITEM = re.compile(r"각\s*호에\s*기재된\s*날부터\s*(시행|적용)\s*한다\s*\.")
DATED_ITEM = re.compile(r"(?ms)^\s*\d{1,2}\.\s+((?:(?!^\s*\d{1,2}\.\s).)+?)\s*:\s*" + DAY)
ARTICLE = re.compile(r"제\s*\d+\s*조\s*\([^)]*\)")
ARTICLE_HEAD = re.compile(r"(?m)^[ \t]*제\s*(\d+)\s*조\s*\([^)]*\)")
# The title of the annex, or the head of a comparison table without one.
AFTER_ADDENDUM = re.compile(r"(?m)^\W*요양급여의\s*적용\s*기준\s*및\s*방법에\s*관한\s*세부\s*사항\W*(?:\[별지.*)?$|^\s*현\s{2,}행\s*$|^\s*항\s*목(?:\s+제\s*목.*)?$")


SUPPORTED = {"hwp", "hwpx", "pdf", "xlsx"}


RANK = {"hwpx": 0, "hwp": 1, "pdf": 2}


def compact(value):
    return re.sub(r"\s+", "", normalize_punctuation(value))


def mark(value):
    """신설 or 삭제 when the cell holds nothing else, printed once or once per line."""
    value = compact(value)
    words = set(re.findall("신설|삭제", value)) if MARK.fullmatch(value) else ()
    return words.pop() if len(words) == 1 else None


def withdraws(old, new):
    """The new body holds deletion marks alone, or a table keeps its headings with marks under them."""
    heading = re.match(r"\[표\]\n.*\n", new)
    return bool(WITHDRAWN.fullmatch(new[heading.end():] if heading and old.startswith(heading[0]) else new))


def cell_text(cell):
    return normalize_punctuation("\n".join(_nested_cell_lines(cell["text"], cell.get("nested", []))))


def locator(table, cells, start, end):
    if "inside" in table:
        # Rows of a small table inside one cell: the place is that cell, and the row inside it.
        row, columns = table["inside"]
        return {"table": table["index"], "rows": [row, row], "detail_rows": [start, end],
                "cells": sorted({(row, columns[cell["col"] // 2]) for cell in cells})}
    inner = sorted({cell["inner_row"] for cell in cells if "inner_row" in cell})
    return {"table": table["index"], "rows": [start, end], **({"detail_rows": [inner[0], inner[-1]]} if inner else {}),
            "cells": sorted({cell.get("place") or (cell["row"], cell["col"]) for cell in cells})}


def side_by_side(table):
    """A correction notice prints each edition as its own table inside the 정정 전 and 정정 후 cells. Set them side by side."""
    columns = comparison_columns([cell for cell in table["cells"] if cell["row"] == 0])
    if not columns or table["rows"] != 2:
        return None
    editions = [cell.get("nested") or [] for start, _ in columns for cell in table["cells"]
                if cell["row"] == 1 and cell["col"] == start]
    if [len(nested) for nested in editions] != [1, 1]:
        return None
    (old,), (new,) = editions
    width = old["cols"]
    header = [{"row": 0, "col": 0, "rowSpan": 1, "colSpan": width, "text": "정정 전"},
              {"row": 0, "col": width, "rowSpan": 1, "colSpan": new["cols"], "text": "정정 후"}]
    cells = [dict(cell, row=cell["row"] + 1, col=cell["col"] + shift)
             for edition, shift in ((old, 0), (new, width)) for cell in edition["cells"]]
    return {"index": table["index"], "rows": max(old["rows"], new["rows"]) + 1, "cols": width + new["cols"],
            "cells": header + cells}


DETAIL_HEADER, PLAIN_HEADER = ["구분", "세부기준"], ["제목", "세부인정사항"]


def detail_cells(cell, headers=(DETAIL_HEADER,)):
    """The rows of the table that a "(별첨) 세부기준" cell or a cell without text holds. Each row is a criterion of its own."""
    while re.fullmatch(r"(?:\(별첨\)?세부기준\)?)?", compact(cell["text"])) and len(cell.get("nested") or ()) == 1:
        inner = cell["nested"][0]
        if ([compact(c["text"]) for c in inner["cells"] if c["row"] == 0] in headers
                and {(c["col"], c["col"] + c["colSpan"]) for c in inner["cells"]} <= {(0, 1), (1, inner["cols"]), (0, inner["cols"])}):
            return [dict(c, colSpan=min(c["colSpan"], 2 - c["col"])) for c in inner["cells"] if c["row"]]
        if len(inner["cells"]) != 1:
            return None
        cell = inner["cells"][0]
    return None


def detail_table(index, row, sides):
    """Set the rows of such cells under the headers of an ordinary table. Row and column places stay those of the outer cells."""
    names = [("제목", "세부인정사항")] * len(sides)
    header = [{"row": 1, "col": col, "rowSpan": 1, "colSpan": 1, "text": text}
              for col, text in enumerate(text for pair in names for text in pair)]
    if len(sides) == 2:
        header += [{"row": 0, "col": col, "rowSpan": 1, "colSpan": 2, "text": text} for col, text in ((0, "현행"), (2, "개정"))]
    cells = [dict(cell, row=cell["row"] + 1, col=cell["col"] + 2 * side)
             for side, (_, rows) in enumerate(sides) for cell in rows]
    return {"index": index, "rows": max(c["row"] + c["rowSpan"] for c in cells), "cols": 2 * len(sides),
            "cells": header + cells, "inside": (row, [col for col, _ in sides])}


def spread_details(table):
    """Beside a header and the old rows below it, one tall new cell may hold as many criteria as a table of their own.
    Set each of them beside the old row it follows, in order. An old row printed earlier in the table was divided."""
    columns = next((cols for row in range(min(8, table["rows"]))
                    if (cols := comparison_columns([c for c in table["cells"] if c["row"] == row]))), None)
    if not columns:
        return table
    (left, middle), (start, end) = columns
    old = {}
    for cell in sorted(table["cells"], key=lambda c: (c["row"], c["col"])):
        if left <= cell["col"] < middle:
            old.setdefault(cell["row"], []).append(cell)
    names = {row: tuple(compact(c["text"]) for c in cells[:2]) for row, cells in old.items()}
    for cell in table["cells"]:
        rows = range(cell["row"] + 1, cell["row"] + cell["rowSpan"])
        if (cell["col"], cell["colSpan"]) != (start, end - start) or not field_map(old.get(cell["row"], ()), (left, middle)):
            continue
        inner = detail_cells(cell)
        if (not inner or {c["row"] for c in inner} != {row - cell["row"] for row in rows}
                or any(len(old.get(row, ())) < 3 for row in rows)):
            continue
        divided = {row for row in rows if names[row] in {names[above] for above in names if above < cell["row"]}}
        place = {"place": (cell["row"], start)}
        fresh = [dict(cell, rowSpan=1, colSpan=1, text="제목", nested=[], **place),
                 dict(cell, rowSpan=1, col=start + 1, colSpan=end - start - 1, text="세부인정사항", nested=[], **place)]
        fresh += [dict(c, row=cell["row"] + c["row"], col=start + c["col"], inner_row=c["row"],
                       colSpan=1 if c["col"] == 0 else end - start - 1, **place) for c in inner]
        kept = [dict(c, text="<신설>", nested=[]) if c["row"] in divided and left <= c["col"] < middle else c
                for c in table["cells"] if c is not cell]
        return dict(table, cells=kept + fresh)
    return table


def split_details(table, *, count):
    """Take the rows that hold only such cells, one for each side, out of a table: the rest and [(row, its criteria as a table)]."""
    by_row = {}
    for cell in table["cells"]:
        by_row.setdefault(cell["row"], []).append(cell)
    found = []
    # Only a comparison table without criteria rows of its own holds them as a table on each side.
    plain = count == 2 and not any(field_map(cells, (0, table["cols"])) for cells in by_row.values())
    headers = (DETAIL_HEADER, PLAIN_HEADER) if plain else (DETAIL_HEADER,)
    for row, cells in sorted(by_row.items()):
        sides = [(cell["col"], rows) for cell in cells if (rows := detail_cells(cell, headers))]
        if len(sides) == count and all(detail_cells(cell, headers) or cell["col"] > sides[-1][0] for cell in cells):
            found.append((row, detail_table(table["index"], row, sides)))
    rows = {row for row, _ in found}
    return (dict(table, cells=[c for c in table["cells"] if c["row"] not in rows]) if rows else table), found


def comparison_columns(cells):
    current = next((c for c in cells if OLD_HEADER.fullmatch(compact(c["text"]))), None)
    revised = next((c for c in cells if NEW_HEADER.fullmatch(compact(c["text"]))), None)
    if current and revised and current["col"] < revised["col"]:
        return ((current["col"], revised["col"]),
                (revised["col"], revised["col"] + revised["colSpan"]))
    return None


def heading_path(path, value):
    headings = path.copy()
    saw_top = False
    for line in value.splitlines():
        line = line.strip()
        if not line or headings and mark(line):
            continue
        line = BARE_CHAPTER.sub(r"제\1장", UNDOTTED_TOP.sub(r"\1. ", line))
        match = CHAPTER.match(line)
        if DIVISION.match(line) and not saw_top and headings and headings[0][0] == 0:
            # "Ⅵ. 요양병원 제2부 …" printed over two rows reads like the same heading printed in one.
            headings = [(0, re.sub(r"\s+제\s*\d+\s*부\s.*$|\s+일반사항$", "", headings[0][1]) + f" {line}")]
            continue
        if TOP.match(line):
            level = 0
            saw_top = True
        elif match:
            level = {"장": 1, "절": 2, "관": 3}[match[1]]
        elif ANNEX.match(line):
            level = 4
        elif headings and (NUMBERED.match(line) or compact(line) == "일반사항"):
            level = 1
        elif saw_top and headings[-1][0] == 0:
            headings[-1] = (0, f"{headings[-1][1]} {line}")
            continue
        else:
            return None
        headings = [(depth, heading) for depth, heading in headings if depth < level]
        headings.append((level, line))
    return headings if headings else None


def field_map(cells, bounds):
    lo, hi = bounds
    fields = {FIELDS[v]: c["col"] for c in cells if lo <= c["col"] < hi
              and (v := compact(c["text"])) in FIELDS}
    return fields if {"title", "body"} <= fields.keys() else None


def material_fields(path, cells, bounds):
    lo, hi = bounds
    if (path and compact(path[0][1]).startswith(("Ⅲ.치료재료", "III.치료재료"))
            and len(cells) == 2 and cells[0]["col"] == lo
            and cells[0]["col"] + cells[0]["colSpan"] == cells[1]["col"]
            and cells[1]["col"] + cells[1]["colSpan"] == hi):
        return {"title": lo, "body": cells[1]["col"]}
    return None


def clause_prefix(value):
    match = re.match(r"^\s*(?:(\d+)([.)])|([가-하])([.)]))\s+", value)
    if not match:
        return None
    number, numeric_style, letter, letter_style = match.groups()
    return ("number" if number else "letter", numeric_style or letter_style,
            int(number) if number else "가나다라마바사아자차카타파하".find(letter))


def shadow_continuation(active, row, values, covered, by_row, bounds, fields):
    if not active or not fields or active["end"] != row or active["bounds"] != bounds:
        return False
    lo, hi = bounds
    body_column = active["body_column"]
    if fields["body"] != body_column or any(
            c["col"] < body_column or c["col"] + c["colSpan"] > hi
            or ANNEX.match(c["text"].strip()) or mark(c["text"])
            or heading_path([], c["text"]) or c.get("nested") for c in values):
        return False
    layout = tuple((c["col"], c["colSpan"]) for c in covered if body_column <= c["col"] < hi)
    if layout != active["body_layout"] or len(values) != 1:
        return False
    following = [c for c in by_row.get(row + 1, ()) if body_column <= c["col"] < hi]
    if following and tuple(sorted((c["col"], c["colSpan"]) for c in following)) != layout:
        return False
    owner = active["item_cell"]
    if owner and owner["text"].strip() and any(c is owner for c in covered):
        return True
    if not active["body"]:
        return False
    previous = clause_prefix(active["body"][-1].splitlines()[-1])
    current = clause_prefix(values[0]["text"])
    return bool(previous and current and previous[:2] == current[:2]
                and previous[2] >= 0 and current[2] == previous[2] + 1)


def shifted_fields(row, covered, by_row, bounds, fields, path):
    if not fields or not path or "item" not in fields or len(covered) != 3:
        return None
    lo, hi = bounds
    item, title, body = covered
    if not (item["col"] in (lo, lo + 1) and title["col"] == fields["title"] + 1
            and body["col"] == fields["body"] and body["col"] + body["colSpan"] == hi
            and item["col"] + item["colSpan"] == title["col"]
            and title["col"] + title["colSpan"] == body["col"]
            and item["row"] == title["row"] == row and item["rowSpan"] == title["rowSpan"]
            and title["rowSpan"] > 1 and item["text"].strip() and title["text"].strip()
            and body["text"].strip() and not any(c.get("nested") for c in (item, title))
            and not any(pattern.search(title["text"]) for pattern in (OMISSION, ANNEX))
            and not mark(title["text"])):
        return None
    opposite = [c for c in sorted(by_row[row], key=lambda c: c["col"]) if c["col"] < lo]
    if len(opposite) < 3:
        return None
    peer_item, peer_title, peer_body = opposite[-3:]
    if not (peer_item["row"] == peer_title["row"] == row
            and compact(peer_item["text"]) == compact(item["text"])
            and compact(peer_title["text"]) == compact(title["text"])
            and peer_item["rowSpan"] == peer_title["rowSpan"] == title["rowSpan"]
            and peer_body["col"] + peer_body["colSpan"] == item["col"]):
        return None
    last = row + title["rowSpan"] - 1
    for adjacent in (row + 1, last):
        if not any(c["col"] == body["col"] and c["colSpan"] == body["colSpan"]
                   for c in by_row.get(adjacent, ())):
            return None
    return {"item": item["col"], "title": title["col"], "body": body["col"]}


def opposite_opens(by_row, row, bounds, fields):
    """The other side of the row starts a criterion: its item or title cell is filled there."""
    lo, hi = bounds
    other = sorted((c for c in by_row[row] if not lo <= c["col"] < hi), key=lambda c: c["col"])
    return any(c["row"] == row and c["text"].strip() for c in other[:len(fields) - 1])


def close_marker(records, row):
    """A <신설> whose item cell spans several rows covers only the rows before the next criterion."""
    if records and "marker" in records[-1]:
        records[-1]["end"] = min(records[-1]["end"], row)


def side_rows(table, bounds, whole_rows, sections=(), *, heading=(), extend_body=False, shadow=False):
    lo, hi = bounds
    by_row = {}
    for cell in table["cells"]:
        for row in range(cell["row"], cell["row"] + cell["rowSpan"]):
            by_row.setdefault(row, []).append(cell)
    path, fields = list(heading), None
    records, unresolved, payload_rows = [], [], set()
    active = attached = None
    section_bounds = dict(sections)
    for row in range(table["rows"]):
        if row in section_bounds:
            lo, hi = section_bounds[row]
            if shadow:
                active = None
        covered = sorted((c for c in by_row.get(row, []) if lo <= c["col"] < hi),
                         key=lambda c: c["col"])
        anchors = [c for c in covered if c["row"] == row]
        values = [c for c in anchors if c["text"].strip() or c.get("nested")]
        if row in whole_rows and (heading := heading_path(path, whole_rows[row])):
            path = heading
            active = None
            continue
        if any(c["col"] == lo and c["colSpan"] >= hi - lo
               and (OLD_HEADER.fullmatch(compact(c["text"])) or NEW_HEADER.fullmatch(compact(c["text"])))
               for c in values):
            active = None
            continue
        new_fields = field_map(anchors, (lo, hi))
        if new_fields or fields and "제목" in {compact(c["text"]) for c in anchors if c["col"] in (fields.get("item"), fields["title"])}:
            # A header may be printed again for one row, with other names for the columns of the text.
            fields = new_fields or fields
            active = None
            continue
        if not values:
            if shadow and active and row >= active["end"]:
                active = None
            # The new side may leave a line of the same criterion blank while the old side goes on.
            elif (extend_body and not shadow and fields and active and active["end"] == row and anchors
                  and not opposite_opens(by_row, row, (lo, hi), fields)):
                active["end"] = row + 1
            continue
        if len(values) == 1 and values[0]["col"] == lo and values[0]["colSpan"] >= hi - lo:
            heading = heading_path(path, values[0]["text"])
            if heading is not None and not mark(values[0]["text"]):
                path = heading
                active = None
                continue
            if ATTACHED.fullmatch(values[0]["text"].strip()):
                active, attached = None, row
                continue
            if OMISSION.fullmatch(values[0]["text"].strip()):
                active = None
                continue
            lines = values[0]["text"].strip().splitlines()
            if attached == row - 1 and len(lines) > 1 and not mark(values[0]["text"]):
                # An attachment printed in one cell: its title, then its text.
                payload_rows.add(row)
                close_marker(records, row)
                records.append({"row": row, "end": row + values[0]["rowSpan"], "title": lines[0].strip(), "item": "",
                                "path": [text for _, text in path], "cells": values,
                                "body": [cell_text(values[0]).split("\n", 1)[1].strip()]})
                active = None
                continue
        material = material_fields(path, covered, (lo, hi))
        if material and compact(covered[0]["text"]) == "제목":
            active = None
            continue
        payload_rows.add(row)

        item_column = lo if fields and "item" in fields and not material else None
        item = next((c for c in covered if c["col"] == item_column), None)
        if item and len(covered) >= 3 and covered[0] is item:
            row_fields = {"item": lo, "title": covered[1]["col"], "body": covered[2]["col"]}
        elif (fields and "item" not in fields and len(covered) == 3 and covered[0]["col"] == lo
              and covered[1]["col"] < fields["body"] == covered[2]["col"] and covered[0]["row"] == covered[1]["row"] == row):
            # The last part has no header of its own and splits the title column into item and title.
            row_fields = {"item": lo, "title": covered[1]["col"], "body": covered[2]["col"]}
        elif fields and "item" not in fields and len(covered) >= 2:
            row_fields = {"title": covered[0]["col"], "body": covered[1]["col"]}
        else:
            row_fields = fields
        row_fields = material or row_fields
        # A lone <신설> or <삭제> beside blank item and title cells adds or drops one clause of the criterion above.
        blank = next((c for c in anchors if row_fields and c["col"] == row_fields["title"]), None)
        clause_marker = (extend_body and not shadow and fields and active and active["end"] == row and blank
                         and all(c["col"] >= row_fields["body"] for c in values)
                         and not opposite_opens(by_row, row, (lo, hi), fields))
        identity_markers = [c for c in values if not row_fields or c["col"] != row_fields.get("item")
                            or (c["colSpan"] > 1 and mark(c["text"]))]
        markers = [mark(c["text"]) for c in identity_markers]
        if (markers and all(markers) and records and records[-1].get("marker") == markers[0] and len(set(markers)) == 1
                and row < records[-1]["end"] and active is None):
            records[-1]["cells"] = records[-1]["cells"] + values
            continue
        if (not clause_marker and (active is None or row >= active["end"]) and markers
                and (row_fields is None or any(c["col"] <= row_fields["title"] for c in identity_markers)
                     or not any(c["col"] == row_fields["title"] for c in values))
                and all(markers) and len(set(markers)) == 1):
            close_marker(records, row)
            records.append({"marker": markers[0], "row": row,
                            "end": max(c["row"] + c["rowSpan"] for c in values), "cells": values})
            active = None
            continue
        if row_fields is None:

            edges = [c["col"] for c in covered] + [hi]
            row_fields = ({"item": lo, "title": lo + 1, "body": lo + 2} if hi - lo == 3
                          else {"title": lo, "body": lo + 1} if hi - lo == 2
                          else {"item": lo, "title": edges[1], "body": edges[2]}
                          if len(covered) == 3 and edges[1:] == [c["col"] + c["colSpan"] for c in covered] else None)
        # Some tables move the item and title edges by one column partway down.
        shifted = None
        if active and active.get("shifted_title") in covered and row < active["end"]:
            row_fields = active["row_fields"]
        elif shifted := shifted_fields(row, covered, by_row, (lo, hi), fields, path):
            row_fields = shifted
        title = next((c for c in covered if row_fields and c["col"] == row_fields["title"]), None)
        continuation = (
            extend_body and not shadow and row_fields and fields and active and active["end"] >= row
            and all(c["col"] >= row_fields["body"] and c["col"] + c["colSpan"] <= hi for c in values)
            and (title is None or not title["text"].strip())
        )
        if shadow and (not title or not title["text"].strip()):
            continuation = shadow_continuation(active, row, values, covered, by_row, (lo, hi), fields)
            if continuation:
                row_fields = active["row_fields"]
        if continuation:
            active["end"] = max(active["end"], row + 1)
        elif not title or not title["text"].strip() or mark(title["text"]):
            unresolved.append((row, values, "제목 열 또는 셀을 판별할 수 없음"))
            active = None
            continue
        elif title["row"] == row:
            item = next((c for c in covered if c["col"] == row_fields.get("item")), None)
            active = {"row": row, "end": row + title["rowSpan"], "title": title["text"].strip(),
                      "item": item["text"].strip() if item else "", "path": [text for _, text in path],
                      "cells": [c for c in [item, title] if c], "body": []}
            if shadow or shifted:
                active.update(row_fields=row_fields, shifted_title=title)
            if shadow:
                active.update(bounds=(lo, hi), item_cell=item, body_column=row_fields["body"],
                              body_layout=tuple((c["col"], c["colSpan"]) for c in covered
                                                if row_fields["body"] <= c["col"] < hi))
            close_marker(records, row)
            records.append(active)
        if not active or row >= active["end"]:
            unresolved.append((row, values, "병합된 기준 본문을 제목에 연결할 수 없음"))
            continue
        body = [c for c in covered if row_fields["body"] <= c["col"] < hi]
        known = {(c["row"], c["col"]) for c in active["cells"]}
        body = [c for c in body if (c["row"], c["col"]) not in known]
        if active["body"] and any(c["row"] == active["end"] and c["col"] == row_fields["title"] and c["text"].strip()
                                  for c in by_row.get(active["end"], ())):
            # A later text that runs on beside the next title is the next criterion's.
            body = [c for c in body if c["row"] + c["rowSpan"] <= active["end"]]
        active["cells"].extend(body)
        pieces = [cell_text(c).strip() for c in body]
        if any(pieces):
            active["body"].append(" | ".join(pieces).rstrip(" |"))
    return records, unresolved, payload_rows


def parse_comparison(table, *, heading=(), shadow=False):
    if shadow:
        return comparison_with_layout(table, heading=heading, extend_body=True, shadow=True)
    table, details = split_details(spread_details(table), count=2)
    result = comparison_without_details(table, heading=heading)
    if result is None or not details:
        return result
    entries, issues, rows, parsed = result
    for row, detail in details:
        path = list(heading)
        for above in range(row):
            cells = sorted((c for c in table["cells"] if c["row"] == above), key=lambda c: c["col"])
            # A chapter heading fills the row, or opens both sides with the same words.
            printed = [c for c in cells if heading_path([], c["text"])]
            if printed and printed[0] is cells[0] and len({compact(c["text"]) for c in printed}) == 1 and len(printed) == min(2, len(cells)):
                path = heading_path(path, printed[0]["text"])
        found, unread, _, _ = comparison_with_layout(detail, heading=path, extend_body=False)
        entries, issues = entries + found, issues + unread
        rows, parsed = rows + detail["rows"] - 2, parsed + len(found)
    return entries, issues, rows, parsed


def comparison_without_details(table, *, heading=()):
    baseline = comparison_with_layout(table, heading=heading, extend_body=False)
    if baseline is None or not any(issue["reason"] == "제목 열 또는 셀을 판별할 수 없음" for issue in baseline[1]):
        return baseline
    extended = comparison_with_layout(table, heading=heading, extend_body=True)

    def identities(entries):
        return {(entry["action"], entry["제목"], entry["항목"], tuple(entry["path"]),
                 entry["locator"]["old"]["rows"][0], entry["locator"]["new"]["rows"][0]) for entry in entries}

    return extended if identities(baseline[0]) <= identities(extended[0]) else baseline


def moved_rows(old, new, pairs):
    """Read rows that merge several criteria into one, or divide one into several.

    The criterion with the same title continues; without one, a merged row continues its first criterion
    and a divided criterion ends. Returns the continued pairs, {ended: [its new rows]} and {added: its old row}."""
    beside_old, beside_new = {}, {}
    for left, right in pairs:
        if "marker" not in old[left] and "marker" not in new[right]:
            beside_old.setdefault(left, []).append(right)
            beside_new.setdefault(right, []).append(left)

    def same(left, right):
        return instruction_title(old[left]["title"]) == instruction_title(new[right]["title"])

    continued, moved, split_off = [], {}, {}
    for right, lefts in beside_new.items():
        if len(lefts) > 1 and all(len(beside_old[left]) == 1 for left in lefts):
            first = next((left for left in lefts if same(left, right)), lefts[0])
            continued.append((first, right))
            moved.update({left: [right] for left in lefts if left != first})
    for left, rights in beside_old.items():
        if len(rights) > 1 and all(len(beside_new[right]) == 1 for right in rights):
            first = next((right for right in rights if same(left, right)), None)
            if first is None:
                moved[left] = rights
            else:
                continued.append((left, first))
            split_off.update({right: left for right in rights if right != first})
    return continued, moved, split_off


def comparison_with_layout(table, *, extend_body, heading=(), shadow=False):
    by_row = {}
    for cell in table["cells"]:
        by_row.setdefault(cell["row"], []).append(cell)
    columns = next((cols for row in sorted(by_row)[:8]
                    if (cols := comparison_columns(by_row[row]))), None)
    if not columns:
        return None
    shared = {r: c[0]["text"] for r, c in by_row.items()
              if len(c) == 1 and c[0]["colSpan"] == table["cols"]}
    left, right = columns
    opening = min(row for row, cells in by_row.items() if comparison_columns(cells))
    for row, cells in by_row.items():
        # A heading printed once, above the columns of a spreadsheet or on the old side alone, holds for both sides.
        written = [c for c in cells if c["text"].strip()]
        if (len(written) == 1 and written[0]["col"] == left[0]
                and (row < opening or written[0]["colSpan"] >= left[1] - left[0] and written[0]["rowSpan"] == 1
                     and heading_path([(0, "")], written[0]["text"]) and not mark(written[0]["text"])
                     and not ANNEX.match(written[0]["text"].strip()))):
            shared.setdefault(row, written[0]["text"])
    remarks = [c["col"] for row in sorted(by_row)[:8] for c in by_row[row]
               if right[0] < c["col"] < right[1] and compact(c["text"]) == "비고"]
    if remarks:
        right = right[0], min(remarks)
    dividers = []
    for row, cells in sorted(by_row.items()):
        headings = sorted((c for c in cells if heading_path([], c["text"])), key=lambda c: c["col"])
        if (len(headings) == 2 and headings[0]["col"] == left[0]
                and headings[0]["colSpan"] == headings[1]["col"] - left[0]
                and compact(headings[0]["text"]) == compact(headings[1]["text"])):
            dividers.append((row, headings[1]["col"]))
    # In a row whose old side is already complete, a cell across the middle line opens the new side.
    split = left[1]
    sections = dict(dividers)
    for row, cells in sorted(by_row.items()):
        split = sections.get(row, split)
        across = [c for c in cells if left[0] < c["col"] < split < c["col"] + c["colSpan"]]
        if (len(across) == 1 and row not in sections and sum(c["col"] < across[0]["col"] for c in cells) >= 3
                and sum(split <= c["col"] < right[1] for c in cells) < 3):
            dividers += [(row, across[0]["col"]), (row + 1, sections.get(row + 1, split))]
    dividers = sorted(dict(dividers).items())
    old, failures_left, rows_left = side_rows(
        table, left, shared, [(row, (left[0], col)) for row, col in dividers],
        heading=heading, extend_body=extend_body, shadow=shadow)
    new, failures_right, rows_right = side_rows(
        table, right, shared, [(row, (col, right[1])) for row, col in dividers],
        heading=heading, extend_body=extend_body, shadow=shadow)
    issues = [{"reason": reason, "locator": locator(table, cells, row, row),
               "side": side}
              for side, failures in (("현행", failures_left), ("개정", failures_right))
              for row, cells, reason in failures]
    entries = []
    # A new criterion may face cells left blank where other rows print <신설>.
    faced = {row for record in old for row in range(record["row"], record["end"])} | {row for row, _, _ in failures_left}
    for revised in new:
        rows = range(revised["row"], revised["end"])
        blank = [cell for row in rows for cell in by_row.get(row, ()) if left[0] <= cell["col"] < left[1]]
        if "marker" not in revised and blank and not rows_left & set(rows) and not faced & set(rows):
            old.append({"marker": "신설", "row": revised["row"], "end": revised["end"], "cells": blank})
    pairs = [(left, right) for left, current in enumerate(old) for right, revised in enumerate(new)
             if current["row"] < revised["end"] and revised["row"] < current["end"]]
    # The two sides of a table may break their merged rows at different lines. Rows of different titles that only
    # touch there do not belong together when each stands beside a row of its own title.
    titled = [(left, right) for left, right in pairs
              if not {"marker"} & (old[left].keys() | new[right].keys())
              and instruction_title(old[left]["title"]) == instruction_title(new[right]["title"])]
    pairs = [(left, right) for left, right in pairs if (left, right) in titled
             or left not in {own for own, _ in titled} or right not in {own for _, own in titled}]
    left_counts = Counter(left for left, _ in pairs)
    right_counts = Counter(right for _, right in pairs)
    accepted = [(left, right) for left, right in pairs
                if (left_counts[left] == 1 or old[left].get("marker") == "신설")
                and (right_counts[right] == 1 or new[right].get("marker") == "삭제")]
    continued, moved, split_off = moved_rows(old, new, pairs)
    accepted += continued
    accepted_left = {left for left, _ in accepted} | set(moved)
    accepted_right = {right for _, right in accepted} | set(split_off)
    for left, current in enumerate(old):
        if left not in accepted_left:
            issues.append({"reason": "현행 행에 대응하는 개정 행이 없거나 여러 개임",
                           "locator": locator(table, current["cells"], current["row"], current["end"] - 1)})
    steps = ([(old[left], new[right], None) for left, right in accepted]
             + [(old[left], dict(new[rights[0]], marker="삭제"), rights) for left, rights in moved.items()]
             + [(dict(old[left], marker="신설"), new[right], None) for right, left in split_off.items()])
    for current, revised, destinations in steps:
        action = ("신설" if current.get("marker") == "신설" else
                  "삭제" if revised.get("marker") == "삭제" else "변경")
        previous = None if "marker" in current else current
        updated = None if "marker" in revised else revised
        if previous and updated and withdraws("\n".join(previous["body"]), "\n".join(updated["body"])):
            action, updated = "삭제", None
        target = (updated or previous or {}).copy()
        if previous and updated:
            for field in ("item", "title"):
                if SAME_LABEL.fullmatch(updated[field]):
                    target[field] = previous[field]
        cells = current["cells"] + revised["cells"]
        start, end = max(current["row"], revised["row"]), min(current["end"], revised["end"]) - 1
        span = locator(table, cells, start, end)
        if (not target or not target["path"]
                or (action != "신설" and not previous) or (action != "삭제" and not updated)
                or (previous and not previous["body"]) or (updated and not updated["body"])):
            issues.append({"reason": "경로·동작·본문을 확정할 수 없음", "locator": span})
            continue
        if any(OMISSION.search(record[field]) or SAME_LABEL.fullmatch(record[field])
               for record in (target, previous) if record for field in ("item", "title")):
            issues.append({"reason": "항목 또는 제목이 생략되어 식별할 수 없음", "locator": span})
            continue
        spans = ((current["row"], current["end"], failures_left),
                 (revised["row"], revised["end"], failures_right)) if shadow else (
                     (start, end + 1, failures_left + failures_right),)
        if any(first <= row < last for first, last, failures in spans for row, _, _ in failures):
            issues.append({"reason": "같은 행 범위에 판별하지 못한 셀이 있음", "locator": span})
            continue
        entries.append({
            "path": target["path"], "항목": normalize_punctuation(target["item"]),
            "제목": normalize_punctuation(target["title"]), "action": action,
            "old_text": "\n".join(previous["body"]) if previous else "",
            "new_text": "\n".join(updated["body"]) if updated else "",
            "old_identity": ({"path": previous["path"], "항목": normalize_punctuation(previous["item"]),
                              "제목": normalize_punctuation(previous["title"])} if previous else None),
            "locator": {"comparison": span,
                        "old": locator(table, current["cells"], current["row"], current["end"] - 1),
                        "new": locator(table, revised["cells"], revised["row"], revised["end"] - 1),
                        # "<현행과 같음>" in the title cell: the title itself is printed on the old side only.
                        **({"title_side": "old"} if previous and updated and SAME_LABEL.fullmatch(updated["title"]) else {})},
            **({"moved_to": [locator(table, new[right]["cells"], new[right]["row"], new[right]["end"] - 1)
                             for right in destinations]} if destinations else {}),
        })
    for index, revised in enumerate(new):
        if index not in accepted_right:
            issues.append({"reason": "개정 행에 대응하는 현행 행이 없거나 여러 개임",
                           "locator": locator(table, revised["cells"], revised["row"], revised["end"] - 1)})
    parsed_rows = {row for entry in entries
                   for row in range(entry["locator"]["comparison"]["rows"][0],
                                    entry["locator"]["comparison"]["rows"][1] + 1)}
    data_rows = rows_left | rows_right
    return entries, issues, len(data_rows), len(data_rows & parsed_rows)


def instructions_from(text):
    start = AMENDMENT.search(text)
    if not start:
        return []
    text = text[start.end():]
    cutoff = COMPARISON.search(text)
    text = text[:cutoff.start()] if cutoff else text
    cutoff = ADDENDUM.search(text)
    text = text[:cutoff.start()] if cutoff else text
    return [{"ordinal": n, "text": text[begin:match.end()].strip()}
            for n, (begin, match) in enumerate(_instruction_spans(text), 1)]


def instruction_title(value):
    # ㆍ is a letter to Unicode, but notices write it for the middle dot.
    return re.sub(r"[^\w]|[_ㆍᆞ]", "", compact(without_marks(value))).casefold()


def instruction_targets(instruction, entries):
    text = compact(instruction["text"])
    normalized = instruction_title(text)
    matches = [index for index, entry in enumerate(entries)
               if any(title in text or (len(key) >= 8 and key in normalized)
                      for identity in (entry, entry["old_identity"]) if identity
                      if (title := compact(identity["제목"]))
                      and (key := instruction_title(title)))]
    if matches:
        return matches
    action = next((value for value in ("신설", "삭제", "변경") if text.endswith(value + "한다.")), None)
    subject = instruction_title(text.rsplit("다음에", 1)[-1] if action == "신설" else text)
    matches = [
        index for index, entry in enumerate(entries)
        if (action is None and entry["action"] == "변경" or entry["action"] == action)
        and any(re.match(r"[가-힣]{1,2}\d", item) and len(item) >= 7 and item in subject
                for identity in (entry, entry["old_identity"]) if identity
                if (item := instruction_title(identity["항목"])))
    ]
    if len(matches) != 1:
        # The instruction may name a criterion without the explanation its title carries in brackets on the next line.
        matches = [index for index, entry in enumerate(entries)
                   if len(key := instruction_title(entry["제목"].split("\n(")[0])) >= 8 and key in normalized]
    return matches if len(matches) == 1 else []


def _instruction_spans(text):
    begin = 0
    for match in INSTRUCTION.finditer(text):
        yield begin, match
        begin = match.end()


def printed_day(groups):
    year, month, day = groups[:3]
    try:
        return date(int(year if year.isdigit() else f"20{year[1:]}"), int(month), int(day)).strftime("%Y%m%d")
    except ValueError:
        return None


def part_of(scope):
    """A sentence may date some words of a criterion, not the whole, or keep a clause it prints from applying yet."""
    if re.search(r"별지\s*서식\s*관련", scope):
        return {"partial": "별지서식"}
    if words := re.search(r"(「[^」]+」\s*관련)\s*일부|([“\"‘][^“”\"‘’]+[”\"’])\s*부\s*분\s*$|란의\s*(\[별표\s*\d+\])", scope):
        return {"partial": " ".join(next(filter(None, words.groups())).replace("\n", "").replace("」", "」 ").split())}
    return {"postponed": True} if re.search(r"유예\s*하", scope) else {}


def addendum_clauses(text):
    start = AMENDMENT.search(text)
    if not start or not (addendum := ADDENDUM.search(text, start.end())):
        return ""
    clauses = text[addendum.end():]
    end = COMPARISON.search(clauses)
    clauses = clauses[:end.start()] if end else clauses
    # A form or an annex follows the last sentence. "제1항\n[별표2] 제3호" is still inside one.
    if form := next((match for match in re.finditer(r"(?m)^\s*\[(?:별지|별표|별첨)", clauses)
                     if re.search(r"(?:\.|일)\s*(?:-\s*\d+\s*-\s*)?$", clauses[:match.start()])), None):
        clauses = clauses[:form.start()]
    return clauses


def addendum_articles(text):
    """The articles of an addendum that say whom, how often or until when a text covers, in the notice's own words.
    An article that only gives a first day is a rule of effective_rules. One that also asks for a filing stays whole."""
    clauses, heads = addendum_clauses(text), []
    if after := AFTER_ADDENDUM.search(clauses):
        clauses = clauses[:after.start()]
    for match in ARTICLE_HEAD.finditer(clauses):
        if int(match[1]) == len(heads) + 1:
            heads.append(match)
    articles = [clauses[head.start():after.start() if after else None] for head, after in zip(heads, [*heads[1:], None])]
    # The text wraps inside words. A line that broke at a space still ends with it.
    joined = [re.sub(r"\n(?!\s*(?:\d+\.|[①-⑳]|[가-하]\.)\s)", "", article).strip() for article in articles[1:]]
    return [{"article": re.sub(r"\s*-\s*\d+\s*-$", "", article)} for article in joined
            if not (start := EXPLICIT_START.search(article)) or "제출하여" in article[:start.end()]]


def effective_rules(text):
    clauses, rules = addendum_clauses(text), []
    if by_item := DAYS_BY_ITEM.search(clauses):
        rules += [{"effective": day, "scope": match[1].strip(), "default": False,
                   **({"applies": True} if by_item[1] == "적용" else {}), **part_of(match[1])}
                  for match in DATED_ITEM.finditer(clauses, by_item.end()) if (day := printed_day(match.groups()[1:]))]
        clauses = clauses[:by_item.end()]
    begin = 0
    for match in EXPLICIT_START.finditer(clauses):
        scope = re.split(r"한\s*다\s*\.\s", ARTICLE.sub("한다. ", clauses[begin:match.start()]))[-1]
        scope = re.sub(r"^\s*제\s*1\s*조\s*에도\s*불구하고", "", scope).strip(" .\n")
        begin = match.end()
        closing = re.match(r"\s*한다\s*\.", clauses[begin:])
        if closing:
            begin += closing.end()
        default = bool(re.fullmatch(r"이\s*고시는", scope))
        if not match[1]:
            # "다만, …은 발령한 날부터 시행한다" prints no day: the caller knows when the notice was issued.
            if not default:
                rules.append({"effective": None, "on_issue": True, "scope": scope, "default": False, **part_of(scope)})
            continue
        if not (effective := printed_day(match.groups())):
            continue
        rules.append({"effective": effective, "scope": scope, "default": default,
                      **({"applies": True} if match[4].startswith("적") else {}), **part_of(scope)})
    return rules




def annex_rows(tables, first_comparison):
    """The criteria a notice prints in full before its comparison table, by title. That print is the enacted wording."""
    annex = {}
    printed = []
    for table in tables[:first_comparison]:
        whole = detail_cells({"text": "", "nested": [table]})
        rest, details = split_details(table, count=1)
        printed += [rest, *(detail for _, detail in details)]
        if whole:
            headed = [dict(c, text=text) for c, text in zip(table["cells"], ("제목", "세부인정사항"))]
            printed.append(dict(table, cells=headed + table["cells"][2:]))
    for table in printed:
        header = [c for c in table["cells"] if c["row"] == ("inside" in table)]
        if not field_map(header, (0, table["cols"])):
            continue
        records, unresolved, _ = side_rows(table, (0, table["cols"]), {}, extend_body=True)
        loose = {row for row, _, _ in unresolved}
        for row in records:
            if row.get("title") and row["body"] and row["end"] not in loose:
                annex.setdefault(instruction_title(row["title"]), []).append((table, row))
    return annex


def opens_at_later_group(title, text):
    return "각분류항목별" in compact(title) and bool(LATER_GROUP.match(text))


def whole_annex(table, row):
    body = "\n".join(row["body"])
    if not OMISSION.search(body) and not LIST_FROM_MIDDLE.search(body):
        return {"operative_text": body,
                "operative_locator": locator(table, row["cells"], row["row"], row["end"] - 1)}


def attach_operative_text(comparisons, annex):
    """Give each entry the annex row that has its title and item. A title may differ by a few letters, as in 제19조제1항 and 제19조1항."""
    titled = {instruction_title(entry["제목"]) for entries, _, _, _ in comparisons for entry in entries}
    for entries, _, _, _ in comparisons:
        for entry in entries:
            if entry["action"] == "삭제":
                continue
            item = instruction_title(entry["항목"])
            title = instruction_title(entry["제목"])
            if title not in annex and title.startswith(code := re.match(r"(?:[가-힣]{1,2}\d+)?", item)[0]):
                title = title[len(code):]
            if title not in annex:
                near = [other for other in annex if other not in titled and len(other) >= 12
                        and SequenceMatcher(None, title, other, autojunk=False).ratio() >= 0.95]
                title = near[0] if len(near) == 1 else title
            printed = annex.get(title, ())
            candidates = [(table, row) for table, row in printed
                          if not item or not row["item"] or instruction_title(row["item"]) == item]
            if not candidates and len(printed) == 1:
                # The one row of that title may misspell its item, as in 분자유전자 for 분자유전검사.
                candidates = [place for place in printed if SequenceMatcher(
                    None, item, instruction_title(place[1]["item"]), autojunk=False).ratio() >= 0.9]
            if len(candidates) != 1:
                continue
            entry.update(whole_annex(*candidates[0]) or {})
            titled.add(title)
    return titled


def annex_entries(instructions, comparisons, annex, titled):
    """Read a criterion from the annex when an instruction names it and the comparison table gave nothing for it."""
    entries = [entry for result in comparisons for entry in result[0]]
    known = titled | {instruction_title(entry["old_identity"]["제목"]) for entry in entries if entry["old_identity"]}
    found = []
    for instruction in instructions:
        if instruction_targets(instruction, entries):
            continue
        text = instruction["text"].strip()
        heading = INSTRUCTION_HEADING.match(text)
        words = instruction_title(text)
        for title, rows in annex.items():
            # An instruction may name "간이검사란" for the title "간이검사의 급여기준", and leave out a leading code such as 가15.
            short = re.sub(r"^[가-힣]{1,2}\d+|의?급여기준$", "", title)
            item = instruction_title(rows[0][1]["item"])
            coded = re.match(r"[가-힣]{1,2}\d", item) and len(item) >= 8 and item in words and sum(
                instruction_title(row["item"]) == item for printed in annex.values() for _, row in printed) == 1
            if (title in known or len(rows) != 1 or not heading
                    or not (len(title) >= 6 and title in words or len(short) >= 12 and short in words or coded)
                    or not (whole := whole_annex(*rows[0]))):
                continue
            known.add(title)
            _, row = rows[0]
            identity = {"path": [" ".join(part.split()) for part in heading.groups() if part],
                        "항목": normalize_punctuation(row["item"]), "제목": normalize_punctuation(row["title"])}
            new = re.search(re.escape(title) + r"란?을?를?다음과같이신설", words)
            place = whole["operative_locator"]
            found.append({**identity, "action": "신설" if new else "변경", "old_text": "", "new_text": whole["operative_text"],
                          "old_identity": None if new else identity, "annex_only": True, **whole,
                          "locator": {"comparison": place, "new": place}})
    return found


PRINTED_TABLE = re.compile(r"([Ⅰ-ⅫIVX]+\s*[.．]\s*[^\s]+)[^\n]*?의\s*\[별첨\s*\d+\]\s*([^\[\]]{6,80}?)[을를]\s*(?:아래|다음)와\s*같이\s*한다")


def printed_table(text, tables):
    """An instruction may print the whole new table of an annex, "[별첨3] 추나요법 …을 아래와 같이 한다", and give no
    comparison that can be read. The table replaces the one in the criterion of that title."""
    start = AMENDMENT.search(text)
    text = text[start.end():] if start else ""
    text = text[:addendum.start()] if (addendum := ADDENDUM.search(text)) else text
    stated = list(PRINTED_TABLE.finditer(text))
    if len(stated) != 1 or not tables or tables[0]["rows"] < 2:
        return []
    cells = tables[0]["cells"]
    place = locator(tables[0], cells, 0, tables[0]["rows"] - 1)
    return [{"path": [" ".join(stated[0][1].split())], "항목": "", "제목": " ".join(stated[0][2].split()), "action": "변경",
             "old_text": "", "new_text": "\n".join(_nested_cell_lines("", [tables[0]])).strip(), "old_identity": None,
             "annex_only": True, "table_only": True, "locator": {"comparison": place, "new": place}}]


def attachment_tables(path, fmt):
    tables = sheet_tables(path) if fmt == "xlsx" else _rhwp_json(path, "export-tables")["tables"]
    return [side_by_side(table) or table for table in tables]


def common_heading(instructions):
    """The part and chapter that every instruction names, for a comparison table that prints no heading."""
    found = {match.groups() for item in instructions if (match := INSTRUCTION_HEADING.match(item["text"].strip()))}
    if len(found) != 1:
        return ()
    return [(level, " ".join(part.split())) for level, part in enumerate(next(iter(found))) if part]


def analyze_attachment(path, attachment, *, shadow=False):
    fmt = attachment["format"]
    if fmt not in SUPPORTED:
        raise ExtractionError("지원하지 않는 첨부 형식")
    if fmt == "pdf":
        raw = extract_document(path, fmt)
        return instructions_from(raw), [], 0, effective_rules(raw)
    if fmt == "xlsx":
        tables, raw = sheet_tables(path), ""
    else:
        payload = _rhwp_json(path, "export-tables")
        tables = payload["tables"]
        if payload["tableCount"] != len(tables):
            raise ExtractionError("rhwp 표 개수가 일치하지 않습니다")
        structure = _rhwp_json(path, "export-structure")["structure"]
        paragraphs = structure.get("preamble", [])
        raw = "\n".join(paragraphs)
        if not raw or re.search(r"부\s*칙\s*$", raw):
            # The structure reader keeps numbered articles of the supplement apart from the text before them.
            raw = re.sub(r"(?m)^[ \t]*-[ \t]*\d+[ \t]*-[ \t]*\n?", "", _extract_text_payload(path)[0])
        tables = [side_by_side(table) or table for table in tables]
    instructions = instructions_from(raw)
    heading = common_heading(instructions)
    comparison_tables = [(i, result) for i, table in enumerate(tables)
                         if (result := parse_comparison(table, heading=heading, shadow=shadow)) is not None]
    comparisons = [result for _, result in comparison_tables]
    for identity in (identity for entries, _, _, _ in comparisons for entry in entries
                     for identity in (entry, entry["old_identity"]) if identity):
        for printed, name in MISPRINTED.items():
            identity.update({field: identity[field].replace(printed, name) for field in ("항목", "제목")})
    if not shadow:
        annex = annex_rows(tables, comparison_tables[0][0] if comparison_tables else len(tables))
        titled = attach_operative_text(comparisons, annex)
        if entries := annex_entries(instructions, comparisons, annex, titled):
            comparisons.append((entries, [], len(entries), len(entries)))
        if not comparisons and (entries := printed_table(raw, tables)):
            comparisons.append((entries, [], len(entries), len(entries)))
    return instructions, comparisons, len(tables), effective_rules(raw) + addendum_articles(raw)
