from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import re
from unicodedata import normalize

from drug_criteria.search.product_membership import ProductMembership, plain


CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contracts" / "product_forms.json"
ANNOTATION = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
SUBSTANCE = re.compile(r"\(((?:[^()]|\([^()]*\))*)\)")
SUFFIX = re.compile(r"_\(([^()]*)\)")
NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
RAW_FIELDS = {"ingredient_code": "gnlNmCd", "injcPthNm": "injcPthNm", "name": "itmNm", "unit": "unit"}


def normalized_text(value):
    return normalize("NFKC", value).casefold().strip()


def unit_pattern(units):
    return "|".join(re.escape(unit) for unit in sorted(units, key=len, reverse=True))


def unit_lookup(table):
    return {normalized_text(alias): (unit, Decimal(factor))
            for unit, aliases in table.items() for alias, factor in aliases.items()}


def _load_contract():
    table = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    grammar = table["ingredient_code_grammar"]
    table["code_patterns"] = [(key, re.compile(pattern)) for key, pattern in grammar.items() if key != "fallback"]
    for rule in table["route_review_rules"]:
        rule["form_patterns"] = {form: re.compile(pattern) for form, pattern in rule["form_patterns"].items()}
    amounts = unit_lookup(table["strength_units"])
    denominators = unit_lookup(table["denominator_units"])
    numerator = rf"(?P<amount>{NUMBER})\s*(?P<unit>{unit_pattern(amounts)})"
    denominator = rf"(?P<per_amount>{NUMBER})?\s*(?P<per_unit>{unit_pattern(denominators)})"
    quantity = rf"{numerator}(?:\s*/\s*{denominator})?"
    table["label_quantity"] = re.compile(rf"(?<![\d.,/]){quantity}$")
    policy = table["strength_policy"]
    volume_unit = policy["volume_unit"]
    volume_units = unit_pattern(alias for alias, (unit, _) in denominators.items() if unit == volume_unit)
    volume_containers = unit_pattern(table["package_units_by_content"][volume_unit])
    table["package_volume"] = re.compile(rf"(?<![\d.,/])(?P<amount>{NUMBER})\s*(?P<unit>{volume_units})"
                                         rf"(?:\s*/\s*(?P<container>{volume_containers}))?$")
    table["spec_quantity"] = re.compile(NUMBER)
    table["amount_lookup"], table["denominator_lookup"] = amounts, denominators
    return table


PRODUCT_FORMS = _load_contract()


def _bare_label(name):
    label = re.split(r"_\s*\(|-{2,}>", normalized_text(name), maxsplit=1)[0]
    while (plain := ANNOTATION.sub("", label)) != label:
        label = plain
    return label.strip()


def _clinical_route(label, billing, form, unit, table):
    rejected = set()
    remaining = label
    for entry in sorted(table["route_tokens"], key=lambda entry: len(entry["token"]), reverse=True):
        token = entry["token"]
        if token not in remaining:
            continue
        if entry.get("form", form) != form or form in entry.get("exclude_forms", ()):
            continue
        billings = entry.get("billing_routes", (entry.get("billing_route"),))
        if billing in billings:
            return entry["route"]
        rejected.add(entry["route"])
        remaining = remaining.replace(token, " ")
    for rule in table["route_review_rules"]:
        if billing != rule["billing_route"]:
            continue
        pattern = rule["form_patterns"].get(form)
        if rejected.intersection(rule["rejected_routes"]) or (pattern and pattern.search(label)):
            return "unknown"
    fallback = table["forms"].get(form, {})
    by_unit = fallback.get("routes_by_unit", {}).get(billing, {})
    return by_unit.get(normalized_text(unit)) or fallback.get("routes", {}).get(billing, "unknown")


def _quantity(value, alias, conversions):
    unit, factor = conversions[alias]
    number = Decimal((value or "1").replace(",", "")) * factor
    return unit, format(number.normalize(), "f")


