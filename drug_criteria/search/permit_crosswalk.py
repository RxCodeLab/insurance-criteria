from collections import defaultdict

from drug_criteria.contracts.moiety_synonyms import MOIETY_SYNONYMS, SUBSTANCE_SYNONYMS
from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.search.permit_links import (
    compile_rules, edi_codes, has_chemical_aside, link_product, substance_form_key, substance_stem,
)
from drug_criteria.search.permit_route_audit import route_evidence_review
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
        exact_names = {plain(name).casefold(), plain(substance_form_key(name, rules))}
        if has_chemical_aside(permit["main_item_ingr_eng"], rules):
            by_permit[seq] = dict.fromkeys(exact_names)
            continue
        korean_stem = plain(substance_stem(name, rules))
        english_stem = substance_stem(english_name, rules)
        keys[plain(english_name)] = substance
        if korean_stem and english_stem and english_stem != english_name:
            base = SUBSTANCE_SYNONYMS.get(english_stem, english_stem)
            if korean_stem not in exact_names or rules["substance_stems"]["spellings"].get(
                    english_name, {}).get("same_substance"):
                if korean_stem in aliases:
                    stems[korean_stem].add(base)
                by_permit[seq] = {korean_stem: base}
            else:
                by_permit[seq] = {korean_stem: None}
            exact_names.discard(korean_stem)
        local = dict.fromkeys(exact_names, substance)
        by_permit.setdefault(seq, {}).update(local)
        for key in exact_names:
            translations[key].add(substance)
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
        self.rules = compile_rules(rules, PRODUCT_FORMS["denominator_units"], PRODUCT_FORMS["strength_policy"]["salt_markers"])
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

    def exact_links(self):
        for code, permits in self.by_edi.items():
            if len(permits) == 1 and permits[0]["material"]:
                _, outcome = self.product(code)
                if outcome["status"] == "exact":
                    yield code, outcome["links"][0]


class PermitRouteEvidenceError(ValueError):
    def __init__(self, failures):
        self.failures = failures
        super().__init__("허가 경로 근거 검사 실패: " + "; ".join(" ".join(map(str, failure)) for failure in failures))


def audited_exact_links(inputs):
    products, permits, _, rules = inputs
    review = route_evidence_review(products, permits, rules)
    if review["failures"]:
        raise PermitRouteEvidenceError(review["failures"])
    return dict(ProductCrosswalk(*inputs).exact_links()), review["drift"]


def replay_product_permits(inputs, codes):
    crosswalk = ProductCrosswalk(*inputs)
    proofs = {}
    for code in codes:
        if code in crosswalk.products:
            _, outcome = crosswalk.product(code)
            if outcome["status"] == "exact":
                proofs[code] = outcome["links"][0]
    return proofs
