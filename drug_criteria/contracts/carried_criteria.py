"""Drug criteria still in force from notices older than the law centre's list.

Each notice here is on the Ministry's own board. It changed hundreds of criteria, most of which later notices
changed again, so only the criteria named in carried_criteria.json are read from it: no notice after it names them,
and the page of HIRA's 2026 book that prints them cites this notice as the last one.
"""
import json
import re
from pathlib import Path

from drug_criteria.contracts.text_normalization import normalize_punctuation


_NOTICES = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))["notices"]
VERSIONS = [notice["version"] for notice in _NOTICES]
SEQUENCES = frozenset(version["행정규칙일련번호"] for version in VERSIONS)
_CRITERIA = {sha256: frozenset(pages) for notice in _NOTICES for sha256, pages in notice["criteria"].items()}


def _letters(text):
    return re.sub(r"\s", "", normalize_punctuation(text))


def _own_cell(entry):
    """The title cell and the text cell of the criterion in the annex, which prints each criterion as one table row."""
    title = _letters(entry["title"])[:12]
    for table in entry.get("tables", ()):
        cells = {(cell["row"], cell["col"]): cell["text"] for cell in table["cells"]}
        for (row, column), name in cells.items():
            if column == 0 and cells.get((row, 1), "").strip():
                name = re.sub(r"^\s*\[[^]]*]\s*", "", normalize_punctuation(name))
                if _letters(name).startswith(title):
                    return name, normalize_punctuation(cells[row, 1])


def _as_printed(entry):
    """The page text of these annexes runs on into the heading of the next class, so the cell decides."""
    cell = _own_cell(entry)
    if cell is None or _letters(cell[1]) == _letters(entry["body"]):
        return entry
    title, body = cell[0].strip(), cell[1].strip()
    kept = {key: value for key, value in entry.items() if key != "source_body"}
    return {**kept, "title": title if entry["title"].count("(") > entry["title"].count(")") else entry["title"], "body": body,
            "tables": [table for table in entry["tables"] if table.get("layout")],
            "line_cells": [-1] * len(body.split("\n"))}


def carried(entries, attachment):
    """The entries of an annex that are read: all of them, unless the annex is one of the older notices."""
    kept = _CRITERIA.get(attachment["sha256"])
    if kept is None:
        return entries
    entries = [entry for entry in entries if entry["block_identity"] in kept]
    if {entry["block_identity"] for entry in entries} != kept or len(entries) != len(kept):
        raise ValueError(f"이어서 적용되는 기준을 별지에서 찾지 못했습니다: {attachment['original_name']}")
    return list(map(_as_printed, entries))
