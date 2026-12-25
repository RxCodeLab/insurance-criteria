import json
import math
from pathlib import Path


CONTRACT_PATH = Path(__file__).with_name("lookup_scoring.json")
SCORING = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))

LOOKUP_VERSION = 5
MODEL = "Xenova/multilingual-e5-small"
COMMIT = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
WEIGHTS = "onnx/model_quantized.onnx"
FILE_HASHES = {
    WEIGHTS: "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}


# The published file holds the terms as four columns: the letters shared with the term before, the letters added, the
# weight, and the targets in order of rank. A target number takes two of these digits in the smallest base that
# reaches every target. A weight of 0 is the one that follows from the number of targets listed. The same rule is in
# search-core.js. The characters a web address needs are no digits: the release audit read "XL?Oc" as an address with
# the key of the law centre.
DIGITS = "".join(chr(code) for code in range(33, 127) if chr(code) not in '"\\?&=/')
VALUES = {char: value for value, char in enumerate(DIGITS)}
_FORMAT = "유사 기준 자료 형식을 확인할 수 없습니다."


def digit_base(size):
    base = math.isqrt(max(size, 1) - 1) + 1
    if base > len(DIGITS):
        raise ValueError(f"유사 기준 대상이 {len(DIGITS) ** 2:,}개를 넘어 번호를 압축할 수 없습니다.")
    return base


def term_weight(size, found):
    return round(math.log(size / found) * 1000) if found else 0


def _packed_targets(targets, base):
    return "".join(DIGITS[target // base] + DIGITS[target % base] for target in targets)


def _unpacked_targets(text, base):
    if len(text) % 2 or any(char not in VALUES for char in text):
        raise ValueError(_FORMAT)
    return [VALUES[text[index]] * base + VALUES[text[index + 1]] for index in range(0, len(text), 2)]


def packed_terms(postings, size):
    base = digit_base(size)
    previous = ""
    prefixes, suffixes, weights, lists = [], [], [], []
    for term, (weight, targets) in sorted(postings.items()):
        if any(type(target) is not int or not 0 <= target < size for target in targets):
            raise ValueError(_FORMAT)
        prefix = next((index for index, pair in enumerate(zip(previous, term)) if pair[0] != pair[1]),
                      min(len(previous), len(term)))
        prefixes.append(prefix)
        suffixes.append(term[prefix:])
        weights.append(0 if weight == term_weight(size, len(targets)) else weight)
        lists.append(_packed_targets(targets, base))
        previous = term
    return [prefixes, suffixes, weights, " ".join(lists)]


def unpack_terms(columns, size):
    if (not isinstance(columns, list) or len(columns) != 4 or not all(isinstance(column, list) for column in columns[:3])
            or not isinstance(columns[3], str)):
        raise ValueError(_FORMAT)
    prefixes, suffixes, weights, lists = *columns[:3], columns[3].split(" ") if columns[0] else []
    if not len(prefixes) == len(suffixes) == len(weights) == len(lists):
        raise ValueError(_FORMAT)
    base, previous, terms = digit_base(size), "", {}
    for prefix, suffix, weight, text in zip(prefixes, suffixes, weights, lists):
        if type(prefix) is not int or not 0 <= prefix <= len(previous) or not isinstance(suffix, str) or not suffix:
            raise ValueError(_FORMAT)
        term = previous[:prefix] + suffix
        if term in terms:
            raise ValueError(_FORMAT)
        targets = _unpacked_targets(text, base)
        terms[term] = [term_weight(size, len(targets)) if weight == 0 else weight, targets]
        previous = term
    return terms


def packed_lookup(lookup):
    """The targets of a title term stand in ascending order, so the file holds the steps between them."""
    steps = {term: [weight, [target - before for before, target in zip([-1, *targets], targets)]]
             for term, (weight, targets) in lookup["title_terms"].items()}
    return {**lookup, "terms": packed_terms(lookup["terms"], len(lookup["targets"])), "title_terms": steps}


def unpacked_lookup(lookup):
    if not isinstance(lookup.get("terms"), list):
        return lookup
    titles = {}
    if not isinstance(lookup.get("title_terms"), dict):
        raise ValueError(_FORMAT)
    for term, entry in lookup["title_terms"].items():
        if (not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[1], list)
                or any(type(step) is not int or step < 1 for step in entry[1])):
            raise ValueError(_FORMAT)
        targets, position = [], -1
        for step in entry[1]:
            position += step
            targets.append(position)
        titles[term] = [entry[0], targets]
    return {**lookup, "terms": unpack_terms(lookup["terms"], len(lookup["targets"])), "title_terms": titles}
