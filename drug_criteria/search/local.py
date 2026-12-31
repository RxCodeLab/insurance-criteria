import re
import unicodedata
from dataclasses import dataclass, replace

from drug_criteria.contracts.criteria_constants import ROLE_ORDER
from drug_criteria.contracts.everyday_names import official_phrase
from drug_criteria.contracts.procedure_names import procedure_map
from drug_criteria.contracts.lookup_scoring import LOOKUP_VERSION, unpacked_lookup
from drug_criteria.contracts.lookup_text import form_bases, lookup_words, query_forms
from drug_criteria.contracts.source_authorization import RESPONSE_COVERAGE_FIELDS
from drug_criteria.contracts.criterion_codes import code_key
from drug_criteria.search.criterion_fields import class_display, date_label, phrase_fields
from drug_criteria.search.query_shape import (
    ASKING, CANCER_FILED, collapse_search_whitespace, compact_name, criterion_facets, criterion_matches_brand, files_opposite, korean_phrase, normalize_query_text as normalize_search_text,
    phrase_in, prose_in, prose_spots, search_phrase, solid_cancer, spaced_in, text_in, title_names_brand, names_cancer, starts_word, inside_word, words_apart,
)


_CLASS_NUMBER = re.compile(r"^\[[0-9]+\] *")
_PARAGRAPH_NUMBER = r"(?:[（(]?[0-9]{1,2}[.)．）]|[①-⑳]) *"
_SUBSECTION_NUMBER = r"[가나다라마바사아자차카타파하][.)．）] *"
_SCOPE_HEADING = re.compile(
    r"^(?:" + _PARAGRAPH_NUMBER + r")?(?:약(?:효분류|제)의? +(?:적용 +)?범위|적용 +범위)"
    r"(?=$|[ :：.．○●◦•·–—-])[ :：.．]*"
)
_SCOPE_OPENING = re.compile(r"^(?:[○●◦•·–—-] *)*가[.)．）] *(?:항암요법제 사용 관련 *)?")
_SCOPE_END = re.compile(r" +(?:(?:" + _PARAGRAPH_NUMBER + r")(?=[가-힣])|" + _SUBSECTION_NUMBER + r")")
_SCOPE_BULLET = re.compile(r"[○●◦•]")
_SCOPE_CLASS = re.compile(r"(?:^|[ ,，;；/、.．])\[?([0-9]{3})\]? *(?=[가-힣])")
_SCOPE_NAME_END = re.compile(r"[(（,，;；/、.．:：]")
_SCOPE_PARENTHESES = re.compile(r"[（(][0-9]{1,2}[)）]|[()（）]")
_SCOPE_STATEMENT = re.compile(
    r"^(?:" + _PARAGRAPH_NUMBER + r")?[^.!?:：]*?환자에게[,， ]*투여하는 +"
    r"([가-힣]+(?: [가-힣]+)*?제)(?:은|는)[ ,，:：]*허가사항 범위"
)

_ROLE_RANK = {role: rank for rank, role in enumerate(ROLE_ORDER)}


def role_rank(role: str) -> int:
    return _ROLE_RANK.get(role, len(ROLE_ORDER))


def sort_newest_first(records: list[dict]) -> list[dict]:
    return sorted(records, key=lambda record: (record["effective_date"], record["sequence"]), reverse=True)


def _without_scope_parentheses(text: str) -> str:
    parts = []
    depth = 0
    start = 0
    for token in _SCOPE_PARENTHESES.finditer(text):
        if token[0] in ("(", "（"):
            if depth == 0:
                parts.extend((text[start:token.start()], ","))
            depth += 1
        elif token[0] in (")", "）") and depth:
            depth -= 1
            start = token.end()
    if depth == 0:
        parts.append(text[start:])
    return "".join(parts)


def _scope_class_names(section: str) -> list[str]:
    section = _SCOPE_OPENING.sub("", section, count=1)
    section = _SCOPE_END.split(_without_scope_parentheses(section), maxsplit=1)[0]
    names = []
    for part in _SCOPE_BULLET.split(section.lstrip("○●◦• ")):
        part = part.strip()
        entries = list(_SCOPE_CLASS.finditer(part))
        if not entries or entries[0].start() != 0:
            break
        ends = [entry.start() for entry in entries[1:]] + [len(part)]
        for entry, end in zip(entries, ends, strict=True):
            name = _SCOPE_NAME_END.split(part[entry.end():end], maxsplit=1)[0].strip()
            if name:
                names.append(name)
    return names


def criterion_rank(record: dict, phrase: str) -> int:
    if any(phrase_in(field or "", phrase) for field in (record["title"], record.get("aliases"))):
        return 3
    class_name = _CLASS_NUMBER.sub("", normalize_search_text(record.get("class_header") or ""))
    if text_in(class_name, phrase) or text_in(normalize_search_text(class_display(record)), phrase):
        return 2
    if class_name.startswith("[일반원칙]"):
        text = normalize_search_text(record.get("body") or "")
        heading = _SCOPE_HEADING.match(text)
        if heading:
            return 2 if any(text_in(name, phrase) for name in _scope_class_names(text[heading.end():])) else 0
        statement = _SCOPE_STATEMENT.match(text)
        if statement and text_in(statement[1], phrase):
            return 1
    return 0


