import json
import unicodedata
from pathlib import Path

from .portable_patterns import alternatives, compile_pattern, expand, literal_alternatives


RANKING_SPEC_PATH = Path(__file__).with_name("ranking_spec.json")
_SPEC = json.loads(RANKING_SPEC_PATH.read_text(encoding="utf-8"))
_RULES = _SPEC["normalization"]
_PATTERNS = _RULES["code_patterns"]
_HYPHENS = str.maketrans({char: "-" for char in _RULES["code_hyphens"]})
_PREFIX = expand(_PATTERNS["prefix"], prefixes=_RULES["code_procedure_prefixes"])
_LETTER = expand(_PATTERNS["letter"], letters=_RULES["code_procedure_letters"])
_ALNUM = _RULES["regex_classes"]["alnum"]
_PARTICLES = literal_alternatives(_RULES["code_particles"])
_SUBITEM = expand(_PATTERNS["subitem"], letter=_LETTER)
_RANGE = expand(_RULES["code_procedure_range"], prefix=_PREFIX)
_END = expand(_RULES["code_token_end"], alnum=_ALNUM, range=_RANGE)
_NOTE = literal_alternatives([_RULES["code_procedure_note"]])
_HYPHEN_LETTER = expand(_RULES["code_procedure_hyphen_letter"], letter=_LETTER, subitem=_SUBITEM,
                        note=_NOTE, particles=_PARTICLES, end=_END)
_SUFFIX = expand(_PATTERNS["suffix"], letter=_LETTER, note=_NOTE, subitem=_SUBITEM,
                 hyphen_letter=_HYPHEN_LETTER)
_PRODUCT_FORMATS = _RULES["code_product_query_formats"] + [
    pattern for _, pattern in _SPEC["checker_tables"]["code_formats"]
]
_PRODUCT = alternatives(pattern.lower() for pattern in _PRODUCT_FORMATS)
_CODES = compile_pattern(expand(_PATTERNS["token"], leading=expand(_PATTERNS["leading"], alnum=_ALNUM),
                                prefix=_PREFIX, suffix=_SUFFIX, product=_PRODUCT, particles=_PARTICLES, end=_END))
_PROCEDURE_HYPHEN = compile_pattern(expand(_RULES["code_procedure_compare_hyphen"], prefix=_PREFIX, letter=_LETTER))


def normalize_code(text):
    return unicodedata.normalize("NFKC", text).casefold().translate(_HYPHENS)


def code_tokens(text):
    return tuple(match["code"] for match in _CODES.finditer(normalize_code(text)))


def canonical_code(code):
    match = _PROCEDURE_HYPHEN.match(code)
    if match is None:
        return code
    return "".join(match[group] for group in _RULES["code_procedure_compare_groups"]) + code[match.end():]


def query_has_code(query, assignment):
    wanted = canonical_code(normalize_code(assignment))
    return any(canonical_code(code) == wanted for code in code_tokens(query))
