import hashlib
import re
import unicodedata
from collections import Counter, defaultdict

from drug_criteria.contracts.criteria_constants import norm_title
from drug_criteria.contracts.drug_l1 import PUBLISHED_PLACEMENTS, SPACE, item_key
from drug_criteria.contracts.law_fields import EFFECTIVE, ISSUED, NUMBER, SEQUENCE
from drug_criteria.contracts.ledger_successions import checked_successions, successor_source
from drug_criteria.contracts.notice_links import notice_page, notice_url
from drug_criteria.contracts.text_normalization import body_key, normalize_punctuation
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.infra.checked_files import source_allowed
from drug_criteria.parsing.hira_drug import date_ok
from drug_criteria.storage.l1 import read_json


SERIES = "mohw_drug"


ACTIONS = {"신설", "변경", "삭제"}


AUXILIARY = {"notice", "reason", "comparison", "qa", "transition", "other", "annex"}


UNMARKED_AMENDMENTS = {"2013-127", "2019-342", "2023-101"}


REPEATED_ANNEX = {"2025-177": {"[259]atosiban주사제", "[391]odevixibat경구제"}}


# A criterion whose start the next notice postponed before it came: its notice and key, the notice that postpones it, the day.
POSTPONED = {("2021-294", "[119]pitolisanthydrochloride경구제"): ("2021-337", "20220201")}
LATER_DAY = re.compile(r"(?:([0-9]{4})년)?([0-9]{1,2})월([0-9]{1,2})일(?:(?:진료분)?부터|로변경)")
ADDENDUM_END = re.compile(r"대비표|\[별지|<별지|구분현행|-[0-9]+-변경")


# A new criterion that a court stayed before it took effect. It applies from the day the Ministry's notice of the lifted stay gives.
STAYED_STARTS = {
    ("2020-183", "[119]cholinealfoscerate경구ᆞ시럽ᆞ주사제"): {
        "notice_no": "2020-183", "from": "20200828", "until": "20250921", "state": "delayed", "url": notice_url("mohw-1487451"),
    },
}


OMISSION_WORDS = r"(?:이하|중간|일부)?(?:생략|현행과같음)"


COPY_OMISSION_PHRASES = r"이하\s*생략|앞부분\s*생략|이하\s*같음|중략|후략"
COPY_OMISSION = re.compile(
    rf"[([{{<〈《〔【「『〖〘〚]\s*(?P<bracketed>{COPY_OMISSION_PHRASES}|생략)\s*[)\]}}>〉》〕】」』〗〙〛]"
    rf"|(?<!\w)(?P<bare>{COPY_OMISSION_PHRASES}(?!\w)|생략(?=[.。…⋯\s]*$|[ \t]+(?:[0-9]+|[가-힣])\.))",
    re.MULTILINE,
)


BRACKETED_OMISSION = re.compile(
    rf"[([{{<〈《〔【「『〖〘〚](?:{OMISSION_WORDS}|[.…⋯·]{{2,}})[)\]}}>〉》〕】」』〗〙〛]|[⋯…]"
)


LABELS = tuple(re.compile(pattern) for pattern in (
    r"^([0-9]+\.)", r"^([가-힣]\.)", r"^([0-9]+\))", r"^([가-힣]\))",
    r"^(\([0-9]+\))", r"^(\([가-힣]\))",
))


def notice_order(notice):
    return (notice[EFFECTIVE], notice[ISSUED],
            tuple(map(int, re.findall(r"[0-9]+", notice[NUMBER]))), notice[SEQUENCE])


def marker(text):
    compact = SPACE.sub("", unicodedata.normalize("NFKC", text))
    return bool(re.fullmatch(rf"(?:{OMISSION_WORDS}|[.…⋯·]{{2,}})", compact)
                or BRACKETED_OMISSION.fullmatch(compact))


def clause_lines(lines):
    parents = {}
    paths = {}
    for index, line in enumerate(lines):
        for depth, pattern in enumerate(LABELS):
            match = pattern.match(line.strip())
            if match:
                parents = {level: token for level, token in parents.items() if level < depth}
                parents[depth] = match[0]
                paths[index] = tuple(parents.items())
                break
    return paths


def omissions(body):
    result = []
    lines = body.splitlines()
    paths = clause_lines(lines)
    for index, line in enumerate(lines):
        path = paths.get(index)
        content = line.strip()
        if path:
            content = content[len(path[-1][1]):].strip()
        compact = SPACE.sub("", unicodedata.normalize("NFKC", content))
        if (marker(content) or BRACKETED_OMISSION.search(compact)
                or re.search(r"\.{3,}|(?:이하|중간|일부)생략$"
                             r"|(?:아래|관련)표(?:는|의경우).{0,60}첨부.{0,60}(?:참고|참조)", compact)):
            result.append((index, path, marker(content)))
    return result


