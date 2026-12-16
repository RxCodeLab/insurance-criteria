import argparse
import json
from hashlib import sha256
from pathlib import Path

from drug_criteria.site.semantic.publication import audit_vector_cache
from drug_criteria.site.source_manifest import MANIFEST_PATH, encoded


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads((args.site / MANIFEST_PATH).read_bytes())
    authority = sha256(encoded({key: value for key, value in manifest.items()
                                if key not in {"derivatives", "input_receipt_groups", "stage4b_fields", "target_heading_receipts"}})).hexdigest()
    counts = audit_vector_cache(args.cache, authority, manifest["criteria_sha256"])
    print(f"게시용 의미 검색 캐시 검증 통과 · 청크 {counts['criterion-passage-v1']:,}개 · 용어 {counts['lookup-query-v1']:,}개")


if __name__ == "__main__":
    main()
