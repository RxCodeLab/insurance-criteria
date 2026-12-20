import argparse
import json
from pathlib import Path

from drug_criteria.search.permit_route_audit import route_evidence_review
from drug_criteria.storage.product_identity import read_permit_link_inputs


def main():
    parser = argparse.ArgumentParser(description="Check permit route evidence against the tracked stores")
    parser.add_argument("--data", type=Path, default=Path("data"))
    args = parser.parse_args()
    products, permits, _, rules = read_permit_link_inputs(args.data)
    review = route_evidence_review(products, permits, rules)
    print(json.dumps(review, ensure_ascii=False, indent=2))
    return 1 if review["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