MATCH_TIERS = ("exact_code", "exact_title_alias", "whole_phrase", "related", "semantic")
WORD_LIMIT = 3
WORD_SHARE = 0.05
TIER_LABELS = {"semantic": "유사 기준"}
TITLE_WORDS = "제목에 낱말 모두 포함"
TEXT_WORDS = "본문에 낱말이 함께 나옴"
# How far apart, in characters, the words may stand in a text and still speak of one thing.
WORDS_APART = 60
LOOKUP_LIMIT = 10
SIMILAR_NOTE = "입력한 문구가 그대로 들어 있지 않지만 관련 있을 수 있는 기준입니다."
LOOKUP_ORDER = ("score", "date", "target")
_LOOKUP_DATE = re.compile(r"(?:[0-9]{8})?")
_LOOKUP_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Candidates:
    codes: tuple[str, ...] = ()
    relations: tuple[str, ...] = ()
    semantic: tuple[str, ...] = ()
    titles: tuple[dict, ...] = ()
    texts: tuple[dict, ...] = ()
    telling: tuple[str, ...] = ()
    near: str = ""  # The word of nearest_word that the rows of semantic share.
    # What the finder ranks best for the typed words, and nothing when nothing answers them. None without a finder.
    found: tuple[str, ...] | None = None
    # Criteria outside the finder's list that hold every word. They come last.
    more: tuple[dict, ...] = ()


@dataclass(frozen=True)
class CriterionGroup:
    tier: str
    records: list[dict]
    match_type: str = ""
    matched: dict | None = None
    representative: dict | None = None


def alias_names(record: dict) -> list[str]:
    return [name for name in (normalize_search_text(part) for part in re.split(r"[\n,]", record.get("aliases") or ""))
            if name]


def exact_title_or_alias(record: dict, phrase: str) -> bool:
    return any(name == phrase or (korean_phrase(phrase) and compact_name(name) == compact_name(phrase))
               for name in (normalize_search_text(record["title"]), *alias_names(record)))


def _index_list(value: object, size: int) -> bool:
    return isinstance(value, list) and all(type(index) is int and 0 <= index < size for index in value)


def _counts(value: object, names: tuple[str, ...]) -> bool:
    return (isinstance(value, dict) and set(value) == set(names)
            and all(type(value[name]) is int and value[name] > 0 for name in names))


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(part, str) and part for part in value)


def _forms(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(rule, dict) and set(rule) == {"query", "title", "brand_suffix"} and _strings(rule["query"])
        and rule["query"] and _strings(rule["title"]) and _strings(rule["brand_suffix"])
        for rule in value.values())


def _scoring(value: object) -> bool:
    if not isinstance(value, dict) or set(value) - {"benefit"} != {"aliases", "classes", "forms", "order", "terms"}:
        return False
    if "benefit" in value and not _counts(value["benefit"], ("minimum_hits", "rarity_denominator")):
        return False
    terms = value["terms"]
    counted = ("expand_length", "offset", "scale", "words")
    return (_counts(value["aliases"], ("exact", "prefix", "prefix_length", "scale", "targets"))
            and _forms(value["forms"])
            and isinstance(value["classes"], dict) and set(value["classes"]) == {"ignored", "particles", "words"}
            and all(_strings(value["classes"][name]) for name in ("ignored", "particles", "words"))
            and value["order"] == list(LOOKUP_ORDER)
            and isinstance(terms, dict) and set(terms) == {"bigrams", "coverage", *counted}
            and type(terms["bigrams"]) is bool
            and _counts({key: terms[key] for key in counted}, counted)
            and isinstance(terms["coverage"], list) and len(terms["coverage"]) == 2
            and all(type(part) is int and part > 0 for part in terms["coverage"]))


def checked_lookup(lookup: object) -> dict:
    message = "유사 기준 자료 형식을 확인할 수 없습니다."
    if (not isinstance(lookup, dict) or lookup.get("version") != LOOKUP_VERSION
            or not isinstance(lookup.get("targets"), list)):
        raise ValueError(message)
    lookup = unpacked_lookup(lookup)
    size = len(lookup["targets"])
    valid = (
        all(isinstance(target, list) and len(target) == 2 and isinstance(target[0], str)
            and isinstance(target[1], str) and _LOOKUP_DATE.fullmatch(target[1]) for target in lookup["targets"])
        and isinstance(lookup.get("index_sha256"), str) and _LOOKUP_DIGEST.fullmatch(lookup["index_sha256"])
        and _scoring(lookup.get("scoring"))
        and all(isinstance(lookup.get(name), dict) and all(_index_list(value, size) for value in lookup[name].values())
                for name in ("codes", "relations", "aliases"))
        and all(isinstance(lookup.get(name), dict)
                and all(isinstance(entry, list) and len(entry) == 2 and type(entry[0]) is int and entry[0] > 0
                        and _index_list(entry[1], size) for entry in lookup[name].values())
                for name in ("terms", "title_terms"))
        and isinstance(lookup.get("forms"), dict) and set(lookup["forms"]) <= set(lookup["scoring"]["forms"])
        and all(_index_list(value, size) for value in lookup["forms"].values())
        and _index_list(lookup.get("formless"), size)
        and _strings(lookup.get("generic"))
        and not lookup.keys() & (RESPONSE_COVERAGE_FIELDS | {"quantity_terms"})
    )
    if not valid:
        raise ValueError(message)
    # Test sites have no procedure table. Never trust a precomputed map from the wire.
    if "procedure_names" not in lookup and "procedure_map" not in lookup:
        return lookup
    return {**lookup, "procedure_map": procedure_map(lookup.get("procedure_names", []))}


def _ranked(lookup: dict, scores: dict[int, tuple[int, ...]]) -> list[tuple[int, tuple[int, ...]]]:
    by_index = sorted(scores.items())
    by_date = sorted(by_index, key=lambda entry: lookup["targets"][entry[0]][1], reverse=True)
    return sorted(by_date, key=lambda entry: entry[1], reverse=True)


