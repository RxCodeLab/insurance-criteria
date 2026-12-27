"""Finds criteria from any wording: every pair of letters in the query counts by how rare it is among the criteria.

A criterion is written down as its title, the words people type for it (data/search_words.json), everyday names of the
official terms in its title, its product names, the cancer it is filed under and the start of its text. The build turns this into small
files, so that a phone ranks everything from a few of them. Nothing here is a rule for a single word, and none of these
words is ever shown.
"""
from __future__ import annotations

import collections
import json
import math
import re
import unicodedata

from drug_criteria.search.mfds_indexes import gram_bucket

FINDER_ROOT = "search-slices/find/"
# These must equal the ones in drug_criteria/site/assets/search-core.js.
FINDER_BUCKETS = 1024
FINDER_LIMIT = 10
SCORE_STEPS = 1020
TITLE, TYPED, NAMED, BODY = 1.0, 1.0, 0.3, 0.3
SATURATION, LENGTH = 1.2, 0.2
BODY_LETTERS = 400
# What a pair of letters that no criterion holds counts for in a query.
UNKNOWN = 612

_TOKEN = re.compile(r"[0-9]+|[a-z]+|[가-힣]+")
_OUTSIDE = re.compile(r"[^0-9a-z가-힣]")


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def joined(text: str) -> str:
    return _OUTSIDE.sub("", _plain(text))


def pieces(text: str) -> set[str]:
    """Pairs of neighbouring Korean letters, a lone Korean letter, and whole Latin words and numbers."""
    found = set()
    for token in _TOKEN.findall(_plain(text)):
        if not "가" <= token[0] <= "힣":
            found.add("=" + token)
        elif len(token) == 1:
            found.add("^" + token)
        else:
            found.update(token[i:i + 2] for i in range(len(token) - 1))
    return found


def piece_bucket(piece: str) -> int:
    return gram_bucket((piece + "  ")[:2] if len(piece) < 3 else piece[1] + piece[-1], FINDER_BUCKETS)


def _named(title: str, names: dict[str, list[str]], starts: dict[str, list[str]]) -> set[str]:
    text = joined(title)
    return {piece for at in range(len(text)) for term in starts.get(text[at:at + 2], ()) if text.startswith(term, at)
            for name in names[term] for piece in pieces(name)}


def finder_scores(criteria: list[dict], names: dict[str, list[str]]) -> dict[str, dict[int, int]]:
    """piece -> {position: score}. A criterion has titles, typed, filed and body."""
    starts = collections.defaultdict(list)
    for term in names:
        starts[term[:2]].append(term)
    postings, sizes = collections.defaultdict(dict), []
    for position, row in enumerate(criteria):
        weights = collections.Counter()
        for part, weight in (
                (set().union(*map(pieces, row["titles"])), TITLE),
                (set().union(*map(pieces, row["typed"])) if row["typed"] else (), TYPED),
                (set().union(*(_named(title, names, starts) for title in row["titles"])), NAMED),
                (pieces(row["filed"]), NAMED), (pieces(row["body"][:BODY_LETTERS]), BODY)):
            for piece in part:
                weights[piece] += weight
        sizes.append(sum(weights.values()))
        for piece, weight in weights.items():
            postings[piece][position] = weight
    average = sum(sizes) / len(sizes) or 1
    score = {}
    for piece, held in postings.items():
        rare = math.log(1 + (len(criteria) - len(held) + .5) / (len(held) + .5))
        score[piece] = {position: rare * weight * (SATURATION + 1)
                        / (weight + SATURATION * (1 - LENGTH + LENGTH * sizes[position] / average))
                        for position, weight in held.items()}
    top = max(value for held in score.values() for value in held.values())
    return {piece: {position: max(1, round(SCORE_STEPS * value / top)) for position, value in held.items()}
            for piece, held in score.items()}


def finder_files(criteria: list[dict], names: dict[str, list[str]], answers: dict[str, list[int]], build: str) -> dict[str, bytes]:
    buckets = [{"build": build, "pieces": {}, "answers": {}} for _ in range(FINDER_BUCKETS)]
    for piece, held in sorted(finder_scores(criteria, names).items()):
        positions = sorted(held)
        gaps = [position - before for before, position in zip([-1, *positions], positions)]
        buckets[piece_bucket(piece)]["pieces"][piece] = [gaps, [held[position] for position in positions]]
    for word, positions in sorted(answers.items()):
        buckets[piece_bucket(word)]["answers"][word] = positions
    return {f"{FINDER_ROOT}{number}.json": (json.dumps(bucket, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
            for number, bucket in enumerate(buckets)}


def find(query: str, load, limit: int = FINDER_LIMIT, passes=lambda position: True) -> list[int]:
    """Positions, best first. load(number) gives a parsed file. Under a filter only the criteria that pass it are ranked."""
    word = joined(query)
    if not word:
        return []
    scores, asked = collections.Counter(), 0
    for piece in sorted(pieces(query)):
        gaps, values = load(piece_bucket(piece))["pieces"].get(piece, ((), ()))
        asked += max(values, default=UNKNOWN)
        position = -1
        for gap, value in zip(gaps, values):
            position += gap
            scores[position] += value
    scores = {position: score for position, score in scores.items() if passes(position)}
    first = list(filter(passes, load(piece_bucket(word))["answers"].get(word, [])))
    # Below half of the best score the criteria only share common letters with the query.
    # When the best holds less than a quarter of the query, nothing answers it.
    best = max(scores.values(), default=0)
    ranked = sorted((position for position, score in scores.items() if 2 * score >= best and 4 * best >= asked), key=lambda position: (-scores[position], position))
    return list(dict.fromkeys([*first, *ranked]))[:limit]
