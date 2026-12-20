import json
from pathlib import Path
from .list_markers import LIST_MARKERS, is_separator, list_marker
from .portable_patterns import alternatives, compile_pattern, expand, literal_alternatives


_ROOT = Path(__file__).parent
TERMS_PATH = _ROOT / "quantity_terms.json"
RANKING_SPEC_PATH = _ROOT / "ranking_spec.json"
_RULES = json.loads(TERMS_PATH.read_text(encoding="utf-8"))
_SPEC = json.loads(RANKING_SPEC_PATH.read_text(encoding="utf-8"))
_PATTERNS = _RULES["patterns"]
_SHARED_CLASSES = _SPEC["normalization"]["regex_classes"]
_CLASSES = {**_SHARED_CLASSES, "space": _SHARED_CLASSES["horizontal"]}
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
_COMPARISON_PREFIX = literal_alternatives(_RULES["comparator_prefixes"], case_variants={})
_EXCLUSIONS = literal_alternatives(_RULES["comparison_exclusions"])
_SPECIAL_FORMS = {value: expand(pattern, **_CLASSES) for value, pattern in _RULES["comparator_forms"].items()}
_SCOPED_FORMS = [(entry, expand(entry["pattern"], **_CLASSES)) for entry in _RULES["unit_scoped_comparator_forms"]]
_SCOPE_ONLY = expand(_PATTERNS["scope_only"], scope_markers=literal_alternatives(_RULES["scope_only_markers"]), **_CLASSES)
_FORMS = [*_SPECIAL_FORMS.values(), *(pattern for _, pattern in _SCOPED_FORMS), _SCOPE_ONLY]
_COMPARATOR_MARK = alternatives([*_FORMS, literal_alternatives([*_COMPARATORS, *_RULES["unclassified_comparators"]])])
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
_MARKERS = (set(_RULES["comparison_markers"]) | _COMPARATORS.keys() | _RULES["comparator_prefixes"].keys()
            | set(_RULES["unclassified_comparators"]))
_MARKER_PATTERN = alternatives([*_FORMS, literal_alternatives(_MARKERS, case_variants={})])
_QUANTITY_END = expand(_PATTERNS["quantity_end"], word_end=_WORD_END, markers=_MARKER_PATTERN)
_PARTICLE = expand(_PATTERNS["particle"], particles=literal_alternatives(set(_TABLES["unit_particles"]) - _MARKERS))
_UNITS = literal_alternatives([*_RULES["quantity_units"], _RULES["calendar_unit"]],
                              case_variants=_RULES["unit_case_variants"])
_PER = literal_alternatives(_RULES["denominators"], case_variants=_RULES["unit_case_variants"])
_PREFIX_PERIOD = period_markers(_RULES["periods"], "before")
_INTERVAL = expand(_PATTERNS["interval"], interval_units=literal_alternatives(_RULES["interval_units"]), **_CLASSES)
_COUNT_PERIOD = expand(_PATTERNS["bare_period"], periods=alternatives([_PREFIX_PERIOD, _INTERVAL]),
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
    number_start=_NUMBER_START, range=_RANGE, number=_NUMBER, units=_UNITS, word_end=_WORD_END, **_CLASSES))
_STANDALONE_PERIOD = compile_pattern(expand(_PATTERNS["standalone_period"], leading=_START,
                                            prefix_period=_PREFIX_PERIOD, word_end=_WORD_END))
_BOUNDARIES = compile_pattern(_PATTERNS["clause_boundary"])
_FORM_PATTERNS = [(value, compile_pattern(pattern)) for value, pattern in _SPECIAL_FORMS.items()]
_UNIT_FORMS = [(entry["comparator"], entry["units"], compile_pattern(pattern)) for entry, pattern in _SCOPED_FORMS]
_COMPARISON_TAIL = compile_pattern(expand(_PATTERNS["comparison_tail"], markers=_MARKER_PATTERN,
                                          exclusions=_EXCLUSIONS, **_CLASSES))
_INTERVENING_PATTERN = expand(_PATTERNS["intervening_comparator"], markers=_MARKER_PATTERN,
                              exclusions=_EXCLUSIONS, **_CLASSES)
_INTERVENING_COMPARATOR = compile_pattern(_INTERVENING_PATTERN)
_RANGE_PATTERN = compile_pattern(expand(_PATTERNS["range"],
                                        number=expand(_PATTERNS["range_bound"], number=_NUMBER), **_CLASSES))
