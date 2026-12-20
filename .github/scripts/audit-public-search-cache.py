import argparse
import json
from hashlib import sha256
from pathlib import Path

from drug_criteria.search.permit_crosswalk import replay_product_permits
from drug_criteria.site.semantic.publication import audit_vector_cache
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.source_authorization import AUDIT_NAME, encoded
from drug_criteria.verify.source_release import verified_release


def vector_authority(manifest):
    fields = ("version", "build_id", "policy_sha256", "criteria_sha256", "receipts", "field_bindings")
    return sha256(encoded({key: manifest[key] for key in fields})).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--audit-dir", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    verified_release(args.site, args.audit_dir, data_root=args.data_dir, permit_replay=replay_product_permits)
    manifest = json.loads((args.audit_dir / AUDIT_NAME).read_bytes())
    authority = vector_authority(manifest)
    counts = audit_vector_cache(args.cache, authority, manifest["criteria_sha256"])
    print(f"게시용 의미 검색 캐시 검증 통과 · 청크 {counts['criterion-passage-v1']:,}개 · 용어 {counts['lookup-query-v1']:,}개")


if __name__ == "__main__":
    main()