def clause_before_proviso(lines, index, paths, previous, previous_paths):
    heading = next((i for i in reversed(paths) if i < index), None)
    if heading is None or any(line.strip() for line in lines[heading + 1:index]):
        return []
    path = paths[heading]
    outlines = tuple(path[:depth] for depth in range(1, len(path) + 1))
    signature = [SPACE.sub("", lines[i]) for i, key in paths.items()
                 if i <= heading and key in outlines]
    matches = [i for i, key in previous_paths.items() if key == path]
    if len(matches) != 1:
        return []
    start = matches[0]
    previous_signature = [SPACE.sub("", previous[i]) for i, key in previous_paths.items()
                          if i <= start and key in outlines]
    if signature != previous_signature:
        return []
    stop = next((i for i, key in previous_paths.items()
                 if i > start and key[:len(path)] != path), len(previous))
    fragment = previous[start + 1:stop]
    if any(re.match(r"^[-–―]\s*다만\s*[,，]", line.strip()) for line in fragment):
        return []
    return fragment


def restore_omissions(body, prior):
    lines = body.splitlines()
    previous = prior["text"].splitlines() if prior and prior["status"] == "in_force" else []
    previous_paths = clause_lines(previous)
    replacements = []
    unresolved = []
    current_paths = clause_lines(lines)
    for index, path, whole in omissions(body):
        fragment = []
        if whole and previous:
            if len(lines) == 1 and not path and not prior["source"].get("partial"):
                fragment = previous
            elif path:
                matches = [start for start, key in previous_paths.items() if key == path]
                if len(matches) == 1:
                    start = matches[0]
                    stop = next((i for i, key in previous_paths.items()
                                 if i > start and key[:len(path)] != path), len(previous))

                    next_clause = next((i for i in current_paths if i > index), len(lines))
                    if (not any(line.strip() for line in lines[index + 1:next_clause])
                            and (next_clause == len(lines)
                                 or current_paths[next_clause][:len(path)] != path)):
                        fragment = previous[start:stop]
            else:

                before = next((line.strip() for line in reversed(lines[:index]) if line.strip()), None)
                after = next((line.strip() for line in lines[index + 1:] if line.strip()), None)
                left = [i for i, line in enumerate(previous) if line.strip() == before]
                right = [i for i, line in enumerate(previous) if line.strip() == after]
                if after and re.match(r"^[-–―]\s*다만\s*[,，]", after):
                    fragment = clause_before_proviso(lines, index, current_paths, previous, previous_paths)
                elif len(left) == len(right) == 1 and left[0] < right[0]:
                    fragment = previous[left[0] + 1:right[0]]
        prior_has_only_omissions = prior and all(
            reason.startswith("생략 범위 확인 필요") for reason in prior["source"].get("unresolved", [])
        )
        if fragment and prior_has_only_omissions and not omissions("\n".join(fragment)):
            replacements.append((index, fragment))
        else:
            unresolved.append(f"생략 범위 확인 필요 (원문 {index + 1}행)")
    for index, fragment in reversed(replacements):
        lines[index:index + 1] = fragment
    return "\n".join(lines).strip(), [index + 1 for index, _ in replacements], unresolved


def mark_partial(source, *reasons):
    source["partial"] = True
    source.setdefault("unresolved", []).extend(reasons)


def revision(item_id, date, action, title, path, body, source):
    deleted = action == "삭제"
    body = "" if deleted else normalize_punctuation(body).strip()
    identifier = hashlib.sha256(f"{item_id}|{date}|{body}".encode()).hexdigest()[:16]
    return {"series": SERIES, "item_id": item_id, "revision_id": identifier,
            "valid_from": date, "valid_to": None, "status": "deleted" if deleted else "in_force",
            "action": action, "title": title, "path": path, "text": body, "source": source,
            "supersedes": None}


def mark_unplaced(unplaced, reason, source, entry):
    unplaced.append({"series": SERIES, "reason": reason, "source": source,
                     "item_id": entry.get("block_identity") or entry.get("item_id"),
                     "title": entry.get("title"), "action": entry.get("action")})