def _package_size(raw, label, table):
    content, _, container = normalized_text(raw["unit"]).partition("/")
    volume_unit = table["strength_policy"]["volume_unit"]
    unit = table["denominator_lookup"].get(content, ("", 1))[0]
    containers = table["package_units_by_content"]
    supported_spec = container in containers.get(unit, ()) or (unit == volume_unit and not container)
    spec = normalized_text(raw.get("nomNm", ""))
    if supported_spec and table["spec_quantity"].fullmatch(spec):
        _, amount = _quantity(spec, content, table["denominator_lookup"])
        if amount != "0":
            return f"{amount} {unit}" + (f"/{container}" if container else "")
    name = normalized_text(raw["name"])
    label_text = re.split(r"_\s*\(|-{2,}>", name, maxsplit=1)[0]
    for value in [*SUFFIX.findall(name), *SUBSTANCE.findall(label_text), label]:
        match = table["package_volume"].fullmatch(value.strip())
        if match is None and value == label and table["label_quantity"].search(label) is None:
            match = table["package_volume"].search(label)
        if match is not None:
            _, amount = _quantity(match["amount"], match["unit"], table["denominator_lookup"])
            if amount != "0":
                package_container = match["container"] or next(
                    (value for value in (container, content) if value in containers[volume_unit]), ""
                )
                return f"{amount} {volume_unit}" + (f"/{package_container}" if package_container else "")
    return None


def _strength(match, moiety, source, basis, table):
    amount_unit, amount = _quantity(match["amount"], match["unit"], table["amount_lookup"])
    if amount == "0":
        return None
    strength = {"moiety": moiety, "amount": amount, "unit": amount_unit,
                "basis": basis, "certainty": "parsed", "source": source}
    if match["per_unit"] is not None:
        per_unit, per_amount = _quantity(match["per_amount"], match["per_unit"], table["denominator_lookup"])
        if per_amount == "0":
            return None
        strength["per"] = f"{per_amount} {per_unit}"
    return strength


def _component_strengths(text, moieties, aliases, table):
    policy = table["strength_policy"]
    components = re.split(r"\s*[+;]\s*", text)
    if len(components) != len(moieties):
        return []
    strengths = {}
    for component in components:
        component, _, qualifier = component.partition(":")
        qualifiers = policy["basis_qualifiers"]
        if qualifier and qualifier.strip() not in qualifiers:
            return []
        match = table["label_quantity"].search(component.rstrip())
        if match is None:
            return []
        label = component[:match.start()].strip().rstrip(",").strip()
        moiety = aliases.get(plain(label), label) if label else moieties[0]
        if moiety not in moieties or moiety in strengths:
            return []
        strength = _strength(match, moiety, policy["sources"]["suffix"], qualifiers.get(qualifier.strip(), "unknown"), table)
        if strength is None:
            return []
        if label:
            strength["substance"] = label
        strengths[moiety] = strength
    return [strengths[moiety] for moiety in moieties]


def _reviewed_equivalent(code, suffix, policy):
    reviewed = policy["reviewed_equivalents"].get(code)
    if not reviewed or suffix["amount"] != reviewed["salt_amount"]:
        return None
    if any(suffix.get(key) != reviewed[key] for key in ("moiety", "substance", "unit", "per")):
        return None
    return {key: reviewed[key] for key in ("moiety", "amount", "unit", "per", "source")} | {
        "basis": "base", "role": "moiety_amount", "certainty": "reviewed",
    }


