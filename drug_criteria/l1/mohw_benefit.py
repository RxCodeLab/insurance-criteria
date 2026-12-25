import re
from collections import defaultdict
from difflib import SequenceMatcher

from drug_criteria.contracts.ledger_successions import checked_successions, successor_source
from drug_criteria.contracts.text_normalization import without_marks
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.l1.benefit_effective import (
    apply_deferred,
    deferred_comparison,
    effective_plan,
    parts_dated,
    prepare_deferred,
    speaks_of,
    split_effective_text,
)
from drug_criteria.l1.benefit_lists import patch_list, shows_list
from drug_criteria.l1.benefit_patch import (
    align_omissions,
    annex_completes,
    annex_matches,
    apply_clause_patch,
    corroborates_successor,
    enacted_text,
    fill_by_clause_number,
    fill_remainder,
    instruction_patch,
    lacks_main_clause,
    letters_shown,
    operative_annex_matches,
    replace_changed_lines,
    replace_shown_part,
    shows_lines,
    shows_printed_clauses,
    words_of,
)
from drug_criteria.l1.benefit_portal import (
    CORROBORATED,
    TITLE_CANDIDATE,
    add_portal_only,
    hira_date,
    portal_baseline,
    portal_evidence,
    reconcile_portal,
)
from drug_criteria.l1.benefit_records import (
    SERIES,
    flag_uncertainty,
    item_id,
    item_key,
    key_text,
    make_revision,
    notice_entries,
    observed_source,
    record_issue,
    revision_id,
)
from drug_criteria.l1.benefit_rulebook import apply_rulebook, claimed_ids, letters, rulebooks
from drug_criteria.l1.benefit_stays import apply_stays, flag_waiting
from drug_criteria.parsing.benefit import LIST_FROM_MIDDLE, OMISSION, instruction_targets, instruction_title, opens_at_later_group
from drug_criteria.sources.law.benefit import notice_order


def complete_amendment(entry, previous, rows, date, following, instructions):
    """The text an amendment makes. An annex that prints it whole settles what the comparison leaves out."""
    text, evidence = amended_text(entry, previous, rows, date, following, instructions)
    if entry["action"] != "삭제" and evidence.get("patch_method") != "operative_annex" and OMISSION.search(entry["new_text"]):
        if enacted := enacted_text(entry, text or (previous["text"] if previous else "")):
            return enacted, {"clause_evidence": dict(entry["source"], locator=entry["operative_locator"]),
                             "patch_method": "enacted_annex"}
    return text, evidence


SHOWN_LINES, NUMBERED_LIST = "shown_lines", "numbered_list"
_ADDED_BELOW = re.compile(r"[<〈＜]\s*신\s*설\s*[>〉＞]")


def shows_old_lines(previous, history):
    """The criterion is known only from what comparison tables print of it: "생략" for the rest, "<신설>" where the new
    column has more."""
    if not previous or previous["status"] != "in_force" or previous["source"].get("identity_unknown"):
        return False
    first, *later = history or [previous]
    return (first["valid_from"] is None and first["action"] == "baseline"
            and bool(first["source"].get("partial") or _ADDED_BELOW.search(first["text"]))
            and all(row["source"].get("patch_method") in {SHOWN_LINES, NUMBERED_LIST} for row in later))


def amended_text(entry, previous, rows, date, following, instructions):
    new, omitted = entry["new_text"], OMISSION.search(entry["new_text"])
    if entry["action"] == "삭제":
        return new, {}
    annex = entry.get("operative_text")
    known = previous and not (previous["source"].get("partial") or previous["source"].get("end_unknown"))
    if (annex and not lacks_main_clause(entry, annex)
            and (omitted and operative_annex_matches(entry, annex) or annex_completes(entry, annex))):
        return entry["operative_text"], {
            "clause_evidence": dict(entry["source"], locator=entry["operative_locator"]),
            "patch_method": "operative_annex"}
    if enacted := enacted_text(entry):
        return enacted, {"clause_evidence": dict(entry["source"], locator=entry["operative_locator"]),
                         "patch_method": "enacted_annex"}
    # A list that opens at "나." is marked unconfirmed from its first day. The rule for lists checks the numbers it holds itself.
    listing = known or previous and not previous["source"].get("partial") and (
        previous["source"].get("unverified_from") == previous["valid_from"] is not None)
    listed = listing and patch_list(entry["old_text"], new, previous["text"])
    if not omitted:
        if known and (whole := replace_shown_part(entry["old_text"], new, previous["text"])):
            return whole, {"clause_evidence": previous["source"], "patch_method": "shown_part"}
        if listed:
            return listed, {"clause_evidence": previous["source"], "patch_method": NUMBERED_LIST}
        return (None if LIST_FROM_MIDDLE.search(new) else new), {}
    if replacement := instruction_patch(entry, previous, instructions):
        return replacement
    if known:
        patched = apply_clause_patch(entry["old_text"], new, previous["text"])
        if patched is not None:
            return patched, {"clause_evidence": previous["source"], "patch_method": "prior_clauses"}
        patched = (fill_by_clause_number(entry["old_text"], new, previous["text"])
                   or fill_remainder(entry["old_text"], new, previous["text"]))
        if patched is not None:
            return patched, {"clause_evidence": previous["source"], "patch_method": "clause_numbers"}
        if patched := replace_changed_lines(entry["old_text"], new, previous["text"]):
            return patched, {"clause_evidence": previous["source"], "patch_method": "changed_lines"}
    if listed:
        return listed, {"clause_evidence": previous["source"], "patch_method": NUMBERED_LIST}
    if entry["old_text"] and not OMISSION.search(entry["old_text"]):
        patched = apply_clause_patch(entry["old_text"], new, entry["old_text"])
        if patched is not None:
            return patched, {"clause_evidence": dict(entry["source"], locator=entry["locator"]["old"]),
                             "patch_method": "same_notice_old_cell"}
    matches = [row for row in rows if row["source"].get("evidence_grade") in CORROBORATED
               and (row["effective"] == date or row["source"].get("date_basis") == "mohw_notice")
               and row["source"]["notice_no"] == entry["source"]["notice_no"]
               and not row["source"].get("partial") and annex_matches(new, row["text"])]
    if len(matches) == 1:
        return matches[0]["text"], {"clause_evidence": matches[0]["source"], "patch_method": "same_notice_portal"}

    if following and previous and previous["source"].get("publisher") == "건강보험심사평가원":
        evidence = previous["source"].get("successors", [])
        if (any(ref["notice_no"] == entry["source"]["notice_no"] and ref["effective"] == date for ref in evidence)
                and align_omissions(new, following["old_text"]) is not None
                and item_key(following["old_identity"]) == item_key(entry)
                and corroborates_successor(entry, previous, following)):
            return following["old_text"], {"clause_evidence": following["source"],
                                           "patch_method": "successor_comparison"}
    return None, {}


