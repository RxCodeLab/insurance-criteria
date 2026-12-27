"""Clauses that a notice in force leaves out as "(현행과 같음)" and no collected notice prints.

HIRA publishes the whole criterion of the same notice. Each row holds the clauses left out, word for word, and the
address of HIRA's page they were read from. They are shown under the notice's own text, never in it."""
import json
from pathlib import Path


OMITTED_CLAUSES = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
_BY_EDITION = {(row["notice_number"], row["block_identity"]): row for row in OMITTED_CLAUSES}


def omitted_clauses(notice_number, identity, body):
    row = _BY_EDITION.get((notice_number, identity))
    return row if row and row["replaces"] in body else None
