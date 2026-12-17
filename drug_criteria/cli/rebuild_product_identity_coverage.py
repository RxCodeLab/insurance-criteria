import argparse
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run

from drug_criteria.infra.common import atomic_json
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, catalogue_moiety_evidence, product_identity_coverage,
)
from drug_criteria.storage.hira_products import product_snapshot_path, read_products


PERMIT_FIELDS = ("item_seq", "item_name", "main_item_ingr", "main_item_ingr_eng", "edi_code", "entp_name")
PERMIT_PATH = Path("mfds/items")
PLAN_ROW_COUNT = 94_437


def permit_evidence(data):
    tracked = run(
        ["git", "-C", str(data), "ls-files", "--cached", "-z", "--", f":(glob){PERMIT_PATH}/*.json"],
        capture_output=True, check=True,
    )
    paths = sorted(Path(path.decode("utf-8")) for path in set(tracked.stdout.split(b"\0")) if path)
    permits = []
    digest = sha256()
    for path in paths:
        document = json.loads((data / path).read_bytes())
        fields = {field: document.get(field, "") for field in PERMIT_FIELDS}
        digest.update(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        permits.append(fields)
    if not permits:
        raise ValueError(f"No tracked MFDS permit records found in {data / PERMIT_PATH}")
    return permits, digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.rebuild_product_identity_coverage")
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path, default=Path("eval/product_identity_coverage.json"))
    args = parser.parse_args()

    manifest = json.loads((args.data / "hira_products.manifest.json").read_bytes())
    products = read_products(args.data, required=True)
    permits, permit_digest = permit_evidence(args.data)
    moieties, aliases = catalogue_moiety_evidence(products, permits)
    counts = product_identity_coverage([row["source_fields"] for row in products], moieties, moiety_aliases=aliases)
    atomic_json(args.output, {
        "version": 2,
        "form_table_version": PRODUCT_FORMS["version"],
        "catalogue_file": (Path("data") / product_snapshot_path(args.data, manifest).relative_to(args.data)).as_posix(),
        "catalogue_sha256": manifest["sha256"],
        "catalogue_row_count": len(products),
        "catalogue_fetched_on": manifest["fetched_on"],
        "plan_row_count": PLAN_ROW_COUNT,
        "row_count_difference": len(products) - PLAN_ROW_COUNT,
        "moiety_evidence": {
            "owner": "search.product_identity_normalize.catalogue_moiety_evidence",
            "source": (Path("data") / PERMIT_PATH).as_posix(),
            "permit_count": len(permits),
            "permit_fields_sha256": permit_digest,
        },
        "counts_by_payTpNm": counts,
    })


if __name__ == "__main__":
    main()
