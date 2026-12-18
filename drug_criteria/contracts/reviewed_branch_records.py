import json
from datetime import date
from pathlib import Path

from drug_criteria.contracts.source_authorization import content_hash


_RECORDS_PATH = Path(__file__).with_suffix(".json")
_SCHEMA_PATH = Path(__file__).with_suffix(".schema.json")


def unique_fields(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("검토 기록에 중복 필드가 있습니다.")
    return value


def load_reviewed_branch_records():
    from jsonschema import Draft202012Validator

    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    registry = json.loads(_RECORDS_PATH.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(registry)
    records = registry["records"]
    for revision, record in records.items():
        date.fromisoformat(record["effective"])
        source = record["source"]
        code = record["assignment"]
        if code and code not in source["quoted_span"]:
            raise ValueError(f"검토 기록에 고시 분류번호의 인용이 없습니다 ({revision}).")
        scopes = set()
        for claim in record["claims"]:
            if claim["scope"] in scopes:
                raise ValueError(f"검토 기록에 중복 산정 범위가 있습니다 ({revision}).")
            scopes.add(claim["scope"])
            if prior_id := claim.get("carried_from"):
                prior = records.get(prior_id)
                if (not prior or prior["item_id"] != record["item_id"] or prior["effective"] >= record["effective"]
                        or not any(row["scope"] == claim["scope"] and row["quoted_span"] == claim["quoted_span"]
                                   and "carried_from" not in row
                                   and all(row[field] == claim[field] for field in ("kind", "value", "unit"))
                                   for row in prior["claims"])):
                    raise ValueError(f"검토 기록의 선행 조항 출처가 일치하지 않습니다 ({revision}).")
        if any(row != source["row"] for row, _ in source["cells"]):
            raise ValueError(f"검토 기록의 셀 위치가 일치하지 않습니다 ({revision}).")
    return registry


def attested_branch(member, records):
    record = records.get(member["revision_id"])
    if (record is None or member.get("kind") != "operative" or member["item_id"] != record["item_id"]
            or member["valid_from"] != record["effective"] or member["title_display"] != record["title"]
            or member["page_path"] != record["destination"]):
        return None
    source = record["source"]
    if member["notice_number"] != source["notice"] or member["official_url"] != source["url"]:
        return None
    expected = [source["table"], [source["row"], source["row"]], source["cells"]]
    for proof in member["proof"]:
        location = proof.get("locator", {}).get("new", {})
        observed = [location.get("table"), location.get("rows"), [list(cell) for cell in location.get("cells", ())]]
        if (proof.get("attachment_ordinal") == source["attachment"] and proof.get("attachment_sha256") == source["sha256"]
                and observed == expected):
            return record
    return None


def reviewed_claims(coverage, records=None):
    if records is None:
        records = load_reviewed_branch_records()["records"]
    members = {member["revision_id"]: member for member in coverage["benefit_members"]}
    admitted = {revision: record for revision, member in members.items()
                if (record := attested_branch(member, records))}
    result = {}
    for revision, record in admitted.items():
        for claim in record["claims"]:
            origin = claim.get("carried_from", revision)
            if origin not in admitted:
                continue
            if origin != revision:
                prior = members[origin]
                if prior["valid_to"] != record["effective"] or prior.get("unverified_from"):
                    continue
            source = admitted[origin]["source"]
            row = {field: claim[field] for field in ("kind", "value", "unit", "scope", "label")}
            row["source"] = [source[key] for key in ("notice", "attachment", "sha256", "table", "row", "url")]
            result.setdefault(revision, []).append(row)
    return result


def reviewed_claims_pin(claims):
    return {"sha256": content_hash(claims), "revisions": sorted(claims)} if claims else None
