from __future__ import annotations

import json
import re
from pathlib import Path

from drug_criteria.contracts.source_authorization import MFDS_PUBLIC_ITEM_FIELDS, MFDS_PUBLIC_REVISION_FIELDS
from drug_criteria.infra.common import validate_mfds_source


EE_MARKUP_LEFTOVER = re.compile(r"<[a-zA-Z/][^>]*>|&[a-zA-Z#][a-zA-Z0-9]*;")

def has_clean_current_text(record: dict) -> bool:
    """Every collected item is published unless its current text still has pre-v3 markup."""
    revisions = record.get("revisions") or []
    if not revisions:
        return False
    return not EE_MARKUP_LEFTOVER.search(str(revisions[0].get("ee_text") or ""))


def iter_mfds_records(items: Path, *, usage=None):
    for path in sorted(items.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("complete") is not True:
            raise RuntimeError(f"incomplete MFDS item: {path}")
        if has_clean_current_text(record):
            validate_mfds_source(record)
            revisions = record.get("revisions") or []
            published = {field: record[field] for field in MFDS_PUBLIC_ITEM_FIELDS if field in record}
            published["revisions"] = [
                {field: revision[field] for field in MFDS_PUBLIC_REVISION_FIELDS if field in revision}
                for revision in revisions
            ]
            if usage is not None and record.get("usage_revisions"):
                usage[record["item_seq"]] = record["usage_revisions"]
            yield path.name, published
