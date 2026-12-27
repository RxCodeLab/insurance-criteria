"""Whole texts of the drug criteria that a notice prints only as a comparison table.

A changed criterion is completed from the edition before it. The old column says which edition that is: with the held
text in the places it leaves out, it has to give the held text. Where that fails, or a table stands inside the cell,
the notice still changed the criterion on its day, so the change is recorded without a text."""
import re

from drug_criteria.contracts.law_fields import EFFECTIVE, ISSUED, NUMBER, SEQUENCE
from drug_criteria.l1.benefit_patch import fill_by_clause_number, replace_changed_lines, replace_shown_part
from drug_criteria.parsing.benefit import OMISSION, compact


ACTIONS = {"신설", "변경", "삭제"}
MARK = re.compile(r"[ \t]*[<〈＜(]\s*(?:추\s*가|신\s*설|삭\s*제)\s*[>〉＞)][ \t]*")
LABEL = r"(?:[0-9]{1,2}|[가나다라마바사아자차카타파하])"
SAME = r"\(\s*(?:생\s*략|현\s*행\s*과\s*같\s*음)"
DROPPED = re.compile(rf"(?m)^[ \t]*{LABEL}[.)][ \t]*[<〈＜(]\s*삭\s*제\s*[>〉＞)][ \t]*\n?")
# "고칼슘혈증이 동반된(삭제)" does not say where the words that go begin.
STRUCK = re.compile(r"(?m)^[ \t]*[^\s<〈＜(].*[<〈＜(]\s*삭\s*제\s*[>〉＞)]|[<〈＜(]\s*삭\s*제\s*[>〉＞)][ \t]*\S")
SPLIT = re.compile(rf"(?m)^([ \t]*{LABEL})[ \t]+([.)])(?=\s)")
RANGE = re.compile(rf"(?m)^([ \t]*)({LABEL})[ \t]*([.)])?[ \t]*[~∼～〜][ \t]*({LABEL})[ \t]*([.)])?[ \t]*(?={SAME})")
SINGLE = re.compile(rf"(?m)^([ \t]*)({LABEL})[ \t]*([.)])?[ \t]*(?={SAME})")
HIDDEN = re.compile(r"-{6,}|생\s*략|현\s*행\s*과\s*같\s*음")
EMPTY_LINES = re.compile(r"\n(?:[ \t]*\n){2,}")
BULLETS = " \t-*·※(○"
START = re.compile(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일\s*(?:진료분)?부터")


def letters(text):
    return re.sub(r"[^\w]", "", compact(text)).casefold()


def tidy(text):
    """The place marks are notes of the table, and "가 .", "나. ∼ 다" are the clauses 가., 나. ~ 다."""
    text = SPLIT.sub(r"\1\2", MARK.sub("", DROPPED.sub("", text)))
    text = RANGE.sub(lambda m: f"{m[1]}{m[2]}{m[3] or m[5] or '.'} ~ {m[4]}{m[5] or m[3] or '.'} ", text)
    return SINGLE.sub(lambda m: f"{m[1]}{m[2]}{m[3] or '.'} ", text)


def whole(text):
    return bool(len(letters(text)) >= 20 and not HIDDEN.search(text) and not OMISSION.search(text))


def omitted(text):
    """Start, end, first and last label of every clause left out; None when words follow the mark on its line."""
    found = []
    for mark in OMISSION.finditer(text):
        start = text.rfind("\n", 0, mark.start()) + 1
        stop = text.find("\n", mark.end())
        stop = len(text) if stop < 0 else stop
        if text[mark.end():stop].strip():
            return None
        head = re.fullmatch(rf"\s*({LABEL}[.)])(?:\s*~\s*({LABEL}[.)]))?\s*", text[start:mark.start()])
        if head:
            found.append((start, stop, head[1], head[2] or head[1]))
        else:
            words = text[start:mark.start()].strip(BULLETS)
            found.append((mark.start() if words else start, stop, None, None))
    return found


def fill_same_places(old, new, held):
    """Both columns leave out the same clauses, one for one."""
    before, after = omitted(old), omitted(new)
    if not before or not after or len(before) != len(after) or OMISSION.search(held):
        return None
    places = [(at, letter) for at, character in enumerate(held) for letter in letters(character)]
    text = "".join(letter for _, letter in places)
    starts, stops = [0, *(slot[1] for slot in before)], [*(slot[0] for slot in before), len(old)]
    shown = [letters(old[start:stop]) for start, stop in zip(starts, stops)]
    if not text.startswith(shown[0]) or not text.endswith(shown[-1]):
        return None
    cursor, limit, spans = len(shown[0]), len(text) - len(shown[-1]), []
    for part in shown[1:-1]:
        at = text.find(part, cursor + 1, limit) if part else -1
        if at < 0 or text.find(part, at + 1, limit) >= 0:
            return None
        spans.append((cursor, at))
        cursor = at + len(part)
    spans.append((cursor, limit))
    if any(start >= stop for start, stop in spans):
        return None
    for (start, stop, first, last), (_, _, old_first, old_last), (begin, end) in reversed(
            list(zip(after, before, spans))):
        opening, closing = places[begin][0], places[end - 1][0] + 1
        line = held.rfind("\n", 0, opening) + 1
        while opening > line and held[opening - 1] in "[(<「『“‘":
            opening -= 1
        if not held[line:opening].strip(BULLETS):
            opening = line
        closing += len(re.match(r"[^\w\n]*", held[closing:])[0])
        clause = held[opening:closing].rstrip()
        if (first is None) != (old_first is None) or old_first and not letters(clause).startswith(letters(old_first)):
            return None
        if (first, last) != (old_first, old_last):
            if first != last or old_first != old_last:
                return None
            clause = re.sub(rf"^(\s*){re.escape(old_first)}", lambda match: match[1] + first, clause, count=1)
        new = new[:start] + clause + new[stop:]
    return None if OMISSION.search(new) else new


def completed(old, new, held):
    """The text the amendment makes and how it was found, or None."""
    if STRUCK.search(DROPPED.sub("", new)):
        return None
    old, new = tidy(old), tidy(new)
    if not held:
        if whole(old) and whole(new):
            return new, "whole_columns"
        if not whole(old):
            return None
        held = old
    if whole(new):
        if letters(old) == letters(held) or whole(old) and len(letters(old)) > .9 * len(letters(held)):
            return new, "whole_columns"
        ways = (("shown_part", replace_shown_part), ("changed_lines", replace_changed_lines))
    else:
        ways = (("same_places", fill_same_places), ("clause_numbers", fill_by_clause_number),
                ("changed_lines", replace_changed_lines))
    for name, way in ways:
        text = way(old, new, held)
        if text and not HIDDEN.search(text) and not OMISSION.search(text):
            return text, name
    return None


def start_days(document, rows, annexed=False):
    """The day each row starts. None where the addendum names no day, such as "협상이 완료된 날의 다음날"."""
    notice = next((entry["body"] for entry in document["entries"]
                   if entry["action"] in {"notice", "other"} and re.search(r"부\s*칙", entry["body"])), "")
    addendum = re.split(r"부\s*칙", notice)[-1].split("대비표")[0].split("[별지")[0].split("<별지")[0]
    days = [document["version"][EFFECTIVE]] * len(rows)
    rules = re.sub(r"\s+", " ", addendum)
    pieces, cursor = [], 0
    for match in START.finditer(rules):
        pieces.append((rules[cursor:match.start()], "".join((match[1], match[2].zfill(2), match[3].zfill(2)))))
        cursor = match.end()
    for scope, day in pieces:
        said = letters(scope)
        if said.endswith("이고시는"):
            continue
        named = [index for index, row in enumerate(rows)
                 if letters(re.split(r"\(품명", row["title"])[0]) in said]
        if not named and not annexed:
            raise ValueError(f"부칙의 항목별 시행일을 읽지 못했습니다: {document['version'][NUMBER]}")
        for index in named:
            days[index] = day
    if re.search(r"신설되는 약제\s*는[^.]*완료된 날", rules):
        days = [None if row["action"] == "신설" else day for row, day in zip(rows, days)]
    return days


def _order(document):
    version = document["version"]
    return (version[EFFECTIVE], version[ISSUED], tuple(map(int, re.findall(r"[0-9]+", version[NUMBER]))),
            version[SEQUENCE])


def complete_changes(documents):
    """Write the completed editions and the changes without a text into the notices that print comparison tables.

    Returns the notices whose content changed."""
    held, titles, headers, altered = {}, {}, {}, []
    for document in sorted(documents, key=_order):
        for entry in document["entries"]:
            if entry["action"] in ACTIONS and entry["class_no"] and "change" not in entry:
                plain = "[표]" not in entry["body"] and not OMISSION.search(entry["body"])
                held[entry["block_identity"]] = entry["body"] if entry["action"] != "삭제" and plain else None
                titles[re.sub(r"\s", "", entry["title"])] = entry["title"]
                headers[entry["class_no"]] = entry["class_header"]
        tables = document.get("change_rows")
        if not tables:
            continue
        kept = [entry for entry in document["entries"] if "change" not in entry]
        entries, textless = [], []
        annexed = any(entry["class_no"] for entry in kept)
        for row, day in zip(tables, start_days(document, tables, annexed)):
            identity = row["block_identity"]
            prior = held.get(row["previous_identity"]) or held.get(identity)
            if annexed and row["action"] != "삭제" and not held.keys() & {identity, row["previous_identity"]}:
                continue  # The annex prints it under another name.
            if row["action"] == "삭제":
                result = "", "deleted"
            elif annexed or row.get("nested_tables") or not day:
                result = None
            elif row["action"] == "신설":
                text = tidy(row["new_text"])
                result = (text, "new") if whole(text) else None
            else:
                result = completed(row["old_text"], row["new_text"], prior)
            held[identity] = result[0] or None if result else None
            if result is None:
                textless.append({"item_id": identity, "previous_item_id": row["previous_identity"], "effective": day,
                                 "action": row["action"], "attachment_ordinal": row["attachment_ordinal"],
                                 "attachment_sha256": row["attachment_sha256"]})
                continue
            body = EMPTY_LINES.sub("\n\n", result[0]).strip()
            title, class_no = titles.get(re.sub(r"\s", "", row["title"]), row["title"]), row["class_no"]
            entries.append({
                "action": row["action"], "class_no": class_no, "title": title, "body": body,
                "class_header": (f"[{class_no}] {title}" if class_no == "일반원칙"
                                 else headers.get(class_no, row["class_header"])),
                "attachment_ordinal": row["attachment_ordinal"], "attachment_sha256": row["attachment_sha256"],
                "block_identity": identity,
                "change": {"method": result[1], "effective": day, "locator": row["locator"]}})
        if [*kept, *entries] != document["entries"] or textless != document.get("textless_changes"):
            document["entries"], document["textless_changes"] = [*kept, *entries], textless
            altered.append(document)
    return altered
