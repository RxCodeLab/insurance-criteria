from collections import ChainMap, defaultdict
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
import re
from unicodedata import normalize

from drug_criteria.contracts.ingredient_keys import ingredient_key
from drug_criteria.contracts.mfds_permits import cancelled_permit


_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_ANNOTATION = re.compile(r"\(([^()]*)\)")
_SUFFIX = re.compile(r"_\s*\((.*)\)$")
_SUFFIX_START = re.compile(r"_\s*\(")
_MAKER = re.compile(r"\((?:주|유)\)|주식회사|유한회사|\s+")
_COMPONENT_START = re.compile(r"(?:^|[;|\n])\s*(?=(?:총량|성분명)\s*:)")
_BASIS = re.compile(r"^\(?\s*([^()|,:;]+?)(?:\(으\)로서|으로서|로서)\s*(.+?)\s*\)?$")
_DENOMINATOR_PREFIX = re.compile(r"^(?:이\s*약|본품|완제)\s*")
_PERMIT_FIELDS = {
    "edi": "EDI_CODE", "maker": "ENTP_NAME", "name_core": "ITEM_NAME",
    "moieties": "MAIN_ITEM_INGR,MAIN_INGR_ENG", "route": "CHART",
    "form": "CHART", "strengths": "MATERIAL_NAME",
}
_PRODUCT_FIELDS = {
    "edi": "mdsCd", "maker": "mnfEntpNm", "name_core": "itmNm",
    "moieties": "gnlNmCd,itmNm", "route": "gnlNmCd,injcPthNm,itmNm",
    "form": "gnlNmCd", "strengths": "itmNm,unit,nomNm",
}
_TRACKED_FIELDS = {
    "edi": "edi_code", "maker": "entp_name", "name_core": "item_name",
    "moieties": "main_item_ingr,main_item_ingr_eng", "route": "chart",
    "form": "chart", "strengths": "material_name",
}


def _text(value):
    return normalize("NFKC", value or "").casefold().strip()


def _key(value):
    return re.sub(r"\s+", "", _text(value))


def _ingredient_key(value):
    return re.sub(r"[^가-힣a-z0-9]", "", _text(value))


def _pattern(values):
    return "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))