def alias_scores(lookup: dict, words: list[str]) -> list[tuple[int, tuple[int, ...]]]:
    rule = lookup["scoring"]["aliases"]
    prefixes = [word for word in words if re.fullmatch(r"[가-힣]+", word) and len(word) >= rule["prefix_length"]]
    scores: dict[int, tuple[int, ...]] = {}
    for alias, targets in lookup["aliases"].items():
        if not targets or len(targets) > rule["targets"]:
            continue
        parts = alias.split(" ")
        exact = any(words[i:i + len(parts)] == parts for i in range(len(words)))
        prefix = not exact and len(parts) == 1 and any(parts[0].startswith(word) for word in prefixes)
        if not exact and not prefix:
            continue
        score = rule["exact" if exact else "prefix"] * rule["scale"] // len(targets)
        for target in targets:
            scores[target] = max(scores.get(target, (0,)), (score,))
    return _ranked(lookup, scores)


def class_stem(scoring: dict, word: str) -> str:
    rule = scoring["classes"]
    names = {*rule["words"], *rule["ignored"]}
    if word in names:
        return word
    for particle in rule["particles"]:
        if word.endswith(particle) and word[:-len(particle)] in names:
            return word[:-len(particle)]
    return word


def class_word(scoring: dict, word: str) -> bool:
    return word in scoring["classes"]["words"]


def _expanded(lookup: dict, word: str) -> list[str] | None:
    rule = lookup["scoring"]["terms"]
    if not re.search(r"[가-힣]", word) or len(word) < rule["expand_length"]:
        return []
    if any(word in generic for generic in lookup["generic"]):
        return None
    return sorted(term for term in lookup["terms"] if " " not in term and word in term)


def compound(lookup: dict, word: str) -> tuple[list, list] | None:
    """Read "뇌색전필터", which no criterion writes, as "뇌색전" and "필터" in one criterion."""
    terms = lookup["terms"]
    if not re.fullmatch(r"[가-힣]+", word):
        return None
    return next(((terms[word[:end]], terms[word[end:]]) for end in range(len(word) - 2, 1, -1)
                 if word[:end] in terms and word[end:] in terms), None)


def known_stem(lookup: dict, word: str) -> str:
    """Read "고지혈증약" as "고지혈증": an unknown word loses an ending that search already ignores."""
    word = class_stem(lookup["scoring"], word)
    if word in lookup["terms"] or word in lookup["title_terms"] or class_word(lookup["scoring"], word) or _expanded(lookup, word) != []:
        return word
    for ending in sorted(lookup["scoring"]["classes"]["ignored"], key=lambda ending: (-len(ending), ending)):
        if word.endswith(ending) and len(word) - len(ending) >= lookup["scoring"]["terms"]["expand_length"]:
            return word[:-len(ending)]
    return word


def content_words(lookup: dict, phrase: str) -> list[str]:
    """The words of a query that name something: no form, filler, class ending or number."""
    scoring = lookup["scoring"]
    words = lookup_words(phrase)[:scoring["terms"]["words"]]
    _, form_words = query_forms(scoring, words)
    stems = dict.fromkeys(known_stem(lookup, word) for word in words if word not in form_words)
    return [word for word in stems if len(word) >= scoring["terms"]["expand_length"] and not word.isdigit()
            and word not in lookup["generic"] and word not in scoring["classes"]["ignored"]]


def title_has(title, word):
    """A Latin word counts only as a whole word: "ct" is not in "Fracture"."""
    if re.fullmatch(r"[a-z]+", word):
        return bool(re.search(rf"(?<![a-z]){word}(?![a-z])", unicodedata.normalize("NFKC", title).lower()))
    # A lone syllable has to be a word of its own: 당뇨 약 is not 당뇨병용제 약제.
    return spaced_in(title, word) if len(word) > 1 else bool(re.search(rf"(?<![가-힣]){re.escape(word)}(?![가-힣])", title))


def filed_title(row):
    """The title, and for a regimen the cancer it is filed under: 유방암 paclitaxel, 대장암 oxaliplatin."""
    cancer = criterion_facets(row).get("cancer", "")
    return " ".join((row["title"], cancer, *(word for word, chapter in CANCER_FILED.items() if chapter == cancer)))


def _typed_words(phrase):
    return [word for word in lookup_words(phrase) if word not in ASKING and not word.isdigit()]


def _numbers(phrase):
    """3제 and 2제 name different criteria, so a number has to be there too. So does a lone letter: 비타민 D, A 형 간염."""
    return [rf"(?<![0-9.]){re.escape(number)}(?![0-9])"
            for number in re.findall(r"[0-9]+(?:[.~-][0-9]+)*[가-힣a-z%]*", normalize_search_text(phrase))] + [
            rf"(?<![a-z]){word}(?![a-z])" for word in lookup_words(phrase) if re.fullmatch("[a-z]", word)]


def title_candidates(lookup, phrase, candidates, rows):
    """Criteria whose title holds every word, however far apart the words are: those in force first, then titles with every
    typed word before those with every word that says something, then the shortest title. The second kind needs the lookup,
    which is left out when a text already holds the whole phrase."""
    typed = _typed_words(phrase)
    # A title rarely says the dosage form, so a query that names one keeps the form-checked order.
    telling = content_words(lookup, phrase) if lookup and not query_forms(lookup["scoring"], lookup_words(phrase))[0] else []
    sets = [words for words in (typed, telling) if len(words) > 1 and any(len(word) > 1 for word in words)]
    if not sets or candidates.codes or candidates.relations:
        return candidates
    numbers = _numbers(phrase)
    found = {}
    for row in rows:
        title, filed = compact_name(row["title"]), filed_title(row)
        rank = next((rank for rank, words in enumerate(sets) if all(title_has(filed, word) for word in words)), None)
        if rank is not None and all(re.search(number, title) for number in numbers):
            ended = not stands(row)
            edition = ended, -int(row.get("effective_date") or 0), row.get("sequence") or ""
            if row["key"] not in found or edition < found[row["key"]][0]:
                found[row["key"]] = edition, (ended, sets[rank] is not typed, len(title), row["key"]), row
    return replace(candidates, titles=tuple(row for _, _, row in sorted(found.values(), key=lambda entry: entry[1])))


