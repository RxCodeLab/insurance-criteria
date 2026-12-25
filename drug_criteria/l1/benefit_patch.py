import re
from difflib import SequenceMatcher
from functools import lru_cache

from drug_criteria.l1.benefit_records import key_text
from drug_criteria.parsing.benefit import OMISSION, compact


LABEL = r"(?:[0-9]+|[가-힣A-Za-z])[.)]"
INDENT = r"[^\S\r\n]*"


RANGE = re.compile(rf"^[ \t]*({LABEL})\s*~\s*({LABEL})\s*$")


CLAUSE = re.compile(rf"(?m)^{INDENT}({LABEL})(?=[\s「『“‘]|$)")


CLAUSE_LEVEL = {(True, "."): 1, (False, "."): 2, (True, ")"): 3, (False, ")"): 4}


DASH = "[-–—―？?]"
BODY_LAYOUT = re.compile(rf"(?m)^\s*(?:{DASH}+\s*(다\s*음|아\s*래)\s*{DASH}*|(다\s*음|아\s*래)\s*{DASH}+)\s*$")
NEW_CLAUSE_PLACE = re.compile(rf"(?m)^[ \t]*{LABEL}[ \t]*<\s*신\s*설\s*>[ \t]*$")


SPLIT_LABEL = re.compile(r"(?m)^([ \t]*(?:[0-9]+|[가나다라마바사아자차카타파하])) \.(?=\s)")


def even_layout(text):
    """A divider line reads the same with or without its dashes, as in "- 아 래 -" and "아 래 -", and "다 ." is clause "다."."""
    return BODY_LAYOUT.sub(lambda match: f"\n- {''.join((match[1] or match[2]).split())} -\n",
                           SPLIT_LABEL.sub(r"\1.", text))


@lru_cache(maxsize=8192)
def body_key(text):
    return key_text(even_layout(text))


def clauses(text):
    levels = {}
    for match in CLAUSE.finditer(text):
        label = match[1]
        level = CLAUSE_LEVEL[label[:-1].isdigit(), label[-1]]
        levels = {depth: value for depth, value in levels.items() if depth < level}
        levels[level] = label
        yield match, tuple(levels.values()), level


def omission_slots(text):
    slots = []
    for marker in OMISSION.finditer(text):
        before = text[:marker.start()]
        line = before.rsplit("\n", 1)[-1]
        range_label = RANGE.fullmatch(line)
        matches = list(clauses(before))
        if range_label:
            start = before.rfind("\n") + 1
            labels = range_label.groups()
        else:
            start = marker.start()
            labels = matches[-1][1] if matches else ()
        slots.append((start, marker.end(), labels))
    return slots


def template_chunks(text, slots):
    bounds = zip([0, *(end for _, end, _ in slots)],
                 [*(start for start, _, _ in slots), len(text)])
    return [body_key(text[begin:end]) for begin, end in bounds]


def align_trailing_range(full_text, slots, prefix):
    path, bounds = (slot[2] for slot in slots)
    if not path or len(bounds) != 2 or not (number := re.fullmatch(r"([0-9]+)([.)])", bounds[0])):
        return None
    nodes = list(clauses(full_text))
    for index, (match, labels, level) in enumerate(nodes):
        if labels == path and body_key(full_text[:match.end()]) == prefix:
            break
    else:
        return None
    following = nodes[index + 1:]
    boundary = next((node for node in following if node[2] <= level), None)
    if boundary is None:
        return None
    start, range_path, range_level = boundary
    siblings = [labels for _, labels, depth in following if depth <= range_level]
    if len(siblings) < 2 or siblings[-1][-1] != bounds[1] or any(
            labels != (*range_path[:-1], f"{value}{number[2]}")
            for value, labels in enumerate(siblings, int(number[1]))):
        return None
    omitted = full_text[match.end():start.start()].strip()
    return [omitted, full_text[start.start():].strip()] if omitted else None


