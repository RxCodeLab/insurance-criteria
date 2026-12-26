"""The criteria an annex prints, part by part, from the paragraphs and tables of the attachment."""
import re
import unicodedata
from collections import Counter

from drug_criteria.parsing.documents import ExtractionError, _document_events, _rhwp_json
from drug_criteria.parsing.printed_tables import printed_tables
from drug_criteria.parsing.table_grid import _render_table_grid
from drug_criteria.parsing.table_placement import _nested_cell_lines

LABEL = re.compile(r"^\s*[\[<〔]?\s*별\s*표\s*[0-9의 ]*\s*[\]>〕]?\s*(?:<[^>]*>)?\s*")
HEADING = re.compile(r"^\s*\d+(?:-\d+)?(?:\.\s*|\s+|\)\s*)(?=\S)(?P<name>[^.:]{2,40}?)\s*$")
NOTE = re.compile(r"^\s*[(\[]?\s*비\s*고")


def letters(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text))


def tidy_name(text):
    text = " ".join(text.split())
    text = re.sub(r"\s*\(이하[^)]*\)", "", text)
    return re.sub(r"^\s*(?:\d+(?:-\d+)?[.)]?|[가-하]\.)\s*", "", text)


def annex_blocks(path):
    """Paragraphs as text and tables as records, in the order they are printed."""
    tables = {}
    for table in _rhwp_json(path, "export-tables")["tables"]:
        tables.setdefault((table["section"], table["paragraph"]), []).append(table)
    blocks = []
    for place, text in _document_events(path):
        if place is None:
            blocks.append(text.rstrip())
        else:
            found = tables.get(place[:2], [])
            if place[2] >= len(found):
                raise ExtractionError("별표의 표 위치를 확인할 수 없습니다")
            blocks.append(found[place[2]])
    if sum(isinstance(block, dict) for block in blocks) != sum(map(len, tables.values())):
        raise ExtractionError("별표의 표 건수가 일치하지 않습니다")
    return blocks


def block_text(block):
    return block if isinstance(block, str) else _render_table_grid(block)


def joined(blocks):
    return re.sub(r"\n{3,}", "\n\n", "\n".join(map(block_text, blocks))).strip("\n")


def grouped_rows(table):
    """The rows under each cell of the first column, the heading rows apart."""
    first = sorted((cell for cell in table["cells"] if cell["col"] == 0), key=lambda cell: cell["row"])
    heading = first[0]["rowSpan"]
    return heading, [(cell, range(cell["row"], cell["row"] + cell["rowSpan"])) for cell in first[1:]]


def rows_table(table, rows):
    """The table with these rows alone."""
    order = {row: index for index, row in enumerate(rows)}
    cells = [dict(cell, row=order[cell["row"]]) for cell in table["cells"] if cell["row"] in order]
    return {**{key: value for key, value in table.items() if key in ("index", "section", "paragraph", "cols")},
            "rows": len(rows), "cells": cells, "cellCount": len(cells)}


def divided(blocks, how):
    """The parts of an annex as (name, text, place). The name of a whole annex is empty."""
    if how == "whole":
        return [("", joined(blocks), {"occurrence": 1})]
    if how == "headings":
        parts, opening = [], []
        for block in blocks:
            match = HEADING.match(block) if isinstance(block, str) else None
            if match:
                parts.append((tidy_name(block), []))
            else:
                (parts[-1][1] if parts else opening).append(block)
        if not parts or any(letters(block_text(block)) for block in opening):
            raise ExtractionError("별표의 항목 제목을 확인할 수 없습니다")
        return [(name, joined(body), {"occurrence": index}) for index, (name, body) in enumerate(parts, 1)]
    tables = [block for block in blocks if isinstance(block, dict)]
    if not tables:
        raise ExtractionError("별표에서 표를 찾을 수 없습니다")
    table = max(tables, key=lambda item: item["rows"] * item["cols"])
    rest = [block for block in blocks if block is not table and letters(block_text(block))]
    heading, groups = grouped_rows(table)
    notes = [cell["text"] for cell, _ in groups if NOTE.match(cell["text"])]
    parts = []
    for cell, rows in groups:
        if NOTE.match(cell["text"]):
            continue
        if how == "rows":
            if len(rows) != 1 or table["cols"] != 2:
                raise ExtractionError("별표의 대상자 표 모양이 다릅니다")
            body = "\n".join(_nested_cell_lines(*next((item["text"], item.get("nested") or [])
                                                      for item in table["cells"] if item["row"] == rows[0] and item["col"] == 1)))
        else:
            body = _render_table_grid(rows_table(table, [*range(heading), *rows]))
        parts.append((tidy_name(cell["text"]), "\n".join([body, *notes, *map(block_text, rest)]).strip("\n"),
                      {"table": table["index"], "rows": [rows[0], rows[-1]]}))
    if not parts:
        raise ExtractionError("별표에서 항목을 찾을 수 없습니다")
    return parts


def annex_parts(path, title, how):
    blocks = annex_blocks(path)
    whole = list(blocks)
    # The label and the title of the annex open it; the page shows the title already. The title may stand on two lines.
    wanted = letters(LABEL.sub("", title))
    while blocks and isinstance(blocks[0], str):
        found = letters(LABEL.sub("", blocks[0]))
        if wanted.startswith(found):
            wanted = wanted[len(found):]
        elif not re.fullmatch(r"\s*\(제[^()]*관련\)\s*", blocks[0]):
            break
        blocks.pop(0)
    return divided(blocks, how), whole


def annex_tables(blocks, how):
    """The tables of an annex as the parts print them."""
    tables = [block for block in blocks if isinstance(block, dict)]
    if how == "groups":
        table = max(tables, key=lambda item: item["rows"] * item["cols"])
        heading, groups = grouped_rows(table)
        tables += [rows_table(table, [*range(heading), *rows]) for _, rows in groups]
    return printed_tables(tables)


def annex_letters(blocks):
    """Every letter the attachment prints, each cell once."""
    def texts(block):
        if isinstance(block, str):
            yield block
            return
        for cell in block["cells"]:
            yield cell["text"]
            for inner in cell.get("nested") or ():
                yield from texts(inner)
    return Counter(letters("".join(text for block in blocks for text in texts(block))))


def differing_letters(blocks, official):
    """How many letters the attachment and the law centre's text of the annex do not share. The centre draws the
    tables of older notices line by line, so the order of the letters says nothing."""
    ours, theirs = annex_letters(blocks), Counter(letters(official))
    return sum(((ours - theirs) + (theirs - ours)).values())