def prior_key(aliases, histories, old_key, entry):
    if not old_key[0]:
        return None
    candidates = set()
    for key, identifier in aliases.items():
        if (key[2] != old_key[2] or key == old_key or key[1] and old_key[1] and key[1] != old_key[1]
                or not key[0] or key[0][0].split(".", 1)[0] != old_key[0][0].split(".", 1)[0]):
            continue
        previous = histories[identifier][-1]
        old_comparison = re.sub(r"(?m)^[ \t]*<신\s*설>[ \t]*$", "", entry["old_text"])
        old_comparison = re.sub(r"(?m)^(\s*[가-힣][.)][ \t]*)생략[ \t]*$", r"\1<생략>", old_comparison)
        if (previous["status"] == "in_force" and not previous["source"].get("partial")
                and (annex_matches(old_comparison, previous["text"])
                     or replace_shown_part(old_comparison, "", previous["text"]) is not None)):
            candidates.add(key)
    return next(iter(candidates)) if len(candidates) == 1 else None


WITHDRAWS = re.compile(r"((?:(?!신설|변경|각각|[“”\"]).)+?)\s*란?을\s*삭제한다\s*\.?", re.S)


def named(title):
    """A title by its letters, without a clause mark or a leading fee code such as 가15."""
    return re.sub(r"^[가-힣]{1,2}\d+", "", instruction_title(re.sub(r"<\s*(?:신설|변경|삭제)\s*>", "", title)))


def replaces(entry, tail):
    """The old column of a notice prints the edition we hold, although the item or title is spelled differently."""
    before, held = named(entry["old_identity"]["제목"]), named(tail["title"])
    # One edition may print the English name after the Korean one, and the other leave it out.
    korean = [re.sub(r"[a-z0-9]+$", "", title) for title in (before, held)]
    if korean[0] == korean[1] and len(korean[0]) >= 8 and korean[0] in (before, held):
        before = held
    # A title that names two materials may name them the other way round.
    if sorted(before) == sorted(held) and len(held) >= 20:
        before = held
    if before != held and not (before in held or held in before):
        names = SequenceMatcher(None, before, held, autojunk=False)
        if names.quick_ratio() < 0.8 or names.ratio() < 0.8:
            return False
    share, printed = letters_shown(entry["old_text"], tail["text"])
    return (share >= 0.95 or not printed) if before == held else (printed >= 40 and share >= 0.95)


WORDING = re.compile(r"(.+?)란\s*중\s*[“\"](.+?)[”\"]\s*[을를]\s*[“\"](.+?)[”\"]\s*(?:으로|로)\s*한다\s*\.?", re.S)


def wording_entries(document):
    """A correction may change a phrase in its instruction alone and print no table."""
    if document["entries"]:
        return []
    source = next((issue["source"] for issue in document["unplaced"] if "instruction" in issue["source"].get("locator", {})), None)
    return [{"path": [], "항목": "", "제목": "", "old_identity": None, "action": "변경", "old_text": "", "new_text": "",
             "wording": stated.groups(), "locator": {"instruction": instruction["ordinal"]},
             "source": dict(source, locator={"instruction": instruction["ordinal"]})}
            for instruction in document.get("instructions", []) if source and (stated := WORDING.fullmatch(instruction["text"].strip()))]


def reworded(histories, wording):
    """The entry fields of the one open criterion that the instruction names and that holds the phrase."""
    name, old, new = wording
    phrase = re.compile(r"\s*".join(map(re.escape, re.sub(r"\s+", "", old))))
    place = instruction_title(name)
    found = [tail for history in histories.values() if history and (tail := history[-1])["status"] == "in_force" and tail["path"]
             and key_text(name).split(".")[0] == key_text(tail["path"][0]).split(".")[0] and phrase.search(tail["text"])
             and any(len(held := instruction_title(printed)) >= 8 and place.endswith(re.sub("의?급여기준$", "", held))
                     for printed in (tail["title"], tail["source"].get("item") or ""))]
    if len(found) != 1:
        return None
    tail, = found
    identity = {"path": tail["path"], "항목": tail["source"].get("item") or "", "제목": tail["title"]}
    return {"path": tail["path"], "old_identity": identity, "old_text": tail["text"],
            **{field: phrase.sub(new, text) for field, text in (
                ("항목", identity["항목"]), ("제목", tail["title"]), ("new_text", tail["text"]))}}