def _day(value):
    if not re.fullmatch(r"[0-9]{8}", value or ""):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def compile_rules(rules, denominator_units, salt_markers):
    policy = rules["strength"]
    amounts = {_text(alias): (canonical, Fraction(factor))
               for canonical, units in policy["numerators"].items() for alias, factor in units.items()}
    per = {_text(alias): (canonical, Fraction(factor))
           for canonical, units in denominator_units.items() for alias, factor in units.items()}
    unit = _pattern(amounts)
    count = _pattern(policy["count_units"])
    route_policy = rules["route_policy"]
    affirmative = route_policy["affirmative_administration"]
    forms = sorted(((label, form) for form, labels in rules["form_labels"].items() for label in labels),
                   key=lambda item: -len(item[0]))
    chart_forms = [(label, form) for form, labels in rules["chart_form_phrases"].items() for label in labels]
    chart_forms += [(label, form) for label, form in forms if len(label) > 1]
    chart_endings = _pattern(rules["chart_form_endings"])
    generic_forms = rules["generic_name_forms"]
    qualifiers = rules["substance_form_qualifiers"]
    stems = rules["substance_stems"]
    spellings = stems["spellings"]
    markers = (set(salt_markers) | set(stems["markers"]) | set(stems["korean_transliterations"]["markers"])
               | {word for word, entry in spellings.items() if "marker" in entry})
    korean = {word for word in markers if not word.isascii()}
    english = _pattern(markers - korean)
    korean_end = _pattern(korean | {word + "염" for word in korean if word.endswith("산") or word in {"나트륨", "칼륨", "칼슘", "마그네슘"}})
    capsule = rules["chart_capsule_contents"]
    material_fields = ("총량", "성분명", "분량", "단위", "규격", "성분정보", "비고", policy["material_component_type_field"])
    unit_spellings = {}
    preferred_spellings = {}
    for alias, dimension in amounts.items():
        unit_spellings[alias] = preferred_spellings.setdefault(dimension, alias)
    return rules | {
        "amounts": amounts,
        "denominators": per,
        "quantity": re.compile(rf"(?<![\d.,/])({_NUMBER})\s*({unit})(?![a-z가-힣])"),
        "label_dose": re.compile(rf"(?<![\d.,/])({_NUMBER})\s*({unit})(?=$|\s*/|\s*(?:{count})$)"),
        "per": re.compile(rf"({_NUMBER})?\s*({_pattern(per)})(?![a-z])"),
        "routes": {route: re.compile("|".join(f"(?:{pattern.replace('<affirmative>', affirmative)})(?![가-힣])"
                                             for pattern in patterns))
                   for route, patterns in rules["route_patterns"].items()},
        "route_clause": re.compile(route_policy["clause_separator"]),
        **{key: re.compile(route_policy[key]) for key in (
            "route_prohibition", "route_instruction_context",
            "route_self", "route_subject_boundary", "oral_fallback", "administration_modifier",
            "named_subject", "subject_condition", "route_technique_limits", "shared_route_instruction", "compact_route_instruction",
        )},
        "route_site_patterns": {
            marker: re.compile(entry["pattern"]) for marker, entry in rules["route_site_markers"].items()
        },
        "ambiguous_name_patterns": {
            marker: re.compile(entry["pattern"]) for marker, entry in rules["ambiguous_route_site_names"].items()
        },
        "route_mentions": {route: re.compile(pattern) for route, pattern in route_policy["route_mentions"].items()},
        "peritoneal_infusion": re.compile(route_policy["peritoneal_infusion"].replace("<affirmative>", affirmative)),
        "peritoneal_dialysis_context": re.compile(route_policy["peritoneal_dialysis_context"]),
        "forms": forms,
        "specific_forms": [(label, form) for label, form in forms if label not in generic_forms],
        "chart_forms": [(re.compile(rf"(?<![a-z0-9가-힣]){re.escape(label)}(?:{chart_endings})?(?![a-z0-9가-힣])"), form)
                        for label, form in chart_forms],
        "capsule_contents": re.compile(capsule["contents_pattern"]),
        "capsule_container": re.compile(capsule["container_pattern"]),
        "substance_qualifiers": re.compile("|".join(qualifiers["remove"])),
        "dispersion": re.compile(qualifiers["dispersion"]),
        "stem_affixes": re.compile(rf"^(?:{english})\s+|\s+(?:{english})$|^(?:{_pattern(korean)})"
                                   rf"|(?:{stems['korean_hydrates']}|{korean_end})$"),
        "stem_spellings": {word: entry["stem"] for word, entry in spellings.items() if "stem" in entry},
        "extract_spellings": [(re.compile(pattern), value) for pattern, value in qualifiers["extract_spellings"]],
        "form_family": {form: name for name, members in rules["form_families"].items() for form in members},
        "form_strength": re.compile(rf"{_NUMBER}(?:(?:\s*/\s*{_NUMBER})*\s*(?:{unit}|%)"
                                    rf"(?:\s*/\s*{_NUMBER}\s*(?:{unit}))?)"),
        "name_unit": re.compile(rf"(?<=[0-9])\s*({unit})(?![a-z])"),
        "unit_spellings": unit_spellings,
        "export_annotation": re.compile(rules["name_policy"]["export_annotation"]),
        "material_fields": re.compile(rf"(?:^|\|)\s*({_pattern(material_fields)})\s*:\s*"),
        "gas": re.compile("|".join(rules["gas_names"])),
    }


def edi_codes(value):
    return sorted({part.strip().upper() for part in (value or "").split(",") if part.strip()})


