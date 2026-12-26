import gzip
import json
import os
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from drug_criteria.sources.law.benefit import benefit_publication_paths, benefit_withdrawal_paths
from drug_criteria.sources.law.benefit_rules import rule_publication_paths
from drug_criteria.contracts.hira_products import PRODUCTS_FILE, PROVENANCE_FILE
from drug_criteria.storage.hira_products import product_snapshot_path
from drug_criteria.storage.material_observation import material_edition_paths
from drug_criteria.storage.stage4b import stage4b_source_paths
from drug_criteria.infra.common import validate_credential_urls
secret_names = ("LAW_OC", "DATA_GO_KEY", "DATA_GO_KR_KEY", "HIRA_DATA_GO_KEY", "HIRA_CACHE_KEY", "KOREAN_LAW_MCP_KEY")
secrets = [value for name in secret_names if (value := os.environ.get(name))]
secrets.extend(urllib.parse.unquote(value) for value in list(secrets))
forms = {form for value in secrets for form in (value, urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value))}
encoded = [form.encode("utf-8") for form in forms]
pages_only = os.environ.get("AUDIT_PAGES_ONLY") == "true"
audit_roots = []
canonical = withdrawals = ()
product_snapshot = None
material_root = Path("data/stage4b")
qa_review = None
if pages_only:
    vectors = Path(os.environ["RUNNER_TEMP"]) / "semantic-cache/vectors.sqlite"
    if not vectors.is_file():
        sys.exit("::error::의미 검색 벡터 캐시를 검사할 수 없습니다.")
    audit_roots = [vectors]
    if source_audit_dir := os.environ.get("SOURCE_RELEASE_AUDIT_DIR"):
        release = Path(source_audit_dir)
        receipts = [release / name for name in ("stage5-source-audit.json", "stage5-release.json")]
        if release.is_symlink() or not all(path.is_file() for path in receipts):
            sys.exit("::error::비공개 출처 감사 자료를 검사할 수 없습니다.")
        audit_roots.extend(receipts)
