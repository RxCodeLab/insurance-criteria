import json
import re
import unicodedata
from pathlib import Path


_SPEC = json.loads(Path(__file__).with_name("ranking_spec.json").read_text(encoding="utf-8"))
_RULES = _SPEC["normalization"]
_HYPHENS = str.maketrans({char: "-" for char in _RULES["code_hyphens"]})
_PREFIX = f"[{_RULES['code_procedure_prefixes']}]"
_LETTER = f"[{_RULES['code_procedure_letters']}]"
_PARTICLES = "|".join(sorted(_RULES["code_particles"], key=len, reverse=True))
_SUBITEM = rf"\((?:[0-9]+|{_LETTER})\)(?:[0-9]+\))?"
_SUFFIX = rf"(?:{_LETTER}|주[0-9]*|{_SUBITEM}|-[0-9]+)*"
_PRODUCT_FORMATS = _RULES["code_product_query_formats"] + [
    pattern for _, pattern in _SPEC["checker_tables"]["code_formats"]
]
_PRODUCT = "|".join(pattern.lower() for pattern in _PRODUCT_FORMATS)
_CODES = re.compile(
    rf"(?P<code>(?:{_PREFIX}-?[0-9]+(?>{_SUFFIX})|(?:{_PRODUCT})(?:-[0-9]+)*))"
    rf"(?:{_PARTICLES})?(?![^\W_]|-[^\W_])"
)


def normalize_code(text):
    return unicodedata.normalize("NFKC", text).casefold().translate(_HYPHENS)


def code_tokens(text):
    normalized = normalize_code(text)
    return tuple(match["code"] for match in _CODES.finditer(normalized)
                 if match.start() == 0 or not normalized[match.start() - 1].isalnum())


def query_has_code(query, assignment):
    return normalize_code(assignment) in code_tokens(query)
