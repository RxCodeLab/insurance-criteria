from collections import ChainMap, defaultdict
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
import re
from unicodedata import normalize

from drug_criteria.contracts.ingredient_keys import ingredient_key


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
    "moieties": "MAIN_ITEM_INGR,MAIN_INGR_ENG", "route": "UD_DOC_DATA",
    "form": "ITEM_NAME,CHART", "strengths": "MATERIAL_NAME",
}
_PRODUCT_FIELDS = {
    "edi": "mdsCd", "maker": "mnfEntpNm", "name_core": "itmNm",
    "moieties": "gnlNmCd,itmNm", "route": "gnlNmCd,injcPthNm,itmNm",
    "form": "gnlNmCd", "strengths": "itmNm,unit,nomNm",
}
_TRACKED_FIELDS = {
    "edi": "edi_code", "maker": "entp_name", "name_core": "item_name",
    "moieties": "main_item_ingr,main_item_ingr_eng", "route": "usage_revisions",
    "form": "item_name", "strengths": "MATERIAL_NAME",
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
    markers = set(salt_markers) | set(stems["markers"]) | {word for word, entry in spellings.items() if "marker" in entry}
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
        "route_prohibition": re.compile(route_policy["prohibition"]),
        "oral_fallback": re.compile(route_policy["oral_fallback"]),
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
        "chemical_aside": re.compile(rf"\b(?:{english}|(?:mono|di|tri|tetra|hemi|sesqui)?hydrates?)\b|{stems['solvates']}"),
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


def _route(usage, rules):
    parts = rules["route_clause"].split(" ".join(_text(usage).split()))
    questions = rules["route_policy"]["question_marks"]
    clauses = [clause for clause, end in zip(parts[::2], [*parts[1::2], ""], strict=True)
               if end not in questions and not rules["route_prohibition"].search(clause)]
    routes = [route for route, pattern in rules["routes"].items() if any(map(pattern.search, clauses))]
    if len(routes) > 1:
        return None, "route_ambiguous"
    if routes:
        return routes[0], None
    return ("oral" if any(map(rules["oral_fallback"].search, clauses)) else None), None


def _form(name, chart, rules):
    label = rules["export_annotation"].sub("", _label(name))
    while (plain := _ANNOTATION.sub("", label)) != label:
        label = plain
    label = rules["form_strength"].sub("", label).strip()
    named = next((form for word, form in rules["specific_forms"] if label.endswith(word)), None)
    chart_text = _text(chart)
    described = list(dict.fromkeys(form for pattern, form in rules["chart_forms"] if pattern.search(chart_text)))
    capsule = rules["chart_capsule_contents"]
    if rules["capsule_contents"].search(chart_text) and rules["capsule_container"].search(chart_text):
        described = [form for form in described if form in capsule["forms"]]
    families = rules["form_family"]
    if named:
        conflict = named in families and any(form in families and families[form] != families[named] for form in described)
        return named, conflict
    generic = next((entry for suffix, entry in rules["generic_name_forms"].items() if label.endswith(suffix)), None)
    if generic:
        allowed = generic.get("forms") or {key for key, family in families.items() if family == generic["family"]}
        refinements = generic.get("refinements", allowed)
        compatible = [form for form in described if form in refinements and form != generic.get("default")]
        conflict = bool(generic.get("default")) and any(form not in allowed for form in described)
        return (compatible[0] if len(compatible) == 1 else generic.get("default")), conflict
    return (described[0] if len(described) == 1 else None), False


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
    return any(rules["chemical_aside"].search(part) for part in re.findall(r"\(([^)]*)\)", _text(name)))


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
        dispersion = rules["dispersion"]
        basis = "unknown" if dispersion.search(ingredient) or dispersion.search(substance or "") else _basis(
            substance, canonical, rules,
        )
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
                choices.add((quantity, denominator, _basis(equivalent, canonical, rules), equivalent or ""))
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
    route, route_reason = _route(permit["usage"], rules)
    form, form_conflict = _form(permit["item_name"], permit["chart"], rules)
    codes = edi_codes(permit["edi_code"])
    offers, unknown_product = _product_offers(row, product_moieties, aliases, substance_keys, rules)
    components, unknown_permit = _material_components(
        permit["material"], permit["component_aliases"], product_moieties, permit_moieties, aliases,
        substance_keys, rules,
    )
    incomplete = unknown_product or unknown_permit
    strength_state, strengths = _strength_status(offers, components, product_moieties, source + "#MATERIAL_NAME", rules)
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
    locators = _PERMIT_FIELDS if permit.get("evidence_kind") == "api" else _TRACKED_FIELDS
    if usage_locator := permit.get("usage_locator"):
        locators = locators | {"route": usage_locator}
    comparisons = [_comparison(field, *fields[field], locators[field]) for field in rules["exact_fields"]]
    reasons = [
        route_reason if check["field"] == "route" and route_reason else f"{check['field']}_{check['state']}"
        for check in comparisons if check["state"] != "agree"
    ]
    reasons.extend(reason for present, reason in (
        (unknown_product, "unrecognized_product_component"),
        (unknown_permit, "unrecognized_permit_component"),
        (form_conflict, "permit_form_sources_disagree"),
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
