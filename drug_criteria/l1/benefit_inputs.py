import hashlib
import json
from itertools import groupby

from drug_criteria.contracts.instruction_placements import INSTRUCTION_PLACEMENTS
from drug_criteria.contracts.notice_links import notice_url
from drug_criteria.contracts.reviewed_branch_records import source_outline_text, validate_claim_inventory
from drug_criteria.infra.common import has_credential_query
from drug_criteria.parsing.benefit import (
    PARSER_VERSION,
    SHADOW_PARSER_VERSION,
    RANK,
    analyze_attachment,
    attachment_tables,
    compact,
    instruction_targets,
)
from drug_criteria.parsing.benefit_rulebook import CHAPTER_TABLES, rulebook
from drug_criteria.parsing.documents import ExtractionError
from drug_criteria.parsing.printed_tables import printed_tables
from drug_criteria.sources.law.benefit import clean_attachment_url, completed_benefit_meta_valid, version_dir
from drug_criteria.sources.law.renditions import _normalized_stem


def source_for(version, attachment=None):
    seq = version["행정규칙일련번호"]
    url = notice_url(seq)
    return {"publisher": "보건복지부", "notice_no": version["발령번호"],
            "issued": version["발령일자"], "url": url,
            "attachment_sha256": attachment["sha256"] if attachment else None,
            "attachment_ordinal": attachment["ordinal"] if attachment else None,
            "sequence": seq}


def notice_tables(version, raw_dir):
    """The tables of the attachments of a notice, by the text a criterion prints for them."""
    directory, found = version_dir(version, raw_dir), {}
    for attachment in json.loads((directory / "meta.json").read_text(encoding="utf-8"))["attachments"]:
        if attachment["format"] in {"hwp", "hwpx", "xlsx"}:
            try:
                found.update(printed_tables(attachment_tables(directory / attachment["stored_name"], attachment["format"])))
            except (OSError, ExtractionError):
                continue  # parse_notice reports an attachment that cannot be read
    return found


def parse_notice(version, raw_dir=None, *, require_verified=False, shadow=False):
    directory = version_dir(version, raw_dir)
    meta_path = directory / "meta.json"
    normalized = {"version": version, "parser_version": SHADOW_PARSER_VERSION if shadow else PARSER_VERSION,
                  "manifest_sha256": manifest_sha256(meta_path),
                  "entries": [], "unplaced": [], "instructions": [],
                  "counts": {"instructions": 0, "table_rows": 0, "parsed_rows": 0, "entries": 0,
                             "comparison_tables": 0}}
    issues = normalized["unplaced"]
    if not completed_benefit_meta_valid(meta_path, version):
        if require_verified:
            raise ValueError(f"보험급여 고시 첨부 검증 실패 ({version['행정규칙일련번호']})")
        issues.append({"reason": "첨부 메타데이터가 없거나 해시 검증에 실패함",
                       "source": dict(source_for(version), locator={})})
        return normalized
    attachments = json.loads(meta_path.read_text(encoding="utf-8"))["attachments"]
    seen_entries, seen_instructions, starts = set(), set(), set()
    normalized["effective_rules"], normalized["addendum_articles"] = [], []
    for group in attachment_groups(attachments):
        for attachment in group:
            source = source_for(version, attachment)
            path = directory / attachment["stored_name"]
            try:
                url = attachment["source_url"]
                if has_credential_query(url) or clean_attachment_url(url) != url:
                    raise ExtractionError("인증정보가 포함된 첨부 URL")
                instructions, comparisons, num_tables, dates = (
                    analyze_attachment(path, attachment, shadow=True) if shadow
                    else analyze_attachment(path, attachment)
                )
            except (OSError, ExtractionError, KeyError, TypeError, ValueError):
                issues.append({"reason": "첨부 구조를 추출할 수 없음", "source": dict(source, locator={})})
                continue
            break
        else:
            continue
        for rule in dates:
            if "article" in rule:
                if rule["article"] not in normalized["addendum_articles"]:
                    normalized["addendum_articles"].append(rule["article"])
                continue
            if rule.get("on_issue"):
                rule = dict(rule, effective=version["발령일자"])
            starts.add(rule["effective"])
            normalized["effective_rules"].append(dict(rule, attachment_ordinal=attachment["ordinal"]))
        for instruction in instructions:
            key = compact(instruction["text"])
            if key not in seen_instructions:
                seen_instructions.add(key)
                normalized["instructions"].append(dict(instruction, attachment_ordinal=attachment["ordinal"]))
        if not comparisons:
            normalized.setdefault("non_comparison_attachments", []).append({
                "ordinal": attachment["ordinal"], "tables": num_tables})
            if (not shadow and num_tables >= CHAPTER_TABLES and attachment["format"] in {"hwp", "hwpx"}
                    and (rows := rulebook(path))):
                normalized["rulebook"] = {"source": source, "rows": rows}
        for entries, failures, rows, parsed in comparisons:
            counts = normalized["counts"]
            counts["comparison_tables"] += 1
            counts["table_rows"] += rows
            counts["parsed_rows"] += parsed
            for failure in failures:
                issues.append(dict(failure, source=dict(source, locator=failure["locator"])))
            for entry in entries:
                key = json.dumps({k: v for k, v in entry.items() if k != "locator"}, ensure_ascii=False)
                if key not in seen_entries:
                    seen_entries.add(key)
                    normalized["entries"].append(dict(entry, source=dict(source, locator=entry["locator"])))
    counts = normalized["counts"]
    counts["entries"] = len(normalized["entries"])
    counts["instructions"] = len(normalized["instructions"])
    normalized["explicit_start_dates"] = sorted(starts)
    if not counts["comparison_tables"]:
        issues.append({"reason": "구조화된 신구조문 대비표를 찾지 못함",
                       "source": dict(source_for(version), locator={})})
    for instruction in normalized["instructions"]:
        candidates = [a for a in attachments if a["ordinal"] == instruction["attachment_ordinal"]]
        instruction["target_entries"] = instruction_targets(instruction, normalized["entries"])
        if not instruction["target_entries"] and candidates:
            placement = INSTRUCTION_PLACEMENTS.get((candidates[0]["sha256"], instruction["ordinal"],
                                                    hashlib.sha256(compact(instruction["text"]).encode()).hexdigest()))
            if placement and placement.get("outside"):
                instruction["reviewed_outside"] = {"part": placement["outside"], "target_title": placement["target_title"]}
                continue
            if placement:
                titled = [index for index, entry in enumerate(normalized["entries"])
                          if compact(entry["제목"]) == placement["target_title"]]
                instruction["target_entries"] = titled if len(titled) == 1 else []
        if not instruction["target_entries"]:
            issues.append({"reason": "개정 지시문을 대비표 항목과 연결할 수 없음",
                           "source": dict(source_for(version, candidates[0]),
                                          locator={"instruction": instruction["ordinal"]})})
    return normalized


