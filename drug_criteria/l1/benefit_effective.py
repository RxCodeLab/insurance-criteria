import re
from difflib import SequenceMatcher

from drug_criteria.l1.benefit_patch import ANNEX_OMISSION, ANNEX_REMAINDER, INLINE_DELETION, body_key, clause_span, clauses
from drug_criteria.l1.benefit_records import key_text
from drug_criteria.parsing.benefit import OMISSION, instruction_title


def scope_key(text):
    # ㆍ becomes ᆞ when the key is made.
    return re.sub("[・･‧ㆍᆞ]", "·", key_text(text))


def uncoded(title):
    return re.sub(r"^[가-힣]{1,3}\d+[가-힣]?", "", instruction_title(title))


FORM = re.compile(r"(?:과|와|및|,)?\[?별지제?[\d-]+호?(?:의\d+)?서식\]?")
CLAUSE_PATH = r"(?:\d+\.|[가-하][.목])(?:\d+[.)]|[가-하][.)]|\(\d+\))*"
ITEM_BOX = re.compile(r"((?!제)[가-힣]\d+(?:-\d+)?[가-힣·]+?)(?:란(?!중)|의?개정)")
# "제2장 검사료 [별표1] 누591 …" is a row of an annex, which the comparison does not list.
ANNEX_ROW = re.compile(r"제\d+장[가-힣]*\[별표\d+\]")
CHAPTER = re.compile(r"([ivx]+\.[가-힣]+?)?(제\d+부[가-힣]*?)?(제\d+장[가-힣]*?)?(?:(?:의|에관한)?개정(?:규정|사항|항목))?[은는]?")


def scope_name(text):
    """Notices write "검사 A의 급여기준" and "검사 A 급여기준" for one criterion."""
    return re.sub(r"의(?=(?:급여|인정|산정|적용)기준)", "", scope_key(text))


def scope_body(scope):
    """What an addendum sentence names besides report forms: nothing when it speaks of forms only."""
    return FORM.sub("", re.sub(r"^(?:다만|단|하고),?", "", scope_name(scope)))


def named_clauses(rest):
    """The clauses listed right after a criterion's name: "중 나목 4) 및 다목 5)의 개정사항" lists two."""
    rest, paths = re.sub(r"^(?:란|의|중|세부인정사항)+", "", rest), []
    while match := re.match(rf"({CLAUSE_PATH})(?:및|,)?", rest):
        paths.append(tuple(label.replace("목", ".") for label in re.findall(r"\(\d+\)|\d+[.)]|[가-하][.)목]", match[1])))
        rest = rest[match.end():]
    return paths


def scope_covers(scope, entry, instructions):
    """None when the sentence does not name the criterion, else the clauses it names: an empty list is all of it."""
    scope = scope_body(scope)
    paths = [scope_key(part) for part in entry["path"]]
    titles = {scope_name(identity["제목"]) for identity in (entry, entry["old_identity"]) if identity}
    item = scope_name(entry["항목"])
    for title in sorted(filter(None, titles), key=len, reverse=True):
        if title in scope:
            return named_clauses(scope[scope.index(title) + len(title):])
    # "가9 중환자실 입원료 중환자실 전담의 급여기준" names one criterion of the item, "가2 입원료 개정규정" names them all.
    code = re.match(r"([가-힣]{1,3})-?(\d+(?:-\d+)?)(?![가-힣\d-])", entry["항목"].strip())
    names = [re.escape(item)] if len(item) >= 6 or re.match(r"[가-힣]{1,3}\d", item) else []
    if code:
        names.append(rf"(?<![가-힣\d]){code[1]}-?{code[2]}(?=란)")
    for name in names if item != "일반사항" else ():
        if match := re.search(rf"{name}(?=,|및|항목|급여기준|란|의?개정|중{CLAUSE_PATH})", scope):
            rest = scope[match.end():]
            if clauses := named_clauses(rest):
                return clauses
            if not re.match(r"란?중", rest):
                return []
    # A table row without its item name: the instruction that amends the criterion prints both.
    if not item and any(name in printed and title in printed for name in ITEM_BOX.findall(scope) for title in filter(None, titles)
                        for printed in (scope_name(instruction["text"]) for instruction in instructions)):
        return []
    names = {uncoded(title) for title in titles}
    if any(len(quoted) >= 8 and quoted in name for name in names
           for quoted in map(uncoded, re.findall(r"[‘“]([^’”]+)[’”]", scope))):
        return []
    if "보조생식술관련" in scope and (any("보조생식술" in title for title in titles) or (
            item.startswith("자641") and any(path.startswith("제9장") for path in paths))):
        return []
    if chapter := CHAPTER.fullmatch(scope):
        section, printed = "".join(paths), "".join(scope_key(instruction["text"]) for instruction in instructions)
        parts = [part for part in chapter.groups() if part]
        if parts and all(part in section for part in parts):
            return []
        # The table may leave out the section that the instructions name.
        if parts and not any(re.match(r"[ivx]+\.", path) for path in paths) and all(part in printed for part in parts) and any(
                title and title in scope_name(instruction["text"]) and parts[-1] in scope_key(instruction["text"])
                for title in titles for instruction in instructions):
            return []
    return None


