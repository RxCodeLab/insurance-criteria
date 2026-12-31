"""Small pieces of the criteria index that let a search page show direct matches, or the criteria similar
to the query, before the full index arrives.

The pieces are a pure function of the published index and date coverage, so the release check can rebuild them.
"""
from __future__ import annotations

import collections
import json
import re
from datetime import date, timedelta
from hashlib import sha256

from drug_criteria.contracts.coverage_dates import revision_member, stands_on
from drug_criteria.contracts.site_series import notice_member
from drug_criteria.contracts.text_normalization import compact_name
from drug_criteria.search.criterion_fields import phrase_fields
from drug_criteria.search.finder import finder_files
from drug_criteria.search.mfds_indexes import gram_bucket
from drug_criteria.search.query_shape import normalize_query_text, plain_name, spellings, squeezed


SLICE_ROOT = "search-slices/"
# Both constants must equal the ones in drug_criteria/site/assets/search-core.js.
SLICE_BUCKETS = 1024
SLICE_CRITERIA = 8
MEMBER_FIELDS = ("benefit_members", "date_members")
FIRST_DAY = "19000101"


def slice_meta(pin: dict) -> str:
    return (f'<meta name="search-slices" content="{SLICE_ROOT}" data-build="{pin["build"]}" '
            f'data-revisions="{pin["revisions"]}">')


