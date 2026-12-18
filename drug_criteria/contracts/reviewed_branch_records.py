import json
import re
from datetime import date
from pathlib import Path

from drug_criteria.contracts.source_authorization import content_hash


_RECORDS_PATH = Path(__file__).with_suffix(".json")
_SCHEMA_PATH = Path(__file__).with_suffix(".schema.json")


_COMPARATORS = {"at_least": "이상", "above": ">"}
_POLARITIES = {
    "surgically_ineligible": "불가능하다고",
    "applies": "적용",
    "separate": "별도 산정",
    "prohibited": "없",
    "recognized": "인정",
}
_CONNECTIVES = {"any_one": "중 어느 하나에 해당"}
_ELIGIBILITY_KINDS = {"eligibility", "age_minimum", "sts_above", "team_reference"}

def unique_fields(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("검토 기록에 중복 필드가 있습니다.")
    return value


def review_error(revision, reason):
    return ValueError(f"ReviewedBranchRecordError ({revision}): {reason}")


def source_text(span):
    return " ".join(span.split())


def normalized_claim_label(claim):
    return re.sub(r"^(?:[가-힣]\.|[0-9]+[.)]) ", "", source_text(claim["quoted_span"]))


def reviewed_heading(record, claim):
    if claim["kind"] in _ELIGIBILITY_KINDS:
        return source_text(record["eligibility_heading"]["quoted_span"])
    return ""


def validate_claim_span(revision, claim, rule):
    scope = claim["scope"]
    value = claim["value"]
    span = source_text(claim["quoted_span"])
    if not rule or (claim["kind"], claim["unit"]) != (rule["kind"], rule["unit"]):
        raise review_error(revision, f"evidence rule disagrees with {scope}")
    value_matches = {
        "integer": type(value) is int,
        "list": isinstance(value, list) and value == rule.get("items") and all(item in span for item in value),
        "none": value is None,
    }
    fields = {}
    if rule["value_type"] == "integer":
        fields["value"] = value
    if rule["unit"] is not None:
        fields["unit"] = rule["unit"]
    for key, vocabulary in (("comparator", _COMPARATORS), ("polarity", _POLARITIES)):
        if key in rule:
            fields[key] = vocabulary[rule[key]]

    placeholders = re.compile(r"\{([a-z_][a-z_0-9]*)\}|\$\{?([a-z_][a-z_0-9]*)")
    pattern = rule["source_pattern"]
    if {match.group(1) for match in placeholders.finditer(pattern)} != fields.keys():
        raise review_error(revision, f"unknown or unbound evidence placeholder for {scope}")
    pattern = placeholders.sub(lambda match: re.escape(str(fields[match.group(1)])), pattern)
    related = claim.get("related_source")
    related_pattern = rule.get("related_pattern")
    try:
        matches = re.fullmatch(pattern, span) and (
            not related or related_pattern and re.fullmatch(related_pattern, source_text(related["quoted_span"])))
    except re.error as error:
        raise review_error(revision, f"invalid evidence pattern for {scope}: {error}") from error
    if not value_matches[rule["value_type"]] or not matches or bool(related) != bool(related_pattern):
        raise review_error(revision, f"cited span does not support {scope}")


def load_reviewed_branch_records():
    from jsonschema import Draft202012Validator

    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    registry = json.loads(_RECORDS_PATH.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    Draft202012Validator.check_schema(schema)
    if error := next(Draft202012Validator(schema).iter_errors(registry), None):
        path = ".".join(map(str, error.absolute_path)) or "registry"
        raise review_error(path, error.message)
    records = registry["records"]
    rules = registry["claim_evidence"]
    for revision, record in records.items():
        try:
            date.fromisoformat(record["effective"])
        except ValueError:
            raise review_error(revision, "invalid effective date") from None
        source = record["source"]
        code = record["assignment"]
        if code and code not in source["quoted_span"]:
            raise ValueError(f"검토 기록에 고시 분류번호의 인용이 없습니다 ({revision}).")
        heading = record.get("eligibility_heading")
        grouped = any(claim["kind"] in _ELIGIBILITY_KINDS for claim in record["claims"])
        if bool(heading) != grouped or (heading and not re.fullmatch(
                r"급여대상: [0-9]+\)~[0-9]+\) " + re.escape(_CONNECTIVES[heading["connective"]]) + r"하는 경우",
                source_text(heading["quoted_span"]))):
            raise review_error(revision, "cited heading does not support the eligibility connective")
        scopes = set()
        for claim in record["claims"]:
            validate_claim_span(revision, claim, rules.get(claim["evidence_rule"]))
            if related := claim.get("related_source"):
                if (any(related[key] != source[key] for key in ("notice", "attachment", "sha256", "table", "url"))
                        or related["row"] == source["row"]
                        or any(row != related["row"] for row, _ in related["cells"])):
                    raise review_error(revision, "related source must identify a separate row in the same attachment")
            if claim["scope"] in scopes:
                raise ValueError(f"검토 기록에 중복 산정 범위가 있습니다 ({revision}).")
            scopes.add(claim["scope"])
            if prior_id := claim.get("carried_from"):
                prior = records.get(prior_id)
                if (not prior or prior["item_id"] != record["item_id"] or prior["effective"] >= record["effective"]
                        or not any(row["scope"] == claim["scope"] and row["quoted_span"] == claim["quoted_span"]
                                   and "carried_from" not in row
                                   and all(row[field] == claim[field] for field in ("kind", "value", "unit", "evidence_rule"))
                                   for row in prior["claims"])):
                    raise ValueError(f"검토 기록의 선행 조항 출처가 일치하지 않습니다 ({revision}).")
        if any(row != source["row"] for row, _ in source["cells"]):
            raise ValueError(f"검토 기록의 셀 위치가 일치하지 않습니다 ({revision}).")
    for code, note in registry["procedure_notes"].items():
        if revision := note.get("follow_revision"):
            record = records.get(revision)
            if not record or (record["assignment"], record["effective"]) != (code, note["follow_from"]):
                raise review_error(revision, f"procedure follow-up date or assignment drifted ({code})")
    return registry


def attested_branch(member, records):
    revision = member["revision_id"]
    record = records.get(revision)
    if record is None:
        return None
    if (member.get("kind") != "operative" or member["item_id"] != record["item_id"]
            or member["valid_from"] != record["effective"] or member["title_display"] != record["title"]
            or member["page_path"] != record["destination"]):
        raise review_error(revision, "coverage title, date, kind, item or destination drifted")
    source = record["source"]
    if member["notice_number"] != source["notice"] or member["official_url"] != source["url"]:
        raise review_error(revision, "coverage notice or URL drifted")
    expected = [source["table"], [source["row"], source["row"]], source["cells"]]
    for proof in member["proof"]:
        location = proof.get("locator", {}).get("new", {})
        observed = [location.get("table"), location.get("rows"), [list(cell) for cell in location.get("cells", ())]]
        if (proof.get("attachment_ordinal") == source["attachment"] and proof.get("attachment_sha256") == source["sha256"]
                and observed == expected):
            return record
    raise review_error(revision, "coverage has no matching source attachment and cell")


def attested_members(coverage, records, *, complete):
    members = {}
    for member in coverage["benefit_members"]:
        revision = member["revision_id"]
        if attested_branch(member, records):
            if revision in members:
                raise review_error(revision, "duplicate coverage revision")
            members[revision] = member
    if complete and (missing := records.keys() - members.keys()):
        raise review_error(", ".join(sorted(missing)), "reviewed coverage revision missing")
    return members


def reviewed_claims(coverage, records=None, *, complete=True):
    registry = load_reviewed_branch_records()
    if records is None:
        records = registry["records"]
    members = attested_members(coverage, records, complete=complete)
    result = {}
    for revision in members:
        record = records[revision]
        for claim in record["claims"]:
            origin = claim.get("carried_from", revision)
            if origin not in members:
                raise review_error(revision, f"carried source {origin} missing")
            if origin != revision:
                prior = members[origin]
                if prior["valid_to"] != record["effective"] or prior.get("unverified_from"):
                    raise review_error(revision, f"carried source {origin} is not contiguous")
            source = records[origin]["source"]
            row = {field: claim[field] for field in ("kind", "value", "unit", "scope")}
            row["label"] = normalized_claim_label(claim)
            row["group"] = reviewed_heading(record, claim)
            fields = ("notice", "attachment", "sha256", "table", "row", "url")
            row["source"] = [source[key] for key in fields]
            if related := claim.get("related_source"):
                row["related_source"] = [related[key] for key in fields]
            result.setdefault(revision, []).append(row)
    return result


def reviewed_claims_pin(claims):
    return {"sha256": content_hash(claims), "revisions": sorted(claims)} if claims else None