@lru_cache(maxsize=2048)
def align_omissions(template, full_text):
    """Find omitted spans only when all visible anchors have a unique ordered placement."""
    if not full_text or OMISSION.search(full_text):
        return None
    slots = omission_slots(template)
    if not slots:
        return [] if body_key(template) == body_key(full_text) else None
    chunks = template_chunks(template, slots)
    full_text = even_layout(full_text)
    if len(slots) == 2 and not any(chunks[1:]):
        return align_trailing_range(full_text, slots, chunks[0])
    positions = [m.start() for m in re.finditer(r"\S", full_text)]
    compact_full = "".join(key_text(full_text[pos]) for pos in positions)

    offsets = [pos for pos in positions for _ in key_text(full_text[pos])] + [len(full_text)]
    if not compact_full.startswith(chunks[0]) or not compact_full.endswith(chunks[-1]):
        return None
    cursor = len(chunks[0])
    limit = len(compact_full) - len(chunks[-1])
    spans = []
    for chunk in chunks[1:-1]:
        boundary = compact_full.find(chunk, cursor + 1, limit)
        if not chunk or boundary < 0 or compact_full.find(chunk, boundary + 1, limit) >= 0:
            return None
        spans.append((cursor, boundary))
        cursor = boundary + len(chunk)
    spans.append((cursor, limit))
    if any(begin >= end or offsets[begin] == offsets[end] for begin, end in spans):
        return None
    return [full_text[offsets[begin]:offsets[end - 1] + 1] for begin, end in spans]


def fill_numbered_clauses(new, slots, prior):
    """Use full old cells for individually labelled, wholly omitted clauses."""
    prior_clauses = list(clauses(prior))
    result = new
    for start, end, path in reversed(slots):
        prefix = new[:start].rsplit("\n", 1)[-1]
        suffix = new[end:].split("\n", 1)[0]
        if not path or prefix.strip() != path[-1] or suffix.strip():
            return None
        matches = [index for index, (_, labels, _) in enumerate(prior_clauses) if labels == path]
        if len(matches) != 1:
            return None
        index = matches[0]
        match, _, level = prior_clauses[index]
        boundary = next((other.start() for other, _, depth in prior_clauses[index + 1:] if depth <= level),
                        len(prior))
        result = result[:start] + prior[match.end():boundary].strip() + result[end:]
    return result if align_omissions(new, result) is not None else None


def apply_clause_patch(old, new, prior):
    new_slots = omission_slots(new)
    if not new_slots:
        return new
    if not prior:
        return None
    old = NEW_CLAUSE_PLACE.sub("", old)
    if OMISSION.fullmatch(new.strip()):
        return prior if align_omissions(old, prior) is not None else None
    old_slots = omission_slots(old)
    if not old_slots:
        if align_omissions(old, prior) is None:
            return None
        if align_omissions(new, prior) is not None:
            return prior
        return fill_numbered_clauses(new, new_slots, prior)
    if [slot[2] for slot in old_slots] != [slot[2] for slot in new_slots]:
        return None
    retained = align_omissions(old, prior)
    if retained is None:
        return None

    old_chunks = template_chunks(old, old_slots)
    new_chunks = template_chunks(new, new_slots)
    for index, (_, _, label) in enumerate(new_slots):
        if not label and old_chunks[index:index + 2] != new_chunks[index:index + 2]:
            return None
    result = new
    for (start, end, _), text in reversed(list(zip(new_slots, retained))):
        if start and new[start - 1].isalnum():
            text = " " + text
        result = result[:start] + text + result[end:]
    return result if align_omissions(new, result) is not None else None


NEW_TEXT_MARK = re.compile(r"(?:[·ㆍ‧･․,][ \t]*)?<\s*(?:신\s*설|추\s*가)\s*>")
CLAUSE_LINE = re.compile(rf"^{INDENT}((?:{LABEL}[ \t]*)*?)({LABEL}|[0-9]+|[가-힣])\s*[~∼～]\s*({LABEL})[ \t]*$")
MOVED_CLAUSE = re.compile(rf"[<〈]\s*(?:종\s*전|현\s*행)\s*의?\s*({LABEL})\s*[와과]\s*같\s*음\s*[>〉]")
KOREAN_ORDER = "가나다라마바사아자차카타파하"


ROMAN = "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ"
ROMAN_LINE = re.compile(rf"(?m)^([ \t]*)([{ROMAN}])(?:([ \t]*[~∼～][ \t]*)([{ROMAN}])[ \t]*:?|[ \t]*:)")


