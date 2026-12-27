import argparse
import json
import shutil
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from drug_criteria.search.permit_crosswalk import replay_product_permits
from drug_criteria.contracts.omitted_clauses import OMITTED_CLAUSES
from drug_criteria.contracts.paths import BASE, DATA, LEDGER_SUCCESSIONS, RATE_STAYS
from drug_criteria.contracts.site_series import SERIES_LABELS
from drug_criteria.contracts.reviewed_branch_records import load_reviewed_branch_records
from drug_criteria.l1.benefit_inputs import verify_reviewed_source_cells
from drug_criteria.contracts.source_authorization import AUDIT_NAME, RELEASE_NAME, RELEASE_POINTER, encoded
from drug_criteria.contracts.publication import (
    HiraPublicationError, PublicationInputError, PublicationRecords, SourceParagraphError, with_own_dates,
)
from drug_criteria.infra.common import atomic_json, file_sha256, today_kst
from drug_criteria.l1.drug_evidence import publication_drug_rows
from drug_criteria.parsing.documents import PARSER_VERSION
from drug_criteria.search.product_membership import permit_mismatches
from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.contracts.stage4b import DIRECTORY as STAGE4B_DIRECTORY
from drug_criteria.l1.selective_target_classes import selective_target_classes
from drug_criteria.l1.target_cost_special import special_target
from drug_criteria.storage.stage4b import load_stage4b
from drug_criteria.site.build import approved_output, build_output, prepare_targets
from drug_criteria.site.inputs import load_site_inputs
from drug_criteria.site.publish import publish_output
from drug_criteria.site.source_manifest import bind_artifacts
from drug_criteria.site.urls import page_slugs
from drug_criteria.storage.criteria_db import IngestedWrapsError, database_snapshot, with_ingested_wraps
from drug_criteria.storage.fingerprints import matches_ingest_run
from drug_criteria.storage.l1 import read_json
from drug_criteria.storage.normalized import load_normalized
from drug_criteria.verify.book_text import BookText, normalized, record_texts, source_texts
from drug_criteria.verify.coverage import assemble_coverage, book_metadata_texts, validate_staged
from drug_criteria.verify.hira_faq import faq_posts
from drug_criteria.verify.relation_publication import input_digests, load_publication, pinned_failures
from drug_criteria.verify.series import book_page_texts, load_series, notice_name
from drug_criteria.verify.source_release import check_detached_path, source_release
from drug_criteria.storage.qa_sources import validate_public_qa
from drug_criteria.storage.search_records import (
    collection_window_mismatches, feed_coverage_gaps, response_feed_windows,
)
from drug_criteria.verify.hira_snapshot import REVIEWED_AS_OF


FEED_GAP_LABELS = {
    "no_window": "확인된 수집 범위 없음",
    "ledger_missing": "게시 원장 없음",
    "before_window": "수록 시작일 이전",
    "hole": "수집 공백 기간",
    "after_window": "마지막 확인일 이후",
    "not_observed": "관측일이 아님",
}


class FingerprintWriteError(RuntimeError):
    pass


MFDS_REVIEW = DATA / "coverage" / "mfds_ingredient_mismatches.json"
PRODUCT_REVIEW = DATA / "coverage" / "product_ingredient_review.json"


def unreviewed_mismatches(permits, path: Path = MFDS_REVIEW) -> list[dict]:
    reviewed = {entry["item_seq"] for entry in read_json(path)["items"]}
    return [entry for seq, entry in permit_mismatches(permits).items() if seq not in reviewed]


def unlisted_product_conflicts(membership, path: Path = PRODUCT_REVIEW) -> list[dict]:
    listed = {entry["insurance_code"] for entry in read_json(path)["items"]}
    return [entry for entry in membership.review if entry["insurance_code"] not in listed]


def prepare_publication(data_root: Path, documents: list[dict], *, paired: bool,
                        include_hira: bool) -> PublicationRecords:
    from drug_criteria.ingest.publication import with_source_wraps
    from drug_criteria.l1.drug_evidence import baseline_documents
    from drug_criteria.verify.hira_audit import validate_publication_notices
    from drug_criteria.verify.hira_snapshot import select_baselines

    try:
        rows, excluded = select_baselines(documents, data_root, required=include_hira)
        validate_publication_notices([*rows, *(row for row, _ in excluded)], data_root)
    except FileNotFoundError as error:
        raise HiraPublicationError(f"HIRA 검증에 필요한 파일이 없습니다. {error.filename}") from error
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise HiraPublicationError(f"HIRA 게시 입력을 검증할 수 없습니다. {error}") from error

    prepared = (with_ingested_wraps(documents, data_root / "criteria.db") if paired
                else with_source_wraps(documents, data_root / "raw"))
    return PublicationRecords(prepared, baseline_documents(rows, excluded),
                              frozenset(row["popup_id"] for row, _ in excluded))


