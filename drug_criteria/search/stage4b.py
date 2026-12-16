import re
from pathlib import Path

from drug_criteria.contracts.coverage_dates import member_state, parse_date, proven_state, today_kst
from drug_criteria.contracts.stage4b import (
    FEE_PATTERN, MANIFEST_PATH, UNKNOWN, dated_path, day_before, decode_exact_rows, digest, exact_key, known_code, lookup_bucket,
    name_key, resolve_proof,
)
from drug_criteria.storage.search_records import read_published_stage4b
from drug_criteria.storage.stage4b import read_asset


def exact_rows(site, manifest, query):
    key = exact_key(query)
    if not key or len(key) > 128:
        return []
    if manifest["version"] == 1:
        reference = manifest["exact"].get(digest(key[0].encode())[:2])
        if not reference:
            return []
        directory = read_asset(site, reference)
        prefix = key[:3]
        while prefix in directory["branches"]:
            prefix = key[:len(prefix) + 1] if len(prefix) < len(key) else prefix + "$"
        reference = directory["leaves"].get(prefix)
    else:
        reference = manifest["exact"].get(lookup_bucket(key))
    if not reference:
        return []
    return list(decode_exact_rows(read_asset(site, reference).get(key, ()), manifest))


def operative_cutoff(member, day, historical=False):
    checked = max((entry["checked_through"] for entry in member["proof"]), default="")
    if not checked:
        return None
    limits = [checked]
    boundaries = [member.get("unverified_from")]
    if not member.get("intervals"):
        boundaries.append(member.get("valid_to"))
    starts = [start for start, _ in member.get("conflicts", ()) if historical or start > day]
    ends = [span[1] for span in member.get("intervals", ()) if len(span) == 2 and span[1]]
    if not historical:
        ends = [span[1] for span in member.get("intervals", ()) if len(span) == 2 and span[1]
                and span[0] <= day < span[1]]
    if historical:
        limits.append(day_before(day))
        limits.extend(day_before(end) for end in ends)
    else:
        boundaries.extend(ends)
    horizon = min([checked, *(day_before(boundary) for boundary in boundaries if boundary)])
    if not historical:
        return min([horizon, *(day_before(start) for start in starts)])
    limits.extend(day_before(start) for start in starts)
    return next((candidate for candidate in sorted({min(value, horizon, day_before(day)) for value in limits}, reverse=True)
                 if member_state(member, candidate) == "시행 중"), None)


def criterion_choice(members, day):
    ordered = sorted(members, key=lambda row: row["valid_from"] or "", reverse=True)
    for row in ordered:
        if member_state(row, day) == "시행 중":
            return row, "시행 중", None
    fallback = None
    for row in ordered:
        if not row.get("valid_from") or row["valid_from"] > day:
            continue
        fallback = fallback or row
        state = member_state(row, day)
        last = operative_cutoff(row, day, historical=True)
        if state != UNKNOWN or last:
            return row, state, [last, "시행 중", row["proof"]] if last else None
    return fallback, UNKNOWN, None


def resolve_rows(rows, day):
    matches = []
    for row in rows:
        item = dict(row)
        if "spans" in row:
            item.update(resolve_proof(row["spans"], day))
        if "scoped_fields" in item:
            fields = item.pop("scoped_fields")
            if "proof" in item:
                item["fields"] = fields
            elif item.get("last"):
                item["field_locators"] = [field[1] for field in fields.values()]
        if row["namespace"] == "criterion":
            member, state, last = criterion_choice(row["revisions"], day)
            if member is None:
                continue
            current_notice = False
            if not member["valid_to"] and not member["unverified_from"]:
                previous = proven_state(member, day) if state == UNKNOWN else None
                current_notice = state == "시행 중" or (previous is not None and previous[0] == "시행 중")
            item.update(label=member["title_display"], locator=member["proof"], state=state, last=last,
                        official_url=member["official_url"], domain=member["domain"], effective=member["valid_from"],
                        notice=member.get("notice_number"), checked_through=(
                            operative_cutoff(member, day) if state == "시행 중" else last[0] if last else None),
                        current_notice=current_notice,
                        path=f"{member['page_path']}#revision-{member['revision_id']}")
            if "successor" in member:
                successor = member["successor"]
                item["successor"] = dated_path(successor["page_path"], successor["effective"])
            if "predecessor" in member:
                predecessor = member["predecessor"]
                item["predecessor"] = dated_path(predecessor["page_path"], day_before(predecessor["effective"]))
        if row["namespace"] == "28658":
            item["announcements"] = [event for event in row.get("events", []) if event[1] is None]
        if "path" in item and item["path"].startswith(("targets/", "criteria/")):
            item["path"] = dated_path(item["path"], day)
        matches.append(item)
    selected = {}
    for row in matches:
        if row["namespace"] != "36368":
            continue
        key = row["label"], row["scope"]
        latest = selected.get(key)
        score = ("proof" in row, (row.get("last") or [""])[0])
        if latest is None or score > latest[0]:
            selected[key] = score, row
    return [row for row in matches if row["namespace"] != "36368"
            or selected[row["label"], row["scope"]][1] is row]


