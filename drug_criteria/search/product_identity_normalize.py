from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import re
from unicodedata import normalize

from drug_criteria.search.product_membership import ProductMembership, plain


CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contracts" / "product_forms.json"
BILLING_ROUTES = frozenset({"내복", "주사", "외용", "기타"})
ANNOTATION = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
PACKAGE = re.compile(r"_\(([^()]*)\)")
NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
STRENGTH_BASIS = {"염 기준": "salt", "유리염기 기준": "base"}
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
    amounts = unit_lookup(table["strength_units"])
    denominators = unit_lookup(table["denominator_units"])
    numerator = rf"(?P<amount>{NUMBER})\s*(?P<unit>{unit_pattern(amounts)})"
    denominator = rf"(?P<per_amount>{NUMBER})?\s*(?P<per_unit>{unit_pattern(denominators)})"
    quantity = rf"{numerator}(?:\s*/\s*{denominator})?"
    table["label_quantity"] = re.compile(rf"(?<![\d.,/]){quantity}$")
    table["amount_lookup"], table["denominator_lookup"] = amounts, denominators
    return table


PRODUCT_FORMS = _load_contract()


def _bare_label(name):
    label = re.split(r"_\s*\(|-{2,}>", normalized_text(name), maxsplit=1)[0]
    while (plain := ANNOTATION.sub("", label)) != label:
        label = plain
    return label.strip()


def _clinical_route(label, billing, form, unit, table):
    injection_token = False
    for entry in table["route_tokens"]:
        token = entry["token"]
        if token in label:
            if billing == entry["billing_route"] and entry.get("form", form) == form:
                return entry["route"]
            injection_token |= entry["route"] == "injection"
            label = label.replace(token, " ")
    if billing == "외용" and injection_token:
        return "unknown"
    fallback = table["forms"].get(form, {})
    by_unit = fallback.get("routes_by_unit", {}).get(billing, {})
    return by_unit.get(normalized_text(unit)) or fallback.get("routes", {}).get(billing, "unknown")


def _quantity(value, alias, conversions):
    unit, factor = conversions[alias]
    number = Decimal((value or "1").replace(",", "")) * factor
    return unit, format(number.normalize(), "f")


def _strength(match, moiety, unit, source, basis, table):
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
        content, _, container = normalized_text(unit).partition("/")
        content_unit = table["denominator_lookup"].get(content, ("", 1))[0]
        if content_unit == per_unit and container in table["package_units_by_content"].get(per_unit, ()):
            strength["package"] = f"{per_amount} {per_unit}/{container}"
    return strength


def _component_strengths(text, moieties, aliases, unit, table):
    components = re.split(r"\s*[+;]\s*", text)
    if len(components) != len(moieties):
        return "unknown"
    strengths = {}
    for component in components:
        component, _, qualifier = component.partition(":")
        if qualifier and qualifier.strip() not in STRENGTH_BASIS:
            return "unknown"
        match = table["label_quantity"].search(component.rstrip())
        if match is None:
            return "unknown"
        label = component[:match.start()].strip()
        moiety = aliases.get(plain(label), label) if label or len(moieties) > 1 else moieties[0]
        if moiety not in moieties or moiety in strengths:
            return "unknown"
        strength = _strength(match, moiety, unit, "HIRA getDgamtList.itmNm suffix",
                             STRENGTH_BASIS.get(qualifier.strip(), "unknown"), table)
        if strength is None:
            return "unknown"
        strengths[moiety] = strength
    return [strengths[moiety] for moiety in moieties]


def _product_strengths(raw, label, form, clinical, moieties, aliases, table):
    if not moieties or clinical == "irrigation" or any(
        member in {"water", "water for injection", "sterile water for injection"} or member.endswith(" gel")
        for member in moieties
    ):
        return "unknown"
    name = normalized_text(raw["name"])
    suffix = PACKAGE.findall(name)
    if suffix:
        if len(suffix) != 1 or form in table["ambiguous_bulk_strength_forms"]:
            return "unknown"
        return _component_strengths(suffix[0], moieties, aliases, raw["unit"], table)
    if len(moieties) == 1 and form in table["label_strength_forms"]:
        match = table["label_quantity"].search(label)
        if match is not None:
            strength = _strength(match, moieties[0], raw["unit"], "HIRA getDgamtList.itmNm label", "unknown", table)
            if strength is not None:
                return [strength]
    return "unknown"


def normalize_product_identity(row, *, catalogue_codes, moieties=(), moiety_aliases=None):
    table = PRODUCT_FORMS
    raw = {key: row.get(field, "") for key, field in RAW_FIELDS.items()}
    raw.update({key: row[key] for key in ("chgBfMdsCd", "chgAfMdsCd", "meftDivNo") if key in row})
    insurance_code = row["mdsCd"].strip().upper()
    ingredient_code = raw["ingredient_code"].strip()
    code_format = next((key for key, pattern in table["code_patterns"] if pattern.fullmatch(ingredient_code)),
                       table["ingredient_code_grammar"]["fallback"])
    form = ingredient_code[-2:] if code_format == "standard9" else "unknown"
    billing = raw["injcPthNm"].strip()
    billing = billing if billing in BILLING_ROUTES else "기타"
    label = _bare_label(raw["name"])
    clinical = _clinical_route(label, billing, form, raw["unit"], table)
    moieties = sorted(set(moieties))
    strengths = _product_strengths(raw, label, form, clinical, moieties, moiety_aliases or {}, table)
    successor = (raw.get("chgAfMdsCd") or "").strip().upper() or None
    identity = {
        "record": "product_identity", "insurance_code": insurance_code, "raw": raw, "code_format": code_format,
        "billing_route": billing, "clinical_route": clinical, "form": form, "strengths": strengths,
        "moieties": moieties, "code_successor": successor,
    }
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
        counts["unknown_route"] += identity["clinical_route"] == "unknown"
        counts["unknown_form"] += identity["form"] == "unknown"
        counts["unknown_strength"] += identity["strengths"] == "unknown"
        counts["unknown_moieties"] += not identity["moieties"]
    return {status: dict(counts) for status, counts in sorted(statuses.items())}
