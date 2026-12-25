"""Numbered lists under a fee group, such as the genes of 나583. A notice prints only the numbers it adds or changes."""
import re

from drug_criteria.l1.benefit_patch import compact

_GROUP = re.compile(r"(?m)^[ \t]*[가나다라마바사아자차카타파하](?:\(\d\))?[ \t]*주?[ \t]*\.")
_KEPT = r"[<(〈]?\s*(?:생\s*략|현행\s*(?:과\s*(?:같음|동일)|유지))\s*[>)〉]?"
_RANGE = re.compile(rf"\((\d\d)\)?\s*[~∼-]\s*\(?(\d\d)\)\s*{_KEPT}")
_ONE = re.compile(rf"\((\d\d)\)\s*{_KEPT}")
_ITEM = re.compile(r"\((\d\d)\)\s*")
_ADDED_LINE = re.compile(r"\n[ \t]*[<〈＜]\s*신\s*설\s*[>〉＞][ \t]*(?=\n|$)")
_ADDED = re.compile(r"[<〈＜]\s*신\s*설\s*[>〉＞]")


def _place(heading):
    """나. 중합효소연쇄반응-확장 (1) … 주. … is note of 나(1)."""
    letters = compact(heading)
    number = re.search(r"\((\d)\)", heading)
    return letters[:1], number[1] if number else "", bool(re.search(r"(?m)(?:^|[\s-])주\.", heading) or letters[1:2] == "주")


def groups(text):
    """[heading, place, {number: [start, end, text]}, kept (first, last) ranges] in the order printed. None when a cell has
    words outside its numbers, or numbers under a heading that cannot be read."""
    pipes, found = [at for at, letter in enumerate(text) if letter == "|"], []
    starts = []
    for order, pipe in enumerate(pipes):
        floor = pipes[order - 1] + 1 if order else 0
        marks = [match.start() for match in _GROUP.finditer(text, floor, pipe)]
        starts.append(marks[-1] if marks else text.rfind("\n", floor, pipe) + 1 or floor)
    for order, pipe in enumerate(pipes):
        end = starts[order + 1] if order + 1 < len(pipes) else len(text)
        heading, cell = text[starts[order]:pipe].strip(), text[pipe + 1:end]
        named = bool(_GROUP.match(heading))
        if not named and heading.strip("[]표 \n"):
            if _ITEM.search(cell):
                return None
            continue
        kept = [(int(first), int(last)) for first, last in _RANGE.findall(cell)]
        rest = _RANGE.sub(lambda match: " " * len(match[0]), cell)
        kept += [(int(number), int(number)) for number in _ONE.findall(rest)]
        rest = _ONE.sub(lambda match: " " * len(match[0]), rest)
        marks, items = list(_ITEM.finditer(rest)), {}
        if named and _ADDED.sub("", rest[:marks[0].start() if marks else len(rest)]).strip():
            return None  # Words that belong to no number would be lost.
        for at, mark in enumerate(marks):
            stop = marks[at + 1].start() if at + 1 < len(marks) else len(rest)
            printed = rest[mark.start():stop]
            if new := _ADDED.search(printed):
                if _ADDED.sub("", printed[new.start():]).strip("[]표 \n"):
                    return None
                printed = printed[:new.start()]
            printed = re.sub(r"\n\s*\[표\]\s*$", "", printed).rstrip(" \n,")
            begin = pipe + 1 + mark.start()
            items[int(mark[1])] = [begin, begin + len(printed), text[begin:begin + len(printed)]]
        # A row may repeat the heading above it, or leave it out.
        if found and (not named or compact(found[-1][0]) == compact(heading)):
            found[-1][2].update(items)
            found[-1][3].extend(kept)
        elif named:
            found.append([heading, _place(heading), items, kept])
        elif items or kept:
            return None
    return found


def _group_of(heading, place, held):
    """The held group with this heading. A notice may add the English name, which is no question when the place has one group."""
    same = [group for group in held if group[1] == place]
    exact = [group for group in same if compact(group[0]) == compact(heading)]
    return exact[-1] if exact else same[0] if len(same) == 1 else None


def patch_list(old, new, prior):
    """The held list with the numbers of the new column. Nothing is guessed: what the notice leaves as it was has to be there,
    what it prints of the old list has to be the same, and an added number has to be the next one."""
    before, after, held = groups(old), groups(new), [group for group in groups(prior) or () if group[2]]
    if before is None or not after or not held or len(before) > len(after) or not all(items or kept for _, _, items, kept in after):
        return None
    prior = _ADDED_LINE.sub("", prior)
    held = [group for group in groups(prior) if group[2]]
    changes = []
    for order, (heading, place, items, kept) in enumerate(after):
        printed = before[order] if order < len(before) else None
        there = [group for group in held if group[1] == place]
        numbers = {number: span for group in there for number, span in group[2].items()}
        if any(number not in numbers for first, last in kept for number in range(first, last + 1)):
            return None
        was = printed[2] if printed and printed[1] == place else {}
        if any(number not in numbers or compact(numbers[number][2]) != compact(text) for number, (_, _, text) in was.items()):
            return None
        fresh = {number: text for number, (_, _, text) in items.items()}
        if any(number not in fresh and not any(first <= number <= last for first, last in kept) for number in was):
            return None
        if not there or place[2] and not was and not kept:
            # A note group is new as a whole. It follows the group it belongs to.
            above = [group for group in held if group[1][:2] == place[:2]]
            if not above or sorted(fresh) != list(range(1, len(fresh) + 1)):
                return None
            end = max(span[1] for group in above for span in group[2].values())
            changes.append((end, end, f"\n{heading} | " + "\n".join(fresh[number] for number in sorted(fresh))))
            continue
        if was and place[2] and compact(printed[0]) != compact(heading):
            at = prior.index(there[-1][0])
            changes.append((at, at + len(there[-1][0]), heading))
        group, following = _group_of(heading, place, held), max(numbers) + 1
        if group is None:
            return None
        for number in sorted(fresh):
            if number in numbers:
                if number not in was:
                    return None
                if compact(fresh[number]) != compact(numbers[number][2]):
                    changes.append((*numbers[number][:2], fresh[number]))
            elif number != following:
                return None
            else:
                end = max(span[1] for span in group[2].values())
                changes.append((end, end, "\n" + fresh[number]))
                following += 1
    if not changes or sum(len(group[2]) for group in after) >= sum(len(group[2]) for group in held) and not any(group[3] for group in after):
        return None  # The new column prints the whole list itself.
    text = prior
    for at, (begin, end, put) in sorted(enumerate(changes), key=lambda change: (change[1][0], change[1][1], change[0]), reverse=True):
        text = text[:begin] + put + text[end:]
    return text


def shows_list(new, full):
    """Every number the new column prints stands in the full list with the same words, under the same place."""
    held, printed = groups(full), groups(new)
    return bool(held and printed) and all(
        any(place == group[1] and number in group[2] and compact(group[2][number][2]) == compact(text) for group in held)
        for _, place, items, _ in printed for number, (_, _, text) in items.items())
