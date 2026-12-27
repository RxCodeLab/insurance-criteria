"""Drug criteria still in force from notices older than the law centre's list.

Each notice here is on the Ministry's own board. It changed hundreds of criteria, most of which later notices
changed again, so only the criteria named in carried_criteria.json are read from it: no notice after it names them,
and the page of HIRA's 2026 book that prints them cites this notice as the last one.
"""
import json
from pathlib import Path


_NOTICES = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))["notices"]
VERSIONS = [notice["version"] for notice in _NOTICES]
SEQUENCES = frozenset(version["행정규칙일련번호"] for version in VERSIONS)
_CRITERIA = {sha256: frozenset(pages) for notice in _NOTICES for sha256, pages in notice["criteria"].items()}


def carried(entries, attachment):
    """The entries of an annex that are read: all of them, unless the annex is one of the older notices."""
    kept = _CRITERIA.get(attachment["sha256"])
    if kept is None:
        return entries
    entries = [entry for entry in entries if entry["block_identity"] in kept]
    if {entry["block_identity"] for entry in entries} != kept or len(entries) != len(kept):
        raise ValueError(f"이어서 적용되는 기준을 별지에서 찾지 못했습니다: {attachment['original_name']}")
    return entries
