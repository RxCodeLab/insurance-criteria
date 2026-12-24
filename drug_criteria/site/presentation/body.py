import re
from html import escape as html_escape

from drug_criteria.contracts.criteria_constants import KOREAN_MARKERS
from drug_criteria.contracts.table_records import walk_tables
from drug_criteria.site.presentation.criterion import criterion_wrapper
from drug_criteria.site.presentation.tables import body_views, human_view


NOTICE_HEADING = rf"(?:^|(?<=[\r\n]))([ \t]{{0,2}}(?:[{KOREAN_MARKERS}]|[1-9][0-9]?)\.)[ \t]+\S[^\r\n]*"
NOTICE_LINE_BREAK = r"(?:\r\n|\r(?!\n)|\n)"
LINE = re.compile(rf"([^\r\n]*)({NOTICE_LINE_BREAK}|$)")
MARKERS = [re.compile(rf"([^\S\r\n]*)({pattern})(?=[^\S\r\n]+\S)") for pattern in (
    r"[1-9][0-9]?\.", rf"[{KOREAN_MARKERS}]\.", r"[1-9][0-9]?\)", rf"[{KOREAN_MARKERS}]\)",
    r"\([1-9][0-9]?\)", rf"\([{KOREAN_MARKERS}]\)")]
NOTE = re.compile(r"([^\S\r\n]*)([※*○◦•▪-]|주\))(?=[^\S\r\n]*\S)")
DIVIDER = re.compile(r"[^\S\r\n]*-[^\S\r\n]*(?:아[^\S\r\n]*래|다[^\S\r\n]*음)[^\S\r\n]*-[^\S\r\n]*")
LOGIC = re.compile(r"(?:모두|동시에)[^\S\r\n]*(?:만족|충족)|(?:중|가운데)[^\S\r\n]*(?:하나|한[^\S\r\n]*가지|[1-9][^\S\r\n]*(?:가지|개))[^\S\r\n]*이상")
SENTENCE = re.compile(r"(?:[.:,;]|경우|(?<!대상)자|함|임|음|것|이상|이하|미만|초과)[^\S\r\n]*$")
FRAGMENT = re.compile(r"(?:[을를은는의와과및]|에서|으로|하여|되어|또는|까지|[~∼].*)[^\S\r\n]*$|(?:생[^\S\r\n]*략|현행과[^\S\r\n]*같음|삭[^\S\r\n]*제)[^\S\r\n]*\)?[^\S\r\n]*$")
HEADING_LENGTH = 40
CONTENTS = range(3, 21)
CONTENTS_LABEL = 44


def body_lines(*parts: str) -> list[dict]:
    """Every source line with its level. Joining one part's lines gives that part back unchanged.

    Parts are the prose around tables. They share one set of levels, so a list goes on after a table.
    """
    lines = []
    level = 0
    for part, match in ((part, match) for part, body in enumerate(parts) for match in LINE.finditer(body)):
        text, end = match.groups()
        if not text and not end:
            continue
        line = {"text": text, "end": end, "kind": "text", "level": level, "marker": None, "part": part}
        rank, found = next(((rank, found) for rank, pattern in enumerate(MARKERS) if (found := pattern.match(text))), (0, None))
        if not text.strip():
            line["kind"] = "gap"
        elif found:
            level = rank
            line.update(kind="item", level=rank, marker=found)
        elif DIVIDER.fullmatch(text):
            line["kind"] = "divider"
        elif found := NOTE.match(text):
            line.update(kind="note", marker=found)
        lines.append(line)
    shallowest = min((line["level"] for line in lines if line["kind"] == "item"), default=0)
    for line in lines:
        line["level"] = max(line["level"] - shallowest, 0)
    shown = [line for line in lines if line["kind"] not in ("gap", "divider")]
    for line, following in zip(shown, shown[1:]):
        name = line["text"][line["marker"].end():].strip() if line["kind"] == "item" else ""
        line["heading"] = bool(name and len(name) <= HEADING_LENGTH and not SENTENCE.search(name) and not FRAGMENT.search(name)
                               and _belongs_under(following, line))
    return lines