def respelled(histories, entry, date):
    """The one open criterion that this notice amends under another spelling, or under a title it had before."""
    old = entry["old_identity"]

    def continues(history):
        tail = history[-1]
        if (codes := FEE_CODE.findall(old["항목"])) and codes == FEE_CODE.findall(tail["source"].get("item") or "") and (
                patch_list(entry["old_text"], entry["new_text"], tail["text"])):
            return True
        return replaces(entry, tail) or had_title(history, old["제목"]) and (
            (shown := letters_shown(entry["old_text"], tail["text"]))[0] >= 0.95 or not shown[1])

    def same_part(tail):
        # An edition filed under another part still counts when its title is the same and its text is long.
        return ([key_text(part).split(".")[0] for part in tail["path"][:1]]
                == [key_text(part).split(".")[0] for part in old["path"][:1]]
                or named(tail["title"]) == named(old["제목"]) and letters_shown(entry["old_text"], tail["text"])[1] >= 80)

    found = [history[-1] for history in histories.values()
             if history and history[-1]["status"] == "in_force"
             and history[-1]["valid_from"] and (
                 history[-1]["valid_from"] < date or history[-1]["valid_from"] == date
                 and history[-1]["source"]["notice_no"] != entry["source"]["notice_no"])
             and not named(history[-1]["title"]).startswith("각분류항목별")
             and continues(history) and same_part(history[-1])]
    # Criteria for one kind of material share their wording; the title then says which one is meant.
    found = [row for row in found if named(row["title"]) == named(old["제목"])] or found
    return found[0]["item_id"] if len(found) == 1 else None


FEE_CODE = re.compile(r"[가-힣]{1,2}\d{2,4}")


def had_title(history, title):
    """One table title serves every fee item, so it names no criterion of its own."""
    return not named(title).startswith("각분류항목별") and any(named(row["title"]) == named(title) for row in history[:-1])


def printed_twice(histories, entry, date):
    """The edition that another table of the same notice already brought, when this entry only prints it again: with a
    longer title, or as a new criterion of the same fee item in the same words under another spelling of the title."""
    title, item = named(entry["제목"]), named(entry["항목"])
    same_day = [history[-1] for history in histories.values()
                if history and history[-1]["valid_from"] == date and history[-1]["status"] == "in_force"
                and history[-1]["source"]["notice_no"] == entry["source"]["notice_no"]]
    found = [row for row in same_day
             if entry["action"] == "변경" and len(held := named(row["title"])) >= 8 and title != held and title.startswith(held)
             and annex_matches(entry["new_text"], row["text"])
             or entry["action"] == row["action"] == "신설" and item and named(row["source"]["item"]) == item
             and len(words := letters(entry["new_text"])) >= 40 and row["path"][1:] == entry["path"][1:] and words == letters(row["text"])]
    return found[0] if len(found) == 1 else None


def open_history(histories, entry):
    """A criterion read from the annex has no old column. It continues the one open criterion with its title, or with a
    title it had before: a correction may take a new title back."""
    part = [history for history in histories.values()
            if history and history[-1]["status"] == "in_force" and history[-1]["path"][:1]
            and key_text(history[-1]["path"][0]).split(".")[0] == key_text(entry["path"][0]).split(".")[0]]
    found = ([history[-1] for history in part if named(history[-1]["title"]) == named(entry["제목"])]
             or [history[-1] for history in part if had_title(history, entry["제목"])])
    if len(found) > 1:
        item = named(entry["항목"])
        found = [row for row in found if named(row["source"].get("item") or "") == item]
    return found[0] if len(found) == 1 else None


def with_table(text, table):
    """The criterion with its one table replaced. The lines around the table are not printed again."""
    lines = text.splitlines()
    rows = [at for at, line in enumerate(lines) if line.strip() == "[표]" or " | " in line]
    if not rows or [line.strip() for line in lines].count("[표]") != 1:
        return table
    return "\n".join([*lines[:rows[0]], table, *lines[rows[-1] + 1:]])


def note_parts(histories, documents, outcomes):
    """Say on every edition of the days between that a part of the amendment counts from a day of its own."""
    for document in documents:
        for entry in document["entries"]:
            if outcomes.get(id(entry), {}).get("outcome") != "applied":
                continue
            for day, words, start in parts_dated(document, entry):
                note = (f"고시 제{document['version']['발령번호']}호 중 {', '.join(words)} 부분은 "
                        f"{day[:4]}-{day[4:6]}-{day[6:]}부터 적용")
                for row in histories[outcomes[id(entry)]["item_id"]]:
                    if row["valid_from"] == start or row["status"] == "in_force" and (
                            (row["valid_from"] or "0") < max(start, day) and (row["valid_to"] or "9") > min(start, day)):
                        held = row["source"].get("date_note")
                        row["source"]["date_note"] = f"{held}. {note}" if held else note


def attach_articles(histories, documents, outcomes):
    """Keep the addendum's own rules for a criterion, as on who stays covered, with the edition the notice made."""
    for document in documents:
        for article in document.get("addendum_articles", []):
            applied = [entry for entry in document["entries"] if outcomes.get(id(entry), {}).get("outcome") == "applied"]
            named = [entry for entry in applied if speaks_of(article, entry, document.get("instructions", []))]
            for entry in named or (applied if len(document["entries"]) == 1 else []):
                for row in histories[outcomes[id(entry)]["item_id"]]:
                    if row["source"]["sequence"] == document["version"]["행정규칙일련번호"]:
                        if article not in row["source"].setdefault("addendum", []):
                            row["source"]["addendum"].append(article)