def _word_spots(text, word):
    # A Latin word or a lone syllable has to be a word of its own, as in title_has.
    own = "a-z" if re.fullmatch("[a-z]+", word) else "가-힣" if len(word) == 1 else None
    return [match.start() for match in re.finditer(rf"(?<![{own}]){re.escape(word)}(?![{own}])", text)] if own else list(prose_spots(text, word))


def text_words(lookup, phrase):
    """The words a text has to hold: those that say something, or else every typed word but the dosage form and "약".
    None for a lone syllable, which stands for grammar in most texts: "진료과 간", "1년 간", "위 가."."""
    scoring, words = lookup["scoring"], content_words(lookup, phrase)
    _, form_words = query_forms(scoring, lookup_words(phrase))
    typed = [word for word in _typed_words(phrase) if word not in form_words and word not in scoring["classes"]["ignored"]]
    if re.search(r"(?<!\S)[가-힣](?!\S)", phrase):
        return []
    return words if len(words) > 1 else [word for word in typed if len(word) > 1]


def closest_words(text, words):
    """The shortest stretch of a normalized text that holds every word, as the distance between their starts, or None."""
    spots = []
    for word in words:
        spots.append(_word_spots(text, word))
        if not spots[-1]:
            return None
    apart = []
    for start in spots[0]:
        near = [start, *(min(other, key=lambda spot: (abs(spot - start), spot)) for other in spots[1:])]
        apart.append(max(near) - min(near))
    return min(apart, default=0)


def nearest_word(lookup, phrase, rows):
    """When no criterion holds all the words: one word and the criteria that have it in their title. The last word is the
    thing asked about (어깨 MRI); one that too many titles hold gives way to the rarest other. When no title has any, the
    rarest word, unless more criteria write it than a list can stand for (코골이 수술)."""
    words, body = content_words(lookup, phrase), {}
    if not words or words == [phrase]:
        return "", ()

    def titled(row, word):
        return title_has(filed_title(row), word)

    def written(row, word):
        text = body.get(id(row)) or body.setdefault(id(row), normalize_search_text(row["body"]))
        return closest_words(text, [word]) is not None
    share = len(lookup["targets"]) * WORD_SHARE
    for holds, most in ((titled, share), (written, min(share, 3 * LOOKUP_LIMIT))):
        found = {word: {} for word in words}
        for row in rows:
            order = not stands(row), -int(row.get("effective_date") or 0), row["key"]
            for word in words:
                if holds(row, word):
                    found[word][row["key"]] = min(order, found[word].get(row["key"], order))
        if usable := [word for word in words if 0 < len(found[word]) <= most]:
            word = words[-1] if holds is titled and words[-1] in usable else min(usable, key=lambda word: len(found[word]))
            return word, tuple(sorted(found[word], key=found[word].get))
    return "", ()


def text_candidates(lookup, phrases, candidates, rows):
    """When nothing holds the whole phrase: criteria that hold every word that says something, in the title or close
    together in the text. phrases are the official reading and, where notices write it too, what was typed.

    Those in force come first, then the asked dosage form, then a drug if one is asked for, then the criterion whose
    title says the last word (the thing itself: 치매 MRI), more words in the title, words closer together, the shortest title.
    One whose title holds none of the words that say something is only similar: its text may well exclude what was asked."""
    if not lookup or candidates.codes or candidates.relations:
        return candidates
    scoring, found = lookup["scoring"], {}
    keys = lambda targets: {lookup["targets"][target][0] for target in targets}
    for reading, phrase in enumerate(dict.fromkeys(filter(None, (*phrases, *map(solid_cancer, phrases))))):
        asked = lookup_words(phrase)[:scoring["terms"]["words"]]
        words = text_words(lookup, phrase)
        numbers, (forms, form_words) = _numbers(phrase), query_forms(scoring, asked)
        if not words or len(words) + len(numbers) < 2:
            continue
        shaped, formless = keys(target for name in forms for target in lookup["forms"].get(name, ())), keys(lookup["formless"])
        drug = bool(forms) or drug_asked(scoring, [(word, known_stem(lookup, word)) for word in asked if word not in form_words])
        for row in rows:
            if forms and row["key"] not in shaped and row["key"] not in formless:
                continue
            filed = filed_title(row)
            rest = [word for word in words if not title_has(filed, word)]
            text = normalize_search_text(row["body"]) if rest or numbers else ""
            apart = closest_words(text, rest) if rest else 0
            if apart is None or apart > WORDS_APART or not all(re.search(number, compact_name(f"{row['title']} {text}")) for number in numbers):
                continue
            ended = not stands(row)
            edition = ended, -int(row.get("effective_date") or 0), row.get("sequence") or ""
            if row["key"] not in found or edition < found[row["key"]][0]:
                found[row["key"]] = edition, (ended, bool(forms) and row["key"] not in shaped,
                                              drug and not row["key"].startswith(("[", "hira_onc:")), words[-1] in rest, len(rest), apart,
                                              reading, len(compact_name(row["title"])), row["key"]), row
    if not found and not candidates.titles and not candidates.semantic:
        near, keys = nearest_word(lookup, phrases[0], rows)
        return replace(candidates, near=near, semantic=keys)
    return replace(candidates, texts=tuple(row for _, _, row in sorted(found.values(), key=lambda entry: entry[1])),
                   telling=tuple(dict.fromkeys(word for phrase in phrases for word in content_words(lookup, phrase))))


