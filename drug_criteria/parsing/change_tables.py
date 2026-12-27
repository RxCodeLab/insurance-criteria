"""Rows of the comparison tables that print a drug amendment beside the text before it.

From January 2018 to July 2021 the monthly drug notices have no annex. The criteria stand only in tables with the
columns 구분, 현행, 개정 and 사유: a new criterion whole, a changed one with "(현행과 같음)" for what stays."""
import re

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.text_normalization import normalize_punctuation


OLD, NEW = re.compile(r"현행"), re.compile(r"개정(?:\(안\)|안)?|세부인정기준및방법신설(?:\(안\))?")
PLAIN = re.compile(r"구분|세부인정기준및방법")
MARK = re.compile(r"[<〈＜(]\s*(?:추\s*가|신\s*설|삭\s*제)\s*[>〉＞)]")
NOTHING = re.compile(r"[(<〈]?(?:없음|신설)[)>〉]?|-?")
REMOVED = re.compile(r"[(<〈]?삭제[)>〉]?")
CLASS = re.compile(r"\s*\[\s*([^\]]+?)\s*\]")


def _letters(text):
    return re.sub(r"\s", "", text or "")


def _heading(text):
    return " ".join(MARK.sub("", normalize_punctuation(text)).split())


def _columns(table, grid):
    """The first row of the texts and the first and last column of each half."""
    halves = {}
    for row in range(table["rows"]):
        for name, pattern in (("old", OLD), ("new", NEW)):
            at = [col for col in range(table["cols"]) if pattern.fullmatch(_letters(grid.get((row, col), {}).get("text")))]
            if at and name not in halves:
                halves[name] = at[0], at[-1]
        if "old" in halves and "new" not in halves:
            # 2020-195 heads the new column with "세부인정기준 및 방법" only.
            at = [col for col in range(halves["old"][1] + 1, table["cols"])
                  if _letters(grid.get((row, col), {}).get("text")) == "세부인정기준및방법"]
            if at:
                halves["new"] = at[0], at[-1]
        if len(halves) == 2:
            break
    else:
        return None
    # The reason column stands apart, or under the heading of the new half.
    reasons = {col for (_, col), cell in grid.items() if _letters(cell["text"]) == "사유"}
    halves["new"] = halves["new"][0], max(col for col in range(halves["new"][0], halves["new"][1] + 1) if col not in reasons)
    first = row + 1
    while first < table["rows"] and any(
            PLAIN.fullmatch(_letters(grid.get((first, col), {}).get("text"))) for col in range(table["cols"])):
        first += 1
    return first, halves["old"], halves["new"]


def change_rows(tables):
    """One row per criterion that the tables of a notice name, in the order printed."""
    rows = []
    for table in tables:
        grid = {(row, col): cell for cell in table["cells"]
                for row in range(cell["row"], cell["row"] + cell["rowSpan"])
                for col in range(cell["col"], cell["col"] + cell["colSpan"])}
        columns = _columns(table, grid)
        if not columns:
            continue
        first, old, new = columns
        header = ""
        for row in range(table["rows"]):
            cells = [grid.get((row, col), {"text": ""}) for col in range(table["cols"])]
            if all(cell is cells[0] for cell in cells[:-1]):
                if CLASS.match(normalize_punctuation(cells[0]["text"])):
                    header = _heading(cells[0]["text"])
                continue
            if row < first or not cells[0]["text"].strip():
                continue
            both = old[0] == 0  # Each half has its own title column when the title changes too.
            before, after = cells[old[1]], cells[new[1]]
            title = _heading(cells[new[0]]["text"] if both else cells[0]["text"])
            # Two cells misprint the class: [638] under [639], [629] under [634].
            named = CLASS.match(header) or CLASS.match(title)
            if not named or PLAIN.fullmatch(_letters(title)):
                continue
            class_no = named[1]
            title = CLASS.sub("", title, count=1).strip() if CLASS.match(title) else title
            previous = CLASS.sub("", _heading(cells[0]["text"]), count=1).strip() if both else title
            printed, held = normalize_punctuation(after["text"]).strip(), normalize_punctuation(before["text"]).strip()
            action = ("삭제" if REMOVED.fullmatch(_letters(printed)) else
                      "신설" if NOTHING.fullmatch(_letters(held)) else "변경")
            rows.append({
                "action": action, "class_no": class_no, "title": title,
                "class_header": header if header.startswith("[") else f"[{class_no}]",
                "block_identity": norm_title(class_no, title),
                "previous_identity": norm_title(class_no, previous or title),
                "old_text": held, "new_text": printed,
                "locator": {"table": table["index"], "row": row},
                **({"nested_tables": True} if after.get("nested") else {}),
            })
    return rows
