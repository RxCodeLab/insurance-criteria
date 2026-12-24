import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
OVERRIDES = Path("eval/public_search_reference_overrides.json")
COMMIT = re.compile(r"[a-f0-9]{40}")
RESOURCE = re.compile(r"(?:[a-zA-Z0-9_.-]+/)*[a-zA-Z0-9_.-]+/?")

RENDER = """
import runpy
import sys

from drug_criteria.contracts import coverage_dates
from drug_criteria.infra import common
from drug_criteria.site.semantic import publication

as_of = sys.argv.pop(1)
common.today_kst = coverage_dates.today_kst = lambda: as_of
compute_vector = publication.vector_cache


def candidate_vector(cache, purpose, model, authority, source, compute):
    # The comparison isolates code, so both builds read the candidate's vectors. A vector stored by an earlier release may
    # come from another processor, whose last digits reorder tied criteria. This build is never published.
    if cache.execute("SELECT 1 FROM sqlite_master WHERE name='publication_vectors'").fetchone():
        found = cache.execute("SELECT vector FROM publication_vectors WHERE purpose=? AND model=? AND source=? "
                              "ORDER BY rowid DESC LIMIT 1", (purpose, model, source)).fetchone()
        if found:
            return found[0], True
    return compute_vector(cache, purpose, model, authority, source, compute)


publication.vector_cache = candidate_vector
try:
    runpy.run_module("drug_criteria.cli.build_site", run_name="__main__")
except SystemExit as error:
    from pathlib import Path
    from drug_criteria.contracts.publication import PublicationInputError
    from drug_criteria.parsing.documents import PARSER_VERSION
    from drug_criteria.storage.normalized import load_normalized

    if str(error) == str(PublicationInputError()):
        normalized = Path(sys.argv[sys.argv.index("--data-dir") + 1]) / "normalized"
        if any(row.get("parser_version", PARSER_VERSION) != PARSER_VERSION for row in load_normalized(normalized)):
            raise SystemExit("이전 게시기의 파서 버전과 정규화 자료의 파서 버전이 다릅니다.") from None
    raise
"""


def git(*args, root=ROOT):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)


def select_reference(before, candidate, root=ROOT):
    if not all(COMMIT.fullmatch(value) and value != "0" * 40 for value in (before, candidate)):
        raise ValueError("게시된 커밋과 푸시 커밋을 확인할 수 없습니다.")
    if any(git("cat-file", "-e", f"{value}^{{commit}}", root=root).returncode for value in (before, candidate)):
        raise ValueError("게시된 커밋 또는 푸시 커밋이 체크아웃에 없습니다.")
    result = git("merge-base", before, candidate, root=root)
    revision = result.stdout.strip()
    if result.returncode or not COMMIT.fullmatch(revision):
        raise ValueError("게시된 커밋과 푸시 커밋의 공통 조상이 없습니다.")
    return revision


def validate_deltas(deltas):
    if not isinstance(deltas, dict) or not deltas or "total" not in deltas:
        raise ValueError("전송량 승인에는 경로별 증가량과 전체 증가량이 필요합니다.")
    for resource, limit in deltas.items():
        if (not RESOURCE.fullmatch(resource) or any(part in {".", ".."} for part in resource.split("/"))
                or not isinstance(limit, dict) or set(limit) != {"requests", "bytes"}
                or not all(type(value) is int and 0 <= value < 2**53 for value in limit.values())
                or any(other != resource and other.startswith(resource)
                       for other in deltas if resource.endswith("/"))):
            raise ValueError("네트워크 승인 범위 또는 증가 한도가 올바르지 않습니다.")