def _belongs_under(line: dict, heading: dict) -> bool:
    """A deeper item, a note, or text indented past the heading. Anything else may be the rest of a wrapped line."""
    if line["kind"] == "item":
        return line["level"] > heading["level"]
    width = len(line["text"]) - len(line["text"].lstrip())
    return line["kind"] == "note" or width > len(heading["marker"][1])


def contents_items(lines: list[dict]) -> list[dict]:
    """Every item of the shallowest level that is mostly headings, or none.

    Leaving out one sibling would read as "not covered", so a level is listed whole. Its markers must run
    once without a restart; otherwise "1) 투여대상" of one indication could not be told from the next.
    """
    for level in sorted({line["level"] for line in lines if line.get("heading")}):
        items = [line for line in lines if line["kind"] == "item" and line["level"] == level]
        markers = [line["marker"][2] for line in items]
        if (len(items) in CONTENTS and len(set(markers)) == len(markers)
                and 2 * sum(bool(line.get("heading")) for line in items) >= len(items)):
            return items
    return []


def contents_label(line: dict) -> str:
    words = " ".join(line["text"].split())
    if line.get("heading") or len(words) <= CONTENTS_LABEL:
        return words
    return words[:CONTENTS_LABEL].rsplit(" ", 1)[0] + " …"


def _prose(text: str) -> str:
    parts, start = [], 0
    for match in LOGIC.finditer(text):
        parts += [html_escape(text[start:match.start()]), f'<strong class="notice-logic">{html_escape(match[0])}</strong>']
        start = match.end()
    return "".join([*parts, html_escape(text[start:])])


def lines_html(lines: list[dict]) -> str:
    parts = []
    for line in lines:
        text, marker, kind = line["text"], line["marker"], line["kind"]
        if kind == "gap":
            parts.append(f'<span class="notice-paragraph-gap">{text}{line["end"]}</span>')
            continue
        anchor = f' id="{line["anchor"]}" tabindex="-1"' if line.get("anchor") else ""
        heading = " notice-heading" if line.get("heading") else ""
        content = _prose(text)
        if marker:
            css_class = "notice-mark" if kind == "note" else "notice-clause" if marker[2].endswith(".") else "notice-subclause"
            content = (f'<span class="notice-space">{marker[1]}</span><span class="{css_class}">{html_escape(marker[2])}</span>'
                       f'{_prose(text[marker.end():])}')
        elif space := re.match(r"[^\S\r\n]+", text):
            content = f'<span class="notice-space">{space[0]}</span>{_prose(text[space.end():])}'
        parts.append(f'<span class="notice-line notice-{kind}{heading}" data-level="{line["level"]}"{anchor}>{content}{line["end"]}</span>')
    return "".join(parts).replace("\r", "&#13;")


def contents_html(lines: list[dict], prefix: str) -> str:
    """Links to the items of a long criterion. A heading is repeated word for word."""
    links = []
    for number, line in enumerate(contents_items(lines), 1):
        line["anchor"] = f"{prefix}-item-{number}"
        links.append(f'<li><a href="#{line["anchor"]}">{html_escape(contents_label(line))}</a></li>')
    if not links:
        return ""
    return f'<nav class="notice-contents" aria-label="이 기준의 항목"><p>이 기준의 항목</p><ul>{"".join(links)}</ul></nav>'


