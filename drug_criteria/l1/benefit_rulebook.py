"""A notice that prints the whole rule shows every criterion in force on its day. Check the held criteria against it."""
import re
import unicodedata
from collections import defaultdict

from drug_criteria.l1.benefit_patch import letters_shown
from drug_criteria.l1.benefit_records import flag_uncertainty, item_id, item_key, key_text, make_revision, record_issue
from drug_criteria.parsing.benefit import instruction_title


def rulebooks(documents):
    return sorted(({"effective": document["version"]["시행일자"], **document["rulebook"]}
                   for document in documents if document.get("rulebook")), key=lambda book: book["effective"])


def place_key(path, title):
    """The part of the rule and the title. A chapter is numbered 4. in one edition and 제4장 in another."""
    return key_text(path[0]).split(".")[0] if path else "", key_text(instruction_title(title))


def claimed_ids(events):
    """The id a criterion gets from the first amendment that names it, so that a whole rule does not rename it."""
    claims = defaultdict(dict)
    for event in events:
        entry = event[4]
        identity = entry["old_identity"] or entry
        claims[place_key(identity["path"], identity["제목"])].setdefault(
            key_text(identity["항목"]), item_key(identity))
    return claims


def claimed_key(claims, row):
    items = claims.get(place_key(row["path"], row["제목"]), {})
    if len(items) == 1:
        return next(iter(items.values()))
    return items.get(key_text(row["항목"]), item_key(row))


def letters(text):
    """The letters and digits alone. Two prints of one text differ in dots, dashes and blanks."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text))


def open_editions(histories):
    held = defaultdict(list)
    for history in histories.values():
        if history and history[-1]["status"] == "in_force":
            held[place_key(history[-1]["path"], history[-1]["title"])].append(history)
    return held


def retitled(groups, taken, printed, row):
    """The criterion that a later rule prints under another title: the same part, start day and wording."""
    words, part = letters(row["text"]), place_key(row["path"], "")[0]
    found = [history for (chapter, title), histories in groups.items() if chapter == part and (chapter, title) not in printed
             for history in histories
             if history[-1]["item_id"] not in taken and row["start"] and history[-1]["valid_from"] == row["start"]
             and letters_shown(row["text"], history[-1]["text"])[0] > 0.9 and letters_shown(history[-1]["text"], row["text"])[0] > 0.9]
    exact = [history for history in found if letters(history[-1]["text"]) == words]
    return exact if len(exact) == 1 else found if len(found) == 1 else []


def printed_edition(identifier, book, row):
    source = dict(book["source"], locator=row["locator"], item=row["항목"], baseline_origin="rulebook",
                  enacted_by=row["notice"], earlier_history_unknown=True)
    if not row["start"]:
        source["start_unknown"] = True
    return make_revision(identifier, row, row["start"], row["text"], "baseline", source)


def apply_rulebook(book, histories, aliases, claims, issues):
    """Add what the rule prints and we do not hold, complete what we hold in part, and report where the words differ."""
    held, seen = open_editions(histories), set()
    printed = {place_key(row["path"], row["제목"]) for row in book["rows"]}
    for row in book["rows"]:
        if row["start"] and row["start"] > book["effective"]:
            # The rule already prints a criterion that starts later. Its amendment brings it.
            continue
        found = held.get(place_key(row["path"], row["제목"]), [])
        if len(found) > 1:
            found = [history for history in found
                     if key_text(history[-1]["source"].get("item") or "") == key_text(row["항목"])]
        entry = dict(row, source=dict(book["source"], locator=row["locator"]))
        if len(found) > 1:
            record_issue(issues, entry, "전문의 기준과 같은 제목의 이력이 여럿임")
            continue
        found = found or retitled(held, seen, printed, row)
        if not found:
            key = claimed_key(claims, row)
            identifier = item_id(key)
            if histories.get(identifier):
                record_issue(issues, entry, "전문에 있는 기준의 이력이 이미 끝나 있음", item_id=identifier)
                continue
            histories[identifier].append(printed_edition(identifier, book, row))
            aliases[key] = aliases[item_key(row)] = identifier
            seen.add(identifier)
            continue
        history = found[0]
        held_edition, identifier = history[-1], history[-1]["item_id"]
        seen.add(identifier)
        aliases.setdefault(item_key(row), identifier)
        source, start = held_edition["source"], held_edition["valid_from"]
        same = letters(held_edition["text"]) == letters(row["text"])
        details = {"item_id": identifier, "revision_id": held_edition["revision_id"]}
        if start is None or same and source.get("baseline_origin") == "rulebook":
            history[-1] = dict(printed_edition(identifier, book, row), supersedes=held_edition["supersedes"])
        elif same:
            continue
        elif row["start"] and row["start"] > start:
            held_edition["valid_to"] = row["start"]
            history.append(dict(printed_edition(identifier, book, row), supersedes=held_edition["revision_id"]))
            record_issue(issues, entry, "전문에서만 확인한 개정", **details)
        elif source.get("partial") or source.get("end_unknown"):
            complete = {key: value for key, value in source.items()
                        if key not in {"partial", "unresolved", "end_unknown", "unverified_from"}}
            identity = {"제목": held_edition["title"], "path": held_edition["path"]}
            history[-1] = dict(make_revision(identifier, identity, start, row["text"], held_edition["action"], dict(
                complete, completed_from=dict(book["source"], locator=row["locator"]))),
                supersedes=held_edition["supersedes"])
            record_issue(issues, entry, "전문으로 기준 본문을 보완함", **details)
        else:
            record_issue(issues, entry, "전문과 기준 본문의 문구가 다름",
                         agreement=round(letters_shown(row["text"], held_edition["text"])[0], 3), **details)
    printed_text = {(place_key(row["path"], "")[0], letters(row["text"])) for row in book["rows"]
                    if len(letters(row["text"])) >= 40}
    for history in [history for group in held.values() for history in group]:
        tail = history[-1]
        if (len(history) == 1 and tail["item_id"] not in seen and tail["source"].get("baseline_origin") == "rulebook"
                and (place_key(tail["path"], "")[0], letters(tail["text"])) in printed_text):
            # The earlier rule printed one criterion under two titles; this one prints its words once.
            record_issue(issues, {"source": tail["source"]}, "전문이 같은 문구를 다른 제목으로 한 번만 실음",
                         item_id=tail["item_id"], revision_id=tail["revision_id"])
            del histories[tail["item_id"]]
            for key in [key for key, identifier in aliases.items() if identifier == tail["item_id"]]:
                del aliases[key]
            continue
        if history[-1]["item_id"] not in seen and (history[-1]["valid_from"] or "0") <= book["effective"]:
            if history[-1]["source"].get("baseline_origin") == "rulebook":
                # An earlier rule printed it, this one does not, and no notice says when it ended.
                flag_uncertainty(history[-1], book["effective"])
            record_issue(issues, {"source": dict(book["source"], locator={})}, "전문에서 찾지 못한 기준",
                         item_id=history[-1]["item_id"], revision_id=history[-1]["revision_id"])