def speaks_of(article, entry, instructions):
    """An addendum article may leave out "의 급여기준" or the method in brackets of the criterion it names."""
    if scope_covers(article, entry, instructions) is not None:
        return True
    def letters(text):
        return re.sub(r"\W", "", re.sub(r"\[[^\]]*\]", "", text))
    subject = re.sub(r"의?(?:급여|인정|산정|적용)기준$", "", uncoded(letters(entry["제목"])))
    if len(subject) >= 8 and subject in letters(article):
        return True
    # "코로나바이러스감염증-19 검사의 급여기준은" speaks of the screening test (…-19 응급용 선별검사) too.
    named = re.match(r"제\s*\d+\s*조\s*\([^)]*\)\s*([^.,]{4,60}?)의\s*급여기준은", article)
    words = [letters(word) for word in named[1].split()] if named else []
    return len(words) > 1 and len(words[0]) >= 8 and bool(re.fullmatch(".*?".join(map(re.escape, words)), subject))


def names_unread(scope, entries, instructions):
    """A sentence that names no criterion of the notice, or lists several and names one we cannot find, may mean any of them."""
    body = scope_body(scope)
    if (chapter := CHAPTER.fullmatch(body)) and not any(chapter.groups()) or ANNEX_ROW.search(body):
        return False
    listed = re.split(r"(?<=란)(?:및|과|와|,)", body)
    names = [scope, *filter(None, listed)] if len(listed) > 1 else [scope]
    return any(all(scope_covers(name, entry, instructions) is None for entry in entries) for name in names)


def parts_dated(document, entry):
    """The days an addendum gives to some words of a criterion, for the note on its editions: (day, words, start)."""
    start, instructions, parts = effective_plan(document, entry)[0], document.get("instructions", []), {}
    for rule in document.get("effective_rules", []):
        if not (rule.get("partial") or rule.get("postponed") or rule.get("on_issue")):
            continue
        clauses, part = scope_covers(rule["scope"], entry, instructions), rule.get("partial")
        if (clauses is None and part and f'{scope_name(entry["항목"])}란의{scope_key(part)}' in scope_body(rule["scope"])
                and scope_key(part) in scope_key(entry["new_text"])):
            clauses = []  # "일반사항란의 [별표 2]" dates that table in every general criterion that uses it.
        if clauses is None or rule["effective"] == start:
            continue
        words = [part] if part else ["".join(clause) for clause in clauses]
        parts.setdefault(rule["effective"], []).extend(words)
    return [(day, sorted(dict.fromkeys(words)), start) for day, words in sorted(parts.items()) if words]


def effective_plan(document, entry):
    """The day an amendment starts, the clauses that start on days of their own, and the days left open."""
    manifest_date = document["version"]["시행일자"]
    rules = document.get("effective_rules", [])
    # "이 고시는 … 진료분부터 적용한다" says from which care the notice counts, whatever day it took effect.
    defaults = ({rule["effective"] for rule in rules if rule["default"] and rule.get("applies")}
                or {rule["effective"] for rule in rules if rule["default"]})
    default = next(iter(defaults)) if len(defaults) == 1 else manifest_date
    exceptions = [rule for rule in rules if not rule["default"] and rule["effective"] != default
                  and not rule.get("partial") and not rule.get("postponed")]
    alternatives = set(document.get("explicit_start_dates", [])) - {manifest_date}
    if len(defaults) > 1 or alternatives and not rules:
        return default, None, sorted(defaults | alternatives | {manifest_date}), None
    if excluded := [rule for rule in exceptions if re.search(r"제외\s*(?:한|하고)", rule["scope"])]:
        # The sentence dates everything but what it names.
        return default, None, sorted({default, *(rule["effective"] for rule in excluded)}), None
    instructions = document.get("instructions", [])
    matched = [(rule, clauses) for rule in exceptions
               if (clauses := scope_covers(rule["scope"], entry, instructions)) is not None]
    whole = [rule for rule, clauses in matched if not clauses]
    if len({rule["effective"] for rule in whole}) > 1 or whole and len(whole) < len(matched):
        return default, None, sorted({default, *(rule["effective"] for rule, _ in matched)}), None
    if whole:
        return whole[0]["effective"], None, [], whole[0]
    if unknown := [rule for rule in exceptions if names_unread(rule["scope"], document.get("entries", [entry]), instructions)]:
        return default, None, sorted({default, *(rule["effective"] for rule in unknown)}), None
    # A clause that prints its own first day, as in "(’22.1.1.부터 적용)", stays in the text from the start.
    # A clause that counts from the day of issue is in force before the rest of the text: a note says so.
    matched = [(rule, clauses) for rule, clauses in matched if not rule.get("on_issue")]
    deferred = [(rule, clause) for rule, clauses in matched for clause in clauses
                if not ((span := clause_span(entry["new_text"], clause))
                        and re.search(r"\([^()]*부터\s*(?:적용|시행)\s*\)", entry["new_text"][slice(*span)]))]
    return default, deferred or None, [], matched[0][0] if matched else None