def approved_entry(overrides, candidate, revision, root=ROOT):
    if not isinstance(overrides, list):
        raise ValueError("네트워크 예외 승인 파일 형식이 올바르지 않습니다.")
    matches = []
    seen = set()
    for row in overrides:
        required = {"commit", "reference", "reason"}
        if (not isinstance(row, dict) or set(row) not in (required, required | {"deltas"})
                or not all(isinstance(row[key], str) for key in required)
                or not COMMIT.fullmatch(row["commit"]) or not COMMIT.fullmatch(row["reference"])
                or not row["reason"].strip() or not row["reason"].isprintable()):
            raise ValueError("네트워크 예외에는 변경 커밋, 비교 커밋과 승인 사유가 필요합니다.")
        key = row["commit"], row["reference"]
        if key in seen:
            raise ValueError("네트워크 예외 승인에 중복 커밋이 있습니다.")
        seen.add(key)
        if "deltas" in row:
            validate_deltas(row["deltas"])
        if row["reference"] != revision or git("merge-base", "--is-ancestor", row["commit"], candidate,
                                               root=root).returncode != 0:
            continue
        if "deltas" in row and candidate != row["commit"]:
            parent = git("rev-parse", f"{candidate}^", root=root)
            if parent.returncode or parent.stdout.strip() != row["commit"]:
                continue
        unchanged = git("diff", "--quiet", row["commit"], candidate, "--", ".",
                        f":(exclude){OVERRIDES.as_posix()}", root=root)
        if unchanged.returncode == 0:
            matches.append(row)
    if len(matches) > 1:
        raise ValueError("푸시에 적용되는 네트워크 예외 승인이 두 개 이상입니다.")
    return matches[0] if matches else None


def render_reference(revision, wanted, data, cache, output):
    with tempfile.TemporaryDirectory(prefix="search-reference-", dir=output.parent) as scratch:
        reference = Path(scratch)
        source = subprocess.check_output(["git", "archive", revision, "drug_criteria", ".github"], cwd=ROOT)
        subprocess.run(["tar", "-xf", "-", "-C", str(reference)], input=source, check=True)
        (reference / "data").symlink_to(data, target_is_directory=True)
        isolated_cache = reference / "semantic-cache"
        isolated_cache.mkdir()
        (isolated_cache / "models").symlink_to(cache / "models", target_is_directory=True)
        vectors = cache / "vectors.sqlite"
        if vectors.is_file():
            with (closing(sqlite3.connect(f"{vectors.as_uri()}?mode=ro", uri=True)) as source_db,
                  closing(sqlite3.connect(isolated_cache / vectors.name)) as target_db):
                source_db.backup(target_db)
                if target_db.execute("SELECT 1 FROM sqlite_master WHERE name='publication_vectors'").fetchone():
                    target_db.execute("CREATE INDEX vector_source ON publication_vectors (purpose, model, source)")
                    target_db.commit()
        return subprocess.run(
            [sys.executable, "-c", RENDER, wanted, "--data-dir", str(data), "--output", str(output),
             "--require-series", "--hira-book-mode", "links", "--semantic-cache", str(isolated_cache)],
            cwd=reference, env={**os.environ, "PYTHONPATH": str(reference), "PYTHONDONTWRITEBYTECODE": "1"},
        ).returncode


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--before", required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--semantic-cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--decision", type=Path, required=True)
    args = parser.parse_args()
    head = git("rev-parse", "HEAD").stdout.strip()
    try:
        revision = select_reference(args.before, head)
        approved = approved_entry(json.loads((ROOT / OVERRIDES).read_bytes()), head, revision)
        growth = approved if approved and "deltas" in approved else None
        reason = approved["reason"] if approved and growth is None else None
        wanted = json.loads((args.candidate / "coverage/phase1.json").read_bytes())["as_of"]
        if not re.fullmatch(r"[0-9]{8}", wanted):
            raise ValueError("후보의 게시 기준일을 확인할 수 없습니다.")
        date.fromisoformat(wanted)
        print(f"이전 코드의 동일 자료 기준을 빌드합니다 ({revision}).", flush=True)
        status = render_reference(revision, wanted, args.data_dir.resolve(), args.semantic_cache.resolve(),
                                  args.output.resolve())
        if status and not reason:
            parser.exit(1, f"::error::이전 코드 ({revision})가 현재 게시 입력을 빌드하지 못했습니다 "
                           f"(종료 {status}). 위 게시기 오류에서 파서·입력 검토 기록의 호환성을 확인하세요.\n")
        if status:
            print(f"::warning::기준 빌드 실패에 대한 검토 승인 ({revision}): {reason}")
        args.decision.write_text(json.dumps({"revision": revision, "candidate": head,
                                             "override": reason if status else None,
                                             "growth": growth if not status else None}) + "\n")
        if output_file := os.environ.get("GITHUB_OUTPUT"):
            with open(output_file, "a", encoding="utf-8") as output:
                output.write(f"reference={revision}\noverridden={'true' if status else 'false'}\n")
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"::error::이전 코드의 네트워크 기준을 만들 수 없습니다 ({error}).\n")


if __name__ == "__main__":
    main()
