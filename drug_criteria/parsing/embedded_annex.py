"""The annex that five notices of 2020 print inside the notice file, behind the comparison table.

It gives the enacted wording of each criterion whole, under "[별지 N]" and "Ⅱ. 약제 …", in tables with the columns
구분 and 세부인정기준 및 방법. Papers for applicants can follow it in the same file."""
import re
from dataclasses import replace

from drug_criteria.parsing.change_tables import change_rows
from drug_criteria.parsing.criteria_annex import parse_annex_entries
from drug_criteria.parsing.documents import ExtractedText, extract_document


START = re.compile(r"\[별지\s*[0-9]+\]\s*")


def _criteria_table(table):
    heads = {cell["col"]: re.sub(r"\s", "", cell["text"]) for cell in table["cells"] if cell["row"] == 0}
    return table["cols"] == 2 and heads.get(0) == "구분" and heads.get(1) == "세부인정기준및방법"


def _first_line(lines):
    return next((at for at in range(len(lines) - 1)
                 if START.fullmatch(lines[at].strip()) and re.match(r"\s*Ⅱ\.\s*약제", lines[at + 1])), None)


def annex_text(text):
    """The text of a notice file from its annex on, or all of it."""
    lines = text.split("\n")
    return "\n".join(lines[_first_line(lines) or 0:])


def embedded_annex(text):
    """The part of an extracted notice that is its annex, or None."""
    lines = text.split("\n")
    first = _first_line(lines)
    if first is None:
        return None
    tables = [item for item in text.tables if item.start >= first and _criteria_table(item.table)]
    if not tables:
        return None
    last = max(item.end for item in tables)
    placed = [replace(item, start=item.start - first, end=item.end - first)
              for item in text.tables if item.start >= first and item.end <= last]
    return ExtractedText("\n".join(lines[first:last]), placed, keep_wrap_spacing=text.keep_wrap_spacing)


def embedded_entries(path, attachment, *, extract=extract_document):
    """The criteria of the annex inside a notice file; none for a notice without one."""
    if attachment["role"] not in {"notice", "other"} or attachment["format"] != "hwp" or "qa_source" in attachment:
        return []
    text = extract(path, attachment["format"], annex=True)
    annex = embedded_annex(text)
    if not annex:
        return []
    entries = parse_annex_entries(annex, attachment)[0]
    # The annex does not always say which criteria are new. The comparison table in front of it does.
    actions = {row["block_identity"]: row["action"] for row in change_rows([item.table for item in text.tables])}
    for entry in entries:
        entry["action"] = entry["action"] or actions[entry["block_identity"]]
    return entries
