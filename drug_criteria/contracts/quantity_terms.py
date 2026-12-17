import json
import re
from pathlib import Path


_ROOT = Path(__file__).parent
TERMS_PATH = _ROOT / "quantity_terms.json"
RANKING_SPEC_PATH = _ROOT / "ranking_spec.json"
_RULES = json.loads(TERMS_PATH.read_text(encoding="utf-8"))
_TABLES = json.loads(RANKING_SPEC_PATH.read_text(encoding="utf-8"))["checker_tables"]
_DECIMAL = _RULES["number_pattern"]
_NUMBER = rf"[+-]?{_DECIMAL}"
_RANGE = rf"{_NUMBER}\s*[~∼～–-]\s*{_NUMBER}"
_NUMBER_START = _RULES["number_start"]
_START = r"(?<![^\W_])"
_WORD_END = r"(?![^\W_])"


def alternatives(terms):
    return "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))


def period_markers(table, prefix):
    return "|".join(f"(?P<{prefix}_{name}>{'|'.join(markers)})" for name, markers in table.items())


_COMPARATORS = _RULES["comparators"]
_COMPARISON_PREFIX = alternatives(_RULES["comparator_prefixes"])
_COMPARATOR_MARK = alternatives([*_COMPARATORS, *_RULES["unclassified_comparators"]])
_COMPARATOR_OBJECT = alternatives(_RULES["comparator_object_particles"])
_COMPARATOR_START = rf"\s*(?:(?:{_COMPARATOR_OBJECT})\s*)?"
_PREFIX_COMPARATOR = rf"(?:(?P<comparator_prefix>{_COMPARISON_PREFIX})\s*)?"


def comparator_pattern(group):
    return (rf"(?:{_COMPARATOR_START}(?P<{group}>{_COMPARATOR_MARK}){_RULES['comparator_suffix']}"
            rf"|(?!{_COMPARATOR_START}(?:{_COMPARATOR_MARK})))")


_COMPARATOR = comparator_pattern("comparator")
_PARTICLE = rf"(?:{alternatives(set(_TABLES['unit_particles']) - _COMPARATORS.keys())})?"
_UNITS = alternatives([*_RULES["quantity_units"], _RULES["calendar_unit"]])
_PER = alternatives(_RULES["denominators"])
_PREFIX_PERIOD = period_markers(_RULES["periods"], "before")
_COUNT_PERIOD = rf"{_PREFIX_PERIOD}|(?:{period_markers(_RULES['bare_count_periods'], 'bare')})(?=\s*\d)"
_SUFFIX_PERIOD = period_markers(_RULES["suffix_periods"], "after")
_MODIFIER = alternatives(_RULES["modifiers"])
_PREFIX_PER = rf"(?P<per>{_PER})\s*(?:당|마다)\s*"
_PREFIX = rf"{_START}(?!\s)(?:{_PREFIX_PER})?(?:{_COUNT_PERIOD})?\s*(?:(?:{_MODIFIER})\s*)?{_PREFIX_COMPARATOR}"
_SUFFIX = rf"(?:\s*/\s*(?:(?:{_SUFFIX_PERIOD})|(?P<per_after>{_PER})){_WORD_END})?"
_PHRASE = re.compile(
    rf"(?:{_PREFIX})?{_NUMBER_START}(?P<count>{_RANGE}|{_NUMBER})\s*(?P<unit>{_UNITS})"
    rf"{_COMPARATOR}{_PARTICLE}{_WORD_END}{_SUFFIX}{comparator_pattern('comparator_after')}",
    re.IGNORECASE,
)
_STANDALONE_PERIOD = re.compile(rf"{_START}(?:{_PREFIX_PERIOD}){_WORD_END}", re.IGNORECASE)


def period_of(match, position):
    return next((name for name in _RULES["periods"] if match.groupdict().get(f"{position}_{name}")), None)


def denominator(value):
    return _RULES["denominator_aliases"].get(value, value)


def comparison(match):
    prefix = _RULES["comparator_prefixes"].get(match["comparator_prefix"])
    raw = [marker for name, marker in match.groupdict().items()
           if name in {"comparator", "comparator_after"} and marker]
    qualifiers = {_COMPARATORS.get(marker) for marker in raw}
    if prefix:
        qualifiers.add(prefix)
    if None in qualifiers or len(qualifiers) > 1:
        return None, False
    return next(iter(qualifiers), None), True


def quantity_phrases(text):
    used = 0
    for match in _PHRASE.finditer(text):
        yield from standalone_periods(text, used, match.start())
        used = match.end()
        phrase = match[0].strip()
        bare = period_of(match, "bare")
        before, after = period_of(match, "before") or bare, period_of(match, "after")
        per, per_after = denominator(match["per"]), denominator(match["per_after"])
        count, unit = match["count"], match["unit"]
        comparator, classified = comparison(match)
        if (not classified or unit == _RULES["calendar_unit"] or not re.fullmatch(_DECIMAL, count)
                or (before and after and before != after) or (per and per_after and per != per_after)):
            yield phrase, None
        else:
            parts = {"count": count.replace(",", ""), "unit": unit.casefold(), "per": per or per_after,
                     "period": before or after}
            if comparator:
                parts["comparator"] = comparator
            yield phrase, parts
    yield from standalone_periods(text, used, len(text))


def standalone_periods(text, start, end):
    for match in _STANDALONE_PERIOD.finditer(text, start, end):
        yield match[0], {"count": None, "unit": None, "per": None, "period": period_of(match, "before")}


def quantity_in_span(value, text):
    wanted_period = value.get("period")
    wanted_per = value.get("per")
    for _, parts in quantity_phrases(text):
        if parts is None:
            continue
        period = parts["period"]
        implied = _RULES["period_denominators"].get(period)
        as_period = parts["per"] is None and implied is not None and wanted_per == implied
        if (parts["count"] == value["count"].replace(",", "") and parts["unit"] == value["unit"].casefold()
                and (period == wanted_period or (wanted_period is None and as_period))
                and (parts["per"] == wanted_per or as_period)
                and parts.get("comparator") == value.get("comparator")):
            return True
    return False


def token_in(text, token, comparator=None):
    number, unit = token
    boundary = rf"{_PARTICLE}{_WORD_END}" if unit and unit[-1].isalnum() else r"(?![0-9.])"
    pattern = rf"{_PREFIX_COMPARATOR}{_NUMBER_START}(?P<number>{_DECIMAL})(?![0-9.]|,\d)\s*{re.escape(unit)}{_COMPARATOR}{boundary}"
    return any(match["number"].replace(",", "") == number.replace(",", "")
               and comparison(match) == (comparator, True) for match in re.finditer(pattern, text))
