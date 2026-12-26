import argparse
import sys
from contextlib import closing, nullcontext

from drug_criteria.contracts.paths import BENEFIT_STAYS
from drug_criteria.contracts.research_paths import (
    BENEFIT_BOARD, BENEFIT_LINEAGE, BENEFIT_RULES_RAW, BENEFIT_RULES_VERSIONS, BENEFIT_VERSIONS,
)
from drug_criteria.infra.attachment_refresh import AttachmentRefresh
from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.infra.collection_outcome import CollectionFailuresRecorded, note_failure, run_fetch
from drug_criteria.l1.benefit_rules import rule_rows
from drug_criteria.sources.law.benefit import (
    fetch_portal, fetch_session, fetch_versions, list_versions, previous_benefit_versions, verify_lineage,
    with_board_notices,
)
from drug_criteria.sources.law.benefit_rules import collect_rules
from drug_criteria.storage.l1 import read_json


def main():
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.fetch_law_benefit", description="국가법령정보센터의 보험급여 고시 연혁과 첨부를 수집합니다")
    parser.add_argument("--seq", action="append", help="지정한 일련번호의 첨부만 수집")
    parser.add_argument("--hira", action="store_true", help="HIRA 비약제 팝업 수집")
    parser.add_argument("--offline", action="store_true", help="캐시에서만 읽습니다")
    args = parser.parse_args()
    if args.hira:
        return fetch_portal(offline=args.offline)
    with (nullcontext() if args.offline else fetch_session()):
        collect(args)


def collect(args):
    try:
        if args.offline:
            versions, related = read_json(BENEFIT_VERSIONS), read_json(BENEFIT_LINEAGE)
        else:
            versions, related = list_versions()
            previous = previous_benefit_versions(BENEFIT_VERSIONS)
            versions, posts = with_board_notices(
                versions, previous, read_json(BENEFIT_BOARD) if BENEFIT_BOARD.exists() else [], read_json(BENEFIT_STAYS))
            verify_lineage(previous, versions, related)
        selected = set(args.seq or ())
        if selected - {item["행정규칙일련번호"] for item in versions}:
            raise ValueError("보험급여 연혁에 없는 일련번호입니다")
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        raise SystemExit("보험급여 연혁을 수집하거나 검증할 수 없습니다") from None
    print(f"보험급여 연혁 {len(versions)}건, 과거 명칭·동명 연혁 후보 {len(related)}건", flush=True)
    refresh = AttachmentRefresh()
    failed = 0
    items = (item for item in versions if not selected or item["행정규칙일련번호"] in selected)
    with closing(fetch_versions(items, offline=args.offline, refresh=refresh)) as pending:
        for item, attachments in pending:
            seq = item["행정규칙일련번호"]
            if attachments is not None:
                print(f"[완료] {seq} {item['발령번호']} 첨부 {len(attachments)}건", flush=True)
            else:
                failed += 1
                print(f"[실패] {seq} 첨부 수집 또는 검증 실패", file=sys.stderr, flush=True)
    if not args.offline:
        refresh.report("보험급여")
        try:
            refresh.check_limit("보험급여")
        except ValueError as exc:
            note_failure(exc, classification="transient")
            raise SystemExit(str(exc)) from CollectionFailuresRecorded(str(exc))
    if failed:
        raise SystemExit(f"수집 실패 {failed}건")
    if not args.offline:
        write_checked_json(BENEFIT_LINEAGE, related)
        write_checked_json(BENEFIT_VERSIONS, versions)
        write_checked_json(BENEFIT_BOARD, posts)
        if not selected:
            try:
                rules, fetched = collect_rules(BENEFIT_RULES_RAW, BENEFIT_RULES_VERSIONS)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                raise SystemExit("요양비·장애인보조기기 등 전문 고시를 수집할 수 없습니다") from None
            # Read them here, so that a notice nobody can read yet leaves the verified collection in place.
            try:
                rule_rows(rules, BENEFIT_RULES_RAW)
            except ValueError as exc:
                raise SystemExit(f"전문 고시를 읽을 수 없습니다: {exc}") from exc
            print(f"전문 고시 연혁 {len(rules)}건, 새로 받은 판 {fetched}건", flush=True)


if __name__ == "__main__":
    run_fetch(main)
