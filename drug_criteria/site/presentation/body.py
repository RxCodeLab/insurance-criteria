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
FRAGMENT = re.compile(rf"(?:[을를은는의와과및]|에서|으로|하여|되어|또는|까지|[~∼].*){S}*$|(?:생{S}*략|현행과{S}*같음|삭{S}*제){S}*\)?{S}*$")
WORDS = re.compile(f"[^{SPACES}]+")
LIST_CUE = re.compile("다음|아래")
HEADING_LENGTH = 40
CONTENTS = range(3, 21)
CONTENTS_LABEL = 44


def _indent(text: str) -> int:
    return len(re.match(f"{S}*", text)[0])


def _words(text: str) -> str:
    return " ".join(WORDS.findall(text))


def _announces(item: dict, indent: int) -> bool:
    return indent - item["indent"] > 1 or bool(LIST_CUE.search(item["text"]))


def _parent_depth(path: list[dict], rank: int, ordinal: int, indent: int) -> int:
    """How many open items stay above a new one.

    The next number of an open list continues that list. A list that starts over in an outer style goes under the item
    it is indented past only when that item announces a list ("다음", "아래") or the indent is clear (two or more).
    Without that evidence it replaces the open list of its style.
    """
    same = [depth for depth, item in enumerate(path) if item["rank"] == rank]
    following = [depth for depth in same if path[depth]["ordinal"] + 1 == ordinal]
    if following:
        return min(following, key=lambda depth: (abs(path[depth]["indent"] - indent), -depth))
    if ordinal == 1:
        inside = next((depth + 1 for depth in reversed(range(len(path))) if path[depth]["indent"] < indent), 0)
        if inside and (not same or inside > same[-1]) and _announces(path[inside - 1], indent):
            styled = next((depth for depth, item in enumerate(path) if item["rank"] > rank), len(path))
            return max(inside, styled) if not same else inside
    if same:
        return min(same, key=lambda depth: (abs(path[depth]["indent"] - indent), -depth))
    return next((depth + 1 for depth in reversed(range(len(path))) if path[depth]["rank"] < rank), 0)


def body_lines(*parts: str) -> list[dict]:
    """Every source line with its level. Joining one part's lines gives that part back unchanged.

    Parts are the prose around tables. They share one list, so numbering goes on after a table.
    """
    lines, path = [], []
    for part, match in ((part, match) for part, body in enumerate(parts) for match in LINE.finditer(body)):
        text, end = match.groups()
        if not text and not end:
            continue
        line = {"text": text, "end": end, "kind": "text", "level": max(len(path) - 1, 0), "marker": None, "part": part,
                "parent": None}
        rank, found = next(((rank, found) for rank, pattern in enumerate(MARKERS) if (found := pattern.match(text))), (0, None))
        indent = _indent(text)
        if not _words(text):
            line["kind"] = "gap"
        elif found:
            name = found[2].strip("().")
            ordinal = int(name) if name.isdigit() else KOREAN_MARKERS.index(name) + 1
            del path[_parent_depth(path, rank, ordinal, indent):]
            line.update(kind="item", level=len(path), marker=found, parent=path[-1]["line"] if path else None)
            path.append({"rank": rank, "ordinal": ordinal, "indent": indent, "text": text, "line": len(lines)})
        elif DIVIDER.fullmatch(text):
            line["kind"] = "divider"
        else:
            note = NOTE.match(text)
            if note:
                line.update(kind="note", marker=note)
            # Text set further out than the last item belongs to an outer one. Unindented text is often a wrapped line.
            if path and indent < path[-1]["indent"] and (note or indent):
                line["level"] = next((depth for depth in reversed(range(len(path))) if path[depth]["indent"] <= indent), 0)
        lines.append(line)
    shown = [line for line in lines if line["kind"] not in ("gap", "divider")]
    for line, following in zip(shown, shown[1:]):
        name = line["text"][line["marker"].end():].strip(STRIP) if line["kind"] == "item" else ""
        line["heading"] = bool(name and len(name) <= HEADING_LENGTH and not SENTENCE.search(name) and not FRAGMENT.search(name)
                               and _belongs_under(following, line))
    return lines


def _belongs_under(line: dict, heading: dict) -> bool:
    """A deeper item, a note, or text indented past the heading. Anything else may be the rest of a wrapped line."""
    if line["kind"] == "item":
        return line["level"] > heading["level"]
    return line["kind"] == "note" or _indent(line["text"]) > len(heading["marker"][1])


def contents_items(lines: list[dict]) -> list[tuple[dict, int]]:
    """The outermost items when most are headings; otherwise those items with the headed lists under them; or none.

    Every list is shown whole and under its parent, so nothing reads as "not covered".
    """
    groups = {}
    for number, line in enumerate(lines):
        if line["kind"] == "item":
            groups.setdefault(line["parent"], []).append(number)

    def distinct(group):
        return len({lines[number]["marker"][2] for number in group}) == len(group)

    def titled(group):
        return distinct(group) and 2 * sum(bool(lines[number].get("heading")) for number in group) >= len(group)

    outer = groups.get(None, [])
    if len(outer) in CONTENTS and titled(outer):
        return [(lines[number], 0) for number in outer]
    inner = {number: groups[number] for number in outer if len(groups.get(number, [])) > 1 and titled(groups[number])}
    if not distinct(outer) or not any(len(group) in CONTENTS for group in inner.values()):
        return []
    if len(outer) == 1:
        return [(lines[number], 0) for number in inner[outer[0]]]
    items = [(lines[item], depth) for number in outer for depth, group in ((0, [number]), (1, inner.get(number, []))) for item in group]
    return items if len(items) in CONTENTS else []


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
        if line.get("heading"):
            heading, role = " notice-heading", f' role="heading" aria-level="{min(4 + line["level"], 6)}"'
        content = _prose(text)
        if marker:
            css_class = "notice-mark" if kind == "note" else "notice-clause" if marker[2].endswith(".") else "notice-subclause"
            content = (f'<span class="notice-space">{marker[1]}</span><span class="{css_class}">{html_escape(marker[2])}</span>'
                       f'{_prose(text[marker.end():])}')
        elif space := re.match(f"{S}+", text):
            content = f'<span class="notice-space">{space[0]}</span>{_prose(text[space.end():])}'
        parts.append(f'<span class="notice-line notice-{kind}{heading}" data-level="{min(line["level"], 7)}"{role}{anchor}>{content}{line["end"]}</span>')
    return "".join(parts).replace("\r", "&#13;")


def contents_html(lines: list[dict], prefix: str) -> str:
    """Links to the items of a long criterion. A heading is repeated word for word."""
    links = []
    for number, (line, depth) in enumerate(contents_items(lines), 1):
        line["anchor"] = f"{prefix}-item-{number}"
        links.append(f'<li{" data-inner" if depth else ""}><a href="#{line["anchor"]}">{html_escape(contents_label(line))}</a></li>')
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