def _label(value):
    return _text(re.split(r"_\s*\(", value, maxsplit=1)[0])


def _name_core(value, moieties, aliases, rules):
    label = rules["export_annotation"].sub("", _label(value)).strip()
    prefix, opening, suffix = label.partition("(")
    qualifiers = opening + suffix
    if qualifiers.startswith("(") and qualifiers.endswith(")"):
        if aliases.get(_ingredient_key(qualifiers[1:-1])) in moieties:
            qualifiers = ""
    prefix = rules["label_dose"].sub("", prefix.strip())
    prefix = rules["name_unit"].sub(lambda match: rules["unit_spellings"][match[1]], prefix)
    return _key(prefix + qualifiers)


def _maker(value):
    return _MAKER.sub("", _text(value))


def _route_mentions(clause, rules, peritoneal_route):
    weak = [(peritoneal_route if route == "peritoneal" else route, match)
            for route, pattern in rules["route_mentions"].items() for match in pattern.finditer(clause)]
    affirmative = [(route, match) for route, pattern in rules["routes"].items() for match in pattern.finditer(clause)]
    affirmative.extend(("oral", match) for match in rules["oral_fallback"].finditer(clause))
    affirmative.extend((peritoneal_route, match) for match in rules["peritoneal_infusion"].finditer(clause))
    proven = set()
    for route, match in affirmative:
        anchors = [anchor for family, anchor in weak if family == route
                   and match.start() <= anchor.start() < match.end()]
        if anchors:
            proven.update((route, anchor.start(), anchor.end()) for anchor in anchors)
        else:
            proven.add((route, match.start(), match.end()))
    spans = proven | {(route, match.start(), match.end()) for route, match in weak}
    return sorted((start, end, route, (route, start, end) in proven) for route, start, end in spans)


def _named_subjects(clause, rules, aliases, own):
    subjects = [(match.end(), False) for match in rules["route_self"].finditer(clause)]
    local_aliases = rules["route_policy"]["agent_aliases"]
    for match in rules["named_subject"].finditer(clause):
        name = match["name"]
        names = name.split()
        for start in range(len(names)):
            phrase = " ".join(names[start:])
            agent = local_aliases.get(phrase) or aliases.get(phrase) or aliases.get(_ingredient_key(phrase))
            if agent:
                subjects.append((match.end(), agent not in own))
                break
    return sorted(subjects)


def _prohibited_route(clause, start, end, rules):
    before, after = clause[:start], clause[end:]
    context = rules["route_subject_boundary"].split(before)[-1]
    prohibition = rules["route_prohibition"].match(after)
    if (not prohibition or rules["route_instruction_context"].search(context)
            or rules["route_technique_limits"].search(before)):
        return False
    return not (clause[start:end] == "복용" and rules["administration_modifier"].search(before))



def _usage_directions(usage, rules, *, aliases=None, own=()):
    usage = " ".join(_text(usage).split())
    parts = rules["route_clause"].split(usage)
    clauses = zip(parts[::2], [*parts[1::2], ""], strict=True)
    peritoneal = ("peritoneal_dialysis" if rules["peritoneal_dialysis_context"].search(usage)
                  else "injection")
    affirmed = set()
    for clause, end in clauses:
        if end in rules["route_policy"]["question_marks"]:
            continue
        mentions = _route_mentions(clause, rules, peritoneal)
        agents = _named_subjects(clause, rules, aliases or {}, own) if mentions else ()
        for start, stop, family, affirmative in mentions:
            scope = rules["route_subject_boundary"].split(clause[:start])[-1]
            scoped = [(offset, foreign) for offset, foreign in agents if start - len(scope) < offset <= start]
            if scoped:
                offset, foreign = scoped[-1]
                if foreign and not rules["subject_condition"].search(clause, offset, start):
                    continue
            if _prohibited_route(clause, start, stop, rules):
                continue
            shared = any(later_affirmative and rules["shared_route_instruction"].fullmatch(clause[stop:later_start])
                         for later_start, _, _, later_affirmative in mentions if later_start > stop)
            if affirmative or shared or rules["compact_route_instruction"].fullmatch(clause):
                affirmed.add(family)
    return affirmed