def later_starts(notice, document, postponing=None):
    """Criterion to its own start day and the addendum that gives it: "다만, … 개정 규정은 …부터 시행한다".

    `postponing` holds the documents of the notices in POSTPONED by number."""
    found = {}
    criteria = [entry for entry in document["entries"] if entry["class_no"] and "change" not in entry]
    names = {attachment["ordinal"]: SPACE.sub("", attachment.get("original_name", "")) for attachment in document["attachments"]}
    keys = {item_key(notice[NUMBER], entry["block_identity"], entry["title"]): entry for entry in criteria}
    for scope, day, source in _addendum_days(document):
        if day is None or day == notice[EFFECTIVE] and scope.endswith("이고시는"):
            continue
        annex = re.search(r"(별지[0-9]+)의개정", scope)
        for key, entry in keys.items():
            if key.split("]", 1)[1] in scope or annex and annex[1] in names[entry["attachment_ordinal"]]:
                found[key] = {**source, "effective": day}
    for (number, key), (later, day) in POSTPONED.items():
        if number == notice[NUMBER] and key in keys and postponing:
            found[key] = next({**source, "effective": day} for scope, printed, source in _addendum_days(postponing[later])
                              if printed == day and key.split("]", 1)[1] in scope)
    return found


def unread_starts(notice, document):
    """Other start days of the addendum that name a criterion not found here, so the day of every criterion is open."""
    criteria = [entry for entry in document["entries"] if entry["class_no"]]
    named = {key.split("]", 1)[1] for entry in criteria for key in (entry["block_identity"], norm_title("", entry["title"]))}
    named |= {row["block_identity"].split("]", 1)[1] for row in document.get("change_rows", ())}
    files = {attachment["ordinal"]: SPACE.sub("", attachment.get("original_name", "")) for attachment in document["attachments"]}

    def found(scope):
        if annex := re.search(r"(별지[0-9]+)의개정", scope):
            return any(annex[1] in files[entry["attachment_ordinal"]] for entry in criteria)
        # A class heading starts an item and its products end it.
        heading = r"\[(?:[0-9]{3}|일반원칙)\]"
        *parts, rest = scope.split("(품명")
        if not parts or re.search(heading, rest):
            parts.append(rest)
        items = [item for part in parts for item in (re.split(heading, part)[1:] or [part])]
        return all(any(name in item for name in named) for item in items)

    # A notice of comparison rows gives such a criterion no day at all (l1.drug_changes.start_days).
    return [day or "날짜 없음" for scope, day, _ in _addendum_days(document)
            if (not document.get("change_rows") if day is None else day != notice[EFFECTIVE] and not found(scope))]


def _addendum_days(document):
    """Each day an addendum gives, with the words before it and its place. A day without a year is the first one from the
    issue of the notice; a clause for some criteria without any day comes with None."""
    issued = document["version"][ISSUED]
    for entry in document["entries"]:
        if entry["action"] not in {"notice", "other"} or not re.search(r"부\s*칙", entry["body"]):
            continue
        attachment = next(item for item in document["attachments"] if item["ordinal"] == entry["attachment_ordinal"])
        if not source_allowed(attachment["source_url"]):
            continue
        source = {"url": attachment["source_url"], "attachment_sha256": attachment["sha256"],
                  "locator": f"{document['version'][SEQUENCE]}:{attachment['ordinal']}:부칙"}
        addendum = ADDENDUM_END.split(SPACE.sub("", re.split(r"부\s*칙", entry["body"])[-1]).casefold())[0]
        cursor = 0
        for match in LATER_DAY.finditer(addendum):
            year, day = match[1] or issued[:4], match[2].zfill(2) + match[3].zfill(2)
            if not match[1] and year + day < issued:
                year = str(int(year) + 1)
            yield addendum[cursor:match.start()], year + day, source
            cursor = match.end()
        if undated := re.search(r"(?:다만|단),.*?부터(?:적용·?)?시행", addendum[cursor:]):
            yield undated[0], None, source


def postponing_documents(notice, notices, normalized):
    numbers = {later for (number, _), (later, _) in POSTPONED.items() if number == notice[NUMBER]}
    return {other[NUMBER]: read_json(normalized / f"{other[SEQUENCE]}.json") for other in notices if other[NUMBER] in numbers}


