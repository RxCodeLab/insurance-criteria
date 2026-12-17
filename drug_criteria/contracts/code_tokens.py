import json
import re
import unicodedata
from pathlib import Path


RANKING_SPEC_PATH = Path(__file__).with_name("ranking_spec.json")
_SPEC = json.loads(RANKING_SPEC_PATH.read_text(encoding="utf-8"))
_RULES = _SPEC["normalization"]
_HYPHENS = str.maketrans({char: "-" for char in _RULES["code_hyphens"]})
_PREFIX = f"[{_RULES['code_procedure_prefixes']}]"
_LETTER = f"[{_RULES['code_procedure_letters']}]"
_PARTICLES = "|".join(sorted(_RULES["code_particles"], key=len, reverse=True))
_SUBITEM = rf"\((?:[0-9]+|{_LETTER})\)(?:[0-9]+\))?"
_RANGE = _RULES["code_procedure_range"].format(prefix=_PREFIX)
_END = _RULES["code_token_end"].format(range=_RANGE)
_NOTE = re.escape(_RULES["code_procedure_note"])
_HYPHEN_LETTER = _RULES["code_procedure_hyphen_letter"].format(
    letter=_LETTER, subitem=_SUBITEM, note=_NOTE, particles=_PARTICLES, end=_END)
_SUFFIX = rf"(?:{_LETTER}|{_NOTE}[0-9]*|{_SUBITEM}|-[0-9]+|{_HYPHEN_LETTER})*"
_PRODUCT_FORMATS = _RULES["code_product_query_formats"] + [
    pattern for _, pattern in _SPEC["checker_tables"]["code_formats"]
]
_PRODUCT = "|".join(pattern.lower() for pattern in _PRODUCT_FORMATS)
_CODES = re.compile(
    rf"(?P<code>(?:{_PREFIX}-?[0-9]+(?>{_SUFFIX})|(?:{_PRODUCT})(?:-[0-9]+)*))"
    rf"(?:{_PARTICLES})?{_END}"
)
_PROCEDURE_HYPHEN = re.compile(_RULES["code_procedure_compare_hyphen"].format(prefix=_PREFIX, letter=_LETTER))


def normalize_code(text):
    return unicodedata.normalize("NFKC", text).casefold().translate(_HYPHENS)


def code_tokens(text):
    normalized = normalize_code(text)
    return tuple(match["code"] for match in _CODES.finditer(normalized)
                 if match.start() == 0 or not normalized[match.start() - 1].isalnum())


def query_has_code(query, assignment):
    replacement = _RULES["code_procedure_compare_replacement"]
    wanted = _PROCEDURE_HYPHEN.sub(replacement, normalize_code(assignment))
    return any(_PROCEDURE_HYPHEN.sub(replacement, code) == wanted for code in code_tokens(query))
