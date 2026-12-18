import json
from bisect import bisect_right
from pathlib import Path
from .portable_patterns import alternatives, compile_pattern, expand, literal_alternatives


_ROOT = Path(__file__).parent
TERMS_PATH = _ROOT / "quantity_terms.json"
RANKING_SPEC_PATH = _ROOT / "ranking_spec.json"
_RULES = json.loads(TERMS_PATH.read_text(encoding="utf-8"))
_SPEC = json.loads(RANKING_SPEC_PATH.read_text(encoding="utf-8"))
_PATTERNS = _RULES["patterns"]
_CLASSES = _SPEC["normalization"]["regex_classes"]
_TABLES = _SPEC["checker_tables"]
_DECIMAL = _RULES["number_pattern"]
_DECIMAL_PATTERN = compile_pattern(_DECIMAL)
_NUMBER = expand(_PATTERNS["number"], decimal=_DECIMAL)
_RANGE = expand(_PATTERNS["range"], number=_NUMBER, **_CLASSES)
_NUMBER_START = _RULES["number_start"]
_START = expand(_PATTERNS["leading"], **_CLASSES)
_WORD_END = expand(_PATTERNS["word_end"], **_CLASSES)


def period_markers(table, prefix):
    return alternatives(expand(_PATTERNS["period_marker"], group=f"{prefix}_{name}", alternatives=alternatives(markers))
                    for name, markers in table.items())


_COMPARATORS = _RULES["comparators"]
_COMPARISON_PREFIX = literal_alternatives(_RULES["comparator_prefixes"])
_EXCLUSIONS = literal_alternatives(_RULES["comparison_exclusions"])
_SPECIAL_FORMS = {value: expand(pattern, **_CLASSES) for value, pattern in _RULES["comparator_forms"].items()}
_COMPARATOR_MARK = alternatives([*_SPECIAL_FORMS.values(), literal_alternatives([*_COMPARATORS, *_RULES["unclassified_comparators"]])])
_COMPARATOR_OBJECT = literal_alternatives(_RULES["comparator_object_particles"])
_PREFIX_COMPARATOR = expand(_PATTERNS["prefix_comparator"], comparison_prefix=_COMPARISON_PREFIX,
                            bracket_prefix=literal_alternatives(_COMPARATORS.keys() | _RULES["comparator_prefixes"].keys()),
                            **_CLASSES)


def comparator_pattern(group):
    template = _PATTERNS["comparator"].replace("group_name", group).replace("open_name", group + "_open")
    template = template.replace("close_name", group + "_close")
    return expand(template, objects=_COMPARATOR_OBJECT, known=_COMPARATOR_MARK, exclusions=_EXCLUSIONS,
                  comparator_suffix=_RULES["comparator_suffix"], **_CLASSES)


_COMPARATOR = comparator_pattern("comparator")
_COMPARATOR_AFTER = comparator_pattern("comparator_after")
_MARKERS = set(_RULES["comparison_markers"]) | _COMPARATORS.keys() | set(_RULES["unclassified_comparators"])
_QUANTITY_END = expand(_PATTERNS["quantity_end"], word_end=_WORD_END, markers=literal_alternatives(_MARKERS))
_PARTICLE = expand(_PATTERNS["particle"], particles=literal_alternatives(set(_TABLES["unit_particles"]) - _MARKERS))
_UNITS = literal_alternatives([*_RULES["quantity_units"], _RULES["calendar_unit"]],
                              case_variants=_RULES["unit_case_variants"])
_PER = literal_alternatives(_RULES["denominators"], case_variants=_RULES["unit_case_variants"])
_PREFIX_PERIOD = period_markers(_RULES["periods"], "before")
_COUNT_PERIOD = expand(_PATTERNS["bare_period"], periods=_PREFIX_PERIOD,
                       bare=period_markers(_RULES["bare_count_periods"], "bare"), **_CLASSES)
_SUFFIX_PERIOD = period_markers(_RULES["suffix_periods"], "after")
_MODIFIER = literal_alternatives(_RULES["modifiers"])
_PREFIX_PER = expand(_PATTERNS["denominator"], per=_PER, **_CLASSES)
_PREFIX = expand(_PATTERNS["prefix"], leading=_START, denominator=_PREFIX_PER, periods=_COUNT_PERIOD,
                 modifier=_MODIFIER, prefix_comparator=_PREFIX_COMPARATOR, **_CLASSES)
_SUFFIX = expand(_PATTERNS["suffix"], suffix_periods=_SUFFIX_PERIOD, per=_PER, word_end=_WORD_END, **_CLASSES)
_PHRASE = compile_pattern(expand(
    _PATTERNS["phrase"], prefix=_PREFIX, number_start=_NUMBER_START, range=_RANGE, number=_NUMBER,
    units=_UNITS, comparator=_COMPARATOR, particle=_PARTICLE, quantity_end=_QUANTITY_END, suffix=_SUFFIX,
    comparator_after=_COMPARATOR_AFTER, **_CLASSES))