def end_withdrawn(histories, documents):
    """A notice may withdraw a criterion in its instruction alone, without a row in the table. The words before
    "란을 삭제한다" are then the item or the title of what we hold."""
    for document in documents:
        version = document["version"]
        date = version["시행일자"]
        for instruction in document.get("instructions", []):
            text = instruction["text"].strip()
            printed = next((entry["source"] for entry in document["entries"]
                            if entry["source"]["attachment_ordinal"] == instruction.get("attachment_ordinal")), None)
            if (instruction.get("reviewed_outside") or not printed or not (stated := WITHDRAWS.fullmatch(text))
                    or instruction.get("target_entries", instruction_targets(instruction, document["entries"]))):
                continue
            part, words = key_text(text).split(".")[0], instruction_title(stated[1])
            held = [history[-1] for history in histories.values()
                    if history and history[-1]["status"] == "in_force" and history[-1]["valid_from"]
                    and history[-1]["valid_from"] < date and history[-1]["path"]
                    and key_text(history[-1]["path"][0]).split(".")[0] == part]
            items = [row for row in held if len(item := instruction_title(row["source"].get("item") or "")) >= 8
                     and re.match(r"[가-힣]{1,2}\d", item) and words.endswith(item)]
            titles = [row for row in held if len(title := instruction_title(row["title"])) >= 12
                      and SequenceMatcher(None, title, words[-len(title):], autojunk=False).ratio() >= 0.95]
            for row in items or (titles if len(titles) == 1 else ()):
                source = dict(printed, item=row["source"].get("item") or "", notice_effective=date,
                              effective_basis="notice", locator={"instruction": instruction["ordinal"]})
                ended = make_revision(row["item_id"], {"제목": row["title"], "path": row["path"]}, date, "", "삭제", source)
                ended["supersedes"], row["valid_to"] = row["revision_id"], date
                if (row["source"].get("unverified_from") or "") >= date:
                    del row["source"]["unverified_from"]
                    row["source"].pop("end_unknown", None)
                histories[row["item_id"]].append(ended)


def flag_unapplied(histories, documents, issues):
    """A notice changes a criterion we hold, but its text could not be read. The held text is unconfirmed from that day."""
    for document in documents:
        date = document["version"]["시행일자"]
        for instruction in document.get("instructions", []):
            if (instruction.get("reviewed_outside")
                    or instruction.get("target_entries", instruction_targets(instruction, document["entries"]))):
                continue
            words = instruction_title(instruction["text"])
            for identifier, history in histories.items():
                held = next((row for row in history if row["valid_from"] and row["valid_from"] < date
                             and (not row["valid_to"] or date < row["valid_to"])), None)
                if not held or held["status"] != "in_force" or len(title := named(held["title"])) < 6:
                    continue
                if re.search(re.escape(title) + r"(?:란?[을를은]|일부를|의세부인정사항란)", words):
                    flag_uncertainty(held, date)
                    record_issue(issues, held, "고시가 바꾼 본문을 읽지 못함", item_id=identifier,
                                 revision_id=held["revision_id"], effective=date, notice_no=document["version"]["발령번호"])


def link_moved(histories, documents, outcomes, successions):
    """A notice that merges, divides or moves criteria ends the old one. Its last record names the criteria that took over."""
    merged = {claim["predecessor"]["item_id"]: claim["successor"]["item_id"]
              for claim in checked_successions(successions, SERIES) if claim["treatment"] == "merge"}
    for document in documents:
        for entry in document["entries"]:
            if outcomes[id(entry)]["outcome"] != "applied":
                continue
            if places := entry.get("moved_to"):
                taking = [other for place in places for other in document["entries"]
                          if other["action"] != "삭제" and plain(other["locator"].get("new")) == plain(place)
                          and other["source"]["attachment_ordinal"] == entry["source"]["attachment_ordinal"]]
            else:
                # A criterion moved to another chapter is deleted there and printed as new here, under the same title.
                taking = [other for other in document["entries"] if entry["action"] == "삭제" and other["action"] == "신설"
                          and named(other["제목"]) == named(entry["제목"])]
                if len(taking) != 1:
                    continue
            date, ended = outcomes[id(entry)]["valid_from"], outcomes[id(entry)]["item_id"]
            found = [outcomes[id(other)]["item_id"] for other in taking]
            last = next((row for row in histories.get(merged.get(ended, ended), ())
                         if row["status"] == "deleted" and row["valid_from"] == date), None)
            targets = [target for target in dict.fromkeys(merged.get(item, item) for item in found)
                       if target != ended and any(row["valid_from"] == date for row in histories.get(target, ()))]
            if last and targets:
                last["source"]["moved_to"] = targets


def same_text(left, right):
    return bool(left.strip()) and re.sub(r"[·・･ㆍ]", "", key_text(left)) == re.sub(r"[·・･ㆍ]", "", key_text(right))


MERGED_FIELDS = ("notice_no", "sequence", "attachment_ordinal", "attachment_sha256", "locator", "url",
                 "patch_method", "clause_evidence")


def merged_source(tail):
    return {"revision_id": tail["revision_id"], "valid_from": tail["valid_from"],
            **{key: tail["source"][key] for key in MERGED_FIELDS if key in tail["source"]}}


