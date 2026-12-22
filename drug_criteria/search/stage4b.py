import re
from pathlib import Path

from drug_criteria.contracts.coverage_dates import member_state, parse_date, proven_state, today_kst
from drug_criteria.contracts.stage4b import (
    FEE_PATTERN, MANIFEST_PATH, UNKNOWN, browse_mode, dated_path, day_before, decode_exact_rows, digest, exact_key, known_code, lookup_bucket,
    name_key, resolve_proof,
)
from drug_criteria.storage.search_records import read_published_stage4b
from drug_criteria.storage.stage4b import read_asset
from drug_criteria.search.query_shape import parse_query, procedure_name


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
        if not row.get("valid_from") and row["kind"] == "observation" and row["valid_to"] and day < row["valid_to"]:
            return row, UNKNOWN, None
        if not row.get("valid_from") or row["valid_from"] > day:
            continue
        state = member_state(row, day)
        if fallback is not None:
            break
        fallback = row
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
                        path=f"{member['page_path']}#revision-{member['revision_id']}",
                        member_id=member["revision_id"], issued_code=member.get("issued_code"))
            if "successor" in member:
                successor = member["successor"]
                item["successor"] = dated_path(successor["page_path"], day)
            if "predecessor" in member:
                predecessor = member["predecessor"]
                item["predecessor"] = dated_path(predecessor["page_path"], day)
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


def resolve_published(site: Path, phrase: str, day: str = "", *, lookup=None):
    manifest, problem = read_published_stage4b(site, MANIFEST_PATH)
    if problem is not None:
        raise ValueError("치료재료·행위 대상 색인을 확인할 수 없습니다.")
    if not manifest:
        return phrase, "", []
    return resolve_with_manifest(site, manifest, phrase, day, lookup=lookup)


def resolve_with_manifest(site, manifest, phrase, day, *, lookup=None):
    picked = day or min(filter(None, [manifest.get("collected"), today_kst()]))
    parsed = parse_query(phrase, picked)
    text, selected = parsed["query"], parsed["day"]
    parse_date(selected)
    if pair := procedure_name(text, lookup):
        parsed = parse_query(pair[1], selected)
    return text, selected, resolve_query(site, manifest, parsed["query"], selected, parsed)


def target_identity(row):
    return (row["namespace"], row.get("operation"), row.get("scope"),
            row.get("item_id") or row.get("code") or row["label"],
            row.get("path") if row["namespace"] != "criterion" else None)


def exact_assignment(row, key):
    namespace = row["namespace"]
    levels = {"36723": "billing_code", "28658": row.get("scope"), "43592": "classification", "36368": "registration"}
    if namespace == "criterion":
        if row["state"] == "시행 중" and row.get("issued_code") == key:
            return ["mohw", "criterion", "classification", "", key]
    elif namespace in levels and row.get("proof"):
        if namespace == "36723" and exact_key(row["label"]) == key:
            return ["mohw", namespace, "classification", row["operation"], key]
        if exact_key(row.get("code") or row["label"]) == key:
            return ["mohw", namespace, levels[namespace], row.get("operation", ""), key]
    return None


def exact_code(row, key):
    return bool(row.get("last") and not row.get("proof") and row["namespace"] in {"36723", "28658", "43592", "36368"}
                and (exact_key(row.get("code") or row["label"]) == key
                     or row["namespace"] == "36723" and exact_key(row["label"]) == key))


def exact_rank(row):
    return 2 if row.get("assignment_key") else int(bool(row.get("exact_code")))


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


def material_context(site, query, day, chosen="", page=None):
    manifest, problem = read_published_stage4b(site, MANIFEST_PATH)
    if problem is not None or not manifest or not day:
        return None
    mode = browse_mode(manifest["windows"], day, chosen)
    result = {"mode": mode, "chosen": chosen, "complete": False, "rows": []}
    if page is None:
        return result
    if mode == "dated" and browse_mode(manifest["windows"], day) != "dated":
        return {**result, "gap": True, "complete": True}
    index = manifest["browse"][mode]
    query = name_key(query)
    gram = query[:3]
    bucket = f"{int(digest(gram.encode())[:2], 16) % 64:02x}"
    reference = index["grams"].get(bucket)
    slots = read_asset(site, reference).get(gram, []) if reference else []
    if not slots:
        return {**result, "complete": True}
    pages = read_asset(site, index["pages"])
    if slots != sorted(set(slots)) or any(type(slot) is not int or not 0 <= slot < len(pages) for slot in slots):
        raise ValueError("품명 색인의 자료 순서가 올바르지 않습니다.")
    if page >= len(slots):
        return {**result, "complete": True}
    checksum = pages[slots[page]]
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError("품명 색인의 자료 주소가 올바르지 않습니다.")
    rows = read_asset(site, [f"targets/browse-rows/{checksum}.json", checksum])
    for code, name, spans in rows:
        state = resolve_proof(((*span, None) for span in spans), day)
        if query in name_key(name) and (mode == "all" or "proof" in state):
            result["rows"].append({"code": code, "name": name, **state})
    return {**result, "complete": page + 1 == len(slots), "next": page + 1 if page + 1 < len(slots) else None}


