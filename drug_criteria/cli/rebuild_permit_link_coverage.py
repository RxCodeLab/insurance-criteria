import argparse
from collections import Counter, defaultdict
from pathlib import Path
import json
import os

from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.infra.common import atomic_json
from drug_criteria.search.permit_links import compile_rules, edi_codes, link_product
from drug_criteria.search.product_identity import korean_ingredient_base
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, apply_permit_link, normalize_product_identity,
)
from drug_criteria.search.product_membership import ProductMembership, permit_composition, plain
from drug_criteria.sources.mfds.client import collect_permit_link_details
from drug_criteria.storage.hira_products import read_products
from drug_criteria.storage.product_identity import DETAIL_CACHE, read_permit_link_inputs


PLAN_COUNT = 94_437
COHORT = Path("eval/permit_link_basis_cohort.json")
STATUSES = ("exact", "conflict", "ambiguous", "unlinked")
CHECK_CODES = frozenset({
    "650500091", "650500090", "A04950021", "641606380", "666800560", "664001681", "649806421", "073100270",
})


def _component_aliases(permit, moieties, aliases):
    ingredients = ingredient_parts(permit["main_item_ingr"])
    resolved = {}
    for name in ingredients:
        moiety = moieties[0] if len(moieties) == len(ingredients) == 1 else aliases.get(plain(name))
        if moiety in moieties:
            resolved[plain(name).casefold()] = moiety
            if base := korean_ingredient_base(name):
                resolved.setdefault(plain(base).casefold(), moiety)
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
    def __init__(self, data, *, detail_cache=None):
        self.products, self.permits, self.inputs, rules = read_permit_link_inputs(data, detail_cache=detail_cache)
        products = list(self.products.values())
        membership = ProductMembership(products, list(self.permits.values()))
        labelled, by_code = _by_ingredient_code(products, membership)
        self.moieties = {
            row["insurance_code"]: sorted(labelled.get(row["insurance_code"]) or by_code.get(row["ingredient_code"], ()))
            for row in products
        }
        self.aliases = {**membership.core, **membership.exact}
        self.by_edi = defaultdict(list)
        for seq, permit in self.permits.items():
            codes = sorted(set(edi_codes(permit["edi_code"])) & self.products.keys())
            if not codes:
                continue
            moieties = (sorted(membership.moiety.identity(permit_composition(permit)) or ())
                        if seq not in membership.mismatched else [])
            evidence = permit | {"moieties": moieties,
                                 "component_aliases": _component_aliases(permit, moieties, self.aliases)}
            for code in codes:
                self.by_edi[code].append(evidence)
        self.rules = compile_rules(rules, PRODUCT_FORMS["denominator_units"])
        self.link_aliases = {key.casefold(): value for key, value in self.aliases.items()}

    def product(self, code):
        row = self.products[code]["source_fields"]
        identity = normalize_product_identity(
            row, catalogue_codes=self.products.keys(), moieties=self.moieties[code], moiety_aliases=self.aliases,
        )
        outcome = link_product(row, identity, self.by_edi.get(code, ()), self.inputs["catalogue_on"],
                               self.link_aliases, self.rules)
        return apply_permit_link(identity, outcome), outcome


def _service_key():
    for name in ("DATA_GO_KEY", "DATA_GO_KR_KEY"):
        if key := os.environ.get(name):
            return key
    path = Path.home() / ".config/drug-criteria/credentials.env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            field, _, value = line.removeprefix("export ").partition("=")
            if field.strip() in {"DATA_GO_KEY", "DATA_GO_KR_KEY"} and value.strip():
                return value.strip().strip("\"'")
    raise ValueError("Set DATA_GO_KEY or DATA_GO_KR_KEY to refresh the MFDS detail cache")


def coverage_receipt(crosswalk, cohort):
    applicable = crosswalk.inputs["catalogue_sha256"] == cohort["catalogue_sha256"]
    cohort_codes = set(cohort["insurance_codes"]) if applicable else set()
    if applicable and (len(cohort_codes) != 1_042 or not cohort_codes <= crosswalk.products.keys()):
        raise ValueError("P2a strength-basis cohort does not match the pinned catalogue")
    counts = Counter(dict.fromkeys(STATUSES, 0))
    reasons = defaultdict(Counter)
    by_coverage = defaultdict(Counter)
    basis = {key: Counter(dict.fromkeys(("total", "resolved", "unknown", "base", "salt"), 0))
             for key in ("급여", "other")} if applicable else {}
    unresolved = {}
    pinned = {}
    linked_rows = record_count = unbacked = intervals = 0
    for code, raw in crosswalk.products.items():
        identity, result = crosswalk.product(code)
        status, links, updates = result["status"], result["links"], result["identity_updates"]
        counts[status] += 1
        by_coverage[raw["coverage"]][status] += 1
        reasons[status].update(result["reasons"])
        linked_rows += bool(links)
        record_count += len(links)
        unbacked += sum(link["item_seq"] not in crosswalk.permits for link in links)
        intervals += sum(link["validity"] is not None for link in links)
        if code in cohort_codes:
            group = "급여" if raw["coverage"] == "급여" else "other"
            basis[group]["total"] += 1
            if updates.get("strengths"):
                basis[group]["resolved"] += 1
                basis[group].update({entry["basis"] for entry in updates["strengths"]})
            else:
                basis[group]["unknown"] += 1
                unresolved[code] = result["reasons"] or ["no_eligible_strength_basis"]
        if code in CHECK_CODES or ("package" in updates and code != "664001681"):
            pinned[code] = {"status": status, "reasons": result["reasons"],
                            "item_seqs": [link["item_seq"] for link in links],
                            "route": identity["clinical_route"], "package": identity.get("package"),
                            "strength_basis": [entry["basis"] for entry in updates.get("strengths", ())]}
    if applicable and (len(crosswalk.products) != PLAN_COUNT or basis["급여"]["total"] != 383):
        raise ValueError("P2b counts do not reconcile to the pinned plan")
    if unbacked or linked_rows != len(crosswalk.products) - counts["unlinked"]:
        raise ValueError("Permit link records do not reconcile to the catalogue")
    return {
        "version": 1,
        "inputs": crosswalk.inputs,
        "rows": len(crosswalk.products),
        "plan_rows": PLAN_COUNT,
        "rows_by_status": dict(counts),
        "rows_by_coverage_and_status": dict(sorted(by_coverage.items())),
        "rows_by_status_and_reason": dict(sorted(reasons.items())),
        "linked_rows": linked_rows,
        "link_records": record_count,
        "links_without_permit_record": unbacked,
        "dated_intervals": intervals,
        "p2a_basis_cohort": {
            "applicability": "pinned_catalogue" if applicable else "pinned_catalogue_moved",
            "counts": dict(basis), "unresolved_codes": unresolved,
        },
        "review_cases": pinned,
    }


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.rebuild_permit_link_coverage")
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path, default=Path("eval/permit_link_coverage.json"))
    parser.add_argument("--detail-cache", type=Path)
    parser.add_argument("--refresh-api", action="store_true")
    args = parser.parse_args()
    cache = args.detail_cache or args.data / DETAIL_CACHE
    if args.refresh_api:
        codes = {row["insurance_code"] for row in read_products(args.data, required=True)}
        atomic_json(cache, collect_permit_link_details(_service_key(), codes))
    cohort = json.loads(COHORT.read_bytes())
    atomic_json(args.output, coverage_receipt(ProductCrosswalk(args.data, detail_cache=cache), cohort))


if __name__ == "__main__":
    main()
