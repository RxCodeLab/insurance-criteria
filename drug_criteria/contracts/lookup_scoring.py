import json
from pathlib import Path


CONTRACT_PATH = Path(__file__).with_name("lookup_scoring.json")
SCORING = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
# Everyday words the notices never use, with the official name for the same thing. Each row names the permit
# or public health page that gives both words.
EVERYDAY_NAMES = json.loads(Path(__file__).with_name("everyday_names.json").read_text(encoding="utf-8"))
SCORING["everyday"] = {row["word"]: " ".join(row["official"]) for row in EVERYDAY_NAMES}

LOOKUP_VERSION = 3
MODEL = "Xenova/multilingual-e5-small"
COMMIT = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
WEIGHTS = "onnx/model_quantized.onnx"
FILE_HASHES = {
    WEIGHTS: "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}


# Two URL-safe base64 digits per 12-bit target id. Larger ids stay in a numeric list.
DIGITS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
VALUES = {char: i for i, char in enumerate(DIGITS)}


def pack_targets(targets):
    if not targets or any(type(i) is not int or not 0 <= i < 4096 for i in targets):
        return targets
    return "".join(DIGITS[i >> 6] + DIGITS[i & 63] for i in targets)


def unpack_targets(value):
    if not isinstance(value, str):
        return value
    if not value or len(value) % 2 or any(c not in VALUES for c in value):
        raise ValueError("유사 기준의 압축 대상 번호가 잘못되었습니다.")
    return [(VALUES[value[i]] << 6) | VALUES[value[i+1]] for i in range(0, len(value), 2)]


def packed_terms(postings):
    """Store each sorted term as a shared prefix length and a suffix."""
    previous = ""
    rows = []
    for term, (weight, targets) in sorted(postings.items()):
        prefix = next((index for index, pair in enumerate(zip(previous, term)) if pair[0] != pair[1]),
                      min(len(previous), len(term)))
        rows.append([prefix, term[prefix:], weight, pack_targets(targets)])
        previous = term
    return rows


def unpack_terms(rows):
    terms = {}
    previous = ""
    message = "유사 기준 자료 형식을 확인할 수 없습니다."
    for row in rows:
        if (not isinstance(row, list) or len(row) != 4 or type(row[0]) is not int
                or not 0 <= row[0] <= len(previous) or not isinstance(row[1], str) or not row[1]):
            raise ValueError(message)
        prefix, suffix, weight, targets = row
        term = previous[:prefix] + suffix
        if term in terms:
            raise ValueError(message)
        terms[term] = [weight, unpack_targets(targets)]
        previous = term
    return terms