def material_browse_receipt(site, query, day, mode):
    manifest, problem = read_published_stage4b(site, MANIFEST_PATH)
    if problem is not None or not manifest:
        raise ValueError("치료재료 품명 색인을 확인할 수 없습니다.")
    query = name_key(query)
    index = manifest["browse"][mode]
    gram = query[:3]
    reference = index["grams"].get(f"{int(digest(gram.encode())[:2], 16) % 64:02x}")
    slots = read_asset(site, reference).get(gram, []) if reference else []
    pages = read_asset(site, index["pages"])
    if slots != sorted(set(slots)) or any(type(slot) is not int or not 0 <= slot < len(pages) for slot in slots):
        raise ValueError("품명 색인의 자료 순서가 올바르지 않습니다.")
    rows = {}
    for slot in slots:
        checksum = pages[slot]
        if not re.fullmatch(r"[a-f0-9]{64}", checksum):
            raise ValueError("품명 색인의 자료 주소가 올바르지 않습니다.")
        for code, name, spans in read_asset(site, [f"targets/browse-rows/{checksum}.json", checksum]):
            status = resolve_proof(((*span, None) for span in spans), day)
            if query in name_key(name) and (mode == "all" or "proof" in status):
                rows.setdefault(code, [code, name, status["state"], status.get("proof"), status.get("last")])
    return {"mode": mode, "pages": len(slots), "complete": True, "rows": list(rows.values())}


def conversion_source(query, day):
    explicit = re.search(r"(?<![0-9])20[0-9]{2}(?![0-9])", query)
    if (explicit[0] if explicit else day[:4]) == "2026":
        return "https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100000268180"
    return "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulId=38049&efYd=0"


def scope_status(query, day, sources, routes):
    by_id = {row["id"]: row for row in sources}
    if "환산지수" in query or "38049" in query.split():
        source = by_id.get("38049")
        if source and source["status"] == "not_collected":
            return {"dependency": "38049", "state": "미수록", "source_id": "38049", "url": conversion_source(query, day)}
    if "치료재료" not in query or "28658" not in by_id:
        return None
    source = by_id["28658"]
    if "전체판" in query and "수록" in query:
        dated = browse_mode(source.get("historical_windows", []), day) == "dated"
        dependency, state = f"material_{day[:6]}_full_edition", "수록" if dated else "미수록"
    elif any(word in query for word in ("상태", "목록", "적용")):
        member = next((row for row in routes if row["namespace"] == "28658" and row.get("scope") == "item"), None)
        if member is None:
            return None
        state = member["state"]
        suffix = f"_{day[:6]}" if state == "시행 중" else ""
        dependency = f"material{suffix}_operational_ledger"
    else:
        return None
    return {"dependency": dependency, "state": state, "source_id": "28658", "url": source["official_url"]}


def resolve_query(site, manifest, text, day, parsed=None):
    direct = exact_rows(site, manifest, text)
    parsed = parsed or parse_query(text)
    parts = parsed["codes"]
    compound = not direct and len(parts) > 1
    normalized = exact_key(text)
    queries = ([(key, exact_rows(site, manifest, key)) for key in parts]
               if not direct and parts != [normalized] and parts else [(normalized, direct)])
    result = {}
    witnesses = []
    for key, raw in queries:
        rows = resolve_rows(raw, day)
        if key == normalized and key != "38049" and FEE_PATTERN.fullmatch(key) and not any(row["namespace"] in {"15021028", "28658", "3074384"} for row in rows):
            rows.append({"namespace": "fee_lookup", "label": key.upper(), "path": manifest["fee_lookup"],
                         "state": "수가기준 공식 조회", "area": "행위"})
        witnesses.extend(row for row in rows if row["namespace"] == "36723" and row.get("code", "").lower() == key)
        for row in rows:
            if assignment := exact_assignment(row, key):
                row["assignment_key"] = assignment
            elif exact_code(row, key):
                row["exact_code"] = True
            identity = target_identity(row)
            if exact_rank(row) >= exact_rank(result.get(identity, {})):
                result[identity] = row
    for alias in parsed["routes"]:
        if alias != normalized:
            for row in resolve_rows(exact_rows(site, manifest, alias), day):
                result.setdefault(target_identity(row), row)
    for witness in witnesses:
        linked = [row for row in exact_rows(site, manifest, witness["label"]) if row["namespace"] == "criterion"]
        for row in resolve_rows(linked, day):
            result.setdefault(target_identity(row), row)
    for context in manifest.get("compound_references", ()):
        terms, codes = context
        if compound and set(terms).issubset(parts):
            for code in codes:
                for row in resolve_rows(exact_rows(site, manifest, code), day):
                    if row["namespace"] == "43592":
                        result.setdefault(target_identity(row), row)
    for row in result.values():
        selective_fields(site, row, day)
    return sorted(result.values(), key=lambda row: ("assignment_key" not in row, not row.get("exact_code"),
                  row["namespace"] == "criterion" and row["state"] == "종료"))
