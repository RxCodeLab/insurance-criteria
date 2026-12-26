"""The tables behind the "[표]" text of a criterion. The text joins the cells of a row with " | " and leaves out merged and
empty ones, so the table cannot be read back from it; the table of the attachment that prints exactly this text can be shown."""
from drug_criteria.contracts.table_records import _dehyphenate_cell_text, table_grid
from drug_criteria.contracts.text_normalization import normalize_punctuation
from drug_criteria.parsing.table_grid import _render_table_grid, structure_table

MARK = "[표]\n"


def _shown(text):
    return normalize_punctuation(_dehyphenate_cell_text(text))


def printed_tables(tables):
    """The text of each table with two or more columns, also of those inside a cell, and the table. A table that holds another
    one is left to its text, because a cell shows no table."""
    found = {}
    for table in tables:
        inner = [child for cell in table.get("cells") or () for child in cell.get("nested") or ()]
        found.update(printed_tables(inner))
        table = structure_table(table)
        if table.get("fallback") or inner or table["cols"] < 2 or table["rows"] < 2 or table_grid(table)[1]:
            continue
        text = normalize_punctuation(_render_table_grid(table))
        if " | " in text:
            cells = [{key: value for key, value in cell.items() if key != "nested"} | {"text": _shown(cell["text"])}
                     for cell in table["cells"]]
            found[text] = {key: table[key] for key in ("rows", "cols", "header_rows", "shape")} | {
                "cells": cells, "column_labels": table.get("column_labels", []), "row_labels": table.get("row_labels", [])}
    return found


def placed_tables(body, printed):
    """The tables whose whole text stands in the body, each with its place."""
    placed, start = [], body.find(MARK)
    while start >= 0:
        fits = [text for text in printed if body.startswith(text, start) and body[start + len(text):start + len(text) + 1] in ("", "\n")]
        end = start + len(MARK)
        if fits:
            text = max(fits, key=len)
            end = start + len(text)
            placed.append({**printed[text], "index": len(placed), "view": {
                "inline": True, "heading": "", "start": start, "end": end, "source_start": start, "source_end": end}})
        start = body.find(MARK, end)
    return placed
