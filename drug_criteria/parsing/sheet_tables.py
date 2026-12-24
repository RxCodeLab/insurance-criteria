import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from drug_criteria.parsing.documents import ExtractionError


MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
MAX_PART = 64 * 1024 * 1024
MAX_CELLS = 200_000


def position(reference):
    letters, digits = re.fullmatch(r"([A-Z]+)([0-9]+)", reference).groups()
    column = 0
    for letter in letters:
        column = column * 26 + ord(letter) - 64
    return int(digits) - 1, column - 1


def written(node):
    """The text of a string without its pronunciation guide."""
    return "".join(part.text or "" for child in node if child.tag != MAIN + "rPh"
                   for part in ([child] if child.tag == MAIN + "t" else child.iter(MAIN + "t")))


def sheet_table(root, strings, index):
    texts = {}
    for cell in root.iter(MAIN + "c"):
        kind, value, inline = cell.get("t"), cell.find(MAIN + "v"), cell.find(MAIN + "is")
        text = (written(inline) if inline is not None else "" if value is None or value.text is None
                else strings[int(value.text)] if kind == "s" else value.text)
        texts[position(cell.get("r"))] = text
    spans, covered = {}, set()
    for merged in root.iter(MAIN + "mergeCell"):
        first, _, last = merged.get("ref").partition(":")
        (top, left), (bottom, right) = position(first), position(last or first)
        spans[top, left] = bottom - top + 1, right - left + 1
        covered.update((row, col) for row in range(top, bottom + 1) for col in range(left, right + 1))
        covered.discard((top, left))
    used = [place for place, text in texts.items() if text.strip()]
    rows = max((row for row, _ in used), default=-1) + 1
    cols = max((col for _, col in used), default=-1) + 1
    if rows * cols > MAX_CELLS:
        raise ExtractionError("통합 문서의 표가 용량 제한을 초과했습니다")
    cells = []
    for row in range(rows):
        for col in range(cols):
            if (row, col) not in covered:
                height, width = spans.get((row, col), (1, 1))
                cells.append({"row": row, "col": col, "rowSpan": min(height, rows - row), "colSpan": min(width, cols - col),
                              "text": texts.get((row, col), "").replace("\r\n", "\n")})
    return {"index": index, "rows": rows, "cols": cols, "cells": cells}


def sheet_tables(path):
    """Each sheet of a workbook as one table, in the same shape as the tables read from HWP."""
    try:
        with ZipFile(path) as archive:
            def part(name):
                if archive.getinfo(name).file_size > MAX_PART:
                    raise ExtractionError("통합 문서가 용량 제한을 초과했습니다")
                return ElementTree.fromstring(archive.read(name))

            strings = ([written(item) for item in part("xl/sharedStrings.xml").iter(MAIN + "si")]
                       if "xl/sharedStrings.xml" in archive.namelist() else [])
            targets = {link.get("Id"): link.get("Target") for link in part("xl/_rels/workbook.xml.rels")}
            return [sheet_table(part("xl/" + targets[sheet.get(RELATION)].removeprefix("/xl/")), strings, index)
                    for index, sheet in enumerate(part("xl/workbook.xml").iter(MAIN + "sheet"))]
    except (BadZipFile, KeyError, IndexError, AttributeError, ValueError, ElementTree.ParseError) as error:
        raise ExtractionError("통합 문서를 읽을 수 없습니다") from error