def table_html(view: dict, anchor: str) -> str:
    rows = view["rows"]
    columns = sum(cell["colSpan"] for cell in rows[0])
    matrix = any(cell["check"] for row in rows for cell in row)
    grouped_matrix = matrix and columns > 2 and rows[0][0]["colSpan"] == 2
    layout = {1: ' data-single', 2: ' data-pair'}.get(columns, '')
    if grouped_matrix:
        layout = ' data-matrix'
    parts = [f'<div class="notice-table" id="{anchor}"{layout}>']
    style = f' style="--drug-columns:{columns - 2}"' if grouped_matrix else ''
    parts.extend([
        f'<div class="table-scroll" tabindex="0" role="region" aria-labelledby="{anchor}-caption">',
        f'<table{style}><caption id="{anchor}-caption"><span>{html_escape(view["caption"])}</span></caption>',
    ])
    if grouped_matrix:
        parts.append(f'<colgroup><col class="table-matrix-group"><col class="table-matrix-row">'
                     f'<col span="{columns - 2}"></colgroup>')
    for tag, rows in (("thead", view["rows"][:view["headers"]]), ("tbody", view["rows"][view["headers"]:])):
        if not rows:
            continue
        parts.append(f"<{tag}>")
        for row in rows:
            parts.append("<tr>")
            for cell in row:
                element = "th" if cell["scope"] else "td"
                attributes = ""
                if cell["scope"]:
                    attributes = f' id="{anchor}-h{cell["header_id"]}"'
                    if cell["scope"] in {"col", "row"}:
                        attributes += f' scope="{cell["scope"]}"'
                elif cell.get("headers"):
                    ids = " ".join(f"{anchor}-h{index}" for index in cell["headers"])
                    attributes = f' headers="{ids}"'
                first = " data-first" if cell["first"] else ""
                check = '<span class="table-check" aria-hidden="true">✓ </span>' if cell["check"] else ""
                parts.append(f'<{element}{attributes}{first} rowspan="{cell["rowSpan"]}" colspan="{cell["colSpan"]}">'
                             f'{check}{html_escape(cell["text"]).replace(chr(13), "&#13;")}</{element}>')
            parts.append("</tr>")
        parts.append(f"</{tag}>")
    parts.append("</table></div></div>")
    return "".join(parts)


def criterion_body_html(record: dict, hira: bool, revision_id: str, visible_title: str = "") -> tuple[str, bool]:
    if not record.get("tables"):
        lines = body_lines(record["body"])
        contents = contents_html(lines, revision_id)
        return (f'{contents}<pre class="notice-body">\n{lines_html(lines)}</pre>',
                len(re.findall(NOTICE_HEADING, record["body"])) >= 2)
    sections = body_views(record["body"], record["tables"], record["title"])
    has_sections = sum(len(re.findall(NOTICE_HEADING, part)) for part in sections if isinstance(part, str)) >= 2
    prose = body_lines(*(part for part in sections if isinstance(part, str)))
    contents = contents_html(prose, revision_id)
    html = [contents] if contents else []
    number = prose_part = 0
    for part in sections:
        if isinstance(part, str):
            if part:
                lines = [line for line in prose if line["part"] == prose_part]
                html.append(f'<pre class="notice-body">\n{lines_html(lines)}</pre>')
            prose_part += 1
        else:
            number += 1
            html.append(table_html(part, f"{revision_id}-table-{number}"))
    visible_body = "\n".join(
        part if isinstance(part, str) else "\n".join(
            [part["caption"], *(cell["text"] for row in part["rows"] for cell in row)])
        for part in sections
    )
    class_no = record.get("class_no")
    original_tables = []
    omitted_wrapper = False
    for table in walk_tables(record["tables"]):
        if "view" not in table or table["view"]["inline"]:
            continue
        if visible_title and criterion_wrapper(table, visible_title, class_no, visible_body):
            omitted_wrapper = True
        else:
            original_tables.append(human_view(table, record["title"]))
    if omitted_wrapper:
        html.insert(0, f'<p class="meta">구분 [{html_escape(class_no)}] · 세부인정기준 및 방법</p>')
    if original_tables:
        html.append('<details class="table-source"><summary>고시 원문 표</summary>')
        html.extend(table_html(view, f"{revision_id}-table-{index}")
                    for index, view in enumerate(original_tables, number + 1))
        html.append("</details>")
    return f'<div class="notice-content">{"".join(html)}</div>', has_sections