def marks_as_labels(text):
    """Read "Ⅰ:" and "Ⅰ ~ Ⅲ:" as clause numbers 9001) to 9010) and a "* " note line as "별)", which no notice uses."""
    number = {numeral: f"{9001 + index})" for index, numeral in enumerate(ROMAN)}
    text = ROMAN_LINE.sub(lambda line: line[1] + number[line[2]] + (line[3] + number[line[4]] if line[3] else ""), text)
    return re.sub(r"(?m)^([ \t]*)\*(?=[ \t])", r"\1별)", text)


def labels_as_marks(text):
    text = re.sub(r"(?m)^([ \t]*)90(0[1-9]|10)\)", lambda line: f"{line[1]}{ROMAN[int(line[2]) - 1]}:", text)
    return re.sub(r"(?m)^([ \t]*)별\)", r"\1*", text)


def label_level(label):
    return CLAUSE_LEVEL[label[:-1].isdigit(), label[-1]]


def label_run(first, last):
    """The labels from `first` to `last`, as in "나. ~ 라.", or None when they do not count up."""
    first = first if first[-1] in ".)" else first + last[-1]
    if label_level(first) != label_level(last):
        return None
    numbered = last[:-1].isdigit()
    begin, end = ((int(label[:-1]) if numbered else KOREAN_ORDER.find(label[:-1])) for label in (first, last))
    if begin < 0 or end <= begin:
        return None
    return [f"{number if numbered else KOREAN_ORDER[number]}{last[-1]}" for number in range(begin, end + 1)]


def numbered_omissions(text):
    """Each omission as (start, end, heading, places), where a place pairs the clause path it is printed at
    with the path it had before. None when an omission has no clause number of its own."""
    found = []
    for marker in sorted([*OMISSION.finditer(text), *MOVED_CLAUSE.finditer(text)], key=lambda match: match.start()):
        line_start = text.rfind("\n", 0, marker.start()) + 1
        line, tail = text[line_start:marker.start()], text[marker.end():].split("\n", 1)[0]
        if tail.strip() or "하" in marker[0]:
            return None
        if run := CLAUSE_LINE.match(line):
            levels = {}
            for _, labels, _ in clauses(text[:line_start]):
                levels = {label_level(label): label for label in labels}
            parents, labels = re.findall(LABEL, run[1]), label_run(run[2], run[3])
            if labels is None:
                return None
            for parent in parents:
                levels = {depth: label for depth, label in levels.items() if depth < label_level(parent)}
                levels[label_level(parent)] = parent
            above = tuple(label for depth, label in sorted(levels.items()) if depth < label_level(labels[0]))
            start = line_start + len(line) - len(line.lstrip())
            found.append((start, marker.end(), above if parents else None, [(above + (label,),) * 2 for label in labels]))
            continue
        before = list(clauses(text[:marker.start()]))
        if not before or line.strip() != before[-1][1][-1]:
            return None
        path = before[-1][1]
        earlier = path if not (moved := MOVED_CLAUSE.fullmatch(marker[0])) else path[:-1] + (moved[1],)
        found.append((before[-1][0].start(1), marker.end(), None, [(path, earlier)]))
    # "가. <현행과 같음>" above printed or omitted clauses of its own leaves out only the heading line.
    deeper = {labels for _, labels, _ in clauses(text)} | {path for *_, places in found for path, _ in places}
    return [(start, end, places[0][0], []) if not above and len(places) == 1 and places[0][0] == places[0][1]
            and any(path[:len(places[0][0])] == places[0][0] != path for path in deeper)
            else (start, end, above, places) for start, end, above, places in found]


def clause_spans(text):
    """Where each clause path begins, where its own clauses begin and where it ends, for paths used once."""
    nodes, spans, repeated = list(clauses(text)), {}, set()
    for index, (match, labels, level) in enumerate(nodes):
        end = next((other.start() for other, _, depth in nodes[index + 1:] if depth <= level), len(text))
        inner = nodes[index + 1][0].start() if index + 1 < len(nodes) and nodes[index + 1][0].start() < end else end
        if labels in spans:
            repeated.add(labels)
        spans[labels] = (match.start(1), inner, end)
    return {path: span for path, span in spans.items() if path not in repeated}


def nearly_same(shown, held):
    """The same numbers in the same order and at least 95% of the same letters."""
    shown, held = body_key(shown), body_key(held)
    return (re.findall(r"\d+", shown) == re.findall(r"\d+", held)
            and SequenceMatcher(None, shown, held, autojunk=False).ratio() >= .95)


