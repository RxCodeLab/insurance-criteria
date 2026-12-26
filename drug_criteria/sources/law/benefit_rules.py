"""Collects the annexes with criteria of the notices that print their whole rule at every amendment."""
import json

from drug_criteria.contracts.benefit_rules import BENEFIT_RULES, annex_division
from drug_criteria.infra.checked_files import write_checked_json
from drug_criteria.infra.common import api_json, require_oc, validate_notice_dates
from drug_criteria.sources.law.benefit import (
    benefit_publication_paths, cached_attachments, clean_attachment_url, notice_order, version_dir,
)
from drug_criteria.sources.law.drug import (
    SVC_URL, attachment_pairs, download_attachment, list_versions, validate_detail_version, version_metadata,
)


def as_list(value):
    return value if isinstance(value, list) else [value] if value else []


def rule_folder(version, raw):
    """One notice may amend two of the rules at once, so each rule has its own folder."""
    return version_dir(version, raw / version["행정규칙ID"])


def rule_publication_paths(versions, raw):
    for rule in BENEFIT_RULES:
        yield from benefit_publication_paths([item for item in versions if item["행정규칙ID"] == rule], raw / rule)


def rule_versions():
    versions = []
    for rule, (name, _, _) in BENEFIT_RULES.items():
        found = [dict(version_metadata(item), 행정규칙ID=rule)
                 for item in list_versions(rule_id=rule, query=name, first_effective="")]
        if not found:
            raise ValueError(f"고시 연혁이 비어 있습니다 ({name})")
        versions += found
    for version in versions:
        validate_notice_dates(version)
        version_dir(version)
    return sorted(versions, key=notice_order)


def check_kept(previous, versions):
    """An edition that was listed before may not vanish from the list."""
    if missing := {item["행정규칙일련번호"] for item in previous} - {item["행정규칙일련번호"] for item in versions}:
        raise ValueError(f"전문 고시 연혁에서 빠진 판이 있습니다 ({', '.join(sorted(missing))})")


def fetch_rule_version(version, raw):
    folder = rule_folder(version, raw)
    manifest = folder / "meta.json"
    if manifest.exists() and cached_attachments(manifest, version) is not None:
        return False
    detail = api_json(SVC_URL, {"OC": require_oc(), "target": "admrul", "type": "JSON",
                                "ID": version["행정규칙일련번호"]})["AdmRulService"]
    rule = version["행정규칙ID"]
    validate_detail_version(detail, rule, version_metadata(version))
    folder.mkdir(parents=True, exist_ok=True)
    attachments, annexes = [], {}
    for ordinal, annex in enumerate(as_list((detail.get("별표") or {}).get("별표단위")), 1):
        if annex.get("별표구분") != "별표" or annex_division(rule, annex["별표제목"]) is None:
            continue
        _, url, _ = attachment_pairs(annex["별표서식파일링크"], "별표.hwp")[0]
        row, temporary = download_attachment(folder, ordinal, url, f"annex-{ordinal}", extra_formats={"hwp", "hwpx"},
                                             detect_format=True)
        temporary.replace(folder / row["stored_name"])
        attachments.append(dict(row, source_url=clean_attachment_url(row["source_url"])))
        annexes[str(ordinal)] = {"key": annex["별표키"], "title": annex["별표제목"].strip(),
                                 "text": annex.get("별표내용", [])}
    write_checked_json(manifest, {
        "schema_version": 1, "version": version_metadata(version), "attachments": attachments, "annexes": annexes,
        "complete": True,
        "supplement": (detail.get("부칙") or {}).get("부칙내용", ""),
    })
    if cached_attachments(manifest, version) is None:
        raise ValueError(f"전문 고시 첨부를 확인할 수 없습니다 ({version['발령번호']})")
    return True


def collect_rules(raw, listing):
    versions = rule_versions()
    check_kept(json.loads(listing.read_text(encoding="utf-8")) if listing.exists() else [], versions)
    fetched = sum(fetch_rule_version(version, raw) for version in versions)
    write_checked_json(listing, versions)
    return versions, fetched