def _form_label(name, rules):
    label = rules["export_annotation"].sub("", _label(name))
    while (plain := _ANNOTATION.sub("", label)) != label:
        label = plain
    return rules["form_strength"].sub("", label).strip()


def _chart_forms(chart, rules):
    chart_text = " ".join(_text(chart).split())
    described = list(dict.fromkeys(form for pattern, form in rules["chart_forms"] if pattern.search(chart_text)))
    capsule = rules["chart_capsule_contents"]
    if rules["capsule_contents"].search(chart_text) and rules["capsule_container"].search(chart_text):
        described = [form for form in described if form in capsule["forms"]]
    return described


def _form(name, chart, rules):
    label = _form_label(name, rules)
    named = next((form for word, form in rules["specific_forms"] if label.endswith(word)), None)
    if not _text(chart):
        return None, False
    described = _chart_forms(chart, rules)
    families = rules["form_family"]
    if named:
        conflict = any(form != named for form in described)
        return named, conflict
    generic = next((entry for suffix, entry in rules["generic_name_forms"].items() if label.endswith(suffix)), None)
    if generic:
        allowed = generic.get("forms") or {key for key, family in families.items() if family == generic["family"]}
        refinements = set(generic.get("refinements", allowed))
        compatible = [form for form in described if form in refinements and form != generic.get("default")]
        default = generic.get("default")
        compatible_descriptions = refinements | {default} | set(generic.get("description_only", ()))
        conflict = bool(default) and not set(described) <= compatible_descriptions
        form = compatible[0] if len(compatible) == 1 else default if not compatible else None
        return form, conflict
    return (described[0] if len(described) == 1 else None), False


def _qualified_chart(form, chart, rules):
    requirements = rules["finished_form_chart_requirements"]
    if form not in requirements:
        return False
    required = requirements[form]
    return not required or bool(re.search(required, _text(chart)))


def _route_site_conflicts(text, route, rules):
    text = _text(text)
    return {marker for marker, pattern in rules["route_site_patterns"].items()
            if route not in rules["route_site_markers"][marker]["compatible_routes"] and pattern.search(text)}


def _ambiguous_name_markers(name, route, references, rules):
    label = _label(name)
    found = set()
    for marker, entry in rules["ambiguous_route_site_names"].items():
        if not rules["ambiguous_name_patterns"][marker].search(label):
            continue
        resolved = (route in entry["resolved_routes"] and references
                    and all(hira_route == route and hira_form in entry["resolved_forms"]
                            for hira_route, hira_form in references))
        if not resolved:
            found.add(marker)
    return found


def _finished_route(permit, form, conflicted, aliases, moieties, rules, references=()):
    chart = permit.get("chart")
    entry = rules["form_fixes_route"].get(form)
    if conflicted or entry is None or not _qualified_chart(form, chart, rules):
        return None, None
    route = entry["route"]
    if (_route_site_conflicts(chart, route, rules)
            or _route_site_conflicts(_label(permit["item_name"]), route, rules)
            or _ambiguous_name_markers(permit["item_name"], route, references, rules)):
        return None, "route_ambiguous"
    directions = _usage_directions(permit["usage"], rules, aliases=aliases, own=moieties)
    if directions - {route}:
        return None, "route_ambiguous"
    return route, None


def _positive(value):
    if not re.fullmatch(_NUMBER, value):
        return None
    number = Fraction(value.replace(",", ""))
    return number if number > 0 else None


def _quantity(amount, unit, lookup):
    number = _positive(amount)
    if number is None or unit not in lookup:
        return None
    canonical, factor = lookup[unit]
    return canonical, number * factor