def fill_remainder(old, new, prior):
    """Complete a text that ends in "<이하 현행과 같음>" with what follows the same line in the held edition."""
    if not prior or OMISSION.search(prior):
        return None
    old, prior = NEW_TEXT_MARK.sub("", old).rstrip(), even_layout(prior)
    endings = [list(OMISSION.finditer(text)) for text in (old, new.rstrip())]
    if any(len(found) != 1 or "하" not in found[0][0] or found[0].end() != len(text)
           for found, text in zip(endings, (old, new.rstrip()))):
        return None
    printed = even_layout(old[:endings[0][0].start()]).rstrip()
    last = body_key(printed.rsplit("\n", 1)[-1])
    places = [line.end() for line in re.finditer(r"(?m)^.+$", prior) if last and body_key(line[0]) == last]
    if len(places) != 1 or not nearly_same(printed, prior[:places[0]]) or not prior[places[0]:].strip():
        return None
    return new[:endings[1][0].start()].rstrip() + "\n" + prior[places[0]:].strip("\n")


def fill_by_clause_number(old, new, prior):
    """Fill the clauses an amendment leaves out with the held edition's clauses of the same number.

    The old column may differ from the held edition in spelling or mark a place where text is added.
    What both print must be nearly the same, and every clause left out must be one that the old
    column prints or also leaves out.
    """
    if not prior or OMISSION.search(prior):
        return None
    old, new, prior = map(marks_as_labels, (NEW_TEXT_MARK.sub("", NEW_CLAUSE_PLACE.sub("", old)), new,
                                             even_layout(prior)))
    if re.match(r"\s*1\.", new) and not re.search(r"(?m)^\s*1\.", old) and re.search(r"(?m)^\s*2\.", old):
        old = "1. " + old.lstrip()  # The old column printed "2." but dropped the "1." above it.
    hidden, kept = numbered_omissions(old), numbered_omissions(new)
    if hidden is None or not kept:
        return None
    held = clause_spans(prior)
    left_out = {earlier for *_, places in hidden for _, earlier in places}
    sources = [earlier for *_, places in kept for _, earlier in places]
    headings = {heading for *_, heading, _ in [*hidden, *kept] if heading}
    printed = {labels for _, labels, _ in clauses(old)}
    ending = [cuts[-1][3][-1][1] for cuts, text in ((hidden, old), (kept, new))
              if cuts and cuts[-1][3] and not text[cuts[-1][1]:].strip()]
    if len(ending) == 2 and ending[0] == ending[1] and len(ending[0]) == 1 and ending[0] in held:
        # Both columns stop at the same clause, so the clauses the held edition has after it are left out as well.
        held[ending[0]] = (*held[ending[0]][:2], len(prior))
    if (not {*left_out, *sources, *headings} <= held.keys() or not left_out <= set(sources)
            or not set(sources) - left_out <= printed):
        return None

    def heading(path):
        return held[path][:2]

    def without(text, cuts):
        for begin, end in sorted(cuts, reverse=True):
            text = text[:begin] + "\n" + text[end:]
        return text

    if not nearly_same(without(old, [(begin, end) for begin, end, *_ in hidden]),
                       without(prior, [(held[path][0], held[path][2]) for path in left_out]
                               + [heading(path) for *_, path, _ in hidden if path])):
        return None
    result = new
    for begin, end, above, places in reversed(kept):
        parts = [prior[slice(*heading(above))].strip()] if above else []
        for path, earlier in places:
            start, _, stop = held[earlier]
            parts.append(path[-1] + prior[start + len(earlier[-1]):stop].rstrip())
        result = result[:begin] + "\n ".join(parts) + result[end:]
    paths = [labels for _, labels, _ in clauses(even_layout(result))]
    expected = [path for *_, places in kept for path, _ in places]
    if OMISSION.search(result) or any(paths.count(path) != 1 for path in expected):
        return None
    return labels_as_marks(result)


BARE_LABEL = r"\(?([0-9]+|[가나다라마바사아자차카타파하]|[A-Za-z])"
OPENING_LABELS = re.compile(rf"\s*(?:{BARE_LABEL}\s*(?:[.)]|(?=[~∼～]))\s*[~∼～]?\s*)+")


def opening_labels(line):
    """The clause numbers a line opens with, and what follows them: "가. ~ 다. <생략>" opens with 가 and 다."""
    opening = OPENING_LABELS.match(line)
    return (re.findall(BARE_LABEL + r"\s*(?=[.)~∼～])", opening[0]), line[opening.end():]) if opening else ([], line)