def _single_strengths(code, name, label, suffix, package, table):
    policy = table["strength_policy"]
    if not suffix:
        return [label] if label else "unknown", [], None
    name_prefix = re.split(r"_\s*\(|-{2,}>", name, maxsplit=1)[0]
    annotations = [value.strip() for value in SUBSTANCE.findall(name_prefix)]
    markers = (*policy["salt_markers"], *policy["preparation_markers"])
    substance = suffix.get("substance") or next((value for value in annotations
                                                  if any(marker in value for marker in markers)), "")
    is_preparation = any(marker in substance for marker in policy["preparation_markers"])
    is_salt = suffix["basis"] == "salt" or any(marker in substance for marker in policy["salt_markers"])
    if substance:
        suffix["substance"] = substance
    suffix["role"] = "suffix_amount"
    if suffix["basis"] != "base" and (is_salt or is_preparation):
        suffix.update(role="substance_amount", basis="salt" if is_salt and not is_preparation else "unknown")
    reviewed = _reviewed_equivalent(code, suffix, policy)
    if reviewed:
        return [reviewed], [suffix], None
    if label is None:
        if suffix["role"] == "substance_amount":
            return "unknown", [suffix], "moiety_amount_unresolved"
        return [suffix], [], None

    concentration_units = policy["concentration_units"]
    label_per_unit = label.get("per", "").partition(" ")[2]
    suffix_per_unit = suffix.get("per", "").partition(" ")[2]
    if (label_per_unit == policy["volume_unit"] and suffix_per_unit not in concentration_units
            and any(marker in name_prefix for marker in policy["reconstitution_markers"])):
        label["role"] = "reconstituted_concentration"
        suffix["role"] = "total_active_amount"
        if suffix["basis"] == "salt" or is_preparation or suffix["unit"] != label["unit"]:
            return "unknown", [label, suffix], "amount_basis_unresolved"
        return [label, suffix], [], None

    ratio = _amount_ratio(label, suffix, package, policy)
    if ratio == 1 and suffix["role"] == "suffix_amount":
        return [label if label.get("per") else suffix], [], None
    if ratio is not None and is_salt and not is_preparation and suffix["basis"] != "base":
        labelled_salt = policy["labelled_salts"].get(substance)
        if ratio <= Decimal(policy["salt_ratio_limit"]):
            if labelled_salt:
                label.update(basis="salt", substance=labelled_salt)
            if not label.get("per") and suffix.get("per", "").startswith("1 "):
                label["per"] = suffix["per"]
            return [label], [suffix], None
        return "unknown", [label, suffix], "implausible_salt_ratio"
    if ratio is not None and is_preparation:
        return [label], [suffix], None
    if not substance:
        annotation = next((value for value in annotations
                           if value and not table["package_volume"].fullmatch(value) and ":" not in value), "")
        if annotation:
            suffix.update(substance=annotation, role="substance_amount")
    return "unknown", [label, suffix], "amount_basis_unresolved"


def _amount_ratio(label, suffix, package, policy):
    if label["unit"] != suffix["unit"]:
        return None
    label_amount = Decimal(label["amount"])
    suffix_amount = Decimal(suffix["amount"])
    label_per, _, label_unit = label.get("per", "").partition(" ")
    suffix_per, _, suffix_unit = suffix.get("per", "").partition(" ")
    if label_unit == suffix_unit:
        label_amount /= Decimal(label_per or "1")
        suffix_amount /= Decimal(suffix_per or "1")
    elif not label_per and suffix_unit not in policy["concentration_units"] and suffix_per == "1":
        pass
    elif label_unit == policy["volume_unit"] and not suffix_per and package:
        volume, _, package_unit = package.partition(" ")
        if package_unit.partition("/")[0] != label_unit:
            return None
        label_amount *= Decimal(volume) / Decimal(label_per)
    else:
        return None
    return max(label_amount, suffix_amount) / min(label_amount, suffix_amount)


def _product_strengths(raw, code, label, form, clinical, moieties, aliases, package, table):
    policy = table["strength_policy"]
    if not moieties or clinical in policy["excluded_routes"] or any(
        member in policy["vehicle_moieties"] or member.endswith(tuple(policy["excluded_moiety_suffixes"]))
        for member in moieties
    ):
        return "unknown", [], None
    name = normalized_text(raw["name"])
    suffixes = SUFFIX.findall(name)
    suffix = []
    if len(suffixes) == 1 and form not in table["ambiguous_bulk_strength_forms"]:
        suffix = _component_strengths(suffixes[0], moieties, aliases, table)
    if len(moieties) > 1:
        if any(item["basis"] == "salt" for item in suffix):
            return "unknown", suffix, "moiety_amount_unresolved"
        return suffix or "unknown", [], None

    match = table["label_quantity"].search(label)
    labelled = None
    if match and (suffix or form in table["label_strength_forms"]):
        labelled = _strength(match, moieties[0], policy["sources"]["label"], "unknown", table)
        if labelled:
            role = "concentration" if labelled.get("per", "").partition(" ")[2] in policy["concentration_units"] else "labelled_amount"
            labelled["role"] = role
    return _single_strengths(code, name, labelled, suffix[0] if suffix else None, package, table)


