from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
import re
from unicodedata import normalize

from drug_criteria.search.product_membership import ProductMembership, plain


CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contracts" / "product_forms.json"
REVIEWED_PATH = CONTRACT_PATH.with_name("product_identity_reviewed.json")
ANNOTATION = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
SUBSTANCE = re.compile(r"\(((?:[^()]|\([^()]*\))*)\)")
SUFFIX = re.compile(r"_\(([^()]*)\)")
LABEL_SPLIT = re.compile(r"_\s*\(|-{2,}>")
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
    reviewed = json.loads(REVIEWED_PATH.read_text(encoding="utf-8"))
    table["reviewed_routes"] = {entry["label"]: entry for entry in reviewed["routes"]}
    table["reviewed_denominators"] = reviewed["denominators"]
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
    table["spec_quantity"] = re.compile(rf"(?P<amount>{NUMBER})(?:\s*\(\s*(?P<count>[1-9][0-9]*)\s*\))?")
    table["reviewed_equivalents"] = {
        code: entry for entry in reviewed["equivalents"] for code in entry["codes"]
    }
    table["amount_lookup"], table["denominator_lookup"] = amounts, denominators
    return table


PRODUCT_FORMS = _load_contract()


def _bare_label(name):
    label = LABEL_SPLIT.split(normalized_text(name), maxsplit=1)[0]
    while (plain := ANNOTATION.sub("", label)) != label:
        label = plain
    return label.strip()


def _clinical_route(label, billing, form, unit, table):
    rejected = set()
    remaining = label
    tokens = table["route_tokens"]
    if reviewed := table["reviewed_routes"].get(label):
        tokens = [*tokens, dict(reviewed, token=label)]
    for entry in sorted(tokens, key=lambda entry: len(entry["token"]), reverse=True):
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


def _matches_active_mass(amount, unit, label, name, table):
    mass_unit, mass_amount = _quantity(amount, unit, table["amount_lookup"])
    policy = table["strength_policy"]
    concentration_units = policy["concentration_units"]
    name_prefix = LABEL_SPLIT.split(name, maxsplit=1)[0]
    substances = {value.strip() for value in SUBSTANCE.findall(name_prefix)}
    labelled = table["label_quantity"].search(label)
    reconstituted = (labelled and labelled["per_unit"]
                     and table["denominator_lookup"][labelled["per_unit"]][0] == policy["volume_unit"]
                     and any(marker in label for marker in policy["reconstitution_markers"]))
    for value in (label, *SUFFIX.findall(name)):
        value = value.strip()
        if match := table["label_quantity"].search(value):
            per_unit = match["per_unit"]
            if per_unit and table["denominator_lookup"][per_unit][0] in concentration_units:
                continue
            if value == label:
                explicit_amount = substances and match["unit"] != unit
            else:
                substance = value[:match.start()].strip().rstrip(",").rstrip()
                explicit_amount = substance in substances or (reconstituted and per_unit)
            if (explicit_amount and _quantity(match["amount"], match["unit"], table["amount_lookup"])
                    == (mass_unit, mass_amount)):
                return True
    return False


def _package_size(raw, label, billing, form, table):
    content, _, container = map(str.strip, normalized_text(raw["unit"]).partition("/"))
    volume_unit = table["strength_policy"]["volume_unit"]
    unit = table["denominator_lookup"].get(content, ("", 1))[0]
    containers = table["package_units_by_content"]
    mass = table["package_mass_policy"]
    billing_mass = unit == mass["unit"] and (
        table["denominator_lookup"][content][1] != 1
        or billing in mass["excluded_billings"] or form in mass["excluded_forms"]
    )
    spec = table["spec_quantity"].fullmatch(normalized_text(raw.get("nomNm", "")))
    name = normalized_text(raw["name"])
    in_container = container in containers.get(unit, ()) and not billing_mass
    if spec and (in_container or unit == volume_unit and not container):
        _, amount = _quantity(spec["amount"], content, table["denominator_lookup"])
        active_mass = unit == mass["unit"] and _matches_active_mass(amount, unit, label, name, table)
        if amount != "0" and (in_container or Decimal(spec["amount"].replace(",", "")) != 1) and not active_mass:
            count = spec["count"] or "1"
            fill = f"{amount} {unit}" + (f"/{container}" if container else "")
            return fill + (f" × {count}" if count != "1" else "")
    label_text = LABEL_SPLIT.split(name, maxsplit=1)[0]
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
        explicit_substance = label.endswith("로서")
        if explicit_substance:
            label = re.sub(r"(?:으로서|로서)$", "", label).rstrip()
        moiety = aliases.get(plain(label), label) if label else moieties[0]
        if moiety not in moieties or moiety in strengths:
            return []
        basis = qualifiers.get(qualifier.strip(), "unknown")
        if explicit_substance and not qualifier and any(marker in label for marker in policy["salt_markers"]):
            basis = "salt"
        strength = _strength(match, moiety, policy["sources"]["suffix"], basis, table)
        if strength is None:
            return []
        if label:
            strength["substance"] = label
        strengths[moiety] = strength
    return [strengths[moiety] for moiety in moieties]