def shows_lines(shown, full):
    """Whether the full text has every line of a comparison column in order, and every clause that the column leaves out."""
    letters, starts, position = "", [], 0
    shown, full = (BODY_LAYOUT.sub("", text) for text in (shown, full))
    for line in full.splitlines():
        at = len(letters)
        for label in opening_labels(line)[0]:
            starts.append((at, label))
        letters += compact(line)
    for line in shown.splitlines():
        labels, rest = opening_labels(line) if (left_out := OMISSION.search(line)) else ([], line)
        for label in labels:
            position = next((at + 1 for at, held in starts if at >= position and held == label), None)
            if position is None:
                return False
        text = compact(OMISSION.sub("", rest))
        if text and (position := letters.find(text, position) + len(text)) < len(text):
            return False
    return True


def replace_changed_lines(old, new, prior):
    """The two columns leave out the same clauses and differ in a few lines. Only those lines of the held edition change.

    A clause missing from the new column is not withdrawn: "(좌 동)" below it covers it, and a withdrawn one says so."""
    if not prior or OMISSION.search(prior):
        return None
    old = NEW_TEXT_MARK.sub("", old)
    before, after = ([(line, compact(OMISSION.sub("<>", line))) for line in text.splitlines() if line.strip()]
                     for text in (old, new))
    numbers = iter(re.findall(r"\d+", prior))
    if letters_shown(old, prior)[0] < .95 or not all(
            number in numbers for line, key in before if "<>" not in key for number in re.findall(r"\d+", line)):
        return None
    held = [(at, key) for at, letter in enumerate(prior) if (key := compact(letter))]
    letters, changes = "".join(key for _, key in held), []
    for kind, first, last, start, stop in SequenceMatcher(
            None, [key for _, key in before], [key for _, key in after], autojunk=False).get_opcodes():
        if kind == "equal":
            continue
        gone, put = before[first:last], [line for line, _ in after[start:stop]]
        shown = "".join(key for _, key in gone or before[first - 1:first])  # An added line follows the one above it.
        dropped = {label for line, _ in gone for label in opening_labels(line)[0]} - {
            label for line in put for label in opening_labels(line)[0]}
        if (not shown or letters.count(shown) != 1 or dropped or not put
                or any("<>" in key for _, key in gone + after[start:stop])):
            return None
        at = letters.index(shown)
        begin, end = held[at][0], held[at + len(shown) - 1][0] + 1
        changes.append((begin, end, "\n".join(put).strip()) if gone else (end, end, "\n" + "\n".join(put)))
    for begin, end, text in reversed(changes):
        prior = prior[:begin] + text + prior[end:]
    return prior if changes and not OMISSION.search(prior) and shows_lines(new, prior) else None


def shows_printed_clauses(new, full):
    """Whether the filled text prints everything the new column prints, in the same order, from start to end."""
    new, full = marks_as_labels(new), marks_as_labels(full)
    ending = list(OMISSION.finditer(new))
    cuts = numbered_omissions(new) or [(mark.start(), mark.end()) for mark in ending if "하" in mark[0]]
    bounds = zip([0, *(end for _, end, *_ in cuts)], [*(begin for begin, *_ in cuts), len(new)])
    pieces, full = [body_key(new[begin:end]) for begin, end in bounds], body_key(full)
    position = 0
    for piece in pieces:
        found = full.find(piece, position)
        if found < 0:
            return False
        position = found + len(piece)
    return bool(cuts) and full.startswith(pieces[0]) and full.endswith(pieces[-1])


def corroborates_successor(entry, previous, following):
    old, new = entry["old_text"], entry["new_text"]
    before = previous["text"]
    after = following["old_text"]
    patch = apply_clause_patch(old, new, before)
    if patch is not None:
        return body_key(patch) == body_key(after)
    if (entry["source"]["notice_no"], previous["source"]["notice_no"], following["source"]["notice_no"]
            ) != ("2024-159", "2021-266", "2026-234"):
        return False

    old_reference = "다277수술중근적외선인도시아닌그린비디오혈관조영술"
    new_reference = old_reference.replace("다277", "다277가", 1)
    baseline = body_key(before).replace("수기료는‘", "").replace("인정함-다음-", "인정함.-다음-")
    return (old_reference in body_key(old) and new_reference in body_key(new)
            and baseline.replace(old_reference, new_reference, 1) == body_key(after))