else:
    audit_roots = [Path("data/criteria.db"), Path("data/mfds.db"), Path("data/cautions/cautions.jsonl")]
    if runner_temp := os.environ.get("RUNNER_TEMP"):
        audit_roots.append(Path(runner_temp) / "mfds-release.md")
    audit_roots.extend(Path("data") / name for name in (PRODUCTS_FILE, PROVENANCE_FILE))
    manifest = Path("data") / PROVENANCE_FILE
    try:
        product_snapshot = product_snapshot_path(Path("data"), json.loads(manifest.read_bytes()))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        product_snapshot = None
    if product_snapshot is not None:
        audit_roots.append(product_snapshot)
    audit_roots.extend(Path("data/mfds").glob("*.json"))
    audit_roots.extend(Path("data/items").glob("*"))
    audit_roots.extend(Path("data/ledgers").glob("hira_onc_notices.json"))
    audit_roots.extend(Path("data/normalized_benefit").glob("*.json"))
    git_roots = ["data/normalized", "data/stage4b"]
    if Path("data/mfds/items").is_dir():
        git_roots.append("data/mfds")
    git_paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *git_roots]
    )
    qa_review_path = os.environ.get("QA_REVIEW_PATH")
    qa_review = Path(qa_review_path) if qa_review_path else None
    if qa_review is not None:
        if qa_review.is_symlink() or not qa_review.is_file():
            sys.exit("::error::질의응답 검토 목록을 확인할 수 없습니다.")
        audit_roots.append(qa_review)
    raw = Path("data/raw")
    raw_paths = [*raw.glob("*/meta.json"), *raw.glob("*/[0-9][0-9][0-9]_*")]
    tracked = {Path(os.fsdecode(name)) for name in git_paths.split(b"\0") if name}
    tracked.update(Path("data") / name for name in (
        "versions.json", "collection.json", "qa_pending.json", "versions_benefit.json", "lineage_benefit.json", "board_benefit.json",
        "versions_benefit_rules.json",
        PROVENANCE_FILE,
    ))
    if product_snapshot is not None:
        tracked.add(product_snapshot)
    benefit_raw = Path("data/raw_benefit")
    versions_benefit = json.loads(Path("data/versions_benefit.json").read_text(encoding="utf-8"))
    benefit_paths = set(benefit_publication_paths(versions_benefit, benefit_raw))
    rules_listing = Path("data/versions_benefit_rules.json")
    if rules_listing.is_file():
        benefit_paths.update(rule_publication_paths(json.loads(rules_listing.read_text(encoding="utf-8")),
                                                    Path("data/raw_benefit_rules")))
    old_benefit_paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--", str(benefit_raw)]
    )
    withdrawals = benefit_withdrawal_paths(
        versions_benefit, json.loads(Path("data/lineage_benefit.json").read_text(encoding="utf-8")),
        benefit_raw, benefit_paths, {Path(os.fsdecode(name)) for name in old_benefit_paths.split(b"\0") if name},
    )
    if product_snapshot is not None and product_snapshot.parent.name == "hira_products":
        prior_blobs = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--", "data/hira_products/*.json.gz",
             "data/hira_products/*.json", f"data/{PRODUCTS_FILE}"]
        )
        withdrawals = sorted(set(withdrawals) | {
            path for name in prior_blobs.split(b"\0") if name and (path := Path(os.fsdecode(name))) != product_snapshot
        })
    material_root = Path("data/stage4b")
    material_paths = material_edition_paths(material_root) if material_root.exists() else set()
    material_candidates = set(material_root.glob("material-observation-*.json")) | set(
        material_root.glob("material-code-name-*.json.gz"))
    material_withdrawals = material_candidates - material_paths
    previous = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--", str(material_root)])
    withdrawals = sorted(set(withdrawals) | {Path(os.fsdecode(item)) for item in previous.split(b"\0") if item}
                         & material_withdrawals)
    stage4b_inputs = stage4b_source_paths(material_root)
    stage4b_seen = {path for path in tracked if path.is_relative_to(material_root)}
    audit_roots.extend(material_candidates | material_paths | stage4b_seen)
    tracked.difference_update(stage4b_seen)
    tracked.update(material_paths | stage4b_inputs | benefit_paths)
    for path in raw_paths:
        if path.is_dir() and not path.is_symlink():
            tracked.update(path.rglob("*"))
        else:
            tracked.add(path)
    canonical = sorted(
        path for path in tracked
        if not any(part.startswith(".") for part in path.parts) and (path.is_file() or path.is_symlink())
    )
pages_root = Path("public")
link_error = "::error::게시 대상에는 심볼릭 링크를 사용할 수 없습니다."
if pages_root.is_symlink():
    sys.exit(link_error)
pages_paths = {
    path for path in pages_root.rglob("*") if not any(part.startswith(".") for part in path.parts)
}
if any(path.is_symlink() for path in (*canonical, *withdrawals, *pages_paths, *audit_roots)):
    sys.exit(link_error)
checkout = {Path(os.fsdecode(path)) for path in subprocess.check_output(
    ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
     "eval", ".github/scripts", "tests/fixtures"]
).split(b"\0") if path}
if any(path.is_symlink() for path in checkout):
    sys.exit(link_error)
paths = sorted(checkout | set(canonical) | set(withdrawals) | {path for path in audit_roots if path.is_file()}
               | pages_paths)
overlap = max(map(len, encoded), default=0)

def contains_secret(path):
    if any(form in os.fsencode(path) for form in encoded):
        return True
    if not path.is_file():
        return False
    tail = b""
    readers = [path.open]
    compressed_json = path.name.endswith(".json.gz")
    if compressed_json and (path == product_snapshot or path.is_relative_to(material_root)
                            or path in pages_paths or path in checkout):
        readers.append(lambda mode: gzip.open(path, mode))
    scan_text = path.suffix in {".json", ".jsonl", ".html", ".xml", ".md", ".txt", ".py", ".js", ".cjs"}
    for index, reader in enumerate(readers):
        with reader("rb") as source:
            if scan_text or compressed_json and index == 1:
                content = source.read()
                if any(form in content for form in encoded):
                    return True
                try:
                    decoded = content.decode("utf-8", errors="replace")
                    if path.parts[-2:] == ("eval", "queries_v1.schema.json"):
                        pattern = json.dumps(r"^https:" + r"//([a-z0-9-]+\.)*(law\.go\.kr|hira\.or\.kr)/")
                        decoded = decoded.replace(pattern, pattern.replace("://", ":[/][/]"))
                    validate_credential_urls(decoded)
                except ValueError:
                    return True
                continue
            tail = b""
            while chunk := source.read(1024 * 1024):
                window = tail + chunk
                if any(form in window for form in encoded):
                    return True
                tail = window[-overlap:] if overlap else b""
    return False
try:
    leaked = [path for path in paths if contains_secret(path)]
except (OSError, EOFError):
    sys.exit("::error::게시 자료의 비밀값 검사를 완료할 수 없습니다.")
if leaked:
    print(f"::error::비밀값이 저장 자료에 남았습니다 ({len(leaked)}개 경로).")
    for path in leaked[:10]:
        if not any(form in os.fsencode(path) for form in encoded):
            print(repr(str(path)))
    sys.exit(1)

print(f"비밀값 누출 없음 ({len(paths)}개 경로 검사)")
if pages_only or os.environ.get("PREPARE_CANDIDATE") == "false":
    sys.exit(0)

candidate = Path("candidate")
candidate.mkdir()
if qa_review is not None:
    shutil.copyfile(qa_review, candidate / "qa-review.json")
for path in canonical:
    target = candidate / "canonical" / path
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, target)
(candidate / "canonical-paths").write_bytes(b"".join(os.fsencode(path) + b"\0" for path in canonical))
(candidate / "canonical-withdrawals").write_bytes(b"".join(os.fsencode(path) + b"\0" for path in withdrawals))
shutil.copyfile("data/criteria.db", candidate / "criteria.db")
