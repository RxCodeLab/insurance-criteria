"""Whole procedure names from the 2018-50 notice. No product or code aliases."""

import re
import unicodedata

_DASHES = str.maketrans(dict.fromkeys("-‐‑‒–—−", " "))
_BRACKETS = re.compile(r"\[[^\[\]]*\]|\([^()]*\)")
_ENGLISH = re.compile(r"(?<=[가-힣\])])\s+([A-Za-z][ -~]*)\Z")


def name_key(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).lower().translate(_DASHES)
    return " ".join(normalized.replace("\ufeff", " ").split())


def query_name(korean: str) -> str:
    while _BRACKETS.search(korean):
        korean = _BRACKETS.sub(" ", korean)
    return " ".join(korean.split())


def usable_english(text: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z][ -~]*", text) and re.search("[A-Za-z]{3}", text)
                and text == text.strip())


def split_cell(cell: str) -> tuple[str, str] | None:
    text = " ".join(cell.split())
    match = _ENGLISH.search(text)
    if match and re.search("[가-힣]", text[:match.start()]) and usable_english(match[1]):
        return text[:match.start()], match[1]
    return None


def current_evidence(korean, current):
    """Keep the original witnesses and distinguish partial label agreement."""
    def compact(text):
        return re.sub(r"[\s·,]", "", query_name(text))

    old = compact(korean)
    exact, prefix = [], []
    if old:
        for label in sorted(current):
            new = compact(label)
            if new == old:
                exact.append(label)
            elif new and (new.startswith(old) or old.startswith(new)):
                prefix.append(label)
    return {"exact": exact, "prefix": prefix}


def matches_current(korean, current) -> bool:
    return any(current_evidence(korean, current).values())


def procedure_map(pairs: list) -> dict:
    if not isinstance(pairs, list):
        raise ValueError("영문 행위명 목록 형식이 잘못되었습니다.")
    result = {}
    for pair in pairs:
        if (not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(x, str) for x in pair)
                or not usable_english(pair[0]) or not re.search("[가-힣]", pair[1])
                or pair[1] != query_name(pair[1]) or name_key(pair[0]) in result):
            raise ValueError("영문 행위명 또는 한글 대응명이 잘못되었습니다.")
        result[name_key(pair[0])] = pair
    return result
