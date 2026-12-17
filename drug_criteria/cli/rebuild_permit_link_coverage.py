import argparse
from collections import Counter, defaultdict
from pathlib import Path
import json

from drug_criteria.infra.common import atomic_json, require_mfds_service_key
from drug_criteria.search.permit_crosswalk import ProductCrosswalk
from drug_criteria.sources.mfds.client import collect_permit_link_details
from drug_criteria.storage.hira_products import read_products
from drug_criteria.storage.product_identity import DETAIL_CACHE, read_permit_link_inputs


PLAN_COUNT = 94_437
COHORT = Path("eval/permit_link_basis_cohort.json")
STATUSES = ("exact", "conflict", "ambiguous", "unlinked")
CHECK_CODES = frozenset({
    "650500091", "650500090", "A04950021", "641606380", "666800560", "664001681", "649806421", "073100270",
})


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
        atomic_json(cache, collect_permit_link_details(require_mfds_service_key(), codes))
    cohort = json.loads(COHORT.read_bytes())
    crosswalk = ProductCrosswalk(*read_permit_link_inputs(args.data, detail_cache=cache))
    atomic_json(args.output, coverage_receipt(crosswalk, cohort))


if __name__ == "__main__":
    main()