def entries_for_notice(notice, doc, unplaced, later=None):
    attachments = {a["ordinal"]: a for a in doc["attachments"]}
    candidates = defaultdict(list)
    for entry in doc["entries"]:
        ordinal = entry["attachment_ordinal"]
        attachment = attachments.get(ordinal, {})
        url = attachment.get("source_url")
        source = {"publisher": "MOHW", "notice_no": notice[NUMBER], "issued": notice[ISSUED],
                  "url": url if source_allowed(url) else None,
                  "attachment_sha256": entry["attachment_sha256"],
                  "locator": f"{notice[SEQUENCE]}:{ordinal}:{entry['block_identity']}"}
        action = entry["action"]
        if action in AUXILIARY:
            mark_unplaced(unplaced, "보조 자료", source, entry)
            continue
        if action == "" and notice[NUMBER] in UNMARKED_AMENDMENTS:
            action = "변경"
        if (action not in ACTIONS or not entry["title"].strip() or not entry["class_no"]
                or (entry["block_identity"] != norm_title(entry["class_no"], entry["title"])
                    and (notice[NUMBER], entry["block_identity"]) not in PUBLISHED_PLACEMENTS)):
            mark_unplaced(unplaced, "항목 식별자 또는 개정 구분 불명", source, entry)
            continue
        if source["url"] is None or attachment.get("sha256") != entry["attachment_sha256"]:
            mark_unplaced(unplaced, "첨부 출처 불일치", source, entry)
            continue
        if action != entry["action"]:
            source["action_as_printed"] = entry["action"]
        key = item_key(notice[NUMBER], entry["block_identity"], entry["title"])
        effective = notice[EFFECTIVE]
        if later and key in later:
            effective, source["effective_exception"] = later[key]["effective"], dict(later[key])
        if change := entry.get("change"):
            effective, source["change_method"] = change["effective"], change["method"]
        if stay := STAYED_STARTS.get((notice[NUMBER], key)):
            if action != "신설":
                raise ValueError("집행정지로 늦게 시행된 기준은 신설이어야 합니다")
            effective, source["stay"] = stay["until"], dict(stay)
        record = revision(key, effective, action, entry["title"],
                          ["Ⅱ. 약제", entry["class_header"] or f"[{entry['class_no']}]"], entry["body"], source)
        candidates[record["item_id"]].append((record, entry, attachment))
    for rows in candidates.values():
        if len(rows) == 1:
            record, entry, _ = rows[0]
            yield record, entry["body"]
            continue
        signatures = {(record["action"], SPACE.sub("", record["text"])) for record, _, _ in rows}
        corrected = [row for row in rows if re.search(r"수정\.[^.]+$", row[2].get("original_name", ""))]
        if len(corrected) == 1 or len(signatures) == 1:
            winner = corrected[0] if len(corrected) == 1 else min(rows, key=lambda row: row[1]["attachment_ordinal"])
            for row in rows:
                if row is not winner:
                    mark_unplaced(unplaced, "같은 고시의 중복 또는 수정 전 첨부", row[0]["source"], row[1])
            record, entry, _ = winner
            yield record, entry["body"]
        else:
            for record, entry, _ in rows:
                mark_unplaced(unplaced, "같은 고시의 항목 ID 충돌", record["source"], entry)