def _read_series_part(task):
    data_root, series, mode, phase1, pages = task
    restricted = BookText() if phase1 and series != "mohw_benefit" else None
    if pages:
        for text in book_page_texts(data_root, series):
            restricted.add(text)
        return series, None, restricted
    options = {"hira_book_mode": mode}
    if restricted is not None:
        options["record_book_text"] = restricted.add
    return series, load_series(data_root, series, **options), restricted


def publication_series(data_root, include_series, mode, phase1, workers):
    if workers < 1:
        raise ValueError("원장 읽기 프로세스 수는 1 이상이어야 합니다.")
    tasks = []
    for series in SERIES_LABELS:
        if series not in include_series and not (data_root / "items" / f"{series}.jsonl").exists():
            continue
        if phase1 and series != "mohw_benefit":
            tasks.append((data_root, series, mode, phase1, True))
        tasks.append((data_root, series, mode, phase1, False))

    documents, notes = [], {}
    restricted = BookText() if phase1 else None
    # Consume results in source order even if a later book finishes first.
    count = min(workers, len(tasks))
    with (ProcessPoolExecutor(max_workers=count) if count > 1 else nullcontext()) as pool:
        run = pool.map if pool else map
        for series, result, book in run(_read_series_part, tasks):
            if book is not None:
                restricted.include(book)
            if result is not None:
                rows, notes[series] = result
                documents.extend(rows)
    return documents, notes, restricted