def plain(value):
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def merge_history(histories, claim, url):
    predecessor, successor, end = claim["predecessor"]["item_id"], claim["successor"]["item_id"], claim["end"]
    history, following = histories[predecessor], histories[successor]
    observed = [row for row in following if not row["valid_from"]]
    dated = [row for row in following if row["valid_from"]]
    last = history[-1]
    if (following[:len(observed)] != observed or not dated or dated[0]["valid_from"] != end
            or any(row["valid_to"] != end or not same_text(row["text"], last["text"]) for row in observed)):
        raise ValueError(f"검토한 보험급여 항목 병합 근거가 원장과 일치하지 않습니다 ({predecessor})")
    renamed = {row["revision_id"]: revision_id(successor, row["valid_from"], row["text"]) for row in history}
    for row in history:
        row["item_id"] = successor
        row["revision_id"] = renamed[row["revision_id"]]
        row["supersedes"] = renamed.get(row["supersedes"], row["supersedes"])
        source = row["source"]
        if source.get("merged_from") in renamed:
            source["merged_from"] = renamed[source["merged_from"]]
        if source.get("merged_source", {}).get("revision_id") in renamed:
            source["merged_source"]["revision_id"] = renamed[source["merged_source"]["revision_id"]]
    evidence = claim["evidence"]
    last["source"]["merged_key"] = {
        "item_id": predecessor, "effective": end, "reviewed_on": claim["reviewed_on"],
        **{key: evidence[key] for key in sorted(evidence)}, **({"url": url} if url else {}),
    }
    dated[0]["supersedes"] = last["revision_id"]
    dated[0]["source"].pop("baseline_missing", None)
    histories[successor] = history + dated
    del histories[predecessor]
    return dated


def end_successions(histories, documents, claims):
    by_sequence = {document["version"]["행정규칙일련번호"]: document for document in documents}
    for claim in checked_successions(claims, SERIES):
        evidence, predecessor, end = claim["evidence"], claim["predecessor"], claim["end"]
        successor = claim["successor"]["item_id"]
        document = by_sequence.get(evidence["sequence"])
        if document is None and predecessor["item_id"] not in histories:
            continue
        document = document or {"version": {}, "entries": []}
        history, following = histories.get(predecessor["item_id"]), histories.get(successor)
        last = history[-1] if history else None
        entries = [entry for entry in document["entries"]
                   if entry["source"]["attachment_ordinal"] == evidence["attachment_ordinal"]
                   and entry["source"]["attachment_sha256"] == evidence["attachment_sha256"]
                   and plain(entry["locator"].get("old")) == evidence["locator"]]
        if (evidence["role"] != "comparison" or len(entries) != 1
                or (document["version"].get("발령번호"), document["version"].get("시행일자")) != (evidence["notice_no"], end)
                or not entries[0]["old_identity"] or item_id(item_key(entries[0]["old_identity"])) != successor
                or not last or last["status"] != "in_force" or last["valid_to"] not in (None, end)
                or (last["source"]["notice_no"], last["valid_from"]) != (predecessor["notice_no"], predecessor["valid_from"])
                or not following
                or claim["treatment"] == "merge" and not same_text(entries[0]["old_text"], last["text"])
                or claim["treatment"] == "rename" and not replaces(entries[0], last)
                and ("unverified_from" not in claim or letters_shown(entries[0]["old_text"], last["text"])[0] < 0.8)):
            raise ValueError(f"검토한 보험급여 승계 근거가 원장과 일치하지 않습니다 ({predecessor['item_id']})")
        revision = next((row["revision_id"] for row in following if row["valid_from"] == end), None)
        if claim["treatment"] == "merge":
            following = merge_history(histories, claim, entries[0]["source"].get("url"))
        last["valid_to"] = end
        source = last["source"]
        if "unverified_from" in claim:
            flag_uncertainty(last, claim["unverified_from"])
        if claim["treatment"] == "rename":
            source["successor"] = successor_source(claim, revision, entries[0]["source"].get("url"))
        pending = source.get("unverified_from")
        if pending and pending >= end:
            del source["unverified_from"]
            source.pop("end_unknown", None)
            covering = [row for row in following if row["valid_from"] and row["valid_from"] <= pending
                        and (row["valid_to"] is None or pending < row["valid_to"])]
            if covering:
                flag_uncertainty(covering[0], pending)
                covering[0]["source"]["uncertainty_from_predecessor"] = predecessor["item_id"]
            else:
                source["successor" if claim["treatment"] == "rename" else "merged_key"]["pending_from"] = pending