def consolidate_notices(notices, normalized, *, source_bodies=None):
    by_id = defaultdict(list)
    unplaced = []
    events, textless = [], []
    for notice in sorted(notices, key=notice_order):
        seq = notice[SEQUENCE]
        path = normalized / f"{seq}.json"
        doc = read_json(path) if path.exists() else None
        if (not doc or doc["version"] != notice or not doc.get("complete")
                or not date_ok(notice[EFFECTIVE]) or not date_ok(notice[ISSUED])):
            unplaced.append({"series": SERIES, "reason": "정규화 고시 또는 메타데이터 확인 필요",
                             "sequence": seq, "notice_no": notice[NUMBER]})
            continue
        later = later_starts(notice, doc, postponing_documents(notice, notices, normalized))
        unread = unread_starts(notice, doc)
        if unread:
            print(f"부칙 시행일 검토 대기 {notice['발령번호']}호: {', '.join(unread)} 시행 항목을 찾지 못했습니다")
        for record, source_body in entries_for_notice(notice, doc, unplaced, later):
            if unread and record["item_id"] not in later:
                record["source"]["start_unread"] = True
            if source_bodies is not None:
                source_bodies[record["source"]["locator"]] = source_body
            events.append((record["valid_from"], notice_order(notice)[1:], record))
        textless.extend(change_reference(notice, doc, change) for change in doc.get("textless_changes", ())
                        if change["effective"])
    for _, _, record in sorted(events, key=lambda event: event[:2]):
        history = by_id[record["item_id"]]
        prior = history[-1] if history else None
        source = record["source"]
        action = record["action"]
        in_force = prior and prior["status"] == "in_force"
        if action == "신설" and in_force:
            if (record["item_id"] in REPEATED_ANNEX.get(source["notice_no"], set())
                    and SPACE.sub("", record["text"]) == SPACE.sub("", prior["text"])):
                mark_unplaced(unplaced, "고시 본문의 변경 대상 밖에 있는 별지 재수록", source, record)
                unplaced[-1]["prior_source"] = prior["source"]
                continue
            mark_unplaced(unplaced, "유효 항목에 신설 표기", source, record)
            unplaced[-1]["prior_source"] = prior["source"]
            source["action_as_printed"] = action
            source["partial"] = True
            source.setdefault("unresolved", []).append("신설 표기와 이전 유효 항목의 동일성 확인 필요")
            action = "변경"
        if action in {"변경", "삭제"} and not in_force:
            source["baseline_missing"] = True
            if prior:
                mark_unplaced(unplaced, "삭제 상태의 항목에 변경 또는 삭제 표기", source, record)
                unplaced[-1]["prior_source"] = prior["source"]
                mark_partial(source, "삭제 이후 재신설 근거 확인 필요")
        if action != "삭제":
            # The text held is not the one this notice changed when a notice between them changed it.
            current = None if prior and changed_between(textless, prior, record["valid_from"]) else prior
            body, restored, unresolved = restore_omissions(record["text"], current)
            if restored:
                source["restored_lines"] = restored
                source["restored_from"] = {k: prior["source"][k] for k in
                                           ("notice_no", "locator", "url", "attachment_sha256")}
            if unresolved or not body:
                mark_partial(source, *(unresolved or ["본문 확인 필요"]))
            record = revision(record["item_id"], record["valid_from"], action, record["title"],
                              record["path"], body, source)
        if history and history[-1]["valid_from"] == record["valid_from"]:
            prior = history.pop()
            if prior["source"].get("baseline_missing") and record["action"] in {"변경", "삭제"}:
                source["baseline_missing"] = True
            if prior["action"] == "신설" and record["action"] in {"변경", "삭제"}:
                source["same_day_creation"] = prior["source"]
            elif prior["source"].get("same_day_creation"):
                source["same_day_creation"] = prior["source"]["same_day_creation"]
            if prior["action"] == "삭제" and record["action"] == "신설":
                source["same_day_deletion"] = prior["source"]
            mark_unplaced(unplaced, "동일 시행일 후속 고시로 대체", prior["source"], prior)
            unplaced[-1].update(valid_from=prior["valid_from"], text=prior["text"], status=prior["status"])
        history.append(record)
    for history in by_id.values():
        for index, row in enumerate(history):
            until = history[index + 1]["valid_from"] if index + 1 < len(history) else None
            if row["status"] == "in_force" and (changes := changed_between(textless, row, until)):
                row["source"]["unverified_successors"] = [
                    {key: value for key, value in change.items() if key != "items"} for change in changes]
    return dict(by_id), unplaced


def change_reference(notice, document, change):
    """A notice that changed a criterion on a day and prints only the changed clauses."""
    attachment = next(item for item in document["attachments"] if item["ordinal"] == change["attachment_ordinal"])
    return {"items": {change["item_id"], change["previous_item_id"]}, "notice_no": notice[NUMBER],
            "effective": change["effective"], "url": notice_page(notice[SEQUENCE]), "changed_clauses_only": True,
            "locator": f"{notice[SEQUENCE]}:{change['attachment_ordinal']}:{change['item_id']}",
            "attachment_sha256": attachment["sha256"]}


def changed_between(textless, row, until):
    """The changes without a text after an edition starts and before the next one does."""
    return sorted((change for change in textless if row["item_id"] in change["items"]
                   and row["valid_from"] < change["effective"] and (until is None or change["effective"] < until)),
                  key=lambda change: change["effective"])


def attach_predecessors(by_id, portal_items):
    validate_credential_fields(portal_items)
    local = {(row["item_id"], row["source"]["notice_no"], row["valid_from"]): row
             for history in by_id.values() for row in history}
    for item in portal_items:
        record = local.get((item["item_id"], item["notice_no"], item["effective"]))
        if not record or not record["source"].get("baseline_missing"):
            continue
        predecessors = record["source"].setdefault("predecessor_references", [])
        for reference in item["history"]:
            evidence = {**reference, "locator": item["id"], "url": item["url"]}
            if evidence not in predecessors:
                predecessors.append(evidence)


def portal_source(item):
    source = {"publisher": "HIRA", "notice_no": item["notice_no"], "issued": item["issued"],
              "posted": item["published"], "url": item["url"] if source_allowed(item["url"]) else None,
              "attachment_sha256": item["html_sha256"], "locator": item["id"] + "#.view",
              "effective_source": item["effective_source"]}
    if not date_ok(item["effective"]):
        source["start_unknown"] = True
    return source


def portal_copy_key(item_id, notice_no, effective, text):
    body = body_key(text or "")
    if date_ok(effective) and body:
        return item_id.partition("]")[2], notice_no, effective, body