def _denominator(text, rules, *, permit=False):
    text = _DENOMINATOR_PREFIX.sub("", _text(text))
    match = rules["per"].match(text) if permit else rules["per"].fullmatch(text)
    if match is None or (permit and match[1] is None):
        return None
    if permit:
        tail = text[match.end():].strip()
        allowed = r"(?:중|당|\([^()]*\)\s*중?|" + _NUMBER + r"\s*(?:mg|g|밀리그램|그램)\s*중?)?"
        if not re.fullmatch(allowed, tail):
            return None
    return _quantity(match[1] or "1", match[2], rules["denominators"])


def substance_form_key(name, rules):
    text = _text(name)
    for pattern, replacement in rules["extract_spellings"]:
        text = pattern.sub(replacement, text)
    return ingredient_key(rules["substance_qualifiers"].sub(" ", text))


def substance_stem(name, rules):
    key = substance_form_key(rules["dispersion"].sub(" ", _text(name)), rules)
    while (stem := rules["stem_affixes"].sub("", key).strip()) and stem != key:
        key = stem
    key = key.replace(" ", "") if re.search(r"[가-힣]", key) else key
    return rules["stem_spellings"].get(key, key)


def has_chemical_aside(name, rules):
    return any(rules["substance_qualifiers"].sub("", part).strip()
               for part in _ANNOTATION.findall(_text(name)))


def _substance_key(name, substance_keys, rules):
    original = _ingredient_key(name)
    bare = _ingredient_key(substance_form_key(name, rules))
    return substance_keys.get(original) or substance_keys.get(bare)


def _substance_moiety(name, aliases, rules):
    return aliases.get(_ingredient_key(name)) or aliases.get(_ingredient_key(substance_form_key(name, rules)))


def _basis(substance, canonical_moiety, rules):
    if not substance or not canonical_moiety:
        return "unknown"
    mode = "same_ingredient_key" if substance == canonical_moiety else "distinct_aliased_ingredient_key"
    return rules["strength"]["basis_policy"][mode]


def _material_basis(name, substance, canonical, rules):
    if rules["dispersion"].search(name) or rules["dispersion"].search(substance or ""):
        return "unknown"
    return _basis(substance, canonical, rules)


def _material_components(material, component_aliases, product_moieties, permit_moieties, aliases, substance_keys, rules):
    variants = defaultdict(set)
    denominator = None
    unrecognized = False
    policy = rules["strength"]
    for chunk in _COMPONENT_START.split(_text(material)):
        fields = rules["material_fields"].split(chunk)
        fields = {key: value.strip() for key, value in zip(fields[1::2], fields[2::2], strict=True)}
        if "총량" in fields:
            denominator = _denominator(fields["총량"], rules, permit=True)
        if "성분명" not in fields or fields.get(policy["material_component_type_field"]) in policy["excipient_types"]:
            continue
        ingredient = fields["성분명"]
        key = _ingredient_key(ingredient)
        moiety = component_aliases.get(key) or _substance_moiety(ingredient, aliases, rules)
        if moiety not in product_moieties or moiety not in permit_moieties:
            unrecognized = True
            continue
        if not denominator or not (amount := _quantity(fields.get("분량", ""), fields.get("단위", ""), rules["amounts"])):
            variants[moiety].add(None)
            continue
        canonical = _substance_key(moiety, substance_keys, rules) or substance_form_key(moiety, rules)
        substance = _substance_key(ingredient, substance_keys, rules)
        basis = _material_basis(ingredient, substance, canonical, rules)
        choices = {(amount, denominator, basis, substance or "")}
        for info in (fields.get("성분정보", ""), fields.get("비고", "")):
            if "로서" not in info:
                continue
            statement = _BASIS.fullmatch(info)
            match = rules["quantity"].fullmatch(statement[2]) if statement else None
            if not match or not (quantity := _quantity(match[1], match[2], rules["amounts"])):
                variants[moiety].add(None)
                continue
            equivalent = _substance_key(statement[1], substance_keys, rules)
            if (equivalent == canonical or _substance_moiety(statement[1], aliases, rules) == moiety):
                basis = _material_basis(statement[1], equivalent, canonical, rules)
                choices.add((quantity, denominator, basis, equivalent or ""))
        variants[moiety].add((substance or key, frozenset(choices)))
    return {moiety: next(iter(choices))[1] for moiety, choices in variants.items()
            if len(choices) == 1 and None not in choices}, unrecognized