ANNEX_OMISSION = re.compile(
    r"(?:(?:\(\d+\)|[가-힣0-9]+[.)]?)\s*~\s*(?:\(\d+\)|[가-힣0-9]+[.)])\s*)?"
    rf"(?:{OMISSION.pattern}|<현\s*행\s*으\s*로\s*유\s*지>)")


def annex_matches(template, text):
    if not text or ANNEX_OMISSION.search(text):
        return False
    chunks = [body_key(chunk) for chunk in ANNEX_OMISSION.split(template)]
    full = body_key(text)
    if len(chunks) == 1:
        return bool(full and full == chunks[0])
    if not any(re.search(r"[가-힣A-Za-z]", chunk) for chunk in chunks):
        return False
    if not full.startswith(chunks[0]) or not full.endswith(chunks[-1]):
        return False
    cursor = len(chunks[0])
    limit = len(full) - len(chunks[-1])
    if cursor > limit:
        return False
    for chunk in chunks[1:-1]:
        if chunk:
            position = full.find(chunk, cursor, limit)
            if position < 0:
                return False
            cursor = position + len(chunk)
    return True


ANNEX_REMAINDER = re.compile(r"<이\s*하\s*(?:생\s*략|현\s*행\s*과\s*같\s*음)>")


INLINE_DELETION = re.compile(r"<삭\s*제>")


NESTED_TABLE = re.compile(r"(?m)^\[표\][ \t]*$")


ANNEX_CLAUSE_RANGE = re.compile(rf"(?m)^[ \t]*({LABEL})\s*~\s*({LABEL})\s*(?:{OMISSION.pattern})")


def nested_cells(table):
    return [[re.sub(r"(?<=[가-힣]),(?=[가-힣])", "", body_key(cell)) for cell in row.split(" | ")]
            for row in table.strip().splitlines()]


def remove_confirmed_deletions(old, new):
    if not INLINE_DELETION.search(new):
        return new
    for marker in reversed(list(INLINE_DELETION.finditer(new))):
        preceding = list(clauses(new[:marker.start()]))
        if not preceding:
            return None
        match, path, _ = preceding[-1]
        old_span = clause_span(old, path)
        new_span = clause_span(new, path)
        if old_span is None or new_span is None:
            return None


        begin = max(match.start(), new.rfind("\n", 0, marker.start()) + 1)
        end = new.find("\n", marker.end(), new_span[1])
        end = new_span[1] if end < 0 else end
        left, right = body_key(new[begin:marker.start()]), body_key(new[marker.end():end])
        if not left or not right or not re.search(re.escape(left) + r"\([^()<>]+\)" + re.escape(right),
                                                  body_key(old[slice(*old_span)])):
            return None
        new = new[:marker.start()] + new[marker.end():]
    return new


def operative_annex_matches(entry, text):
    new = remove_confirmed_deletions(entry["old_text"], entry["new_text"])
    if new is None or not text or ANNEX_REMAINDER.search(text) or INLINE_DELETION.search(text):
        return False


    expected, *expected_tables = NESTED_TABLE.split(new)
    actual, *actual_tables = NESTED_TABLE.split(text)
    if not expected_tables and actual_tables:

        return annex_matches(new, text)
    if len(expected_tables) != len(actual_tables):
        return False
    if any(nested_cells(before) != nested_cells(after)
           for before, after in zip(expected_tables, actual_tables)):
        return False
    remainder = ANNEX_REMAINDER.search(expected)
    if remainder:

        prefix = expected[:remainder.start()]
        nodes = list(clauses(prefix))
        if (expected[remainder.end():].strip() or not nodes or
                prefix[nodes[-1][0].end():].strip() or not clause_span(actual, nodes[-1][1])):
            return False
        expected = ANNEX_REMAINDER.sub("<현행과 같음>", expected)
    if expected_tables:
        actual_labels = [labels for _, labels, _ in clauses(actual)]
        for match in ANNEX_CLAUSE_RANGE.finditer(expected):
            first, last = match.groups()
            if not any(last == later[-1] and earlier[:-1] == later[:-1]
                       for index, earlier in enumerate(actual_labels) if earlier[-1] == first
                       for later in actual_labels[index + 1:]):
                return False
    return annex_matches(expected, actual)