def same_portal_path(item, copy):
    if item["path"] == copy["path"]:
        return True
    path = copy["path"]
    class_prefix = copy["item_id"].partition("]")[0] + "]"
    return (item["path"] in (["Ⅱ. 약제"], ["Ⅱ. 약제", "[미상]"])
            and len(path) == 2 and path[0] == "Ⅱ. 약제"
            and path[1].split("]", 1)[0] + "]" == class_prefix and class_prefix != "[미상]")


def incomplete_copy(text):
    return bool(COPY_OMISSION.search(unicodedata.normalize("NFKC", text)) or omissions(text))


def add_portal_baselines(by_id, unplaced, portal_items, as_of, *, source_bodies=None):
    if source_bodies is None:
        source_bodies = {}
    official = defaultdict(list)
    for history in by_id.values():
        for row in history:
            if row["source"]["publisher"] == "MOHW" and row["status"] == "in_force":
                body = source_bodies.get(row["source"]["locator"], row["text"])
                key = portal_copy_key(row["item_id"], row["source"]["notice_no"], row["valid_from"], body)
                if key:
                    official[key].append(row)
    groups = defaultdict(list)
    for item in portal_items:
        if item["match"] in {"hira_only", "ambiguous"}:
            groups[item["item_id"]].append(item)
    for item_id, rows in sorted(groups.items()):
        candidates = [item for item in rows if not item["superseded"]
                      and (item["effective"] or item["mtgHmeDd"]) <= as_of]
        candidate_counts = Counter(item["effective"] or item["mtgHmeDd"] for item in candidates)
        latest = max(candidates, key=lambda row: (row["effective"] or row["mtgHmeDd"], row["id"]), default=None)
        earlier_notices = {reference["notice_no"] for reference in latest["history"]} if latest else set()
        for item in rows:
            source = portal_source(item)
            key = portal_copy_key(item_id, item["notice_no"], item["effective"], item["text"])
            copies = official.get(key, ())
            copy = copies[0] if len(copies) == 1 else None
            digest = source["attachment_sha256"]
            verified_source = source["url"] and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
            if item["superseded"]:
                reason = "HIRA가 표시한 삭제·변경 이전 게시물"
                source["successor_reference"] = item["superseded"]
                source["end_unknown"] = True
            elif item not in candidates:
                reason = "기준일 이후 HIRA 게시물"
            elif item is not latest:
                reason = "HIRA 목록에 연결된 이전 게시물"
            elif (item_id.startswith("[미상]") and verified_source and item["match"] != "ambiguous"
                  and candidate_counts[item["effective"] or item["mtgHmeDd"]] == 1
                  and copy is not None and copy is by_id[copy["item_id"]][-1] and copy["valid_to"] is None
                  and not (copy["source"].get("end_unknown") or copy["source"].get("unverified_successors"))
                  and same_portal_path(item, copy)
                  and not any(incomplete_copy(text) for text in (
                      item["text"], source_bodies.get(copy["source"]["locator"], copy["text"]), copy["text"]
                  ))):
                reason = "동일 시행일·본문의 복지부 고시로 대체"
                source["superseded_by"] = {
                    "item_id": copy["item_id"], "revision_id": copy["revision_id"], "effective": copy["valid_from"],
                    "notice_no": copy["source"]["notice_no"], "locator": copy["source"]["locator"],
                    "attachment_sha256": copy["source"]["attachment_sha256"],
                    "body_sha256": hashlib.sha256(key[-1].encode()).hexdigest(),
                }
            elif item_id in by_id:
                reason = "HIRA와 트래커의 항목 ID 충돌"
            elif not verified_source:
                reason = "HIRA 출처 확인 필요"
            else:
                if item["match"] == "ambiguous" or any(
                        other is not item and (other["effective"] or other["mtgHmeDd"]) <= as_of
                        and ((other["effective"] or other["mtgHmeDd"]) >=
                             (item["effective"] or item["mtgHmeDd"])
                             or (other["notice_no"] not in earlier_notices and
                                 SPACE.sub("", other["title"]).casefold() !=
                                 SPACE.sub("", item["title"]).casefold()))
                        for other in rows if not other["superseded"]):
                    mark_partial(source, "HIRA 항목 동일성 확인 필요")
                if not item["text"] or omissions(item["text"]):
                    mark_partial(source, "HIRA 기준 전문 확인 필요")
                by_id[item_id] = [revision(item_id, item["effective"], "baseline", item["title"],
                                           item["path"], item["text"] or "", source)]
                continue
            mark_unplaced(unplaced, reason, source, item)


def flag_reference_gaps(by_id, issues, unplaced):
    for issue in issues:
        if issue["match"] != "matched" or issue["superseded"] or not issue["newer"]:
            continue
        record = by_id[issue["item_id"]][-1]
        source = record["source"]
        source["end_unknown"] = True
        source.setdefault("unverified_successors", []).append({
            "notice_no": issue["notice_no"], "effective": issue["effective"], "locator": issue["id"],
            "url": issue["url"], "attachment_sha256": issue["html_sha256"],
        })
        mark_unplaced(unplaced, "HIRA 후속 고시 또는 시행일 확인 필요", source, record)