def clause_words(clause):
    return re.sub(r"^\s*\(?[0-9가-힣]+[.)]", "", body_key(clause))


def split_effective_text(text, entry, previous, target):
    """The text without what the clause changes, for the days before the clause starts."""
    span = clause_span(text, target)
    if span is None:
        return None
    replacement = ""
    if entry["action"] != "신설":
        prior = previous["text"] if previous else entry["old_text"]
        old_span = clause_span(prior, target)
        if not old_span:
            # The text before may number the clause "(3)" where the new one has "3)".
            prior = re.sub(r"(?m)^([ \t]*)\((\d+)\)", r"\1 \2)", prior)
            old_span = clause_span(prior, target)
        if old_span:
            replacement = prior[slice(*old_span)]
            if OMISSION.search(replacement):
                return None
            replaced, following = clause_words(replacement), text[span[1]:]
            if len(replaced) >= 40 and any(
                    (later := clause_span(following, path[-1:])) and SequenceMatcher(
                        None, replaced, clause_words(following[slice(*later)]), autojunk=False).ratio() >= 0.8
                    for _, path, _ in clauses(following)):
                replacement = ""  # The new clause pushed this one to a later number, where the text still has it.
        elif (target != ("3.",)
              or not re.search(r"(?m)^2\.", text)
              or not entry["old_text"].rstrip().endswith("<신설>")):
            return None
    start, end = span
    if replacement and text[end:].strip() and not replacement.endswith("\n"):
        replacement += "\n"
    return (text[:start] + replacement + text[end:]).strip()


def deferred_comparison(entry, previous, pending):
    if not previous or not pending:
        return entry, []
    adjusted = entry.copy()
    excluded = []
    for operation in pending:
        target = operation["path"]
        if clause_span(previous["text"], target):
            continue
        spans = [clause_span(adjusted[field], target) for field in ("old_text", "new_text")]
        if not all(spans):
            continue
        if not all(OMISSION.fullmatch(adjusted[field][slice(*span)].strip()[len(target[-1]):].strip())
                   for field, span in zip(("old_text", "new_text"), spans)):
            continue
        for field, (start, end) in zip(("old_text", "new_text"), spans):
            adjusted[field] = (adjusted[field][:start] + adjusted[field][end:]).strip()
        excluded.append({"clause": list(target), "effective": operation["effective"],
                         "source": operation["source"]})
    return adjusted, excluded


def prepare_deferred(deferred, text, initial, source, *, alone=True):
    rule, path = deferred
    span = clause_span(text, path)
    if not span:
        return None
    start, end = span
    clause = text[start:end].strip()
    if ANNEX_OMISSION.search(clause) or INLINE_DELETION.search(clause) or ANNEX_REMAINDER.search(clause):
        return None
    source = dict(source, effective_basis=rule)
    return {"path": path, "text": clause, "effective": rule["effective"], "source": source,
            "initial_revision_id": initial["revision_id"] if initial else None,
            "previous_clause": (
                initial["text"][slice(*old_span)].strip()
                if initial and (old_span := clause_span(initial["text"], path)) else None),
            "full_text": text if alone else None,
            "before": next((labels for match, labels, _ in clauses(text) if match.start() >= end), None),
            "after": next((labels for match, labels, _ in reversed(list(clauses(text)))
                           if match.start() < start and labels[:-1] == path[:-1]), None)}


def apply_deferred(operation, tail):
    if operation.get("open_from") and tail and (tail["source"].get("unverified_from") == operation["open_from"]
                                                or tail["text"] == operation["full_text"]):
        return operation["full_text"]  # Only the days before the last clause are open. From now on the whole text counts.
    if (not operation["initial_revision_id"] or not tail or tail["status"] != "in_force"
            or tail["source"].get("end_unknown") or tail["source"].get("partial")):
        return None
    if operation["full_text"] and tail["revision_id"] == operation["initial_revision_id"]:
        return operation["full_text"]
    text, path = tail["text"], operation["path"]
    if span := clause_span(text, path):
        if body_key(text[slice(*span)].strip()) == body_key(operation["text"]):
            return text
        if body_key(text[slice(*span)].strip()) != body_key(operation["previous_clause"] or ""):
            return None
        start, end = span
    elif operation["previous_clause"]:
        return None
    elif operation["before"] and (boundary := clause_span(text, operation["before"])):
        start = end = boundary[0]
    elif operation["after"] and (boundary := clause_span(text, operation["after"])):
        start = end = boundary[1]
    else:
        return None
    return "\n".join(part for part in (text[:start].rstrip(), operation["text"], text[end:].lstrip()) if part)