def publish(data_root: Path, public: Path, *, include_hira: bool = False, replace_output: bool = True,
            include_series: tuple[str, ...] = (), hira_book_mode: str = "links",
            semantic_cache: Path | None = None, semantic_threads: int = 4, phase1: bool = False,
            audit_dir: Path | None = None, series_workers: int = 1) -> None:
    if phase1 and hira_book_mode != "links":
        raise ValueError("수록 범위 게시에는 심평원 책자 링크 방식이 필요합니다.")
    if hira_book_mode == "body":
        if replace_output:
            raise ValueError("HIRA 책자 본문 모드에는 명시적인 --output이 필요합니다")
        if public.resolve().is_relative_to((BASE / "public").resolve()):
            raise ValueError("HIRA 책자 본문 모드는 표준 public 디렉터리에 출력할 수 없습니다")
    database = data_root / "criteria.db"
    normalized = data_root / "normalized"
    fingerprint = database.with_name("site-build.json")
    if audit_dir is not None:
        check_detached_path(public, audit_dir)
        if audit_dir.exists():
            raise FileExistsError("비공개 출처 감사 출력 경로는 새 디렉터리여야 합니다.")

    def prepare(staged):
        audit = None

        def capture(source, authorization, targets):
            nonlocal audit
            audit = bind_artifacts(source, approved, authorization, targets)

        snapshot = database_snapshot(database)
        paired = snapshot is not None and matches_ingest_run(database, normalized, snapshot)
        documents = load_normalized(normalized)
        if any(document.get("parser_version", PARSER_VERSION) != PARSER_VERSION for document in documents):
            raise PublicationInputError()
        try:
            validate_public_qa(data_root, documents)
        except (OSError, ValueError) as error:
            raise PublicationInputError(f"보충 첨부 게시 입력을 검증할 수 없습니다. {error}") from error
        publication = prepare_publication(data_root, documents, paired=paired, include_hira=include_hira)
        if paired and (snapshot != database_snapshot(database)
                       or not matches_ingest_run(database, normalized, snapshot)):
            raise IngestedWrapsError()
        series_documents, series_notes, restricted = publication_series(
            data_root, include_series, hira_book_mode, phase1, series_workers)
        inputs = load_site_inputs(data_root, publication=publication, include_hira=include_hira,
                                  series_documents=series_documents, series_notes=series_notes)
        if include_series and semantic_cache is not None and inputs.hira_products and not inputs.english_names:
            raise PublicationInputError("식약처 영문 제품명 자료(data/mfds/english_names.json)가 없습니다.")
        for kind, subject, *values in inputs.permit_route_drift:
            print(f'허가 경로 근거 변동 {kind} {subject}: {" → ".join(json.dumps(value, ensure_ascii=False) for value in values)}',
                  file=sys.stderr)
        if phase1:
            drug_rows = publication_drug_rows(data_root, read_json(LEDGER_SUCCESSIONS))
            documents = with_own_dates(publication.documents, drug_rows)
            publication, inputs = replace(publication, documents=documents), replace(inputs, documents=documents)
        lookup = None
        as_of = today_kst() if phase1 or semantic_cache is not None else None
        if semantic_cache is not None:
            from drug_criteria.site.semantic.publication import approved_criterion_spans, lookup_builder

            approved_spans = approved_criterion_spans(inputs, as_of) if phase1 else None
            lookup = lookup_builder(semantic_cache, semantic_threads, as_of, approved_spans)
        if phase1 and (include_series or (data_root / STAGE4B_DIRECTORY).exists()):
            verify_reviewed_source_cells(data_root, load_reviewed_branch_records()["records"])
            ledger = ledger_from_json(**read_json(data_root / "ledgers" / "selective_benefit_43592.json"))
            cost_ledger = ledger_from_json(**read_json(data_root / "ledgers" / "copay_exception_36368.json"))
            inputs = replace(inputs, stage4b=load_stage4b(data_root, selective_target_classes(ledger, read_json(RATE_STAYS)),
                                                          {"V193": special_target(cost_ledger, "V193")}))
        target_inputs = None
        if phase1:
            relation_dir = data_root / "relations"
            fallback_titles = set()
            if include_series or relation_dir.exists():
                relations, title_targets = load_publication(relation_dir, input_digests(data_root, drug_rows),
                                                            pinned_failures())
                fallback_titles = regimen_titles(relations, series_notes.get("hira_onc", {}).get("regimen_titles", {}))
                inputs = replace(inputs, relations=relations, title_targets=title_targets)
                faq = faq_posts(data_root, source_receipts=True)
                if faq is None:
                    print("심평원 항암제 FAQ 목록이 수집 자료에 없어 FAQ 링크 없이 만듭니다.", file=sys.stderr)
                else:
                    inputs = replace(inputs, hira_faq=faq)
                for entry in unreviewed_mismatches([item for _, item in inputs.mfds_items or ()]):
                    print(f'식약처 성분명 불일치 검토 대기 {entry["item_seq"]} {entry["item_name"]}: '
                          f'{entry["korean"]} / {entry["english"]}', file=sys.stderr)
                target_inputs = prepare_targets(inputs)
                for entry in unlisted_product_conflicts(target_inputs["membership"]) if target_inputs else ():
                    print(f'품목 주성분코드·성분명 불일치 검토 대기 {entry["insurance_code"]} {entry["name"]}: '
                          f'{entry["ingredient_code"]}', file=sys.stderr)
                for merge in target_inputs["merges"] if target_inputs else ():
                    print(f'품명 규칙 병합 검토 {merge["node"]} → {merge["moiety"]} ({merge["rule"]}: '
                          f'{", ".join(merge["brands"])}{" · " + ", ".join(merge["codes"]) if merge.get("codes") else ""})',
                          file=sys.stderr)
                for node, keys in (target_inputs["classes"] if target_inputs else {}).items():
                    print(f'분류 기준 대상 검토 {node} → {", ".join(keys)}', file=sys.stderr)
            response_feeds = None
            if inputs.stage4b is not None:
                present = {document["entries"][0]["series"] for document in series_documents if document["entries"]}
                present.update(name for name, documents in (("mohw_drug", publication.documents),
                                                            ("hira_drug", publication.hira_documents)) if documents)
                reviewed = inputs.hira_reviewed_through if inputs.hira_reviewed_through == REVIEWED_AS_OF else None
                response_feeds = response_feed_windows(data_root, {"as_of": as_of}, present,
                                                       hira_reviewed_through=reviewed)
                for feed in collection_window_mismatches(data_root):
                    print(f"수집 기록의 확인 범위가 추적 자료와 달라 제외 {feed}", file=sys.stderr)
                for feed, (reason, checked) in feed_coverage_gaps(response_feeds, as_of).items():
                    print(f"진료일 검색 수록 범위 밖 {feed}: {FEED_GAP_LABELS[reason]}"
                          f"{f' (확인 {checked})' if checked else ''}", file=sys.stderr)
            coverage, books = assemble_coverage(publication, series_documents, series_notes, page_slugs,
                                                mfds_count=len(inputs.mfds_items or ()), as_of=as_of, drug_rows=drug_rows,
                                                drug_collected_through=inputs.source_dates.get("law"),
                                                benefit_collected_through=inputs.source_dates.get("benefit"),
                                                stage4b=inputs.stage4b,
                                                hira_reviewed_through=inputs.hira_reviewed_through,
                                                product_codes={row["insurance_code"].lower() for row in inputs.hira_products},
                                                response_feeds=response_feeds)
            published_text = set(restricted.fingerprints)
            faq_text, faq_owners = faq_guard(inputs.hira_faq, [*publication.documents, *publication.hira_documents,
                                                               *series_documents])
            restricted.include(faq_text)
            restricted.allow(fallback_titles)
            restricted.allow(source_texts(publication.documents))
            restricted.allow(source_texts(publication.hira_documents))
            restricted.allow(source_texts(doc for doc in series_documents
                                          if doc["entries"][0]["series"] == "mohw_benefit"))
            restricted.allow(book_metadata_texts(books))
            restricted.allow(record_texts([item for _, item in inputs.mfds_items or ()]))
            restored = {
                (row["source"]["locator"], row["source"]["attachment_sha256"]): row["text"]
                for row in drug_rows if row["source"].get("restored_lines") and not row["source"].get("partial")
            }
            restricted.allow(restored.values())
            restricted.allow(row["text"] for row in OMITTED_CLAUSES)
            inputs = replace(inputs, coverage=coverage, restored_drug_text=restored)
            approved = approved_output(inputs, books, lookup=lookup, prepared=target_inputs)
        options = {key: value for key, value in (("lookup", lookup), ("prepared", target_inputs)) if value is not None}
        if phase1 and inputs.stage4b is not None:
            options["audit"] = capture
        counts = build_output(staged, inputs, **options)
        release = None
        while phase1:
            tolerated = {digest for digest in restricted.fingerprints
                         if faq_owners.get(digest) and digest not in published_text}
            hits = validate_staged(staged, coverage, books, approved, restricted=restricted, tolerated=tolerated)
            if not hits:
                if "audit" in options:
                    if audit is None:
                        raise ValueError("비공개 출처 감사 목록을 생성하지 못했습니다.")
                    release = source_release(staged, audit, data_root=data_root, permit_replay=replay_product_permits)
                    if audit_dir is not None:
                        (staged / RELEASE_POINTER).write_bytes(
                            encoded({"sha256": sha256(encoded(release)).hexdigest()})
                        )
                break
            inputs = drop_faq_posts(inputs, restricted, faq_owners, hits)
            approved = approved_output(inputs, books, lookup=lookup, prepared=target_inputs)
            shutil.rmtree(staged)
            counts = build_output(staged, inputs, **options)
        stamp = None
        if (replace_output and paired and snapshot == database_snapshot(database)
                and matches_ingest_run(database, normalized, snapshot)):
            stamp = {
                "db_sha256": snapshot,
                "index_sha256": {name: file_sha256(staged / name)
                                 for name in ("search-index.json", "documents-index.json")},
            }
        if audit_dir is not None and release is None:
            raise ValueError("출처 감사 목록을 내보낼 게시 자료가 없습니다.")
        return counts, snapshot, stamp, audit, release

    def finalize(result):
        _, _, stamp, audit, release = result
        if audit_dir is None:
            update_fingerprint(stamp)
            return
        with tempfile.TemporaryDirectory(prefix=".source-release-", dir=audit_dir.parent) as temporary:
            private = Path(temporary) / "release"
            private.mkdir(mode=0o700)
            (private / AUDIT_NAME).write_bytes(audit)
            (private / RELEASE_NAME).write_bytes(encoded(release))
            if audit_dir.exists() or audit_dir.is_symlink():
                raise FileExistsError("비공개 출처 감사 출력 경로는 새 디렉터리여야 합니다.")
            private.rename(audit_dir)
            try:
                update_fingerprint(stamp)
            except BaseException:
                audit_dir.rename(private)
                raise

    def update_fingerprint(stamp):
        try:
            if stamp is not None:
                atomic_json(fingerprint, stamp)
            elif replace_output:
                fingerprint.unlink(missing_ok=True)
        except OSError as error:
            raise FingerprintWriteError(
                f"게시 색인 지문을 갱신하지 못했습니다. 경로는 {fingerprint}입니다."
            ) from error

    counts, snapshot, stamp, _, _ = publish_output(public, prepare, finalize, replace_output=replace_output)
    if replace_output and snapshot is not None and stamp is None:
        print("경고: 정규화 문서와 검색 DB를 같은 수집 실행에서 생성했는지 확인할 수 없어 "
              "게시 색인 지문을 기록하지 않았습니다. `python ingest.py` 실행 후 `python build_site.py`를 실행하세요.",
              file=sys.stderr)
    records, items, pages, named_pages = counts
    print(f"고시 검색 결과 {records}건, MFDS 품목 {items}건, 기준 페이지 {pages}개 "
          f"(한글 이름 {named_pages}개) → {public}")