_ORDINAL_PREFIX = compile_pattern(expand(_PATTERNS["ordinal_prefix"], **_CLASSES))
_SOURCE_REFERENCE = compile_pattern(_PATTERNS["source_reference"])
_CALENDAR_DATE = compile_pattern(expand(_PATTERNS["calendar_date"], **_CLASSES))
_CALENDAR_YEAR = compile_pattern(_PATTERNS["calendar_year"])
_ABBREVIATED_YEAR = compile_pattern(_PATTERNS["abbreviated_year"])
_MARKUP = compile_pattern(expand(_PATTERNS["markup"], **_CLASSES))
_HARD_BREAK = compile_pattern(_PATTERNS["hard_break"])
_SENTENCE_END = compile_pattern(expand(_PATTERNS["sentence_end"], **_CLASSES))
_SENTENCE_NEGATION = compile_pattern(expand(_PATTERNS["sentence_negation"],
                                            negation_markers=alternatives(_RULES["negation_markers"]), **_CLASSES))
_NEGATION_EXEMPTION = compile_pattern(alternatives(
    expand(pattern, layout=expand(_PATTERNS["negation_exemption_gap"], **_CLASSES), **_CLASSES)
    for pattern in _RULES["negation_exemptions"].values()))
_LINE_BREAK = compile_pattern(_PATTERNS["line_break"])
_LIST_LEAD = compile_pattern(expand(_PATTERNS["list_lead"], **_CLASSES))
_NOTE_BULLETS = _RULES["list_note_bullets"]
_IDENTIFIER_TOKEN = compile_pattern(expand(_PATTERNS["identifier_token"], **_CLASSES))
_PROCEDURE_IDENTIFIER = compile_pattern(expand(
    _PATTERNS["procedure_identifier"], prefixes=_SPEC["normalization"]["code_procedure_prefixes"], **_CLASSES))
_AVERAGE_PERIOD = compile_pattern(expand(_PATTERNS["average_period"], **_CLASSES))
_CONTINUED_COMPARISON = compile_pattern(expand(_PATTERNS["continued_comparison"], markers=_MARKER_PATTERN,
                                              exclusions=_EXCLUSIONS, **_CLASSES))
_UNITLESS_CONTINUATION = compile_pattern(expand(_PATTERNS["unitless_continuation"], **_CLASSES))


def without_negation_exemptions(text):
    return _NEGATION_EXEMPTION.sub(
        lambda match: "".join(char if char in "\r\n\u2028\u2029" else " " for char in match[0]), text)


def negated_sentences(text):
    scoped = without_negation_exemptions(text)
    start = 0
    for end in [*(boundary.end() for boundary in _SENTENCE_END.finditer(text)), len(text)]:
        if _SENTENCE_NEGATION.search(scoped, start, end):
            yield start, end
        start = end


def marked_list_spans(text):
    scoped = without_negation_exemptions(text)
    start, pending, blank = 0, False, False
    headers = []
    stack = []
    for line_break in [*_LINE_BREAK.finditer(text), None]:
        end = line_break.start() if line_break is not None else len(text)
        line = text[start:end]
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if is_separator(stripped):
            start = line_break.end() if line_break is not None else end
            continue
        marker = list_marker(stripped)
        rank = marker[1] if marker is not None else None
        if rank is None and (marker or stripped and stripped[0] in LIST_MARKERS["additional_bullets"]):
            rank = LIST_MARKERS["bullet_rank"]
        marked = bool(_SENTENCE_NEGATION.search(scoped, start + indent, end))
        lead = bool(_LIST_LEAD.search(stripped))
        if rank is not None:
            while stack and indent <= stack[-1][0] and rank <= stack[-1][1]:
                stack.pop()
            note = stripped[0] in _NOTE_BULLETS
            headers = [header for header in headers if not (indent <= header[0] and rank < header[1])]
            if pending and not note:
                headers.append((indent, rank))
            inherited = bool(headers or stack and stack[-1][2] or pending)
            if inherited or marked and lead:
                yield start, end
            stack.append((indent, rank, inherited or marked))
            pending = pending and note or marked and lead
            blank = False
        elif stripped:
            if blank and (not stack or indent <= stack[-1][0]):
                headers.clear()
                stack.clear()
                pending = False
            if headers or stack and stack[-1][2] or pending or marked and lead:
                yield start, end
            pending = marked or pending
            blank = False
        else:
            blank = True
        start = line_break.end() if line_break is not None else end


