"""Drug criteria still in force from notices older than the law centre's list.

Each notice here is on the Ministry's own board. It changed hundreds of criteria, most of which later notices
changed again, so only the criteria named in carried_criteria.json are read from it: no notice after it names them,
and the page of HIRA's 2026 book that prints them cites this notice as the last one.
"""
import json
import re
from pathlib import Path

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.text_normalization import normalize_punctuation


_RECORDS = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
_NOTICES = _RECORDS["notices"]
# Notices of the years the law centre's list covers that stand only on the Ministry's board. They are read whole.
UNLISTED = _RECORDS["unlisted"]
UNLISTED_SEQUENCES = frozenset(version["행정규칙일련번호"] for version in UNLISTED)
VERSIONS = [notice["version"] for notice in _NOTICES]
SEQUENCES = frozenset(version["행정규칙일련번호"] for version in VERSIONS)
_CRITERIA = {sha256: frozenset(pages) for notice in _NOTICES for sha256, pages in notice["criteria"].items()}


def _letters(text):
    return re.sub(r"\s", "", normalize_punctuation(text))


def _own_cell(entry, tables):
    """The title cell and the text cell of the criterion in the annex, which prints each criterion as one table row."""
    title = _letters(entry["title"])[:12]
    for table in tables:
        cells = {(cell["row"], cell["col"]): cell["text"] for cell in table["cells"]}
        for (row, column), name in cells.items():
            if column == 0 and cells.get((row, 1), "").strip():
                name = re.sub(r"^\s*\[[^]]*]\s*", "", normalize_punctuation(name))
                if _letters(name).startswith(title):
                    return " ".join(name.split()), normalize_punctuation(cells[row, 1]).strip()
    raise ValueError(f"이어서 적용되는 기준의 표 칸을 찾지 못했습니다: {entry['title']}")


def _as_printed(entry, loose):
    """The page text of these annexes breaks lines and runs on into the heading of the next class, so the cell decides."""
    title, body = _own_cell(entry, [*entry.get("tables", ()), *loose])
    kept = {key: value for key, value in entry.items() if key not in {"source_body", "tables"}}
    if _letters(title) != _letters(entry["title"]) and norm_title(entry["class_no"], title) == entry["block_identity"]:
        kept["title"] = title
    if entry.get("tables") and _letters(body) == _letters(entry["body"]):
        return {**entry, "title": kept["title"]}
    layout = [table for table in entry.get("tables", ()) if table.get("layout")]
    return {**kept, "body": body, **({"tables": layout} if layout else {}), "line_cells": [-1] * len(body.split("\n"))}


def reads_part(attachment):
    """Whether only some criteria of the annex are read."""
    return attachment["sha256"] in _CRITERIA


def carried(entries, record, attachment):
    """The entries of an annex that are read and its record: all of them, unless the annex is one of the older notices."""
    kept = _CRITERIA.get(attachment["sha256"])
    if kept is None:
        return entries, record
    entries = [entry for entry in entries if entry["block_identity"] in kept]
    if {entry["block_identity"] for entry in entries} != kept or len(entries) != len(kept):
        raise ValueError(f"이어서 적용되는 기준을 별지에서 찾지 못했습니다: {attachment['original_name']}")
    entries = [_as_printed(entry, record.get("unattached_tables", ())) for entry in entries]
    count = len({table["index"] for entry in entries for table in entry.get("tables", ())})
    return entries, {**record, "table_count": count, "unattached_tables": []}
