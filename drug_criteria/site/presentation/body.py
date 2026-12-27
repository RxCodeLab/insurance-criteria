import re
from html import escape as html_escape

from drug_criteria.contracts.criteria_constants import KOREAN_MARKERS
from drug_criteria.contracts.table_records import walk_tables
from drug_criteria.site.presentation.criterion import criterion_wrapper
from drug_criteria.site.presentation.tables import body_views, human_view


NOTICE_HEADING = rf"(?:^|(?<=[\r\n]))([ \t]{{0,2}}(?:[{KOREAN_MARKERS}]|[1-9][0-9]?)\.)[ \t]+\S[^\r\n]*"
NOTICE_LINE_BREAK = r"(?:\r\n|\r(?!\n)|\n)"
# The browser's notice-body.js uses the same set; Python and JavaScript disagree on what \s covers.
SPACES = " \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000"
S = f"[{SPACES}]"
STRIP = " \t\u00a0\u1680\u202f\u205f\u3000" + "".join(map(chr, range(0x2000, 0x200b)))
LINE = re.compile(rf"([^\r\n]*)({NOTICE_LINE_BREAK}|$)")
MARKERS = [re.compile(rf"({S}*)({pattern})(?={S}+[^{SPACES}])") for pattern in (
    r"[1-9][0-9]?\.", rf"[{KOREAN_MARKERS}]\.", r"[1-9][0-9]?\)", rf"[{KOREAN_MARKERS}]\)",
    r"\([1-9][0-9]?\)", rf"\([{KOREAN_MARKERS}]\)")]
NOTE = re.compile(rf"({S}*)([※*○◦•▪-]|주\))(?={S}*[^{SPACES}])")
DIVIDER = re.compile(rf"{S}*-{S}*(?:아{S}*래|다{S}*음){S}*-{S}*")
# Not when the clause goes on to negate it ("모두 만족하지 못한 경우").
LOGIC = re.compile(rf"(?:(?:모두|동시에){S}*(?:만족|충족)|(?:중|가운데){S}*(?:하나|한{S}*가지|[1-9]{S}*(?:가지|개)){S}*이상)"
                   rf"(?![^\r\n.,]{{0,20}}(?:지{S}*(?:않|못|아니)|아니|없))")
SENTENCE = re.compile(rf"(?:[.:,;]|경우|(?<!대상)자|함|임|음|것|이상|이하|미만|초과){S}*$")
FRAGMENT = re.compile(rf"(?:[을를은는의와과및]|에서|으로|하여|되어|또는|까지|[~∼][^\r\n]*){S}*$|(?:생{S}*략|현행과{S}*같음|삭{S}*제){S}*\)?{S}*$")
WORDS = re.compile(f"[^{SPACES}]+")
HEADING_LENGTH = 40
CONTENTS = range(3, 21)
CONTENTS_LABEL = 44
INDENT_LIMIT = 16


def _indent(text: str) -> int:
    """Columns of leading space; an ideographic space is two wide."""
    space = re.match(f"{S}*", text)[0]
    return len(space) + space.count("\u3000")


def _words(text: str) -> str:
    return " ".join(WORDS.findall(text))


def body_lines(*parts: str) -> list[dict]:
    """Every source line with its marker and the indent the notice gives it.

    Joining one part's lines gives that part back unchanged. Position on screen comes from the source alone: which
    item a restarted "1)" belongs to is often a reading of the notice, not something its numbering settles.
    """
    lines = []
    for part, match in ((part, match) for part, body in enumerate(parts) for match in LINE.finditer(body)):
        text, end = match.groups()
        if not text and not end:
            continue
        line = {"text": text, "end": end, "kind": "text", "marker": None, "rank": None, "indent": _indent(text), "part": part}
        rank, found = next(((rank, found) for rank, pattern in enumerate(MARKERS) if (found := pattern.match(text))), (0, None))
        if not _words(text):
            line["kind"] = "gap"
        elif found:
            line.update(kind="item", rank=rank, marker=found)
        elif DIVIDER.fullmatch(text):
            line["kind"] = "divider"
        elif found := NOTE.match(text):
            line.update(kind="note", marker=found)
        lines.append(line)
    shown = [line for line in lines if line["kind"] not in ("gap", "divider")]
    for line, following in zip(shown, shown[1:]):
        name = line["text"][line["marker"].end():].strip(STRIP) if line["kind"] == "item" else ""
        line["heading"] = bool(name and len(name) <= HEADING_LENGTH and not SENTENCE.search(name) and not FRAGMENT.search(name)
                               and following["rank"] != line["rank"]
                               and (following["kind"] == "note" or following["indent"] > line["indent"]
                                    or following["kind"] == "item" and following["rank"] > line["rank"]))
    return lines