def _read_offer(value, moiety, rules, *, label=False, implicit=None):
    pattern = rules["label_dose"] if label else rules["quantity"]
    match = pattern.search(value)
    if not match:
        return None
    amount = _quantity(match[1], match[2], rules["amounts"])
    tail = value[match.end():].strip()
    if tail.startswith("/"):
        denominator = _denominator(tail[1:], rules)
    elif not tail or (label and tail in rules["strength"]["count_units"]):
        denominator = implicit
    else:
        return None
    if not amount:
        return None
    return amount, denominator, moiety


def _product_offers(row, moieties, aliases, substance_keys, rules):
    name = _text(row.get("itmNm", ""))
    suffix = _SUFFIX.search(name)
    label = _label(name)
    while (plain := _ANNOTATION.sub("", label)) != label:
        label = plain
    billing_unit = _text(row.get("unit", ""))
    implicit = None
    if billing_unit in rules["strength"]["count_units"] and _text(row.get("nomNm", "")) == "1":
        implicit = (billing_unit, Fraction(1))
    offers, incomplete = defaultdict(list), suffix is None and bool(_SUFFIX_START.search(name))
    mono = moieties[0] if len(moieties) == 1 else None
    if mono and (offer := _read_offer(label, mono, rules, label=True, implicit=implicit)):
        offers[mono].append((*offer, None))
    for component in re.split(r"\s*[+;]\s*", suffix[1]) if suffix else ():
        match = rules["quantity"].search(component)
        if match:
            name = component[:match.start()].rstrip(" ,")
            key = _ingredient_key(name)
            substance = _substance_key(name, substance_keys, rules) if key else None
            moiety = _substance_moiety(name, aliases, rules) if key else mono
            if (moiety in moieties and (not key or substance)
                    and (offer := _read_offer(component, moiety, rules, implicit=implicit))):
                offers[moiety].append((*offer, substance))
                continue
        incomplete = True
    return offers, incomplete


def _equivalent_units(left, right, moiety, rules):
    return left == right or ({left, right} == {"IU", "units"}
                            and moiety in rules["strength"]["iu_units_equivalent_moieties"])


def _amount_match(offer, permit, rules):
    (unit, amount), per, moiety, named = offer
    comparable = [(other, scale, basis, substance)
                  for (other_unit, other), (per_unit, scale), basis, substance in permit
                  if per is not None and per[0] == per_unit and _equivalent_units(unit, other_unit, moiety, rules)
                  and (named is None or named == substance)]
    if not comparable:
        return "missing", None
    bases = {(basis, substance) for other, scale, basis, substance in comparable if amount * scale == other * per[1]}
    if len(bases) == 1 and all(basis != "unknown" for basis, _ in bases):
        return "agree", next(iter(bases))
    return ("missing" if bases else "disagree"), None


def _number_text(number):
    with localcontext() as context:
        context.prec = len(str(number.numerator)) + number.denominator.bit_length()
        return format((Decimal(number.numerator) / Decimal(number.denominator)).normalize(), "f")


def _strength_evidence(offer, choice, source):
    (unit, amount), per, moiety, _ = offer
    basis, substance = choice
    return {"moiety": moiety, "amount": _number_text(amount), "unit": unit,
            "basis": basis, "basis_substance": substance, "per": f"{_number_text(per[1])} {per[0]}",
            "role": "moiety_amount" if basis == "base" else "substance_amount",
            "certainty": "reviewed", "source": source}