def comparison(match, text, stop):
    groups = match.groupdict()
    qualifiers = []
    for name in ("comparator_prefix", "comparator_prefix_bracket", "comparator", "comparator_after"):
        marker = groups.get(name)
        if marker is None:
            continue
        opened, closed = groups.get(name + "_open"), groups.get(name + "_close")
        if opened and _RULES["comparator_brackets"][opened] != closed:
            return None, False
        if name == "comparator_prefix":
            value = _RULES["comparator_prefixes"][marker.lower()]
        elif name == "comparator_prefix_bracket":
            value = _RULES["comparator_prefixes"].get(marker, _COMPARATORS.get(marker))
        else:
            if _SYMBOL_PREFIX.match(marker):
                return None, False
            value = next((value for value, pattern in _FORM_PATTERNS if pattern.fullmatch(marker)),
                         _COMPARATORS.get(marker))
            if value is None:
                value = next((value for value, units, pattern in _UNIT_FORMS
                              if groups.get("unit") in units and pattern.fullmatch(marker)), None)
        if value is None:
            return None, False
        qualifiers.append((marker.lower(), value))
    if len(qualifiers) > 1 and [marker for marker, _ in qualifiers] not in _RULES["redundant_comparator_pairs"]:
        return None, False
    if not groups.get("unit") and any(value in _RULES["unitless_disallowed_comparators"] for _, value in qualifiers):
        return None, False
    end = match.end()
    suffix = text[end:]
    if (_SOURCE_REFERENCE.search(match[0]) or _INTERVENING_COMPARATOR.match(suffix) or _CONTINUED_COMPARISON.match(suffix)
            or not groups.get("unit") and _UNITLESS_CONTINUATION.match(suffix)):
        return None, False
    if end < stop:
        remainder = text[end:stop]
        boundary = _BOUNDARIES.search(remainder)
        tail = remainder[:boundary.start()] if boundary else remainder
        if _COMPARISON_TAIL.match(tail):
            return None, False
    return (qualifiers[0][1] if qualifiers else None), True


def period_of(match, position):
    return next((name for name in _RULES["periods"] if match.groupdict().get(f"{position}_{name}")), None)


def denominator(value):
    return _RULES["denominator_aliases"].get(value, value)


def classified_quantities(text):
    with_units = list(_PHRASE.finditer(text))
    positions = {match.start("count") for match in with_units}
    unitless = [match for match in _UNITLESS.finditer(text) if match.start("count") not in positions]
    matches = sorted([*with_units, *unitless], key=lambda candidate: candidate.start())
    excluded = [*negated_sentences(text), *marked_list_spans(text),
                *(match.span() for pattern in (_CALENDAR_DATE, _INTERVENING_COMPARATOR, _IDENTIFIER_TOKEN, _PROCEDURE_IDENTIFIER)
                  for match in pattern.finditer(text))]
    markup = [match.span() for match in _MARKUP.finditer(text)]
    for index, match in enumerate(matches):
        groups = match.groupdict()
        before, after = period_of(match, "before") or period_of(match, "bare"), period_of(match, "after")
        per, per_after = denominator(groups.get("per")), denominator(groups.get("per_after"))
        count, unit = match["count"], match["unit"]
        if groups.get("interval_unit"):
            if unit not in _RULES["interval_count_units"]:
                yield match, None
                continue
            before = groups["interval_count"] + groups["interval_unit"]
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        comparator, classified = comparison(match, text, stop)
        interval = _RANGE_PATTERN.fullmatch(count) if not unit else None
        count_start = match.start("count")
        prefix = text[max(0, count_start - 24):count_start]
        if (any(start <= count_start < end for start, end in excluded)
                or any(start <= match.start() < end for start, end in markup)
                or _HARD_BREAK.search(match[0])
                or unit == _RULES["calendar_year_unit"] and (_CALENDAR_YEAR.fullmatch(count) or _ABBREVIATED_YEAR.search(prefix))
                or _ORDINAL_PREFIX.search(prefix) or _AVERAGE_PERIOD.search(prefix)):
            classified = False
        if (not classified or unit == _RULES["calendar_unit"] or not (interval or _DECIMAL_PATTERN.fullmatch(count))
                or (before and after and before != after) or (per and per_after and per != per_after)):
            yield match, None
        else:
            parts = {"count": count.replace(",", ""), "unit": unit.casefold(), "per": per or per_after,
                     "period": before or after}
            if interval:
                parts.update(count=None, range=[bound.replace(",", "") for bound in interval.groups()])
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
                                     word_end=_WORD_END, comparator_after=_COMPARATOR_AFTER, **_CLASSES))
    excluded = [*negated_sentences(text), *marked_list_spans(text),
                *(match.span() for rule in (_RANGE_PATTERN, _CALENDAR_DATE, _MARKUP, _INTERVENING_COMPARATOR,
                                            _IDENTIFIER_TOKEN, _PROCEDURE_IDENTIFIER)
                  for match in rule.finditer(text))]
    return any(match["count"].replace(",", "") == number.replace(",", "")
               and not any(start <= match.start("count") < end for start, end in excluded)
               and not any(pattern.search(text[max(0, match.start("count") - 24):match.start("count")])
                           for pattern in (_ORDINAL_PREFIX, _AVERAGE_PERIOD))
               and comparison(match, text, len(text)) == (comparator, True) for match in pattern.finditer(text))