def link_revisions(by_id):
    records = []
    for item_id, history in sorted(by_id.items()):
        for index, row in enumerate(history):
            row["supersedes"] = history[index - 1]["revision_id"] if index else None
            row["valid_to"] = history[index + 1]["valid_from"] if index + 1 < len(history) else None
            records.append(row)
    return records


def end_successions(records, claims, notices, normalized):
    histories = defaultdict(list)
    for row in records:
        histories[row["item_id"]].append(row)
    by_sequence = {notice[SEQUENCE]: notice for notice in notices}
    for claim in checked_successions(claims, SERIES):
        evidence, predecessor, end = claim["evidence"], claim["predecessor"], claim["end"]
        merge = claim["treatment"] == "merge"
        notice = by_sequence.get(evidence["sequence"])
        history = histories.get(claim["successor"]["item_id"] if merge else predecessor["item_id"])
        marker = (predecessor["notice_no"], predecessor["valid_from"])
        if notice is None and not any((row["source"]["notice_no"], row["valid_from"]) == marker
                                      for row in history or ()):
            continue
        path = normalized / f'{evidence["sequence"]}.json'
        document = read_json(path) if notice and path.exists() else None
        attachment = next((item for item in (document or {}).get("attachments", ())
                           if item["ordinal"] == evidence["attachment_ordinal"]), None)
        unverified = claim.get("unverified_from")
        if merge:
            index = next((index for index, row in enumerate(history or ())
                          if (row["source"]["notice_no"], row["valid_from"]) == marker), None)
            last = history[index] if index is not None else None
            successors = history[index + 1:] if index is not None else []
            if predecessor["item_id"] in histories:
                last = None
        else:
            last = history[-1] if history else None
            successors = histories.get(claim["successor"]["item_id"])
        if (document is None or notice[NUMBER] != evidence["notice_no"] or notice[EFFECTIVE] != (unverified or end)
                or document["version"] != notice or not isinstance(evidence["locator"], str) or not evidence["locator"].strip()
                or not attachment or attachment["sha256"] != evidence["attachment_sha256"]
                or not source_allowed(attachment.get("source_url"))
                or not last or last["status"] != "in_force"
                or last["valid_to"] not in ((end,) if merge else (None, end))
                or (last["source"]["notice_no"], last["valid_from"]) != marker
                or not successors or not successors[0]["valid_from"] or successors[0]["valid_from"] < end
                or (merge and successors[0]["valid_from"] != end)):
            raise ValueError(f"검토한 약제 승계 근거가 원장과 일치하지 않습니다 [{predecessor['item_id']}]")
        if merge:
            if unverified:
                last["source"]["unverified_from"] = unverified
                last["source"].setdefault("unverified_successors", []).append({
                    "notice_no": evidence["notice_no"], "effective": unverified, "locator": evidence["locator"],
                    "url": attachment["source_url"], "attachment_sha256": evidence["attachment_sha256"],
                })
            continue
        revision = successors[0]["revision_id"] if successors[0]["valid_from"] == end else None
        last["valid_to"] = end
        last["source"]["successor"] = successor_source(claim, revision, attachment["source_url"])
    return records


