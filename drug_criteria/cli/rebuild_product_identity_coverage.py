import argparse
from hashlib import sha256
import json
from pathlib import Path
from subprocess import PIPE, Popen, run
import tarfile

from drug_criteria.infra.common import atomic_json
from drug_criteria.search.product_identity_normalize import (
    PRODUCT_FORMS, catalogue_moiety_evidence, product_identity_coverage,
)
from drug_criteria.storage.hira_products import product_snapshot_path, read_products


PERMIT_FIELDS = ("item_seq", "item_name", "main_item_ingr", "main_item_ingr_eng", "edi_code", "entp_name")
PERMIT_PATH = Path("mfds/items")
PLAN_ROW_COUNT = 94_437


def _permit_documents(data, revision):
    if revision:
        command = ["git", "-C", str(data), "archive", "--format=tar", revision, "--", str(PERMIT_PATH)]
        with Popen(command, stdout=PIPE) as archive_process:
            with tarfile.open(fileobj=archive_process.stdout, mode="r|") as archive:
                for entry in archive:
                    path = Path(entry.name)
                    if entry.isfile() and path.parent == PERMIT_PATH and path.suffix == ".json":
                        yield json.load(archive.extractfile(entry))
            if archive_process.wait():
                raise ValueError(f"Could not read MFDS permit records from {revision}")
        return
    tracked = run(
        ["git", "-C", str(data), "ls-files", "--cached", "-z", "--", f":(glob){PERMIT_PATH}/*.json"],
        capture_output=True, check=True,
    )
    paths = sorted(Path(path.decode("utf-8")) for path in set(tracked.stdout.split(b"\0")) if path)
    for path in paths:
        yield json.loads((data / path).read_bytes())


def permit_evidence(data, *, revision=None):
    permits = []
    digest = sha256()
    for document in _permit_documents(data, revision):
        fields = {field: document.get(field, "") for field in PERMIT_FIELDS}
        digest.update(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        permits.append(fields)
    if not permits:
        raise ValueError(f"No tracked MFDS permit records found in {data / PERMIT_PATH}")
    return permits, digest.hexdigest()


def coverage_receipt(data, manifest, products, permits, permit_digest):
    moieties, aliases = catalogue_moiety_evidence(products, permits)
    counts = product_identity_coverage([row["source_fields"] for row in products], moieties, moiety_aliases=aliases)
    return {
        "version": 2,
        "form_table_version": PRODUCT_FORMS["version"],
        "catalogue_file": (Path("data") / product_snapshot_path(data, manifest).relative_to(data)).as_posix(),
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
    }


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.rebuild_product_identity_coverage")
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path, default=Path("eval/product_identity_coverage.json"))
    args = parser.parse_args()

    manifest = json.loads((args.data / "hira_products.manifest.json").read_bytes())
    products = read_products(args.data, required=True)
    atomic_json(args.output, coverage_receipt(args.data, manifest, products, *permit_evidence(args.data)))


if __name__ == "__main__":
    main()