def consolidate(documents, portal_rows=(), *, observations=None, audit=None, reconciliation=None, successions=(), stays=(), waiting=()):
    histories = defaultdict(list)
    aliases = {}
    pending_aliases = {}
    issues = []
    observations = observations if observations is not None else []
    audit = audit if audit is not None else []
    documents = sorted(documents, key=lambda record: notice_order(record["version"]))
    portal_index, unmatched = portal_evidence(documents, portal_rows)
    old_targets = defaultdict(list)
    events = []
    outcomes = {}
    for document in documents:
        issues.extend(dict(issue, series=SERIES) for issue in document["unplaced"])
        for entry in [*notice_entries(document), *wording_entries(document)]:
            start, deferred, uncertain_dates, rule = effective_plan(document, entry)
            order = notice_order(document["version"])[1:]
            events.append((min(uncertain_dates, default=start), order, False, document, entry,
                           start, deferred, uncertain_dates, rule))
            for part in deferred or ():
                events.append((part[0]["effective"], order, True, document, entry, start, part, uncertain_dates, rule))
            if entry["old_identity"]:
                old_targets[item_key(entry["old_identity"])].append((start, entry))
    for targets in old_targets.values():
        targets.sort(key=lambda pair: pair[0])

    # After a reviewed rename, an amendment that still prints the old item name belongs to the renamed criterion.
    reviewed = checked_successions(successions, SERIES)
    decided = {claim["predecessor"]["item_id"]: claim["end"] for claim in reviewed}
    renames = {claim["predecessor"]["item_id"]: (claim["end"], claim["successor"]["item_id"])
               for claim in reviewed if claim["treatment"] == "rename"}

    renamed_from = {(successor, end): predecessor for predecessor, (end, successor) in renames.items()}

    def undecided(identifier, date):
        """From the day of its reviewed link on, only that link says where a criterion goes."""
        return date < decided.get(identifier, "99999999")

    def current(identifier, date):
        end, successor = renames.get(identifier, (None, None))
        return successor if end and date > end and histories.get(successor) else identifier

    deferred_operations = {}
    pending_by_item = defaultdict(dict)
    portal_aliases = {}
    events.sort(key=lambda event: event[:3])
    books, claims = rulebooks(documents), claimed_ids(events)
    for date, _, later, document, entry, start, deferred, uncertain_dates, rule in events:
        while books and books[0]["effective"] < date:
            apply_rulebook(books.pop(0), histories, aliases, claims, issues)
        version = document["version"]
        if later:
            identifier = outcomes[id(entry)]["item_id"]
            history = histories[identifier]
            operation = deferred_operations.get((id(entry), deferred[1]))
            pending_by_item[identifier].pop((id(entry), deferred[1]), None)
            event = {"effective": date, "clause": list(deferred[1])}
            outcomes[id(entry)].setdefault("deferred", []).append(event)
            if operation is None:
                event["outcome"] = "unresolved"
                record_issue(issues, entry, "별도 시행 조항의 본문을 확정할 수 없음", item_id=identifier)
                continue
            source = operation["source"]
            event.update(text=operation["text"], source=source)
            tail = history[-1] if history else None
            text = apply_deferred(operation, tail)
            if text and text == tail["text"]:
                event.update(outcome="restated", revision_id=tail["revision_id"])
            elif text:
                revision = make_revision(identifier, {"제목": tail["title"], "path": tail["path"]},
                                         date, text, "변경", dict(source, item=tail["source"]["item"],
                                                                merged_from=tail["revision_id"],
                                                                merged_source=merged_source(tail)))
                if tail["valid_from"] == date:
                    history.pop()
                    record_issue(issues, tail, "같은 시행일 후속 개정으로 대체됨", item_id=identifier,
                                 revision_id=tail["revision_id"], replacement_source=revision["source"])
                else:
                    tail["valid_to"] = date
                revision["supersedes"] = history[-1]["revision_id"] if history else None
                history.append(revision)
                event.update(outcome="applied", revision_id=revision["revision_id"])
                outcomes[id(entry)]["deferred_revision_id"] = revision["revision_id"]
            else:
                reason = "후속 개정으로 별도 시행 조항의 통합 본문을 확정할 수 없음"
                observation = make_revision(identifier, entry, date, operation["text"], "변경",
                                            dict(source, partial=True, unresolved=[reason],
                                                 observation_kind="deferred_clause"))
                observations.append(observation)
                record_issue(issues, observation, reason, item_id=identifier,
                             revision_id=observation["revision_id"])
                event.update(outcome="clause_only", revision_id=observation["revision_id"])
                if tail:
                    flag_uncertainty(tail, date)
                    tail.setdefault("validity_warnings", []).append({
                        "kind": "unapplied_amendment", "effective": date, "source": source,
                    })
            continue
        if entry.get("wording"):
            if not (fields := reworded(histories, entry["wording"])):
                record_issue(issues, entry, "정정한 문구가 있는 기준을 찾지 못함")
                continue
            entry.update(fields)
        if entry.get("annex_only") and entry["action"] == "변경":
            tail = open_history(histories, entry)
            entry["old_identity"] = tail and {"path": tail["path"], "항목": tail["source"].get("item") or "", "제목": tail["title"]}
            entry.update({"path": tail["path"]} if tail else {"action": "신설"})
            if tail and entry.get("table_only"):
                entry["new_text"] = with_table(tail["text"], entry["new_text"])
        if twin := printed_twice(histories, entry, date):
            outcomes[id(entry)] = {"outcome": "applied", "item_id": twin["item_id"],
                                   "revision_id": twin["revision_id"], "valid_from": date}
            continue
        old_identity = entry["old_identity"]
        new_key = item_key(entry)
        old_key = item_key(old_identity) if old_identity else new_key
        origin = aliases.get(old_key) or pending_aliases.get(old_key)
        if (not origin and old_identity and (linked := prior_key(aliases, histories, old_key, entry))
                and undecided(aliases[linked], date)):
            old_key = linked
            origin = aliases[old_key]
        if not origin and old_identity:
            origin = respelled({identifier: history for identifier, history in histories.items()
                                if undecided(identifier, date)}, entry, date)
        destination = aliases.get(new_key) or pending_aliases.get(new_key)
        origin, destination = current(origin, date), current(destination, date)
        identifier = origin or item_id(old_key)
        history = histories[identifier]
        previous = history[-1] if history else None
        action = entry["action"]
        if action == "삭제" and previous and previous["action"] == "삭제" and previous["valid_from"] == date:
            # A correction notice repeats a deletion of the same day.
            outcomes[id(entry)] = {"outcome": "applied", "item_id": identifier,
                                   "revision_id": previous["revision_id"], "valid_from": date}
            continue
        default_rule = next((r for r in document.get("effective_rules", [])
                             if r["default"] and r["effective"] == start), None)
        basis = rule if rule and not deferred else default_rule
        source = dict(entry["source"], item=entry["항목"], notice_effective=version["시행일자"],
                      effective_basis=basis or "notice")
        reason = None
        if (origin and destination and origin != destination) or (
            old_key != new_key and destination and not origin
        ):
            reason = "개정 전후 항목 키가 서로 다른 이력과 충돌함"
        elif not origin and previous:
            reason = "이전 명칭이 재사용되어 항목을 구분할 수 없음"
        elif previous and ((action == "신설" and previous["status"] == "in_force")
                           or (action != "신설" and previous["status"] == "deleted")):
            reason = "개정 동작과 직전 기준의 상태가 충돌함"
        portal = portal_index[old_key] + (portal_index[new_key] if old_key != new_key else [])
        if old_identity and not previous and not reason:
            baseline = portal_baseline(portal, entry, date) if old_identity["path"] else None
            source["baseline_missing"] = baseline is None
            if baseline:
                before = dict(baseline["source"], item=old_identity["항목"],
                              successors=baseline["successors"], baseline_origin="hira",
                              earlier_history_unknown=True)
                previous = make_revision(identifier, old_identity, baseline["effective"],
                                         baseline["text"], "baseline", before)
            elif entry["old_text"]:
                before = dict(observed_source(entry), item=old_identity["항목"])
                unresolved = []
                if OMISSION.search(entry["old_text"]):
                    unresolved.append("현행 열의 생략 조항")
                if not old_identity["path"]:
                    before["identity_unknown"] = True
                    unresolved.append("현행 열의 구획 미확인")
                if unresolved:
                    before.update(partial=True, unresolved=unresolved)
                previous = make_revision(identifier, old_identity, None, entry["old_text"], "baseline", before)
        following = next((next_entry for next_date, next_entry in old_targets[new_key] if next_date > date), None)
        if uncertain_dates:
            reason = reason or "부칙의 별도 시행일을 항목에 연결할 수 없음"
        comparison, excluded = deferred_comparison(entry, previous, pending_by_item[identifier].values())
        # A criterion that starts under a new name still leaves out clauses of the edition it replaces.
        replaced = next((row for row in reversed(histories.get(renamed_from.get((identifier, date)), ()))
                         if row["status"] == "in_force" and row["valid_from"]), None) if not history else None
        text, evidence = (None, {}) if reason else complete_amendment(
            comparison, replaced or previous, portal, date, following, document.get("instructions", []))
        full_text = text
        for _, clause in deferred or ():
            text = text and split_effective_text(text, entry, previous, clause)
        if deferred and text is None and full_text is not None:
            reason = "별도 시행 조항의 시행 전 본문을 확정할 수 없음"
        if previous and not history:
            history.append(previous)
        if text is None and not (reason or deferred or uncertain_dates) and shows_old_lines(previous, history):
            # All we hold is the old column with clauses left out. The new column is as short, and it is what applies.
            text = full_text = entry["new_text"]
            evidence = {"patch_method": SHOWN_LINES}
            source.update(partial=True, unresolved=["개정 본문에 복원할 수 없는 생략 조항이 있음"])
        if text is None:
            reason = reason or "개정 본문에 복원할 수 없는 생략 조항이 있음"
            status_date = None if uncertain_dates else date
            uncertain_from = date
            for affected in {identifier, destination} - {None}:
                if histories[affected]:
                    flag_uncertainty(histories[affected][-1], uncertain_from)
            if (reason == "개정 본문에 복원할 수 없는 생략 조항이 있음"
                    or uncertain_dates and not destination):
                pending_aliases[old_key] = pending_aliases[new_key] = identifier
            certain = dict(source, **evidence)
            source.update(partial=True, unresolved=[reason], end_unknown=True,
                          observation_kind="unresolved_amendment")
            if not status_date:
                source.update(start_unknown=True, candidate_effective_dates=uncertain_dates)
            if previous:
                source["previous_verified_or_observed"] = previous["source"]
            observation = make_revision(identifier, entry, status_date, entry["new_text"], action, source)
            observations.append(observation)
            record_issue(issues, observation, reason, item_id=identifier, revision_id=observation["revision_id"])
            outcomes[id(entry)] = {"outcome": "unresolved", "item_id": identifier,
                                   "valid_from": status_date, "reason": reason}
            for part in deferred or ():
                operation = prepare_deferred(part, full_text or entry["new_text"], None, source)
                if operation and full_text and part[0]["effective"] == max(rule["effective"] for rule, _ in deferred):
                    operation.update(open_from=date, full_text=full_text, source=dict(certain, effective_basis=part[0]))
                deferred_operations[id(entry), part[1]] = operation
            continue
        obsolete = {key for key in (old_key, *pending_aliases)
                    if key != new_key and aliases.get(key) == identifier}
        for key in obsolete:
            del aliases[key]
        pending_aliases = {key: value for key, value in pending_aliases.items() if value != identifier}
        aliases[new_key] = identifier
        portal_aliases[old_key] = portal_aliases[new_key] = identifier
        if history:
            if previous["valid_from"] == date:
                displaced = history.pop()
                record_issue(issues, displaced, "같은 시행일 후속 개정으로 대체됨",
                             item_id=identifier, revision_id=displaced["revision_id"], replacement_source=source)
            else:
                previous["valid_to"] = date
        source.update(evidence)
        if excluded:
            source["deferred_comparison"] = excluded
        revision = make_revision(identifier, entry, date, text, action, source)
        if action != "삭제" and opens_at_later_group(entry["제목"], text):
            flag_uncertainty(revision, date)
        if deferred:
            revision["source"]["deferred_clauses"] = [{"clause": list(clause), "until": rule["effective"]}
                                                      for rule, clause in deferred]
        for part in deferred or ():
            operation = prepare_deferred(part, full_text, revision, source, alone=len(deferred) == 1)
            deferred_operations[id(entry), part[1]] = operation
            if operation:
                pending_by_item[identifier][id(entry), part[1]] = operation
        verify_applied(comparison, date, revision, full_text)
        revision["supersedes"] = history[-1]["revision_id"] if history else None
        history.append(revision)
        outcomes[id(entry)] = {"outcome": "applied", "item_id": identifier,
                               "revision_id": revision["revision_id"], "valid_from": date}
    for book in books:
        apply_rulebook(book, histories, aliases, claims, issues)
    note_parts(histories, documents, outcomes)
    attach_articles(histories, documents, outcomes)
    apply_stays(histories, stays, outcomes, observations)
    flag_waiting(histories, waiting)
    for document in documents:
        version = document["version"]
        entries = document["entries"]
        date = version["시행일자"]
        audit.append({"sequence": version["행정규칙일련번호"], "notice_no": version["발령번호"],
                      "effective": date, "instructions": [
                          {"ordinal": inst["ordinal"], "attachment_ordinal": inst.get("attachment_ordinal"),
                           "target_entries": instruction_targets(inst, entries)}
                          for inst in document.get("instructions", [])],
                      "targets": [dict(outcomes[id(entry)], action=entry["action"],
                                       item=entry["항목"], title=entry["제목"], path=entry["path"],
                                       locator=entry["locator"]["comparison"],
                                       attachment_ordinal=entry["source"]["attachment_ordinal"])
                                  for entry in entries]})
    reconciled = reconcile_portal(histories, portal_aliases, portal_index, documents, observations)
    upgraded = {event["id"] for event in reconciled if event["outcome"] == "applied_portal"}
    candidates = [(dict(row, source=dict(row["source"], candidate_key=key)), "제목·분류 일치 후보")
                  for key, rows in portal_index.items() for row in rows
                  if row["source"]["evidence_grade"] == TITLE_CANDIDATE and row["id"] not in upgraded]
    add_portal_only(unmatched + candidates, observations)
    if reconciliation is not None:
        reconciliation.extend(reconciled)
    end_successions(histories, documents, successions)
    link_moved(histories, documents, outcomes, successions)
    end_withdrawn(histories, documents)
    flag_unapplied(histories, documents, issues)
    revisions = [revision for _, history in sorted(histories.items()) for revision in history]
    verify_revisions(revisions)
    return revisions, issues


