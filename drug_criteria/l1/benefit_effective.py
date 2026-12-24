import re

from drug_criteria.l1.benefit_patch import ANNEX_OMISSION, ANNEX_REMAINDER, INLINE_DELETION, body_key, clause_span, clauses
from drug_criteria.l1.benefit_records import key_text
from drug_criteria.parsing.benefit import OMISSION, instruction_title


def scope_key(text):
    return key_text(text).replace("・", "·")


def uncoded(title):
    return re.sub(r"^[가-힣]{1,3}\d+[가-힣]?", "", instruction_title(title))


def scope_matches(scope, entry, instructions):
    scope = scope_key(scope)
    paths = [key_text(part) for part in entry["path"]]
    titles = {scope_key(identity["제목"]) for identity in (entry, entry["old_identity"]) if identity}
    item = key_text(entry["항목"])
    if "보조생식술관련" in scope:
        return any("보조생식술" in title for title in titles) or (
            item.startswith("자641") and any(path.startswith("제9장") for path in paths))
    # "가9 중환자실 입원료 중환자실 전담의 급여기준" names one criterion of the item, "가2 입원료 개정규정" names them all.
    if any(title and title in scope for title in titles) or re.match(r"[가-힣]{1,3}\d", item) and re.search(
            re.escape(scope_key(item)) + r"(?=,|및|항목|의?급여기준|의?개정규정)", scope):
        return True
    names = {uncoded(title) for title in titles}
    if any(len(quoted) >= 8 and quoted in name for name in names
           for quoted in map(uncoded, re.findall(r"[‘“]([^’”]+)[’”]", scope))):
        return True
    if chapter := re.fullmatch(r"([ivx]+\.[가-힣]+)(제\d+장)의?개정규정은", scope):
        return len(paths) > 1 and paths[0] == chapter[1] and paths[1].startswith(chapter[2])

    prefixes = re.findall(r"(?:[ivx]+\.요양병원|제\d+장[가-힣]+?)(?=과별지|(?:의)?개정규정)", scope)
    is_chapter = bool(re.fullmatch(
        r"(?:다만,?|단,?)?(?:[ivx]+\.행위)?제\d+장[가-힣]+?의?개정규정은", scope))
    if is_chapter or "vi.요양병원과별지" in scope:
        return any(path and path in prefixes for path in paths) or any(
            prefix in scope_key(instruction["text"]) and any(
                title and title in scope_key(instruction["text"]) for title in titles)
            for prefix in prefixes for instruction in instructions)
    if "자200-2" in scope and "자200-4" in scope:
        return item.startswith(("자200-2", "자200-4"))
    if "자49가관혈적추간판제거술" in scope:
        return any("자49가관혈적추간판제거술" in title for title in titles)
    return False


def effective_plan(document, entry):
    manifest_date = document["version"]["시행일자"]
    rules = document.get("effective_rules", [])
    # "이 고시는 … 진료분부터 적용한다" says from which care the notice counts, whatever day it took effect.
    defaults = ({rule["effective"] for rule in rules if rule["default"] and rule.get("applies")}
                or {rule["effective"] for rule in rules if rule["default"]})
    default = next(iter(defaults)) if len(defaults) == 1 else manifest_date
    exceptions = [rule for rule in rules if not rule["default"] and rule["effective"] != default]
    alternatives = set(document.get("explicit_start_dates", [])) - {manifest_date}
    if len(defaults) > 1 or alternatives and not rules:
        return default, None, sorted(defaults | alternatives | {manifest_date}), None
    matched = [rule for rule in exceptions
               if scope_matches(rule["scope"], entry, document.get("instructions", []))]
    if len({rule["effective"] for rule in matched}) > 1:
        return default, None, sorted({default, *(r["effective"] for r in matched)}), None
    if not matched:
        unknown = [rule for rule in exceptions
                   if not rule.get("applies") and not re.match(r"^(?:다만|단)[, ]", rule["scope"])]
        return default, None, sorted({default, *(r["effective"] for r in unknown)}) if unknown else [], None
    rule = matched[0]
    scope = scope_key(rule["scope"])
    clause = None
    if "세부인정사항3." in scope:
        clause = ("3.",)
    elif "의1.다.1)인력기준" in scope:
        clause = ("1.", "다.", "1)")
    return (default if clause else rule["effective"], (rule, clause) if clause else None, [], rule)


def split_effective_text(text, entry, previous, deferred):
    _, target = deferred
    span = clause_span(text, target)
    if span is None:
        return None
    replacement = ""
    if entry["action"] != "신설":
        prior = previous["text"] if previous else entry["old_text"]
        old_span = clause_span(prior, target)
        if old_span:
            replacement = prior[slice(*old_span)]
            if OMISSION.search(replacement):
                return None
        elif (target != ("3.",)
              or not re.search(r"(?m)^2\.", text)
              or not entry["old_text"].rstrip().endswith("<신설>")):
            return None
    start, end = span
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


def prepare_deferred(deferred, text, initial, source):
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
            "full_text": text,
            "before": next((labels for match, labels, _ in clauses(text) if match.start() >= end), None),
            "after": next((labels for match, labels, _ in reversed(list(clauses(text)))
                           if match.start() < start and labels[:-1] == path[:-1]), None)}


def apply_deferred(operation, tail):
    if (not operation["initial_revision_id"] or not tail or tail["status"] != "in_force"
            or tail["source"].get("end_unknown") or tail["source"].get("partial")):
        return None
    if tail["revision_id"] == operation["initial_revision_id"]:
        return operation["full_text"]
    text, path = tail["text"], operation["path"]
    if span := clause_span(text, path):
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