def _encoded(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _dated(row: dict, member: dict) -> dict:
    start = member.get("valid_from") if member.get("kind") != "snapshot" else None
    return {**row, "title": member.get("title_display") or row["title"],
            "classDisplay": " › ".join(member.get("path_display") or ()),
            "effective_date": start or row["effective_date"]}


def _texts(rows: list[dict], members: list[dict]) -> set[str]:
    texts = set()
    for row in rows:
        for view in (row, *(_dated(row, member) for member in members)):
            texts.update(normalize_query_text(field) for field in phrase_fields(view))
            texts.update(compact_name(normalize_query_text(field)) for field in (view["title"], view.get("aliases") or ""))
        texts.add(squeezed(normalize_query_text(row["body"])))
        texts.update(squeezed(normalize_query_text(field)) for field in (
            row.get("class_header") or "", *(_dated(row, member)["classDisplay"] for member in members)))
    return texts | set(map(plain_name, texts))


def _head(editions: list[dict], members: dict, day: str) -> list:
    """Title, other names, class, start and end of the edition in force on a day. Without one, the newest, which ends at 0."""
    best = None
    for row in editions:
        member = notice_member(row) if row.get("series") == "hira_onc" else (
            revision_member({**row, "attachment_ordinal": row.get("coverage_ordinal")}, members))
        shown = _dated(row, member) if member and row.get("series") != "hira_onc" else row
        stands = bool(member) and stands_on(member, day)
        spans = [span for span in (member or {}).get("intervals") or () if len(span) == 2 and (span[0] or "") <= day and (not span[1] or day < span[1])]
        end = (spans[0][1] if spans else member.get("valid_to")) if stands else 0
        start = shown["effective_date"] or (member or {}).get("valid_from") or ""
        found = (stands, start, row["sequence"]), [row["title"] if shown is row else shown["title"], row.get("aliases") or "", row.get("class_header") or "",
                                                  int(start or 0), int(end) if end else 0 if end == 0 else None]
        if best is None or found[0] > best[0]:
            best = found
    return best[1]


def _members(view: dict) -> dict:
    members = {}
    for field in MEMBER_FIELDS:
        for member in view.get(field, ()):
            identity = member["item_id"], member["revision_id"]
            members[(*identity, member["attachment_ordinal"]) if member.get("attachment_ordinal") else identity] = member
    return members


def _past(keys: list[str], criteria_rows: dict, members: dict) -> dict:
    """What _head gives on every day: [first day, start, end, title, other names, class], the last three only when they change.
    It can change only on a day that the edition or its evidence names, or on the day after one."""
    classes, heads = {}, []
    for key in keys:
        editions, days = [row for _, _, row in criteria_rows[key]], {FIRST_DAY}
        for row in editions:
            member = notice_member(row) if row.get("series") == "hira_onc" else (
                revision_member({**row, "attachment_ordinal": row.get("coverage_ordinal")}, members))
            for named in {row["effective_date"], *re.findall(r'"([0-9]{8})"', json.dumps(member))}:
                if re.fullmatch(r"(?:19|20)[0-9]{6}", named or ""):
                    days |= {named, f"{date.fromisoformat(named) + timedelta(1):%Y%m%d}"}
        spans, before = [], None
        for day in sorted(days):
            title, aliases, path, start, end = found = _head(editions, members, day)
            if found != before:
                same = before and found[:3] == before[:3]
                spans.append([int(day), start, end, *(() if same else (title, aliases, classes.setdefault(path, len(classes))))])
            before = found
        heads.append(spans)
    return {"classes": list(classes), "heads": heads}


def _heads(keys: list[str], criteria_rows: dict, members: dict, day: str) -> dict:
    order, classes, heads = {key: place for place, key in enumerate(sorted(keys))}, {}, []
    for key in keys:
        title, aliases, path, start, end = _head([row for _, _, row in criteria_rows[key]], members, day)
        heads.append([title, aliases, classes.setdefault(path, len(classes)), start, end, order[key]])
    return {"day": day, "classes": list(classes), "heads": heads}


def _pages(keys: list[str], criteria_rows: dict) -> list:
    """Page addresses, apart from the titles: they are a third of the bytes, and a title can show before its link."""
    # Without a page address of its own the browser derives it from the key.
    pages = [criteria_rows[key][0][2].get("page_path") for key in keys]
    return [page.removeprefix("criteria/").removesuffix(".html") if page else [key] for key, page in zip(keys, pages)]


def _drugs(ingredients, pairs: dict, heads: list) -> dict[str, list[int]]:
    """The criteria that can hold an ingredient, for those that no title in force names: a product name then needs
    one request less. The same positions as slicePositions in search-core.js finds in the pair files."""
    held = {pair: set(positions) for pair, positions in pairs.items()}
    titles = "\n".join(normalize_query_text(head[0]) for head in heads if head[3] and head[4] is None)

    def holding(term):
        return set().union(*(set.intersection(*(held.get(name[at:at + 2], set()) for at in range(len(name) - 1)))
                             for name in {term, *spellings(term)} if len(name) > 1))

    found = {}
    for ingredient in sorted(set(map(normalize_query_text, ingredients))):
        if len(ingredient) < 2 or ingredient in titles:
            continue
        words = [word for word in re.findall(r"[a-z]+|[가-힣]+|[0-9]+", ingredient) if not word.isdigit()]
        apart = set.intersection(*(holding(word) for word in words if len(word) > 1)) if len(words) > 1 and max(map(len, words)) > 1 else set()
        if positions := holding(ingredient) | holding(squeezed(ingredient)) | apart:
            found[ingredient] = _gaps(sorted(positions))
    return found


def _word_rules(lookup: dict | None, at: dict[str, int]) -> dict | None:
    """What the browser needs to order the criteria of the finder by their words, before the lookup arrives."""
    if lookup is None:
        return None
    places = lambda targets: sorted(at[key] for key in {lookup["targets"][target][0] for target in targets} if key in at)
    return {"scoring": lookup["scoring"], "generic": lookup["generic"], "formless": places(lookup["formless"]),
            "forms": {name: places(targets) for name, targets in lookup["forms"].items()}}


def _gaps(positions: list[int]) -> list[int]:
    return [position - previous for previous, position in zip([-1, *positions], positions)]


def _newest(editions: list[dict]) -> dict:
    return max(editions, key=lambda row: (row["effective_date"] or "", row["sequence"]))


def _typed(key: str, title: str, words: dict) -> list[str]:
    """The words written for a criterion. A regimen's key ends in its number in the book, which can pass to another regimen."""
    written_for = words.get("titles", {}).get(key)
    return words["criteria"].get(key, []) if written_for is None or title in written_for else []


def word_gaps(criteria: bytes, words: dict) -> tuple[list[str], list[str]]:
    """Published criteria that no words were written for, and criteria with words that are gone or now hold something else."""
    editions = collections.defaultdict(list)
    for row in json.loads(criteria):
        editions[row["key"]].append(row)
    silent = {key for key, rows in editions.items() if not _typed(key, _newest(rows)["title"], words)}
    return sorted(silent - set(words["criteria"])), sorted(set(words["criteria"]) - (set(editions) - silent))


def _findable(newest: dict, typed: list[str]) -> dict:
    """What the finder reads of a criterion: its newest edition, and the words people type for it."""
    filed = " ".join((newest.get("class_header") or "").split(" › ")[2:]) if newest.get("series") == "hira_onc" else ""
    return {"titles": [newest["title"]], "typed": typed, "filed": f'{filed} {newest.get("aliases") or ""}', "body": newest["body"]}


def criteria_slices(criteria: bytes, coverage: bytes, search_words: dict | None = None, day: str = "", lookup: dict | None = None,
                    ingredients=()) -> tuple[dict, dict[str, bytes]]:
    """day is the care date a search page opens on. A broad word is quick on that day. lookup gives the word rules.
    ingredients are those of the products a reader can type."""
    words = search_words or {"criteria": {}, "names": {}, "answers": {}}
    rows, view = json.loads(criteria), json.loads(coverage)
    feeds = [code for code, count in view["response_feed_runs"] for _ in range(count)]
    members = collections.defaultdict(list)
    for field in MEMBER_FIELDS:
        for member in view.get(field, ()):
            members[member["item_id"]].append(member)
    criteria_rows = collections.defaultdict(list)
    for number, (feed, row) in enumerate(zip(feeds, rows, strict=True)):
        criteria_rows[row["key"]].append([number, feed, row])
    # Neighbouring classes share a file, so one search needs fewer files.
    keys = sorted(criteria_rows, key=lambda key: (criteria_rows[key][0][2].get("series", ""),
                                                  criteria_rows[key][0][2]["class_no"], key))
    postings = {name: collections.defaultdict(list) for name in ("pairs", "codes")}
    blocks = collections.defaultdict(list)
    for position, key in enumerate(keys):
        entries = criteria_rows[key]
        editions = [row for _, _, row in entries]
        blocks[position // SLICE_CRITERIA].append([entries, members[key]])
        found = {"pairs": {text[i:i + 2] for text in _texts(editions, members[key]) for i in range(len(text) - 1)},
                 "codes": {code for row in editions for code in row.get("cited_codes", ())}}
        for name, values in found.items():
            for value in values:
                postings[name][value].append(position)
    buckets = [{"pairs": {}, "codes": {}} for _ in range(SLICE_BUCKETS)]
    for name, values in postings.items():
        for value, positions in values.items():
            buckets[gram_bucket(value, SLICE_BUCKETS)][name][value] = _gaps(positions)
    at = {key: position for position, key in enumerate(keys)}
    # A criterion can leave the site before its words do.
    answers = {word: held for word, found in words["answers"].items() if (held := [at[key] for key in found if key in at])}
    newest = [_newest([row for _, _, row in criteria_rows[key]]) for key in keys]
    found = finder_files([_findable(row, _typed(key, row["title"], words)) for key, row in zip(keys, newest)],
                         words["names"], answers, "")
    scope = {key: value for key, value in view.items() if key not in {*MEMBER_FIELDS, "response_feed_runs"}}
    dated = _members(view)
    heads = _heads(keys, criteria_rows, dated, day or view["as_of"])
    files = {f"{SLICE_ROOT}scope.json": {"coverage": scope},
             f"{SLICE_ROOT}keys.json": {"keys": keys},
             f"{SLICE_ROOT}drugs.json": {"drugs": _drugs(ingredients, postings["pairs"], heads["heads"])},
             f"{SLICE_ROOT}heads.json": {**heads, "words": _word_rules(lookup, at)},
             f"{SLICE_ROOT}past.json": _past(keys, criteria_rows, dated),
             f"{SLICE_ROOT}pages.json": {"pages": _pages(keys, criteria_rows)},
             **{path: {name: value for name, value in json.loads(content).items() if name != "build"} for path, content in found.items()},
             **{f"{SLICE_ROOT}pairs/{number}.json": bucket for number, bucket in enumerate(buckets)},
             **{f"{SLICE_ROOT}blocks/{number}.json": {"criteria": block} for number, block in blocks.items()}}
    # The browser keeps a file under this name, so it covers the path and content of every file. verify/source_slices.py works it out again.
    digest = sha256(sha256(criteria).digest() + sha256(coverage).digest())
    for path in sorted(files):
        digest.update(sha256(path.encode()).digest() + sha256(_encoded(files[path])).digest())
    build = digest.hexdigest()[:12]
    return {"build": build, "revisions": len(rows)}, {path: _encoded({**file, "build": build}) for path, file in files.items()}