def verify_applied(entry, date, revision, full_text):
    expected_status = "deleted" if entry["action"] == "삭제" else "in_force"
    if (revision["valid_from"] != date or revision["action"] != entry["action"] or revision["status"] != expected_status
            or revision["path"] != entry["path"] or revision["title"] != without_marks(entry["제목"])
            or revision["source"]["item"] != entry["항목"]
            or (entry["action"] != "삭제" and align_omissions(entry["new_text"], full_text) is None
                and not (revision["source"].get("patch_method") == "operative_annex"
                         and (operative_annex_matches(entry, full_text) or annex_completes(entry, full_text)))
                and not (revision["source"].get("patch_method") == "enacted_annex"
                         and words_of(full_text) == words_of(entry["operative_text"]))
                and not (revision["source"].get("patch_method") in {"operative_instruction", "same_notice_portal"}
                         and annex_matches(entry["new_text"], full_text))
                and not (revision["source"].get("patch_method") == "clause_numbers"
                         and shows_printed_clauses(entry["new_text"], full_text))
                and not (revision["source"].get("patch_method") == "changed_lines"
                         and shows_lines(entry["new_text"], full_text))
                and not (revision["source"].get("patch_method") == NUMBERED_LIST and shows_list(entry["new_text"], full_text))
                and not (revision["source"].get("patch_method") == SHOWN_LINES and revision["source"].get("partial")
                         and entry["new_text"] == full_text)
                and not (revision["source"].get("patch_method") == "shown_part"
                         and entry["new_text"].strip() in full_text))
            or entry["action"] == "삭제" and (entry["new_text"] or revision["text"])):
        raise ValueError("적용 개정의 시행일, 동작 또는 본문이 고시 근거와 일치하지 않습니다")


