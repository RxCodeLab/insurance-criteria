import re
import unicodedata

_SEARCH_WHITESPACE = re.compile(r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")

_PUNCTUATION_MAP = str.maketrans({
    "∶": ":", "：": ":",
    "［": "[", "］": "]",
    "（": "(", "）": ")",
})


def normalize_punctuation(text: str) -> str:
    """전각·유사 구분 기호를 ASCII로 맞춘다. 항목 경계 판정은 이 결과만 본다."""
    return text.translate(_PUNCTUATION_MAP)


def body_key(text):
    return re.sub(r"(?<=\d)(\s*[.,]\s*|\s+)(?=\d)|\s+",
                  lambda match: re.sub(r"\s+", " ", match[1]) if match[1] else "",
                  text)


def compact_name(text):
    return _SEARCH_WHITESPACE.sub("", unicodedata.normalize("NFKC", text)).lower()


def without_marks(name):
    """A title or item without the <신설> and <삭제> that a comparison table prints inside it to show a changed word."""
    kept = re.sub(r"\s*[<〈]\s*(?:신\s*설|추\s*가|삭\s*제)\s*[>〉]", "", name).strip()
    return kept or name
