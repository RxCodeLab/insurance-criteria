"""The whole rule that a notice prints: each criterion in force that day, with the notice and date its cell cites."""
import re
from collections import defaultdict
from datetime import date

from drug_criteria.parsing.benefit import field_map, heading_path, locator, side_rows
from drug_criteria.parsing.documents import _rhwp_json, normalize_punctuation, rhwp_paragraphs

# A notice that prints one annex or a comparison table has a few such tables; the whole rule has one for each chapter.
CHAPTER_TABLES = 20
FIRST_PART = re.compile(r"Ⅰ\s*\.\s*행\s*위")
WHEN = r"[`'‘’´＇]?\s*(\d{2,4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?"
CITATION = re.compile(rf"\(?\s*(?:보건복지(?:가족)?부\s*)?고시\s*제?\s*(\d{{4}})\s*-\s*(\d+)\s*호\s*[,(]?\s*(?:{WHEN}\s*(시행)?)?[\s.)]*$")
LISTED = re.compile(rf"고시\s*제\s*(\d{{4}})\s*-\s*(\d+)\s*호\s*\(\s*{WHEN}\s*시행")
SPACED = re.compile(r"(?<![가-힣0-9])[가-힣](?: +[가-힣])+(?![가-힣])")


def tidy(text):
    """One line without the spaces that a heading such as 행   위 puts between its letters."""
    text = " ".join(normalize_punctuation(text.replace("\u2007", " ").replace("\xa0", " ")).split())
    return SPACED.sub(lambda letters: letters[0].replace(" ", ""), text)


def starting_day(notice, year, month, day):
    """The day in a citation. A notice does not take effect before the year it was issued."""
    year = int(year) + (2000 if len(year) == 2 else 0)
    try:
        starts = date(year, int(month), int(day))
    except ValueError:
        return None
    return starts.strftime("%Y%m%d") if 0 <= year - int(notice.split("-")[0]) <= 2 else None


def numbered(year, serial):
    return f"{year}-{int(serial)}"


def printed_lines(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, (list, dict)):
        for value in node.values() if isinstance(node, dict) else node:
            yield from printed_lines(value)


def rulebook(path):
    """The rows of the whole rule, or nothing when the document is an ordinary amendment."""
    tables = _rhwp_json(path, "export-tables")["tables"]
    printed = [table for table in tables if field_map([c for c in table["cells"] if c["row"] == 0], (0, table["cols"]))]
    if len(printed) < CHAPTER_TABLES:
        return []
    paragraphs = rhwp_paragraphs(path)
    lines = [tidy(line) for line in printed_lines(_rhwp_json(path, "export-structure")["structure"])]
    listed = {}
    for text in paragraphs.values():
        for match in LISTED.finditer(text):
            number = numbered(*match.groups()[:2])
            listed[number] = starting_day(number, *match.groups()[2:])
    places = [(place, 0, text) for place, text in paragraphs.items()]
    places += [((table["section"], table["paragraph"]), 1, table) for table in printed]
    heading, started, rows = [], False, []
    for _, is_table, content in sorted(places, key=lambda place: place[:2]):
        if not is_table:
            text = tidy(content)
            if text.endswith("..."):
                # The paragraph list cuts a long line short. The outline has it whole.
                text = min((line for line in lines if line.startswith(text[:-3].rstrip())), key=len, default=text)
            started = started or bool(FIRST_PART.fullmatch(text))
            if started and len(text) < 120:
                heading = heading_path(heading, text) or heading
            continue
        if not started:
            continue
        records, _, _ = side_rows(content, (0, content["cols"]), {}, heading=heading, extend_body=True)
        found = []
        for record in records:
            body = "\n".join(record.get("body", ())).strip()
            if body and record.get("title"):
                found.append((record, body, CITATION.search(body)))
        # A table whose rows mostly cite nothing lists the fields of one criterion.
        if sum(bool(cited) for _, _, cited in found) * 2 <= len(found):
            continue
        rows += [{"path": record["path"], "항목": tidy(record["item"]), "제목": tidy(record["title"]),
                  "text": body[:cited.start()].strip(), "notice": numbered(cited[1], cited[2]),
                  "start": starting_day(numbered(cited[1], cited[2]), *cited.groups()[2:5]) if cited[6] else None,
                  "locator": locator(content, record["cells"], record["row"], record["end"])}
                 for record, body, cited in found if cited]
    return dated(rows, listed)


def dated(rows, listed):
    """A row that cites a notice without its day takes the day of that notice, when the rule gives only one."""
    days = defaultdict(set)
    for row in rows:
        if row["start"]:
            days[row["notice"]].add(row["start"])
    for row in rows:
        known = days[row["notice"]] | ({listed[row["notice"]]} if listed.get(row["notice"]) else set())
        if not row["start"] and len(known) == 1:
            row["start"] = next(iter(known))
    return rows
