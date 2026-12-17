from collections import defaultdict

from drug_criteria.contracts.ingredient_keys import CATIONS, base_key, korean_core
from drug_criteria.contracts.moiety_synonyms import MOIETY_SYNONYMS, SUBSTANCE_SYNONYMS
from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.search.permit_links import compile_rules, edi_codes, link_product, substance_form_key
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, apply_permit_link, normalize_product_identity,
)
from drug_criteria.search.product_membership import ProductMembership, permit_composition, plain


def _named_substances(permits, mismatched, known, aliases, rules):
    translations, stems = defaultdict(set), defaultdict(set)
    by_permit = {}
    keys = {plain(name).casefold(): substance_form_key(SUBSTANCE_SYNONYMS.get(name, name), rules)
            for name in known | MOIETY_SYNONYMS.keys()}
    for seq, permit in permits.items():
        if seq in mismatched:
            continue
        korean = ingredient_parts(permit["main_item_ingr"])
        english = permit_composition(permit)
        if len(korean) != 1 or len(english) != 1:
            continue
        name = korean[0]
        english_name = substance_form_key(next(iter(english)), rules)
        substance = SUBSTANCE_SYNONYMS.get(english_name, english_name)
        keys[plain(english_name)] = substance
        exact_names = {plain(name).casefold(), plain(substance_form_key(name, rules))}
        by_permit[seq] = dict.fromkeys(exact_names, substance)
        for key in exact_names:
            translations[key].add(substance)
        korean_stem = korean_core(name)
        leading, _, remainder = english_name.partition(" ")
        english_stem = base_key(remainder if leading in CATIONS and remainder else english_name)
        if korean_stem and english_stem and korean_stem in aliases:
            stems[korean_stem].add(SUBSTANCE_SYNONYMS.get(english_stem, english_stem))
    keys.update((key, next(iter(values))) for key, values in stems.items()
                if key not in translations and len(values) == 1)
    keys.update((key, next(iter(values))) for key, values in translations.items() if len(values) == 1)
    return keys, by_permit


def _component_aliases(permit, moieties, aliases):
    ingredients = ingredient_parts(permit["main_item_ingr"])
    resolved = {}
    for name in ingredients:
        moiety = moieties[0] if len(moieties) == len(ingredients) == 1 else aliases.get(plain(name))
        if moiety in moieties:
            resolved[plain(name).casefold()] = moiety
    return resolved


def _by_ingredient_code(products, membership):
    by_code = defaultdict(set)
    labelled = {}
    for row in products:
        code = row["ingredient_code"]
        labels = membership.label(row["name"])
        if labels:
            labelled[row["insurance_code"]] = next(iter(labels))
            if code:
                by_code[code].update(labels)
    return labelled, {code: next(iter(found)) for code, found in by_code.items() if len(found) == 1}


class ProductCrosswalk:
    def __init__(self, products, permits, observations, rules):
        self.products, self.permits, self.inputs = products, permits, observations
        products = list(self.products.values())
        membership = ProductMembership(products, list(self.permits.values()))
        labelled, by_code = _by_ingredient_code(products, membership)
        self.moieties = {
            row["insurance_code"]: sorted(labelled.get(row["insurance_code"]) or by_code.get(row["ingredient_code"], ()))
            for row in products
        }
        self.aliases = {**membership.core, **membership.exact}
        self.rules = compile_rules(rules, PRODUCT_FORMS["denominator_units"])
        self.link_aliases = {key.casefold(): value for key, value in self.aliases.items()}
        self.link_aliases.update((plain(moiety).casefold(), moiety) for moiety in membership.known)
        self.link_aliases.update((plain(name).casefold(), member) for name, member in MOIETY_SYNONYMS.items())
        self.substance_keys, local_substance_keys = _named_substances(
            self.permits, membership.mismatched, membership.known, self.link_aliases, self.rules,
        )
        self.by_edi = defaultdict(list)
        for seq, permit in self.permits.items():
            codes = sorted(set(edi_codes(permit["edi_code"])) & self.products.keys())
            if not codes:
                continue
            moieties = (sorted(membership.moiety.identity(permit_composition(permit)) or ())
                        if seq not in membership.mismatched else [])
            evidence = permit | {"moieties": moieties,
                                 "component_aliases": _component_aliases(permit, moieties, self.aliases),
                                 "substance_keys": local_substance_keys.get(seq, {})}
            for code in codes:
                self.by_edi[code].append(evidence)

    def product(self, code):
        row = self.products[code]["source_fields"]
        identity = normalize_product_identity(
            row, catalogue_codes=self.products.keys(), moieties=self.moieties[code], moiety_aliases=self.aliases,
        )
        outcome = link_product(row, identity, self.by_edi.get(code, ()), self.inputs["catalogue_on"],
                               self.link_aliases, self.rules, substance_keys=self.substance_keys)
        return apply_permit_link(identity, outcome), outcome