def _quantity_view(moiety, amount, denominator):
    unit, number = amount
    return {"moiety": moiety, "amount": _number_text(number), "unit": unit,
            "per": f"{_number_text(denominator[1])} {denominator[0]}" if denominator else None}


def _strength_status(offers, components, moieties, source, rules):
    proven = []
    statuses = set()
    for moiety, amounts in sorted(components.items()):
        candidates = offers.get(moiety, ())
        checks = [_amount_match(offer, amounts, rules) for offer in candidates]
        states = {state for state, _ in checks}
        if not checks or "disagree" in states:
            statuses.add("disagree" if checks else "missing")
            continue
        match = next(((offer, basis) for offer, (state, basis) in zip(candidates, checks, strict=True)
                      if state == "agree"), None)
        if match:
            proven.append(_strength_evidence(*match, source))
        if states != {"agree"}:
            statuses.add("missing")
    if not moieties or set(components) != set(moieties):
        statuses.add("missing")
    state = "disagree" if "disagree" in statuses else "missing" if statuses else "agree"
    return state, proven if len(proven) == len(moieties) else []


def _comparison(field, product, permit, status, permit_field):
    if status is None:
        status = "missing" if not product or not permit else "agree" if product == permit else "disagree"
    return {"field": field, "product_value": product, "other_value": permit, "state": status,
            "source": {"product": _PRODUCT_FIELDS[field], "permit": permit_field}}


def _validity(row, permit, catalogue_on, status):
    observation = _day(catalogue_on)
    start = _day(permit["permit_date"])
    end = _day(permit["cancel_date"])
    price_start = _day(row.get("adtStaDd"))
    if (status != "exact" or row.get("payTpNm") == "삭제" or not observation or not start
            or catalogue_on != permit["observed_on"] or observation < start
            or (price_start and observation < price_start)
            or (permit["cancel_date"] and (not end or observation >= end))):
        return None
    locator = {"product": "catalogue snapshot", "permit": "MFDS permit observation"}
    return {"valid_from": catalogue_on, "valid_through": catalogue_on, "source": locator}


