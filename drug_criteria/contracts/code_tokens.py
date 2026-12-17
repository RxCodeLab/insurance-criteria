import json
import re
import unicodedata
from pathlib import Path


_SPEC = json.loads(Path(__file__).with_name("ranking_spec.json").read_text(encoding="utf-8"))
_RULES = _SPEC["normalization"]
_HYPHENS = str.maketrans({char: "-" for char in _RULES["code_hyphens"]})
_PREFIX = f"[{_RULES['code_procedure_prefixes']}]"
_LETTER = f"[{_RULES['code_procedure_letters']}]"
_PARTICLES = "|".join(sorted({*_RULES["code_particles"], "에도"}, key=len, reverse=True))
_SUBITEM = rf"\((?:[0-9]+|{_LETTER})\)(?:[0-9]+\))?"
_RANGE = rf"-(?={_PREFIX}-?[0-9])"
_END = rf"(?:(?![^\W_]|-[^\W_])|(?={_RANGE}))"
_HYPHEN_LETTER = rf"-{_LETTER}(?={_SUBITEM}|주[0-9]|(?:{_PARTICLES})?{_END})"
_SUFFIX = rf"(?:{_LETTER}|주[0-9]*|{_SUBITEM}|-[0-9]+|{_HYPHEN_LETTER})*"
_PRODUCT_FORMATS = _RULES["code_product_query_formats"] + [
    pattern for _, pattern in _SPEC["checker_tables"]["code_formats"]
]
_PRODUCT = "|".join(pattern.lower() for pattern in _PRODUCT_FORMATS)
_CODES = re.compile(
    rf"(?P<code>(?:{_PREFIX}-?[0-9]+(?>{_SUFFIX})|(?:{_PRODUCT}|bt[0-9]{{3}}|o[0-9]{{4}})(?:-[0-9]+)*))"
    rf"(?:{_PARTICLES})?{_END}"
)
_PROCEDURE_HYPHEN = re.compile(rf"^({_PREFIX}-?[0-9]+(?:-[0-9]+)*)-({_LETTER})")


def normalize_code(text):
    return unicodedata.normalize("NFKC", text).casefold().translate(_HYPHENS)


def code_tokens(text):
    normalized = normalize_code(text)
    return tuple(match["code"] for match in _CODES.finditer(normalized)
                 if match.start() == 0 or not normalized[match.start() - 1].isalnum())


def query_has_code(query, assignment):
    wanted = _PROCEDURE_HYPHEN.sub(r"\1\2", normalize_code(assignment))
    return any(_PROCEDURE_HYPHEN.sub(r"\1\2", code) == wanted for code in code_tokens(query))
