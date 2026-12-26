"""The dated history of the criteria in notices that print their whole rule at every amendment."""
import json
import re
from collections import Counter
from difflib import SequenceMatcher
from functools import cache

from drug_criteria.contracts.benefit_rules import BENEFIT_RULES, DEVICES, ENDED_ANNEXES, HOME_CARE, REVIEWED_DIFFERENCES, UNPRINTED_ADDENDA, annex_division
from drug_criteria.contracts.notice_links import notice_url
from drug_criteria.l1.benefit_records import item_id, make_revision
from drug_criteria.parsing.benefit import printed_day
from drug_criteria.parsing.benefit_rules import annex_parts, annex_tables, differing_letters, letters
from drug_criteria.sources.law.benefit import notice_order
from drug_criteria.sources.law.benefit_rules import rule_folder

RELATED = re.compile(r"\s*\((?:제[^()]*관련|[^()]*규정에 따른[^()]*)\)\s*$")
DAY = re.compile(r"(\d{4}|[`'‘’]\d{2})\s*[.년]\s*(\d{1,2})\s*[.월]\s*(\d{1,2})\s*[.일]?\s*$")
# 별표 5, 별표 4의2, [별표 5], 별표 5(제목), or 별표 alone where a notice has one unnumbered annex.
ANNEX = re.compile(r"[\[<「『]?\s*별표\s*(\d+(?:\s*의\s*\d+)?)?\s*[\]>」』]?(?:\s*\([^()]*\))?")
ANNEX_RANGE = re.compile(r"별표\s*\d+(?:\s*의\s*\d+)?\s*(?:부터\s*별표|내지|[~∼～-])")
# 별표 5, 6 and 별표 5·6 name annex 6 as well.
ANNEX_LIST = re.compile(r"(별표\s*\d+(?:\s*의\s*\d+)?\s*(?:[,、·ㆍ‧]|및|와|과)\s*)(?=\d+(?:\s*의\s*\d+)?\s*(?:[,、·ㆍ‧]|및|와|과|의\s*개정|개정|[은는]|$))")
# An article begins a sentence; one that is only cited does not.
ARTICLE = re.compile(r"(?:(?<=[.>〉])|(?<=;)|^)\s*(제\s*\d+\s*조(?:의\s*\d+)?\s*\([^)]*\))")
STARTS = re.compile(r"(?:(?P<day>부터)|에)\s*시행(?:한다|하고|하며|하되|함)")
OFFICE_ARTICLE = re.compile(r"서식|준비행위|표준코드|실시기관")
ADDENDUM = re.compile(r"(?=부\s*칙\s*(?:\(.{0,200}?\)\s*)?(?:<|&lt;))", re.S)
PROVISION = re.compile(r"별표|별지|서식|제\s*\d+\s*조")
NOT_A_PART = re.compile(r"개정|규정|신설|항목|사항|각각|[의은는이가과와및]|\s")


def own_addendum(text, number):
    """The addendum of this amendment. The law centre prints those of every earlier one before it."""
    parts = [part for part in ADDENDUM.split(text) if letters(part)]
    named = [part for part in parts if re.search(rf"제\s*{re.escape(number)}\s*호", re.split(r">|&gt;", part)[0])]
    if parts and not named:
        raise ValueError(f"고시의 부칙을 찾을 수 없습니다 ({number})")
    return named[-1] if named else ""


def annex_number(key):
    """000402 is annex 4-2 (별표 4의2). A notice with one annex leaves out the number."""
    number = f"{int(key[:4])}의{int(key[4:])}" if int(key[4:]) else str(int(key[:4]))
    return "" if number == "0" else number


def addendum_articles(addendum):
    heads = list(ARTICLE.finditer(addendum))
    return [" ".join(addendum[head.start(1):after.start(1) if after else None].split())
            for head, after in zip(heads, [*heads[1:], None])]


def annexes_named(text):
    """Each annex the text names, and whether it names only a part of it."""
    while (listed := ANNEX_LIST.sub(r"\1별표 ", text)) != text:
        text = listed
    for named in ANNEX.finditer(text):
        rest = re.split(r"[,、·ㆍ‧]|별표|별지|제\s*\d+\s*조", text[named.end():])[0]
        yield re.sub(r"\s", "", named[1] or ""), bool(NOT_A_PART.sub("", rest))