def near_candidates(lookup, keys, phrases, candidates, rows):
    """The finder says which criteria answer a query (keys), and the words in their titles and texts say in which order.
    A title that holds every typed word leads, listed or not. What else holds every word comes last. The browser orders its first rows with the word rules alone, so a word
    counts as known here when one of these criteria writes it (nearCandidates in search-core.js)."""
    keys, rows = list(keys), list(rows)
    listed, scoring = [row for row in rows if row["key"] in set(keys)], lookup["scoring"]
    texts = [normalize_search_text(f"{row['title']} {row['body']}") for row in listed]
    at = lambda targets: [keys.index(key) for key in keys if key in {lookup["targets"][target][0] for target in targets}]
    few = {"scoring": scoring, "generic": lookup["generic"], "title_terms": {}, "targets": [[key, ""] for key in keys],
           "formless": at(lookup["formless"]), "forms": {name: at(targets) for name, targets in lookup["forms"].items()},
           "terms": {known: 1 for text in texts for word in re.findall("[가-힣]{2,}", text) for known in form_bases(scoring, word)}}
    # A word typed together (관절주사) is read apart when these criteria write its parts.
    apart = [words_apart(few, phrase) for phrase in phrases]
    asked = list(dict.fromkeys((official_phrase(apart[0]), *apart)))
    few["terms"] |= {word: 1 for phrase in asked for word in (class_stem(scoring, word) for word in lookup_words(phrase))
                     if any(word in text for text in texts)}
    both = lambda known, said, held: text_candidates(known, said, title_candidates(known, said[0], candidates, held), held)
    more = both(lookup, phrases, [row for row in rows if row["key"] not in set(keys)])
    near, whole = both(few, asked, listed), title_candidates(None, asked[0], candidates, rows).titles
    titles = {}
    for ended in (False, True):
        for row in (*whole, *near.titles):
            if stands(row) != ended:
                titles.setdefault(row["key"], row)
    return replace(near, titles=tuple(titles.values()), semantic=candidates.semantic, near=candidates.near, more=(*more.titles, *more.texts))


def search_words(lookup, phrase):
    """Shorter searches to offer when nothing holds the whole phrase."""
    words = content_words(lookup, phrase) if lookup else []
    return [word for word in dict.fromkeys(([" ".join(words)] if len(words) > 1 else []) + words) if word != phrase]


def offered_words(found, total):
    """Leave out words that find nothing, or so much that they say nothing."""
    return [(word, count) for word, count in found if 0 < count <= total * WORD_SHARE][:WORD_LIMIT]