def _ordinal(line: dict) -> int:
    name = line["marker"][2].strip("().")
    return int(name) if name.isdigit() else KOREAN_MARKERS.index(name) + 1


def contents_items(lines: list[dict]) -> list[tuple[dict, int]]:
    """The outermost items when most are headings; otherwise those items with the headed lists under them; or none.

    Only for numbering that leaves no doubt: the outer style runs 1, 2, 3 once, and so does the next style inside
    each outer item. Every list is shown whole and under its parent, so nothing reads as "not covered".
    """
    items = [line for line in lines if line["kind"] == "item"]
    if not items:
        return []
    rank = min(line["rank"] for line in items)
    if items[0]["rank"] != rank:
        return []

    def running(group):
        return [_ordinal(line) for line in group] == list(range(1, len(group) + 1))

    def titled(group):
        return 2 * sum(bool(line.get("heading")) for line in group) >= len(group)

    outer = [line for line in items if line["rank"] == rank]
    if not running(outer):
        return []
    if len(outer) in CONTENTS and titled(outer):
        return [(line, 0) for line in outer]
    inner = []
    for line in items:
        if line["rank"] == rank:
            inner.append([])
        elif not inner[-1] or line["rank"] == inner[-1][0]["rank"]:
            inner[-1].append(line)
        elif line["rank"] < inner[-1][0]["rank"]:
            return []
    listed = [group if len(group) > 1 and titled(group) else [] for group in inner]
    if not all(running(group) for group in inner if titled(group)) or not any(len(group) in CONTENTS for group in listed):
        return []
    if len(outer) == 1:
        return [(line, 0) for line in listed[0]]
    entries = [(line, depth) for parent, group in zip(outer, listed) for depth, part in ((0, [parent]), (1, group)) for line in part]
    return entries if len(entries) in CONTENTS else []


def contents_label(line: dict) -> str:
    words = _words(line["text"])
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
        heading, role = "", ""
        position = f' style="--in:{min(line["indent"], INDENT_LIMIT)}"' if line["indent"] else ""
        if line.get("heading"):
            heading, role = " notice-heading", f' role="heading" aria-level="{min(4 + line["rank"] // 2, 6)}"'
        content = _prose(text)
        if marker:
            css_class = "notice-mark" if kind == "note" else "notice-clause" if marker[2].endswith(".") else "notice-subclause"
            content = (f'<span class="notice-space">{marker[1]}</span><span class="{css_class}">{html_escape(marker[2])}</span>'
                       f'{_prose(text[marker.end():])}')
        elif space := re.match(f"{S}+", text):
            content = f'<span class="notice-space">{space[0]}</span>{_prose(text[space.end():])}'
        parts.append(f'<span class="notice-line notice-{kind}{heading}"{position}{role}{anchor}>{content}{line["end"]}</span>')
    return "".join(parts).replace("\r", "&#13;")


def contents_html(lines: list[dict], prefix: str) -> str:
    """Links to the items of a long criterion. A heading is repeated word for word."""
    links = []
    for number, (line, depth) in enumerate(contents_items(lines), 1):
        line["anchor"] = f"{prefix}-item-{number}"
        links.append(f'<li{" data-inner" if depth else ""}><a href="#{line["anchor"]}">{html_escape(contents_label(line))}</a></li>')
    if not links:
        return ""
    return f'<nav class="notice-contents" aria-label="이 기준의 항목"><details><summary>이 기준의 항목 {len(links)}개</summary><ul>{"".join(links)}</ul></details></nav>'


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