def later_start(addendum, number):
    """The day an annex starts when the addendum gives it one of its own, and the words when a part of it has another.

    Every clause of the addendum that starts something is read. One that names the annex without a day this can read
    stops the collection, so that a text is never shown under a day nobody checked."""
    whole, part = None, ""
    for sentence in re.split(r"(?<=[다함])\.\s*", " ".join(addendum.split())):
        begin = 0
        for start in STARTS.finditer(sentence + "."):
            clause, begin = sentence[begin:start.start()], start.end()
            found = DAY.search(clause) if start["day"] else None
            named = [partly for name, partly in annexes_named(clause[:found.start()] if found else clause) if name == number]
            if ANNEX_RANGE.search(clause):
                raise ValueError(f"부칙이 별표 여러 개의 시행일을 한꺼번에 정했습니다 ({clause.strip()[:80]})")
            if not named:
                continue
            day = printed_day(found.groups()) if found else None
            if not day:
                raise ValueError(f"부칙에서 별표 {number}의 시행일을 읽을 수 없습니다 ({clause.strip()[:80]})")
            if all(named):
                part = f"{re.sub('^(?:다만|단)?[ ,.]*', '', clause.strip())}부터 시행"
            elif whole not in (None, day):
                raise ValueError(f"부칙이 별표 {number}의 시행일을 두 번 정했습니다 ({clause.strip()[:80]})")
            else:
                whole = day
    return whole, part


def annex_articles(addendum, number, one_subject=False):
    """Articles of the addendum that say to whom this annex applies: those that name it, and those that name no annex and
    are not about paperwork. One that cites an article of the rule belongs to
    every annex only where the whole rule is about one subject.
    The one on the first day is left out unless it holds such a sentence too."""
    found = []
    for text in addendum_articles(addendum):
        names = {name for name, _ in annexes_named(text)}
        if "시행일" in ARTICLE.match(text)[1]:
            rest = STARTS.split(text)[-1]
            if number in {name for name, _ in annexes_named(rest)}:
                found.append(text)
        elif number in names or not names and not OFFICE_ARTICLE.search(ARTICLE.match(text)[1]) and (
                one_subject or not PROVISION.search(ARTICLE.sub("", text, count=1))):
            found.append(text)
    return found


def shared_letters(one, other):
    one, other = letters(one), letters(other)
    return SequenceMatcher(None, one, other, autojunk=False).find_longest_match().size


def renamed_parts(old, new):
    """A part that took the place of another under a like name is the same criterion. The likest pair goes first."""
    found = {}
    keys = [letters(name) for name in old], [letters(name) for name in new]
    for tag, a, b, c, d in SequenceMatcher(None, *keys, autojunk=False).get_opcodes():
        if tag != "replace":
            continue
        gone = [name for name in old[a:b] if letters(name) not in keys[1]]
        come = [name for name in new[c:d] if letters(name) not in keys[0]]
        pairs = sorted(((-shared_letters(before, after), m, n, before, after)
                        for m, before in enumerate(gone) for n, after in enumerate(come)))
        for shared, _, _, before, after in pairs:
            if shared <= -2 and -shared * 10 >= 3 * min(len(letters(before)), len(letters(after))) and before not in found.values() and after not in found:
                found[after] = before
    return found


def parts_without_heading(parts, held):
    """A notice may leave out one heading, and the text of that part then stands at the end of the one before it."""
    names = {letters(name) for name, _, _ in parts}
    result = list(parts)
    for name, text in held.items():
        if letters(name) in names or len(letters(text)) < 40:
            continue
        for index, (other, body, place) in enumerate(result):
            if other != name and body.rstrip().endswith(text.strip()):
                rest = body.rstrip()[:-len(text.strip())].rstrip()
                if letters(rest):
                    result[index:index + 1] = [(other, rest, place), (name, text, place)]
                    break
    return result


def official_text(value):
    text = value if isinstance(value, str) else "\n".join(map(official_text, value or ()))
    return re.sub(r"<img[^>]*>(?:</img>)?", "", text)