def normalize_product_identity(row, *, catalogue_codes, moieties=(), moiety_aliases=None):
    table = PRODUCT_FORMS
    raw = {key: row.get(field, "") for key, field in RAW_FIELDS.items()}
    raw.update({key: row[key] for key in ("chgBfMdsCd", "chgAfMdsCd", "meftDivNo", "nomNm") if key in row})
    insurance_code = row["mdsCd"].strip().upper()
    ingredient_code = raw["ingredient_code"].strip()
    code_format = next((key for key, pattern in table["code_patterns"] if pattern.fullmatch(ingredient_code)),
                       table["ingredient_code_grammar"]["fallback"])
    form_code = ingredient_code[-2:] if code_format == "standard9" else None
    form = form_code if form_code in table["forms"] else "unknown"
    billing = raw["injcPthNm"].strip()
    billing_rules = table["billing_routes"]
    billing = billing if billing in billing_rules["values"] else billing_rules["fallback"]
    label = _bare_label(raw["name"])
    clinical = _clinical_route(label, billing, form, raw["unit"], table)
    moieties = sorted(set(moieties))
    package = _package_size(raw, label, table)
    strengths, evidence, review = _product_strengths(
        raw, insurance_code, label, form, clinical, moieties, moiety_aliases or {}, package, table
    )
    if package and strengths != "unknown":
        for strength in strengths:
            strength["package"] = package
    successor = (raw.get("chgAfMdsCd") or "").strip().upper() or None
    identity = {
        "record": "product_identity", "insurance_code": insurance_code, "raw": raw, "code_format": code_format,
        "billing_route": billing, "clinical_route": clinical, "form": form, "strengths": strengths,
        "moieties": moieties, "code_successor": successor,
    }
    if package:
        identity["package"] = package
    if evidence:
        identity["strength_evidence"] = evidence
    if review:
        identity["strength_review"] = review
    if form_code and form == "unknown":
        identity["form_review"] = True
    if clinical == "unknown":
        identity["route_review"] = True
    if successor == insurance_code:
        identity.update(code_successor=None, successor_reason="self")
    elif successor is not None:
        identity.update(successor_reason="chgAfMdsCd", dangling=successor not in catalogue_codes)
    return identity


def catalogue_moiety_evidence(products, permits):
    membership = ProductMembership(products, permits)
    return membership.members, membership.exact


def product_identity_coverage(rows, moieties_by_code, *, moiety_aliases=None):
    catalogue_codes = {row["mdsCd"].strip().upper() for row in rows}
    statuses = defaultdict(Counter)
    for row in rows:
        code = row["mdsCd"].strip().upper()
        identity = normalize_product_identity(row, catalogue_codes=catalogue_codes,
                                              moieties=moieties_by_code.get(code, ()), moiety_aliases=moiety_aliases)
        counts = statuses[row["payTpNm"]]
        counts["rows"] += 1
        counts["unknown_moieties"] += not identity["moieties"]
        for dimension, field in (("route", "clinical_route"), ("form", "form"), ("strength", "strengths")):
            unknown = identity[field] == "unknown"
            counts[f"unknown_{dimension}"] += unknown
            counts[f"known_{dimension}"] += not unknown
            counts[f"review_{dimension}"] += bool(identity.get(f"{dimension}_review"))
    return {status: dict(counts) for status, counts in sorted(statuses.items())}