def _reviewed_equivalent(code, suffix, table):
    reviewed = table["reviewed_equivalents"].get(code)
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
    name_prefix = LABEL_SPLIT.split(name, maxsplit=1)[0]
    annotations = [value.strip() for value in SUBSTANCE.findall(name_prefix)]
    markers = (*policy["salt_markers"], *policy["preparation_markers"])
    substance = suffix.get("substance") or next((value for value in annotations
                                                  if any(marker in value for marker in markers)), "")
    is_preparation = any(marker in substance for marker in policy["preparation_markers"])
    is_salt = suffix["basis"] == "salt" or any(marker in substance for marker in policy["salt_markers"])
    suffix["role"] = "suffix_amount"
    reviewed = _reviewed_equivalent(code, dict(suffix, substance=substance), table)
    if reviewed:
        suffix.update(substance=substance, role="substance_amount", basis="salt")
        return [reviewed], [suffix], None
    if is_preparation:
        suffix.update(substance=substance, role="substance_amount", basis="unknown")
    elif suffix["basis"] == "salt" or (label is None and is_salt and suffix["basis"] != "base"):
        if substance:
            suffix["substance"] = substance
        suffix["role"] = "substance_amount"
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
        if is_salt or is_preparation or suffix["unit"] != label["unit"]:
            return "unknown", [label, suffix], "amount_basis_unresolved"
        return [label, suffix], [], None

    ratio = _amount_ratio(label, suffix, package, policy)
    if ratio == 1 and not is_salt and not is_preparation:
        return [label if label.get("per") else suffix], [], None
    if ratio is not None and is_salt and not is_preparation and suffix["basis"] != "base":
        limit = Fraction(policy["salt_ratio_limit"])
        if max(ratio, 1 / ratio) > limit:
            return "unknown", [label, suffix], "implausible_salt_ratio"
        if ratio >= 1:
            if not label.get("per") and suffix.get("per", "").startswith("1 "):
                label["per"] = suffix["per"]
            return [label], [suffix], None
    if ratio is not None and is_preparation:
        return [label], [suffix], None
    if not substance:
        annotation = next((value for value in annotations
                           if value and not table["package_volume"].fullmatch(value) and ":" not in value), "")
        if annotation:
            suffix.update(substance=annotation, role="substance_amount")
    return "unknown", [label, suffix], "amount_basis_unresolved"


def _amount_ratio(label, suffix, package, policy):
    units = {label["unit"], suffix["unit"]}
    if len(units) > 1 and units != set(policy["equivalent_units_by_moiety"].get(label["moiety"], ())):
        return None
    label_amount = Fraction(label["amount"])
    suffix_amount = Fraction(suffix["amount"])
    label_per, _, label_unit = label.get("per", "").partition(" ")
    suffix_per, _, suffix_unit = suffix.get("per", "").partition(" ")
    if label_unit == suffix_unit:
        label_amount /= Fraction(label_per or "1")
        suffix_amount /= Fraction(suffix_per or "1")
    elif not label_per and label_amount == suffix_amount:
        if suffix_unit in policy["concentration_units"] and package:
            package_amount, _, package_unit = package.split(" × ", 1)[0].partition(" ")
            if suffix_unit != package_unit.partition("/")[0] or Fraction(suffix_per) != Fraction(package_amount):
                return None
    elif not label_per and suffix_unit not in policy["concentration_units"] and suffix_per == "1":
        pass
    elif label_unit == policy["volume_unit"] and not suffix_per and package:
        volume, _, package_unit = package.split(" × ", 1)[0].partition(" ")
        if package_unit.partition("/")[0] != label_unit:
            return None
        label_amount *= Fraction(volume) / Fraction(label_per)
    else:
        return None
    return suffix_amount / label_amount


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
            reviewed = table["reviewed_denominators"].get(code)
            if reviewed and label == reviewed["label"] and "per" not in labelled and all(
                labelled[key] == reviewed[key] for key in ("moiety", "amount", "unit")
            ):
                labelled.update(per=reviewed["per"], source=reviewed["source"], certainty="reviewed")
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
    package = _package_size(raw, label, billing, form, table)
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


def apply_permit_link(identity, outcome):
    if identity["insurance_code"] != outcome["insurance_code"]:
        raise ValueError("Permit evidence belongs to a different product code")
    updates = outcome["identity_updates"]
    result = identity | updates
    if "clinical_route" in updates:
        result.pop("route_review", None)
    if "strengths" in updates:
        result.pop("strength_review", None)
    if "package" in updates and not updates["package"]:
        result.pop("package")
    if result["strengths"] != "unknown" and {"package", "strengths"}.intersection(updates):
        result["strengths"] = [
            {key: value for key, value in strength.items() if key != "package"}
            | ({"package": result["package"]} if result.get("package") else {})
            for strength in result["strengths"]
        ]
    return result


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