_SYMBOL_PREFIX = compile_pattern(_PATTERNS["symbol_prefix"])
_UNITLESS = compile_pattern(expand(
    _PATTERNS["unitless"], symbol_prefix=literal_alternatives(
        marker for marker in _RULES["comparator_prefixes"] if _SYMBOL_PREFIX.match(marker)),
    number_start=_NUMBER_START, decimal=_DECIMAL, word_end=_WORD_END, **_CLASSES))
_STANDALONE_PERIOD = compile_pattern(expand(_PATTERNS["standalone_period"], leading=_START,
                                            prefix_period=_PREFIX_PERIOD, word_end=_WORD_END))
_BOUNDARIES = compile_pattern(_PATTERNS["clause_boundary"])
_SCAN = compile_pattern(expand(_RULES["comparison_scan"], exclusions=_EXCLUSIONS,
                               markers=literal_alternatives(_MARKERS), negations=literal_alternatives(
                                   _RULES["comparison_negations"])))
_FORM_PATTERNS = [(value, compile_pattern(pattern)) for value, pattern in _SPECIAL_FORMS.items()]


class ComparisonClauses:
    def __init__(self, text):
        self.boundaries = [separator.end() for separator in _BOUNDARIES.finditer(text)]
        self.markers = {}
        for marker in _SCAN.finditer(text):
            if marker.lastgroup:
                index = bisect_right(self.boundaries, marker.start())
                self.markers.setdefault(index, []).append((marker.start(), marker.end(), marker.lastgroup))

    def comparison(self, match):
        clause = self.markers.get(bisect_right(self.boundaries, match.start("count")), ())
        qualifiers = []
        groups = match.groupdict()
        for name in ("comparator_prefix", "comparator_prefix_bracket", "comparator", "comparator_after"):
            marker = groups.get(name)
            if marker is None:
                continue
            start, end = match.span(name)
            opened, closed = groups.get(name + "_open"), groups.get(name + "_close")
            if opened and _RULES["comparator_brackets"][opened] != closed:
                return None, False
            if name == "comparator_prefix":
                value = _RULES["comparator_prefixes"][marker]
            elif name == "comparator_prefix_bracket":
                value = _RULES["comparator_prefixes"].get(marker, _COMPARATORS.get(marker))
            else:
                if _SYMBOL_PREFIX.match(marker):
                    return None, False
                value = next((value for value, pattern in _FORM_PATTERNS if pattern.fullmatch(marker)),
                             _COMPARATORS.get(marker))
            qualifiers.append((start, end, value))
        if not qualifiers:
            return None, not clause
        if len(qualifiers) != 1:
            return None, False
        start, end, value = qualifiers[0]
        if value is None or not clause or not all(start <= left and right <= end for left, right, _ in clause):
            return None, False
        return value, True


def period_of(match, position):
    return next((name for name in _RULES["periods"] if match.groupdict().get(f"{position}_{name}")), None)


def denominator(value):
    return _RULES["denominator_aliases"].get(value, value)


def classified_quantities(text):
    with_units = list(_PHRASE.finditer(text))
    positions = {match.start("count") for match in with_units}
    unitless = [match for match in _UNITLESS.finditer(text) if match.start("count") not in positions]
    clauses = ComparisonClauses(text)
    for match in sorted([*with_units, *unitless], key=lambda candidate: candidate.start()):
        groups = match.groupdict()
        before, after = period_of(match, "before") or period_of(match, "bare"), period_of(match, "after")
        per, per_after = denominator(groups.get("per")), denominator(groups.get("per_after"))
        count, unit = match["count"], match["unit"]
        comparator, classified = clauses.comparison(match)
        if (not classified or unit == _RULES["calendar_unit"] or not _DECIMAL_PATTERN.fullmatch(count)
                or (before and after and before != after) or (per and per_after and per != per_after)):
            yield match, None
        else:
            parts = {"count": count.replace(",", ""), "unit": unit.casefold(), "per": per or per_after,
                     "period": before or after}
            if comparator:
                parts["comparator"] = comparator
            yield match, parts


def quantity_phrases(text):
    used = 0
    for match, parts in classified_quantities(text):
        yield from standalone_periods(text, used, match.start())
        used = match.end()
        yield match[0].strip(), parts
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
    if unit:
        return any(parts is not None and parts["unit"] == unit.casefold()
                   and parts["count"] == number.replace(",", "") and parts.get("comparator") == comparator
                   for _, parts in classified_quantities(text))
    pattern = compile_pattern(expand(_PATTERNS["unitless_token"], prefix_comparator=_PREFIX_COMPARATOR,
                                     number_start=_NUMBER_START, decimal=_DECIMAL,
                                     word_end=_WORD_END, comparator_after=_COMPARATOR_AFTER))
    clauses = ComparisonClauses(text)
    return any(match["count"].replace(",", "") == number.replace(",", "")
               and clauses.comparison(match) == (comparator, True) for match in pattern.finditer(text))