CLAUSE_RANGE_LINE = re.compile(r"(?m)^[ \t]*(?:\(?[0-9가-힣A-Za-z]+[.)][ \t]*)+(?:[~∼][ \t]*(?:\(?[0-9가-힣A-Za-z]+[.)][ \t]*)+)?$")


ANY_LABEL = r"\(?(?:[0-9]+|[가나다라마바사아자차카타파하]|[A-Za-z])[.)]"
CLAUSE_OPENING = re.compile(rf"\s*{ANY_LABEL}(?:\s*[~∼]?\s*{ANY_LABEL})*")
DROPPED_CLAUSE = re.compile(r"(?m)^.*<\s*삭\s*제\s*>[ \t]*$")


def lacks_main_clause(entry, text):
    """The annex of a notice sometimes stops before a main clause that the comparison lists as unchanged."""
    printed, held = (set(re.findall(rf"(?m)^[ \t]*([{KOREAN_ORDER}])[ \t]?\.", part))
                     for part in (DROPPED_CLAUSE.sub("", entry["new_text"]), text))
    return not printed <= held


def clause_labels(text):
    """Every clause number that opens a line or a table column."""
    return {label.strip("().") for part in re.split(r"[\n|]", text)
            if (opening := CLAUSE_OPENING.match(part)) for label in re.findall(ANY_LABEL, opening[0])}


def printed_lines(text):
    """The wording a text prints, line by line, without omission marks, clause marks and bare clause numbers."""
    text = re.sub(r"<\s*(?:신\s*설|삭\s*제)\s*>", "\n", BODY_LAYOUT.sub("\n", OMISSION.sub("\n", text)))
    return [re.sub(r"[^\w]|_", "", line).casefold() for line in CLAUSE_RANGE_LINE.sub("", text).splitlines()]


def shown_share(part, text):
    """How much of the wording that a comparison column prints is in the text, by letters and digits."""
    printed, whole = printed_lines(part), "".join(printed_lines(text))
    return sum(len(line) for line in printed if line in whole) / (sum(map(len, printed)) or 1)


def letters_shown(part, text):
    """The share of the printed letters that the text has, run by run, and how many letters are printed.

    Unlike shown_share, one changed word does not discard its whole line."""
    whole, shown, printed = "".join(printed_lines(text)).replace("ᆞ", ""), 0, 0
    for line in printed_lines(part):
        line = line.replace("ᆞ", "")
        printed += len(line)
        shown += len(line) if line in whole else sum(
            block.size for block in SequenceMatcher(None, line, whole, autojunk=False).get_matching_blocks()
            if block.size >= 6)
    return shown / (printed or 1), printed


def replace_shown_part(old, new, prior):
    """The comparison prints one part of a criterion and no omission mark. What it does not print did not change."""
    held = [(at, key) for at, letter in enumerate(prior) if (key := compact(letter))]
    letters, shown = "".join(key for _, key in held), compact(NEW_TEXT_MARK.sub("", old))
    if len(shown) < 20 or letters.count(shown) != 1:
        return None
    before, after = letters.split(shown)
    if len(before + after) < 20 or any(len(part) > 3 and part in compact(new) for part in (before, after)):
        return None
    start = len(before)
    end = start + len(shown) - 1
    return prior[:held[start][0]] + new.strip() + prior[held[end][0] + 1:]


def annex_completes(entry, text):
    """The annex row holds what the comparison prints and more, so the comparison shows only a part of the enacted wording."""
    if not text or OMISSION.search(text) or ANNEX_REMAINDER.search(text) or INLINE_DELETION.search(text):
        return False
    if not clause_labels(DROPPED_CLAUSE.sub("", entry["new_text"])) <= clause_labels(text):
        return False
    shown = "".join(printed_lines(entry["new_text"]))
    return shown_share(entry["new_text"], text) >= 0.95 and any(
        line not in shown for line in printed_lines(text) if len(line) > 3)


LINE_LABELS = re.compile(rf"[ \t]*(?:(?:{ANY_LABEL}|[①-⑳㉠-㉻➀-➉※▪•○●◦◯◎□■◆▶*]|[-–―·ㆍ∙‧](?=\s))[ \t]*)+")