def verify_revisions(revisions):
    previous = {}
    seen = set()
    for revision in revisions:
        identifier = revision["item_id"]
        start, end = revision["valid_from"], revision["valid_to"]
        source = revision["source"]
        validate_credential_fields(revision)
        for date in (start, end):
            if date is not None and (not re.fullmatch(r"[0-9]{8}", date) or not hira_date(
                    (date[:4], date[4:6], date[6:]))):
                raise ValueError("개정 날짜 형식이 올바르지 않습니다")
        if not start and not source.get("start_unknown"):
            raise ValueError("시행일 미상 표시가 없습니다")
        if source.get("partial") and not source.get("unresolved"):
            raise ValueError("부분 본문의 미확인 근거가 없습니다")
        if revision["revision_id"] != revision_id(identifier, start, revision["text"]):
            raise ValueError("개정 ID 해시가 일치하지 않습니다")
        if revision["revision_id"] in seen or (start and end and start >= end):
            raise ValueError("개정 ID가 중복되었거나 유효기간이 올바르지 않습니다")
        seen.add(revision["revision_id"])
        if revision["status"] == "deleted" and revision["text"]:
            raise ValueError("삭제 개정의 본문이 비어 있지 않습니다")
        prior = previous.get(identifier)
        if prior and (start is None or prior["valid_to"] != start):
            raise ValueError("항목의 유효기간이 겹치거나 공백이 있습니다")
        if revision["supersedes"] != (prior["revision_id"] if prior else None):
            raise ValueError("개정 이력 연결이 끊겼습니다")
        previous[identifier] = revision
    if any(revision["valid_to"] is not None
           and revision["valid_to"] != revision["source"].get("successor", {}).get("effective")
           for revision in previous.values()):
        raise ValueError("마지막 개정이 후속 개정 없이 종료되었습니다")