def validate(records):
    previous = {}
    revisions = set()
    for row in records:
        item_id = row["item_id"]
        prior = previous.get(item_id)
        source = row["source"]
        start = row["valid_from"]
        if ((start is None and (not source.get("start_unknown") or prior or row["valid_to"]))
                or (start is not None and (not date_ok(start) or source.get("start_unknown")))
                or (row["valid_to"] is not None and (
                    not date_ok(row["valid_to"]) or row["valid_to"] <= start))):
            raise ValueError(f"유효기간 오류 [{item_id}]")
        if prior:
            if prior["valid_to"] != row["valid_from"] or row["supersedes"] != prior["revision_id"]:
                raise ValueError(f"유효기간 또는 이전 개정 연결 오류 [{item_id}]")
        elif row["supersedes"] is not None:
            raise ValueError(f"첫 개정의 이전 개정 연결 오류 [{item_id}]")
        expected = revision(item_id, row["valid_from"], row["action"], row["title"], row["path"],
                            row["text"], row["source"])
        if (row["revision_id"] in revisions or any(row[key] != expected[key]
                for key in ("revision_id", "status", "text"))):
            raise ValueError(f"개정 식별자, 상태 또는 본문 오류 [{item_id}]")
        if (not source_allowed(source["url"])
                or (source["issued"] is not None and not date_ok(source["issued"]))
                or (source["publisher"] == "MOHW" and not date_ok(source["issued"]))
                or (source["publisher"] == "HIRA" and not date_ok(source["posted"]))
                or not re.fullmatch(r"[a-f0-9]{64}", source["attachment_sha256"])):
            raise ValueError(f"출처 오류 [{item_id}]")
        if source.get("partial") != (True if source.get("unresolved") else None):
            raise ValueError(f"전문 확인 사유 누락 [{item_id}]")
        if (row["status"] == "in_force" and (not row["text"] or omissions(row["text"]))
                and not source.get("partial")):
            raise ValueError(f"전문 확인 표시 누락 [{item_id}]")
        if (row["action"] == "신설" and prior and prior["status"] == "in_force"
                and not source.get("same_day_deletion")):
            raise ValueError(f"유효 항목의 중복 신설 [{item_id}]")
        if (row["action"] in {"변경", "삭제"} and (not prior or prior["status"] == "deleted")
                and not (source.get("baseline_missing") or source.get("same_day_creation"))):
            raise ValueError(f"기저 기준 누락 표시 필요 [{item_id}]")
        validate_credential_fields(row)
        revisions.add(row["revision_id"])
        previous[item_id] = row
    if any(row["valid_to"] is not None and row["valid_to"] != row["source"].get("successor", {}).get("effective")
           for row in previous.values()):
        raise ValueError("항목의 마지막 개정은 종료일이 없어야 합니다")


def validate_sources(records, notices, normalized, portal_items, unplaced):
    official, starts = {}, {}
    for notice in notices:
        path = normalized / f"{notice[SEQUENCE]}.json"
        if not path.exists():
            continue
        document = read_json(path)
        starts[notice[SEQUENCE]] = later_starts(notice, document, postponing_documents(notice, notices, normalized))
        for entry in document["entries"]:
            locator = f"{notice[SEQUENCE]}:{entry['attachment_ordinal']}:{entry['block_identity']}"
            official.setdefault(locator, []).append((notice, entry))
    portal = {item["id"] + "#.view": item for item in portal_items}
    replayed = {row["source"]["locator"]: row for row in records}
    replayed.update({row["source"]["locator"]: row for row in unplaced
                     if row["reason"] == "동일 시행일 후속 고시로 대체"})

    for row in replayed.values():
        source = row["source"]
        locator = source["locator"]
        if source["publisher"] == "HIRA":
            item = portal[locator]
            if (source != {**portal_source(item), **{k: v for k, v in source.items()
                                                   if k in {"partial", "unresolved"}}}
                    or row["valid_from"] != item["effective"] or row["action"] != "baseline"
                    or row["item_id"] != item["item_id"]
                    or row["text"] != normalize_punctuation(item["text"] or "").strip()):
                raise ValueError(f"HIRA 원문 대조 오류 [{locator}]")
            continue
        date_evidence = source.get("effective_exception", {})
        prior_source = source.get("restored_from")
        prior = replayed[prior_source["locator"]] if prior_source else None
        for notice, entry in official.get(locator, []):
            original = normalize_punctuation(entry["body"]).strip()
            if row["action"] == "삭제":
                expected, restored = "", []
            else:
                expected, restored, _ = restore_omissions(original, prior)
            later = starts[notice[SEQUENCE]].get(row["item_id"], {}).get("effective")
            stay = STAYED_STARTS.get((notice[NUMBER], row["item_id"]))
            change = entry.get("change", {})
            expected_date = (stay["until"] if stay else later if later
                             else change.get("effective") or notice[EFFECTIVE])
            expected_action = entry["action"]
            if (expected_action == "" and notice[NUMBER] in UNMARKED_AMENDMENTS
                    or expected_action == "신설" and source.get("action_as_printed") == "신설"):
                expected_action = "변경"
            if (source["notice_no"] == notice[NUMBER] and source["issued"] == notice[ISSUED]
                    and row["valid_from"] == expected_date
                    and date_evidence.get("effective") == later
                    and source.get("stay") == stay and source.get("change_method") == change.get("method")
                    and row["action"] == expected_action
                    and source.get("action_as_printed", row["action"]) == entry["action"]
                    and entry["attachment_sha256"] == source["attachment_sha256"]
                    and row["item_id"] == item_key(notice[NUMBER], entry["block_identity"], entry["title"])
                    and row["text"] == expected and source.get("restored_lines", []) == restored
                    and (not prior or prior["item_id"] == row["item_id"])):
                break
        else:
            raise ValueError(f"복지부 시행일·개정 구분·본문 대조 오류 [{locator}]")