def line_words(line):
    """The labels that open a line, and its letters and digits."""
    line = re.sub(r"<\s*(?:신\s*설|삭\s*제|추\s*가|변\s*경)\s*>", "", line)
    opening = LINE_LABELS.match(line)
    return opening[0] if opening else "", re.sub(r"[^\w]|[_ㆍᆞ]", "", line[opening.end() if opening else 0:]).casefold()


def body_letters(text):
    return re.sub(r"[^\w]|[_ㆍᆞ]", "", body_key(text))


def lines_of_words(text):
    return [line_words(line) for line in BODY_LAYOUT.sub("", OMISSION.sub("", text)).splitlines()]


def words_of(text):
    return "".join(words for _, words in lines_of_words(text))


def lost_words(text, annex):
    """The stretches of 30 letters or more that a text has and the annex has not."""
    left, right = words_of(text), words_of(annex)
    return [left[start:end] for kind, start, end, _, _ in SequenceMatcher(None, left, right, autojunk=False).get_opcodes()
            if kind in {"delete", "replace"} and end - start >= 30]


def lost_clauses(before, after):
    """The numbered lines of one text of which the other has less than half."""
    kept = words_of(after)
    return [words for opening, words in lines_of_words(before)
            if opening and len(words) >= 6 and words not in kept and letters_shown(words, after)[0] < 0.5]


def enacted_text(entry, held=""):
    """The annex prints the wording that the notice enacts. The comparison beside it may shorten a sentence, carry a
    drafting note or a typing error, or leave out what did not change. Numbers that the word processor generates are
    missing from some annex lines, so those come from the same line of the comparison or of the text we hold.
    None when the two agree or the annex is not whole."""
    text, printed = entry.get("operative_text"), entry["new_text"]
    if (not text or any(mark.search(text) for mark in (OMISSION, ANNEX_REMAINDER, INLINE_DELETION))
            or lacks_main_clause(entry, text) or lost_words(printed, text)):
        return None
    if OMISSION.search(printed):
        # What the comparison calls unchanged has to stand in the annex too.
        if not held or body_letters(held) == body_letters(text) or any(
                letters_shown(part, entry["old_text"])[0] < 0.8 for part in lost_words(held, text) + lost_clauses(held, text)):
            return None
    elif not INLINE_DELETION.search(printed) and (
            body_letters(printed) == body_letters(text) or words_of(printed) == words_of(text)):
        return None
    labels, repeated = {}, set()
    for source in (held, printed):
        openings = {}
        for opening, words in lines_of_words(source):
            openings.setdefault(words, []).append(opening)
        labels.update((words, found[0]) for words, found in openings.items() if words)
        # The same words under two clauses, once without a number, do not tell which number is missing.
        repeated |= {words for words, found in openings.items() if len(found) > 1}
    labels = {words: opening for words, opening in labels.items() if words not in repeated}
    lines = []
    for line in text.splitlines():
        opening, words = line_words(line)
        if words and not opening and (label := labels.get(words)):
            line = f"{label.rstrip()} {line.lstrip()}"
        lines.append(line)
    return "\n".join(lines)


QUOTED_REPLACEMENT = re.compile(r'“([^”]+)”(?:을|를)\s*“([^”]+)”(?:으)?로\s*한다')


def instruction_patch(entry, previous, instructions):
    if not previous or previous["source"].get("partial") or previous["source"].get("end_unknown"):
        return None
    candidates = [(inst, match) for inst in instructions
                  if compact(entry["제목"]) in compact(inst["text"])
                  and (match := QUOTED_REPLACEMENT.search(inst["text"]))]
    if len(candidates) != 1:
        return None
    inst, match = candidates[0]
    old, new = match.groups()
    before = previous["text"]
    if before.count(old) != 1 or compact(new) not in compact(entry["new_text"]):
        return None
    patched = before.replace(old, new, 1)
    if annex_matches(entry["new_text"], patched):
        return patched, {"clause_evidence": dict(entry["source"], locator={"instruction": inst["ordinal"]}),
                         "patch_method": "operative_instruction"}
    return None


def clause_span(text, target):
    nodes = list(clauses(text))
    indices = [i for i, (_, path, _) in enumerate(nodes) if path == target]
    if len(indices) != 1:
        return None
    i = indices[0]
    match, _, level = nodes[i]
    end = next((later.start() for later, _, depth in nodes[i + 1:] if depth <= level), len(text))
    return match.start(), end