def manifest_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def attachment_groups(attachments):
    candidates = [a for a in attachments if a["role"] not in {"reason", "qa", "transition"}]
    def stem(a):
        return _normalized_stem(a["original_name"])
    for _, group in groupby(sorted(candidates, key=stem), key=stem):
        yield sorted(group, key=lambda a: (RANK.get(a["format"], 9), a["ordinal"]))


def verify_reviewed_source_cells(data, records):
    versions = {row["행정규칙일련번호"]: row for row in
                json.loads((data / "versions_benefit.json").read_text(encoding="utf-8"))}
    parsed = {}

    def verify(revision, source, spans, *, inventory=None, related_outline=None):
        sequence = source["url"].rsplit("=", 1)[1]
        try:
            if sequence not in parsed:
                version = versions[sequence]
                parsed[sequence] = (source_for(version), parse_notice(
                    version, data / "raw_benefit", require_verified=True)["entries"])
            notice, entries = parsed[sequence]
            location = {"table": source["table"], "rows": [source["row"]] * 2,
                        "cells": [tuple(cell) for cell in source["cells"]]}
            matches = [entry for entry in entries
                       if entry["source"]["attachment_sha256"] == source["sha256"]
                       and entry["source"]["attachment_ordinal"] == source["attachment"]
                       and entry["locator"]["new"] == location]
            entry, = matches
            text = " ".join((entry["제목"] + " " + entry["new_text"]).split())
            if notice["notice_no"] != source["notice"] or any(" ".join(span.split()) not in text for span in spans):
                raise ValueError("quoted span or notice differs from the verified attachment")
            source_outline = source_outline_text(entry["new_text"])
            if inventory is not None and source_outline_text(inventory["quoted_span"]) != source_outline:
                raise ValueError("reviewed list does not match the complete verified cell")
            if related_outline is not None and "\n" + source_outline_text(related_outline) + "\n" not in (
                    "\n" + source_outline + "\n"):
                raise ValueError("reviewed related list does not match the verified cell outline")
        except (KeyError, OSError, TypeError, ValueError) as error:
            raise ValueError(f"ReviewedBranchRecordError ({revision}): {error}") from error

    for revision, record in records.items():
        source = record["source"]
        spans = [source["quoted_span"], *(claim.get("carry_span", claim["quoted_span"]) for claim in record["claims"])]
        if heading := record.get("eligibility_heading"):
            spans.append(heading["quoted_span"])
        verify(revision, source, spans, inventory=record["claim_inventory"])
        validate_claim_inventory(revision, record)
        for claim in record["claims"]:
            if related := claim.get("related_source"):
                verify(revision, related, [related["quoted_span"]], related_outline=related["quoted_span"])