def regimen_titles(relations, named):
    titles = set()
    for record in relations:
        for node in (record.get("subject"), record.get("target")):
            if not node or node.get("type") != "regimen":
                continue
            try:
                title = named.get(f'{node.get("series")}:{node["id"]}')
                if not title and node.get("label"):
                    title = notice_name(node["label"])
                if not title:
                    continue
                node["title"] = title
            except ValueError as error:
                print(f"경고: 항암요법 이름을 정하지 못해 관계 행 제목을 비웁니다 ({node.get('id')}: {error})", file=sys.stderr)
                continue
            titles.add(node["title"])
    return titles


def faq_guard(posts, documents):
    titles = {normalized(entry.get(field) or "") for document in documents for entry in document["entries"]
              for field in ("title", "class_header")}
    known = sorted((title for title in titles if len(title) >= 8), key=len, reverse=True)
    guard, owners = BookText(), defaultdict(set)
    for post in posts:
        own = BookText()
        own.add_outside(post["body"], known)
        for digest in own.fingerprints:
            owners[digest].add(post["id"])
        guard.include(own)
    guard.allow(post["title"] for post in posts)
    return guard, owners


def drop_faq_posts(inputs, restricted, owners, hits):
    dropped = set().union(*(owners[digest] for digest in hits))
    for post in inputs.hira_faq:
        if post["id"] in dropped:
            print(f"경고: 심평원 항암제 FAQ 게시물의 본문이 게시 파일과 겹쳐 연결에서 뺍니다 (faq/{post['id']})", file=sys.stderr)
    for digest, posts in owners.items():
        posts -= dropped
        if not posts:
            restricted.fingerprints.discard(digest)
    return replace(inputs, hira_faq=[post for post in inputs.hira_faq if post["id"] not in dropped])


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m drug_criteria.cli.build_site")
    parser.add_argument("--data-dir", type=Path, default=DATA, help="읽을 게시 입력 디렉터리")
    parser.add_argument("--output", type=Path, help="새 로컬 출력 디렉터리")
    parser.add_argument("--audit-dir", type=Path, help="게시 경로 밖의 새 비공개 출처 감사 디렉터리")
    parser.add_argument("--include-hira", action="store_true", help="HIRA 스냅샷이 없으면 빌드를 중단")
    parser.add_argument("--semantic-cache", type=Path,
                        help="이 경로의 고정 임베딩 모델로 유사 기준 조회를 만들고 추론 캐시를 저장")
    parser.add_argument("--series-workers", type=int, default=1, help="원장과 심평원 책자를 읽을 최대 프로세스 수")
    parser.add_argument("--semantic-threads", type=int, default=4, help="임베딩 추론에 사용할 CPU 스레드 수")
    parser.add_argument("--require-series", action="store_true", help="보험급여·항암요법·심사지침 원장 필수")
    parser.add_argument("--hira-book-mode", choices=("links", "body"), default="links",
                        help="심평원 책자 게시 방식 (기본값: links)")
    args = parser.parse_args()
    selected = tuple(SERIES_LABELS) if args.require_series else ()
    if args.output is not None and (args.output.exists() or args.output.is_symlink()):
        parser.error("--output은 새 디렉터리여야 합니다")
    if args.semantic_threads < 1:
        parser.error("--semantic-threads는 1 이상이어야 합니다")
    output = args.output or BASE / "public"
    if args.data_dir.resolve() != DATA.resolve() and args.output is None:
        parser.error("--data-dir을 지정하려면 별도의 --output이 필요합니다")
    if args.semantic_cache is not None:
        cache = args.semantic_cache.resolve()
        if cache.is_relative_to(output.resolve()) or cache.is_relative_to(args.data_dir.resolve()):
            parser.error("--semantic-cache는 게시 디렉터리와 데이터 디렉터리 밖에 있어야 합니다")
    try:
        publish(args.data_dir, output, include_hira=args.include_hira, replace_output=args.output is None,
                include_series=selected, hira_book_mode=args.hira_book_mode,
                semantic_cache=args.semantic_cache, semantic_threads=args.semantic_threads,
                phase1=args.hira_book_mode == "links", audit_dir=args.audit_dir, series_workers=args.series_workers)
    except (FingerprintWriteError, HiraPublicationError, IngestedWrapsError, PublicationInputError,
            SourceParagraphError, OSError, ValueError, TypeError, KeyError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