def rule_editions(versions, raw, tables):
    """The annexes with criteria of each edition, by rule, from the oldest. Their tables are added to those given."""
    read = cache(annex_parts)
    for rule in BENEFIT_RULES:
        editions, earlier = [], {}
        for version in sorted((item for item in versions if item["행정규칙ID"] == rule), key=notice_order):
            folder = rule_folder(version, raw)
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            annexes = {}
            if not letters(official_text(meta.get("supplement"))) and version["발령번호"] not in UNPRINTED_ADDENDA:
                raise ValueError(f"고시의 부칙이 비어 있습니다 ({version['발령번호']})")
            for attachment in meta["attachments"]:
                annex = meta["annexes"][str(attachment["ordinal"])]
                index, how = annex_division(rule, annex["title"])
                if index in annexes:
                    raise ValueError(f"한 고시에 같은 별표가 둘 있습니다 ({version['발령번호']})")
                parts, blocks = read(folder / attachment["stored_name"], annex["title"], how)
                tables.update(annex_tables(blocks, how))
                official = official_text(annex["text"])
                differing = differing_letters(blocks, official) if letters(official) else None
                # The centre sometimes leaves the text of an earlier edition on the page of a new one.
                before = earlier.setdefault(index, [])
                if (differing and differing > 4 and (rule, version["발령번호"], annex_number(annex["key"])) not in REVIEWED_DIFFERENCES
                        and not any(letters(page) == letters(official) or differing_letters(file, official) <= 4 for file, page in before)):
                    raise ValueError(f"별표 파일과 법제처 본문의 글자가 {differing}자 다릅니다 ({version['발령번호']} {annex['title'].strip()})")
                before.append((blocks, official))
                annexes[index] = attachment, annex, parts, differing
            editions.append((version, meta.get("supplement") or "", annexes))
        yield rule, editions


def build_rows(rule, editions):
    """One row for each edition of a criterion in which its letters differ."""
    _, path, _ = BENEFIT_RULES[rule]
    rows, held, compared = [], {}, Counter()
    seen = set()
    for version, supplement, annexes in editions:
        date, number = version["시행일자"], version["발령번호"]
        addendum = own_addendum(official_text(supplement), number)
        for index in seen - annexes.keys():
            # The list of this edition lacks an annex that a later one prints again: nobody knows its text then.
            if any(index in later for other, _, later in editions if other["시행일자"] > date):
                for row in held[index].values():
                    row["source"].setdefault("unverified_from", date)
            elif ENDED_ANNEXES.get((rule, index)) == number:
                for row in held.pop(index).values():
                    row["valid_to"] = date
                seen.discard(index)
            else:
                raise ValueError(f"고시에 실리던 별표가 없습니다. 폐지되었는지 확인해야 합니다 ({number} {BENEFIT_RULES[rule][0]})")
        for index, (attachment, printed, parts, differing) in annexes.items():
            compared["unprinted" if differing is None else "same" if differing <= 4 else "differing"] += 1
            before = held.setdefault(index, {})
            parts = parts_without_heading(parts, {name: row["text"] for name, row in before.items() if name})
            names = [name for name, _, _ in parts]
            if len(set(map(letters, names))) != len(names):
                raise ValueError(f"별표에 같은 이름의 항목이 있습니다 ({number})")
            renamed = renamed_parts(list(before), names)
            same = {letters(name): name for name in before}
            annex = annex_number(printed["key"])
            start, waiting = later_start(addendum, annex)
            start = start or date
            articles = annex_articles(addendum, annex, rule not in (HOME_CARE, DEVICES))
            title = RELATED.sub("", " ".join(printed["title"].split()))
            now = {}
            for name, text, place in parts:
                previous = before.pop(renamed.get(name) or same.get(letters(name), name), None)
                heading = f"{name} ({title})" if name else title
                if (previous and letters(previous["text"]) == letters(text) and letters(previous["title"]) == letters(heading)
                        and "unverified_from" not in previous["source"]):
                    now[name] = previous
                    continue
                source = {"publisher": "보건복지부", "notice_no": number, "issued": version["발령일자"],
                          "url": notice_url(version["행정규칙일련번호"]), "sequence": version["행정규칙일련번호"],
                          "attachment_sha256": attachment["sha256"], "attachment_ordinal": attachment["ordinal"],
                          "annex": annex, "locator": place}
                if articles:
                    source["addendum"] = articles
                if waiting:
                    source["date_note"] = waiting
                identifier = previous["item_id"] if previous else item_id([rule, index, letters(name), start])
                action = "변경" if previous else "신설" if index in seen else "baseline"
                row = make_revision(identifier, {"제목": heading, "path": list(path)}, start, text, action, source)
                if previous:
                    row["supersedes"], previous["valid_to"] = previous["revision_id"], start
                rows.append(row)
                now[name] = row
            for row in before.values():
                row["valid_to"] = start
            held[index] = now
            seen.add(index)
    return rows, compared


def rule_rows(versions, raw, tables=None):
    """The rows of every rule. The tables their texts print are added to the given ones, by text."""
    rows, compared = [], Counter()
    for rule, editions in rule_editions(versions, raw, {} if tables is None else tables):
        found, counts = build_rows(rule, editions)
        rows += found
        compared += counts
    for row in rows:
        if row["valid_to"] and row["valid_to"] <= row["valid_from"]:
            raise ValueError(f"전문 고시 기준의 시행 구간이 올바르지 않습니다 ({row['title']})")
    return rows, compared
