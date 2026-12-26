import json
import subprocess
from pathlib import Path

from drug_criteria.contracts.collection import HIRA_COLLECTION_RECEIPT, SOURCES
from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.infra.common import validate_credential_fields, validate_notice_dates
from drug_criteria.sources.law.benefit import benefit_publication_paths
from drug_criteria.sources.law.benefit_rules import rule_publication_paths
from drug_criteria.sources.law.drug import completed_meta_valid
from drug_criteria.verify.law import notice_list_errors


def verify_law(data: Path) -> None:
    metas = {}
    for path in (data / "raw").glob("*/meta.json"):
        meta = json.loads(path.read_bytes())
        version = meta["version"]
        sequence = version["행정규칙일련번호"]
        validate_notice_dates(version)
        if sequence in metas or not completed_meta_valid(path, version):
            raise ValueError()
        metas[sequence] = meta
    if notice_list_errors(metas, data):
        raise ValueError()


def verify_mfds(root: Path, checkpoint: dict) -> None:
    git = ["git", "-C", str(root)]
    subprocess.run([*git, "diff", "--quiet", "HEAD", "--", "data/mfds"], check=True)
    if subprocess.check_output([*git, "ls-files", "--others", "--", "data/mfds"]):
        raise ValueError()
    items = sorted((root / "data/mfds/items").glob("*.json"))
    if not items:
        raise ValueError()
    state = [name for name in checkpoint["STATE_PATHS"] if (root / name).exists()]
    cautions = checkpoint["CAUTIONS"]
    secrets = checkpoint["secret_forms"]()
    for name in {checkpoint["SYNC"], *state, *(str(item.relative_to(root)) for item in items)}:
        if not checkpoint["allowed"](name):
            raise ValueError()
        checkpoint["validate"](root, name, secrets)
    if (root / cautions).exists():
        checkpoint["validate"](root, cautions, secrets)


def verify_benefit(data: Path) -> None:
    versions = validate_credential_fields(json.loads((data / "versions_benefit.json").read_bytes()))
    related = validate_credential_fields(json.loads((data / "lineage_benefit.json").read_bytes()))
    if not isinstance(versions, list) or not isinstance(related, list):
        raise ValueError()
    for item in versions:
        validate_notice_dates(item)
    for _ in benefit_publication_paths(versions, data / "raw_benefit"):
        pass
    if (listing := data / "versions_benefit_rules.json").exists():
        for _ in rule_publication_paths(validate_credential_fields(json.loads(listing.read_bytes())), data / "raw_benefit_rules"):
            pass


def verify_fallbacks(root: Path, succeeded: set[str], checkpoint: dict) -> None:
    if not succeeded:
        raise ValueError("모든 출처의 수집에 실패해 게시할 수 없습니다.")
    data = root / "data"
    for source, verify, args in (
        ("law", verify_law, (data,)),
        ("mfds", verify_mfds, (root, checkpoint)),
        ("benefit", verify_benefit, (data,)),
    ):
        if source not in succeeded:
            try:
                verify(*args)
            except (OSError, KeyError, AttributeError, TypeError, ValueError, RuntimeError, subprocess.CalledProcessError):
                raise ValueError(f"{SOURCES[source]} 이전 검증 자료를 확인할 수 없습니다.") from None


def hira_cache_date(raw: Path) -> str:
    receipt = raw / HIRA_COLLECTION_RECEIPT
    if receipt.exists():
        day = json.loads(receipt.read_bytes())["collected_on"]
    else:
        day = json.loads((raw / "listings.json").read_bytes())["onc_board_checked_on"]
    parse_date(day)
    return day