def exact_input(query, day):
    text = query.strip()
    if match := re.fullmatch(r"(.+?)\s+([0-9]{8})", text):
        head, inline = match.groups()
        try:
            parse_date(inline)
        except ValueError:
            pass
        else:
            if known_code(exact_key(head)):
                return head, inline
    return text, day


def resolve_published(site: Path, phrase: str, day: str = ""):
    manifest, problem = read_published_stage4b(site, MANIFEST_PATH)
    if problem is not None:
        raise ValueError("치료재료·행위 대상 색인을 확인할 수 없습니다.")
    if not manifest:
        return phrase, "", []
    picked = day or min(filter(None, [manifest.get("collected"), today_kst()]))
    text, selected = exact_input(phrase, picked)
    parse_date(selected)
    return text, selected, resolve_query(site, manifest, text, selected)


def target_identity(row):
    return (row["namespace"], row.get("operation"), row.get("scope"),
            row.get("item_id") or row.get("code") or row["label"],
            row.get("path") if row["namespace"] != "criterion" else None)


def selective_fields(site, row, day):
    if row["namespace"] != "43592" or not row.get("detail"):
        return
    groups = read_asset(site, row["detail"])
    matching = [group for group in groups if group[1] <= day < group[2]]
    if matching:
        rates = [fields.get("copay_rate", [None])[0] for _, _, _, fields in matching]
        normalized = [str(rate).strip().removesuffix("%") if rate is not None else "" for rate in rates]
        known = set(filter(None, normalized))
        row["selective"] = {"groups": matching, "rate": normalized[0] if len(known) == 1 and all(normalized) else None,
                            "conflict": len(known) > 1}
        if len(matching) == 1:
            row["fields"] = matching[0][3]
    elif row.get("last"):
        previous_day = row["last"][0]
        row["field_locators"] = [field[1] for _, start, end, fields in groups if start <= previous_day < end
                                 for field in fields.values()]


def resolve_query(site, manifest, text, day):
    direct = exact_rows(site, manifest, text)
    parts = name_key(text).split(" ")
    compound = not direct and 1 < len(parts) <= 8 and all(known_code(part) for part in parts)
    queries = [(exact_key(text), direct)] if not compound else [(key, exact_rows(site, manifest, key)) for key in parts]
    result = {}
    witnesses = []
    for key, raw in queries:
        rows = resolve_rows(raw, day)
        if FEE_PATTERN.fullmatch(key) and not any(row["namespace"] == "15021028" for row in rows):
            rows.append({"namespace": "fee_lookup", "label": key.upper(), "path": manifest["fee_lookup"],
                         "state": "수가기준 공식 조회", "area": "행위"})
        witnesses.extend(row for row in rows if row["namespace"] == "36723" and row.get("code", "").lower() == key)
        result.update((target_identity(row), row) for row in rows)
    for witness in witnesses:
        linked = [row for row in exact_rows(site, manifest, witness["label"]) if row["namespace"] == "criterion"]
        result.update((target_identity(row), row) for row in resolve_rows(linked, day))
    for context in manifest.get("compound_references", ()):
        terms, codes = context
        if compound and set(terms).issubset(parts):
            for code in codes:
                for row in resolve_rows(exact_rows(site, manifest, code), day):
                    if row["namespace"] == "43592":
                        result.setdefault(target_identity(row), row)
    for row in result.values():
        selective_fields(site, row, day)
    return sorted(result.values(), key=lambda row: row["namespace"] == "criterion" and row["state"] == "종료")