def classify_permit(row, identity, permit, catalogue_on, aliases, rules, *, substance_keys=None):
    code = identity["insurance_code"]
    source = permit["source"]
    product_moieties = tuple(identity["moieties"])
    permit_moieties = tuple(permit["moieties"])
    shared_moieties = set(product_moieties).intersection(permit_moieties)
    substance_keys = ChainMap(permit.get("substance_keys", {}), substance_keys or {})
    _, form_conflict = _form(permit["item_name"], permit.get("chart"), rules)
    described = _chart_forms(permit.get("chart"), rules)
    form = described[0] if len(described) == 1 else None
    route, route_reason = _finished_route(permit, form, form_conflict, aliases, permit_moieties, rules,
                                          ((identity["clinical_route"], identity["form"]),))
    codes = edi_codes(permit["edi_code"])
    offers, unknown_product = _product_offers(row, product_moieties, aliases, substance_keys, rules)
    components, unknown_permit = _material_components(
        permit["material"], permit["component_aliases"], product_moieties, permit_moieties, aliases,
        substance_keys, rules,
    )
    incomplete = unknown_product or unknown_permit
    locators = _PERMIT_FIELDS if permit.get("evidence_kind") == "api" else _TRACKED_FIELDS
    strength_state, strengths = _strength_status(
        offers, components, product_moieties, source + "#" + locators["strengths"], rules,
    )
    fields = {
        "edi": (code, codes, "agree" if code in codes else "disagree" if codes else "missing"),
        "maker": (_maker(row.get("mnfEntpNm")), _maker(permit["entp_name"]), None),
        "name_core": (_name_core(row.get("itmNm", ""), shared_moieties, aliases, rules),
                      _name_core(permit["item_name"], shared_moieties, aliases, rules), None),
        "moieties": (list(product_moieties), list(permit_moieties), None),
        "route": (identity["clinical_route"] if identity["clinical_route"] != "unknown" else None, route, None),
        "form": (identity["form"] if identity["form"] != "unknown" else None, form,
                 "disagree" if form_conflict else None),
        "strengths": (
            [_quantity_view(moiety, offer[0], offer[1]) | {"substance": offer[3]}
             for moiety, entries in sorted(offers.items()) for offer in entries if offer],
            [_quantity_view(moiety, amount, per) | {"basis": basis, "substance": substance or None}
             for moiety, entries in sorted(components.items()) for amount, per, basis, substance in sorted(entries)],
            "missing" if incomplete else strength_state,
        ),
    }
    comparisons = [_comparison(field, *fields[field], locators[field]) for field in rules["exact_fields"]]
    reasons = [
        route_reason if check["field"] == "route" and route_reason else f"{check['field']}_{check['state']}"
        for check in comparisons if check["state"] != "agree"
    ]
    reasons.extend(reason for present, reason in (
        (unknown_product, "unrecognized_product_component"),
        (unknown_permit, "unrecognized_permit_component"),
        (form_conflict, "permit_form_sources_disagree"),
        (cancelled_permit(permit), "permit_cancelled"),
    ) if present)
    status = "conflict" if any(check["state"] == "disagree" for check in comparisons) else "ambiguous" if reasons else "exact"
    return {
        "record": "permit_link", "insurance_code": code, "item_seq": permit["item_seq"], "status": status,
        "reasons": reasons, "compatibility": comparisons,
        "observations": {"catalogue_on": catalogue_on, "permit_on": permit["observed_on"],
                         "permit_date": permit["permit_date"] or None, "cancel_date": permit["cancel_date"] or None,
                         "permit_usage_on": permit.get("usage_on") or permit["observed_on"],
                         "price_start": row.get("adtStaDd") or None, "price_status": row.get("payTpNm") or None},
        "sources": {"catalogue": rules["sources"]["hira"], "permit": source},
        "validity": _validity(row, permit, catalogue_on, status),
        "strength_basis": strengths if not incomplete else [],
        "permit_route": route,
        "permit_package": permit["package"] or None,
    }


def link_product(row, identity, candidates, catalogue_on, aliases, rules, *, substance_keys=None):
    code = identity["insurance_code"]
    links = []
    if code in rules["historical_unresolved"]:
        status, reasons = "unlinked", ["historical_edi_unproven"]
    elif not candidates:
        status, reasons = "unlinked", ["no_edi_record"]
    else:
        links = [classify_permit(row, identity, permit, catalogue_on, aliases, rules, substance_keys=substance_keys)
                 for permit in candidates]
        if len(links) > 1:
            status, reasons = "ambiguous", ["multiple_permits"]
            for link in links:
                link.update(status=status, reasons=[*link["reasons"], *reasons], validity=None)
        else:
            status, reasons = links[0]["status"], links[0]["reasons"]
    outcome = {"insurance_code": code, "status": status, "reasons": reasons, "links": links}
    suppress_package = (code in rules["active_mass_package_exclusions"]
                        or bool(rules["gas"].fullmatch(_label(row.get("itmNm", "")))))
    updates = {"package": None} if suppress_package else {}
    if len(links) == 1:
        link = links[0]
        compatible = {entry["field"] for entry in link["compatibility"] if entry["state"] == "agree"}
        if {"edi", "maker", "name_core"} <= compatible and "moieties_disagree" not in reasons:
            if suppress_package and link["permit_package"]:
                updates["package"] = link["permit_package"]
            if identity["clinical_route"] == "unknown" and link["permit_route"]:
                updates["clinical_route"] = link["permit_route"]
            if ("moieties" in compatible and link["strength_basis"]
                    and not {"form_disagree", "route_disagree", "strengths_disagree"}.intersection(reasons)):
                updates["strengths"] = link["strength_basis"]
    outcome["identity_updates"] = updates
    return outcome