def term_points(rule: dict, entry) -> dict[int, int]:
    weight, posting = entry
    return {target: weight * rule["scale"] // (rule["offset"] + position) for position, target in enumerate(posting)}


def drug_asked(scoring: dict, stems: list[tuple[str, str]]) -> bool:
    """"치매약" and "B형간염 약" ask for a drug, not for a test that names the disease."""
    ignored = scoring["classes"]["ignored"]
    return any(stem in ignored or stem != word and word.startswith(stem) and word[len(stem):] in ignored for word, stem in stems)


def term_scores(lookup: dict, words: list[str]) -> list[tuple[int, tuple[int, ...]]]:
    rule = lookup["scoring"]["terms"]
    terms = lookup["terms"]
    forms, form_words = query_forms(lookup["scoring"], words)
    ignored = set(lookup["scoring"]["classes"]["ignored"])
    stems = [(word, known_stem(lookup, word)) for word in words if word not in form_words]
    drug = drug_asked(lookup["scoring"], stems)
    words = [stem for _, stem in stems if stem not in ignored]
    unique = list(dict.fromkeys(words))
    bigrams = [f"{first} {second}" for first, second in zip(words, words[1:])] if rule["bigrams"] else []
    total = 0
    scores: dict[int, int] = {}
    evidence: dict[int, int] = {}
    required: list[set[int]] = []
    for key in dict.fromkeys([*unique, *bigrams]):
        if key in terms:
            sources = [key]
        elif " " in key or key in lookup["title_terms"]:
            continue
        else:
            sources = _expanded(lookup, key)
            if sources == [] and class_word(lookup["scoring"], key):
                return []
            halves = compound(lookup, key) if sources == [] else None
            if not sources and not halves:
                continue
        best: dict[int, int] = {}
        if sources:
            for source in sources:
                for target, score in term_points(rule, terms[source]).items():
                    best[target] = max(best.get(target, 0), score)
        else:
            first, second = (term_points(rule, half) for half in halves)
            best = {target: first[target] + second[target] for target in first if target in second}
            if not best:
                continue
        for target, score in best.items():
            scores[target] = scores.get(target, 0) + score
        if " " not in key:
            weight = min(terms[source][0] for source in sources) if sources else max(half[0] for half in halves)
            total += weight
            for target in best:
                evidence[target] = evidence.get(target, 0) + weight
            if class_word(lookup["scoring"], key):
                required.append(set(best))
    needed, of = rule["coverage"]
    passing = {target: score for target, score in scores.items()
               if total and evidence.get(target, 0) * of >= total * needed
               and all(target in shown for shown in required)}
    for word in unique:
        if word in lookup["title_terms"]:
            weight, targets = lookup["title_terms"][word]
            for target in targets:
                if target in passing:
                    passing[target] += weight * rule["scale"] // rule["offset"]
    shown = {target: set() for target in passing}
    for name, targets in lookup["forms"].items():
        for target in targets:
            if target in shown:
                shown[target].add(name)
    formless = set(lookup["formless"])
    # A drug criterion comes first when its title names the disease, or when another drug of its efficacy class also
    # matches: aspirin mentions 비만, but it is no 비만약. The key of a drug criterion is its class and title.
    keys = {target: lookup["targets"][target][0] for target in passing} if drug else {}
    classes = {target: match[0] for target, key in keys.items() if (match := re.match(r"\[[0-9]{3}\]|hira_onc:", key))}

    def asked_drug(target):
        key = keys.get(target, "")
        # 당뇨병용제 is the general criterion, 당뇨병용제 + 고지혈증 복합경구제 a narrower one.
        named = key.startswith("[") and any(word in key for word in unique)
        return (max(1000 - len(key), 1) if named else 0,
                int(list(classes.values()).count(classes.get(target)) > 1))

    ranked = {target: (int(bool(shown[target] & forms)), *asked_drug(target), score) for target, score in passing.items()
              if not forms or shown[target] & forms or target in formless}
    return _ranked(lookup, ranked)


def lookup_candidates(lookup: dict | None, phrase: str, exact_codes=(), typed="") -> Candidates:
    """typed is the reader's own word (허리) where the phrase has the official one (요추): it finds the similar criteria
    when the official word finds none."""
    if not phrase:
        return Candidates()
    if not lookup:
        return Candidates(codes=tuple(sorted(exact_codes)))
    def keys(indexes):
        return tuple(lookup["targets"][index][0] for index in indexes)

    def similar(text):
        words = lookup_words(text)[:lookup["scoring"]["terms"]["words"]]
        return [target for target, _ in (*alias_scores(lookup, words), *term_scores(lookup, words))]

    ranked = similar(phrase) or similar(typed)
    legacy_codes = keys(lookup["codes"].get(code_key(phrase) or phrase, ()))
    return Candidates(
        codes=tuple(sorted(set(exact_codes).union(legacy_codes))),
        relations=keys(lookup["relations"].get(phrase, ())),
        semantic=tuple(dict.fromkeys(keys(ranked))),
    )


def benefit_candidates(lookup, phrase, candidates, rows):
    """Find rare word combinations in the same verified benefit edition, before the term postings."""
    scoring = lookup["scoring"]
    rule = scoring.get("benefit")
    if (not rule or candidates.codes or candidates.relations or code_key(phrase)
            or candidates.semantic and not candidates.semantic[0].startswith("mohw_benefit:")):
        return candidates
    terms = scoring["terms"]
    words = list(dict.fromkeys(lookup_words(phrase)))
    if len(words) > terms["words"] or query_forms(scoring, words)[0]:
        return candidates
    words = [w for w in words if len(w) >= terms["expand_length"] and not w.isdigit()
             and w not in lookup["generic"] and class_stem(scoring, w) not in scoring["classes"]["ignored"]]
    if len(words) < rule["minimum_hits"] or any(class_word(scoring, class_stem(scoring, w)) for w in words):
        return candidates
    needed, of = terms["coverage"]
    frequencies = dict.fromkeys(words, 0)
    matches = []
    count = 0
    for row in rows:
        if row.get("series") != "mohw_benefit":
            continue
        count += 1
        title = normalize_search_text(row["title"]).replace(" ", "")
        body = normalize_search_text(row["body"]).replace(" ", "")
        hits = [w for w in words if w in title or w in body]
        for w in hits:
            frequencies[w] += 1
        if (len(hits) * of >= len(words) * needed and stands(row)
                and sum(not any(w != other and w in other for other in hits) for w in hits) >= rule["minimum_hits"]):
            matches.append((hits, title, row["key"]))
    # Round up to a whole edition. Leave an already visible match in place.
    threshold = -(-count // rule["rarity_denominator"])
    ranked = sorted((-len(hits), -sum(w in title for w in hits), key) for hits, title, key in matches
                    if min(frequencies[w] for w in hits) <= threshold)
    if not ranked:
        return candidates
    best = tuple(dict.fromkeys(key for score, title_score, key in ranked if (score, title_score) == ranked[0][:2]))
    existing = candidates.semantic
    if not set(best).isdisjoint(existing[:LOOKUP_LIMIT]):
        return candidates
    return Candidates(semantic=tuple(dict.fromkeys((*best, *existing))))


def names_drug(record: dict, phrase: str, brand) -> bool:
    """A criterion that names the drug comes before one that only shares its class."""
    return (not brand or title_names_brand(record["title"], brand[0])
            or any(phrase_in(name or "", phrase) for name in (record["title"], record.get("aliases"))))


def rank_criteria(records: list[dict], phrase: str = "", candidates: Candidates = Candidates(),
                  records_of=lambda key: [], *, brand=None) -> list[CriterionGroup]:
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record["key"], []).append(record)
    direct = set(groups)
    for key in (*candidates.codes, *candidates.relations):
        if key not in groups and (items := records_of(key)):
            groups[key] = list(items)

    def tier(key: str, items: list[dict]) -> str:
        if key in candidates.codes:
            return "exact_code"
        if key not in direct:
            return "related"
        if brand:
            return "exact_title_alias" if criterion_matches_brand(items[0], brand) else "whole_phrase"
        return "exact_title_alias" if any(exact_title_or_alias(record, phrase) for record in items) else "whole_phrase"

    ranked = []
    for key, items in groups.items():
        items = sort_newest_first(items)
        level = tier(key, items)
        weight = max(criterion_rank(record, phrase) for record in items) if level == "whole_phrase" and phrase else 0
        if level == "exact_title_alias":
            weight = names_drug(items[0], phrase, brand)
        ranked.append((level, weight, items))
    ranked.sort(key=lambda entry: (entry[2][0]["effective_date"], entry[2][0]["sequence"]), reverse=True)
    ranked.sort(key=lambda entry: (MATCH_TIERS.index(entry[0]), -entry[1]))
    ordered = [CriterionGroup(level, items) for level, _, items in ranked]
    if brand:  # Beside the criteria of a product, what is merely similar is another drug.
        return ordered
    similar = []
    for key in candidates.semantic:
        if len(similar) >= LOOKUP_LIMIT:
            break
        if key in groups or not (items := records_of(key)):
            continue
        groups[key] = items
        similar.append(CriterionGroup("semantic", sort_newest_first(items)))
    return [*ordered, *similar]


def group_criteria(records: list[dict], phrase: str = "") -> list[list[dict]]:
    return [group.records for group in rank_criteria(records, phrase)]


def stands(record):
    """In force on the care date, or at the last check when the date is later."""
    return record.get("standing", record.get("care_state")) == "시행 중"


def named_in_force(record, phrase):
    """A criterion in force that the phrase names. Without one, a title that holds every word of the query leads."""
    return stands(record) and (
        phrase_in(record["title"], phrase) or phrase_in(record.get("aliases") or "", phrase))


_TITLE_REMARKS = re.compile(r"\([^()]*\)|^\s*[가-힣]{1,2}[0-9]{1,4}(?:-[0-9]+)?[가-힣]?(?:\([0-9]+\))?(?=\s|[가-힣]{2})")
# How a thing is billed, not whether it is covered.
_BILLING = re.compile(r"산정|수가")
_TITLE_END = re.compile(r"(?:의|시)?\s*(?:(?:세부|요양급여|급여|인정|수가)\s*)*(?:기준|산정방법|여부)$|(?:치료제|약제|병용제)$")


def title_length(title: str, phrase: str) -> int:
    """The letters a title has beside its code, remarks in brackets and an ending such as "의 급여기준" or "치료제". A phrase
    that starts no word of the title, or stands in a remark, asks for something wider: omeprazole is not esomeprazole,
    의치 is not in 모의치료. Alone in brackets it is the name itself: 자기공명영상진단(MRI). A title on billing comes after
    one on coverage."""
    if starts_word(title, phrase) and re.match(r"\s*[가-힣]{1,2}[0-9]", phrase) and compact_name(title).startswith(compact_name(phrase)):
        return 0
    name = _TITLE_END.sub("", collapse_search_whitespace(_TITLE_REMARKS.sub(" ", title)))
    named = f"({compact_name(phrase)})" in compact_name(title)
    if not phrase_in(name, phrase) and not named:
        name = title
    billing = 20 if _BILLING.search(title) and not _BILLING.search(phrase) else 0
    return len(compact_name(name)) + billing + (0 if named or starts_word(name, phrase) else 1000 if re.search("[a-z]", phrase)
                                                else 40 if inside_word(name, phrase) else 3)


def near_label(word):
    """What the rows have in common, when one word is all: ‘MRI’ 관련."""
    return f"‘{word.upper() if re.fullmatch('[a-z0-9-]{2,5}', word) else word}’ 관련" if word else TIER_LABELS["semantic"]


def rank_published(records, phrase, candidates, records_of, *, brand, assignments, qualifies, code, navigational=None, typed=""):
    navigational = navigational or {}
    def in_force(record):
        return record.get("rank_state", record.get("standing", record.get("care_state"))) == "시행 중"

    def member_key(record):
        member = record.get("coverageMember", {})
        effective = member.get("valid_from") if member.get("kind") != "snapshot" else None
        return (not in_force(record), -int(effective or record["effective_date"] or 0),
                record["key"], record["sequence"], record.get("attachment_ordinal") or 0)

    def match(record):
        # The typed name counts where the official one says nothing: an old alias must not lift an ended criterion.
        # It comes after the same match for the official one: PAH is 폐동맥고혈압 before it is a clearance test.
        # A title in force that writes the everyday word itself comes before one with the official word: 틀니 before 의치.
        found = match_of(record, phrase)
        if found[0] == 2 and typed and not re.search("[a-z]", phrase + typed) and in_force(record) and phrase_in(record["title"], typed):
            return 2, -6.25, "제목 문구 일치"
        if not typed or found[:2] != (2, -1):
            return found
        tier, rank, reason = match_of(record, typed)
        return tier, rank + 0.5, reason

    def match_of(record, phrase):
        if assignments.get(record["key"]) and record["sequence"].endswith(assignments[record["key"]]):
            return 0, 0, "코드 일치"
        navigation = navigational.get(record["key"])
        if code and navigation and record["sequence"].endswith(navigation):
            title_code = normalize_search_text(record["title"]).split(maxsplit=1)[0]
            if title_code == code:
                return 0, 1, "코드 이력 일치"
            if re.fullmatch(re.escape(code) + r"주\d*", title_code):
                return 0, 2, "하위 코드 일치"
        if code and record.get("notice_number") == code and record.get("series") != "hira_onc":
            return 0, 0, "고시번호 일치"
        if criterion_matches_brand(record, brand) if brand else exact_title_or_alias(record, phrase):
            label = "제목 일치" if exact_title_or_alias({**record, "aliases": ""}, phrase) else "다른 이름으로 일치"
            return 1, 0 if names_drug(record, phrase, brand) else 1, label
        if code and code in record.get("cited_codes", ()):
            return 2, -2, "본문에서 코드 언급"
        # A cancer names its drugs before a test or material for it.
        if names_cancer(record, phrase):
            return 2, -6.5 if in_force(record) else -3.5, "암종 일치"
        if phrase_in(record["title"], phrase):
            return 2, -6, "제목 문구 일치"
        if phrase_in(record.get("aliases") or "", phrase):
            return 2, -4, "다른 이름에 포함"
        if prose_in(normalize_search_text(record["body"]), phrase):
            return 2, -3, "본문 문구 일치"
        if navigational.get(record["key"]) and record["sequence"].endswith(navigational[record["key"]]):
            return 2, -2, "기준명·코드 근거 연결"
        return 2, -1, "검색 문구 일치"

    found = {}
    for record in records:
        if qualifies(record):
            found.setdefault(record["key"], []).append(record)
    for key in dict.fromkeys((*assignments, *navigational, *candidates.codes)):
        matching = [record for record in records_of(key) if qualifies(record) and (
            record["sequence"].endswith(assignments.get(key) or navigational.get(key) or "\0")
            or code in record.get("cited_codes", ()))]
        current = found.setdefault(key, [])
        current.extend(record for record in matching if record not in current)
    ranked = []
    for key, matching in found.items():
        if not matching:
            continue
        best = min(matching, key=lambda record: (*match(record)[:2], *member_key(record)))
        tier, weight, label = match(best)
        editions = records_of(key)
        qualifying = [record for record in editions if qualifies(record)]
        representative = min(editions, key=lambda record: (member_key(record)[0],
                             match(record)[0] if record in matching else len(MATCH_TIERS), *member_key(record)[1:]))
        first = representative if representative in qualifying else min(qualifying, key=member_key)
        members = [first, *sorted((record for record in qualifying if record is not first), key=member_key),
                   *sorted((record for record in editions if not qualifies(record)), key=member_key)]
        # The criterion for the thing itself has the shortest title: 고혈압약제 before 고혈압치료제 + 고지혈증 치료제 복합경구제.
        ended, *newest = member_key(best)
        ranked.append(((tier, weight, ended, title_length(best["title"], phrase if weight == -6 else typed) if tier == 2 and weight in (-6, -6.25) else 0, *newest),
                       CriterionGroup("whole_phrase" if tier == 0 and weight > 0 else MATCH_TIERS[tier],
                                      members, label, best, representative)))
    # These are asked for only when no criterion in force is named by the phrase, so they come before a mention in a text.
    titles = {row["key"]: (index, row) for index, row in enumerate(candidates.titles)}
    ranked = [((2, -7 if in_force(titles[group.records[0]["key"]][1]) else -4.5, titles[group.records[0]["key"]][0]), group)
              if order[0] == 2 and group.records[0]["key"] in titles else (order, group) for order, group in ranked]
    for key, (index, titled) in titles.items():
        if found.get(key):
            continue
        editions = records_of(key)
        if matching := sorted((record for record in editions if qualifies(record)), key=member_key):
            found[key] = matching
            members = [*matching, *sorted((record for record in editions if not qualifies(record)), key=member_key)]
            ranked.append(((2, -7 if in_force(titled) else -4.5, index),
                           CriterionGroup("whole_phrase", members, TITLE_WORDS, titled, matching[0])))
    titled = lambda row: any(title_has(filed_title(row), word) for word in candidates.telling)
    for index, row in enumerate(candidates.texts):
        if found.get(row["key"]) or not titled(row):
            continue
        editions = records_of(row["key"])
        if matching := sorted((record for record in editions if qualifies(record)), key=member_key):
            found[row["key"]] = matching
            members = [*matching, *sorted((record for record in editions if not qualifies(record)), key=member_key)]
            ranked.append(((2, 0 if in_force(row) else 1, index), CriterionGroup("whole_phrase", members, TEXT_WORDS, row, matching[0])))
    direct = [group for _, group in sorted(ranked, key=lambda entry: entry[0])]
    for key in candidates.relations:
        if found.get(key):
            continue
        editions = records_of(key)
        if matching := sorted((record for record in editions if qualifies(record)), key=member_key):
            found[key] = matching
            members = [*matching, *sorted((record for record in editions if not qualifies(record)), key=member_key)]
            direct.append(CriterionGroup("related", members, "관련 기준", matching[0], matching[0]))
    if brand:
        return direct
    similar = []
    # A title that writes the word comes before a text that writes every word, and both before the rest. A regimen that is
    # only filed under the cancer waits: 폐암 검사 asks for the test.
    written = lambda row: any(title_has(row["title"], word) for word in candidates.telling)
    named = [key for key in candidates.semantic if candidates.texts and any(map(written, records_of(key)))]
    listed = dict.fromkeys((*named, *(row["key"] for row in candidates.texts), *candidates.semantic))
    for key in listed if candidates.found is None else candidates.found:
        if found.get(key):
            continue
        editions = records_of(key)
        records = sorted((record for record in editions if qualifies(record)), key=member_key)
        if records and not files_opposite(records[0], phrase):
            similar.append(CriterionGroup("semantic", records, near_label(candidates.near if candidates.found is None else ""), records[0], records[0]))
            if len(similar) == LOOKUP_LIMIT:
                break
    # Of the closest rows, those in force on the care date come first. Each part keeps its order by score.
    more, taken = [], {group.records[0]["key"] for group in similar}
    for row in candidates.more:
        if len(more) == LOOKUP_LIMIT:
            break
        if found.get(row["key"]) or row["key"] in taken:
            continue
        records = sorted((record for record in records_of(row["key"]) if qualifies(record)), key=member_key)
        if records and not files_opposite(records[0], phrase):
            taken.add(row["key"])
            more.append(CriterionGroup("semantic", records, near_label(""), records[0], records[0]))
    return [*direct, *sorted(similar, key=lambda group: not in_force(group.records[0])), *more]


def group_documents(records: list[dict]) -> list[list[dict]]:
    """문서 레코드를 행정규칙 일련번호(개정 회차)별로 묶어 개정은 최신 순으로, 그 안에서는 역할 순위·첨부 순번으로 정렬한다."""
    groups: dict[str, list[dict]] = {}
    for record in records:
        groups.setdefault(record["sequence"], []).append(record)
    ordered = [sorted(items, key=lambda record: (role_rank(record["role"]), record["ordinal"])) for items in groups.values()]
    ordered.sort(key=lambda items: (items[0]["effective_date"], items[0]["sequence"]), reverse=True)
    return ordered


def matches(record: dict, phrase: str) -> bool:
    return (any(text_in(normalize_search_text(field), phrase) for field in phrase_fields(record))
            or not record.get("role") and (
                any(prose_in(normalize_search_text(field), phrase)
                    for field in (record["body"], record.get("class_header") or "", class_display(record)))
                or any(phrase_in(name, phrase) for name in (record["title"], record.get("aliases") or ""))))


def query(terms: list[str], records: list[dict] | None = None) -> list[dict]:
    phrase = search_phrase(terms)
    if not phrase:
        return []
    if records is None:
        from drug_criteria.storage.search_records import search_records

        records = search_records().records
    return [record for record in records if matches(record, phrase)]
