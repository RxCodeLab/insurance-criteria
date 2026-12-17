import re
from copy import deepcopy

from drug_criteria.contracts.code_tokens import code_tokens, query_has_code
from drug_criteria.contracts.coverage_dates import member_state, parse_date, state_label
from drug_criteria.contracts.lookup_text import lookup_words
from drug_criteria.contracts.ontology_checks import (
    Context, Fail, RESPONSE_SCHEMA, SERIES_ORDER, STATE_RANK, TIER_RANK,
    assignment_for, check_response_contract, feed_availability, known_future, match_is_eligible, missing_feed_reason,
    match_order, match_proof, norm, ranking_spec, relation_source, rendition_locator, sha, supported, title_core, witness_rank,
)
from drug_criteria.contracts.source_authorization import content_hash, require_source_role


_SPEC = ranking_spec()


def _identity(match):
    return {field: match[field] for field in ("series", "item_id", "revision_id")}


def _decorate(row, match):
    identity = _identity(match)
    row["revision_id"] = identity.pop("revision_id")
    row["criterion"] = identity
    return row


def _answer(ctx, request, work, match, proof):
    day = request["date"]
    revision = match["revision_id"]
    inventory = ctx.inventory[(*work, revision)]
    member = ctx.member(inventory, day)
    state = member_state(member, day)
    matched = proof["matched_on"]
    tier = min(supported(ctx, request, matched), key=TIER_RANK.get)
    answer = _decorate({"tier": tier, "state": state, "label": state_label(member, day), "proof": proof}, match)
    if "code" in matched:
        assignment = assignment_for(ctx, matched, (*work, revision), day)
        if "navigation" in assignment:
            answer["navigation"] = assignment["navigation"]
    if "representative_of" in inventory:
        answer["representative_of"] = inventory["representative_of"]
    order = (TIER_RANK[tier], match_order(ctx, tier, matched), STATE_RANK[state],
             -int(member["valid_from"] or 0), SERIES_ORDER.index(work[0]), work[1])
    return order, answer


def _other_editions(ctx, request, displayed):
    day = request["date"]
    labels = _SPEC["labels"]["context_editions"]
    for work, revision in displayed.items():
        focus = ctx.inventory[(*work, revision)]["ledger"].get("valid_from") or day
        for (series, item_id, other), row in ctx.inventory.items():
            if (series, item_id) != work or other == revision:
                continue
            start = row["ledger"].get("valid_from") or day
            role = "replaced" if row["role"] == "replaced" else "future" if start > focus else "prior"
            yield _decorate({"label": labels[role]}, row)


def _eligible(ctx, request, match):
    try:
        return match_is_eligible(ctx, request, match)
    except Fail:
        return False


def _answers(ctx, request, candidates):
    selected = {}
    for match in candidates:
        if match.get("source") not in (None, "lexical"):
            continue
        proof = match_proof(ctx, request, match, "answer", wire=True)
        if proof is None:
            continue
        tiers = supported(ctx, request, proof["matched_on"])
        if not tiers:
            continue
        work = match["series"], match["item_id"]
        rank = witness_rank(ctx, request, match)
        previous = selected.get(work)
        required = bool(match.get("required_exact") or tiers & {"code", "title_alias"})
        if previous is None or rank < previous[0]:
            selected[work] = (rank, required or bool(previous and previous[1]), match, proof)
        elif required:
            selected[work] = (previous[0], True, *previous[2:])
    ranked = [_answer(ctx, request, work, match, proof)
              for work, (_, required, match, proof) in selected.items() if required]
    return [answer for _, answer in sorted(ranked, key=lambda pair: pair[0])]


def _discovery(ctx, request, candidates, answers, displayed):
    rules = _SPEC["discovery"]
    for source in rules["sources_by_mode"][request["mode"]]:
        remaining = rules["graph"]["cap"] if source == "graph" else rules["cap"]
        for match in candidates:
            work = match["series"], match["item_id"]
            revision = match["revision_id"]
            if work in displayed or match.get("source", "lexical") != source:
                continue
            if known_future(ctx.member(ctx.inventory[(*work, revision)], request["date"]), request["date"]):
                continue
            proof = match_proof(ctx, request, match, source, answers, wire=True)
            if proof is not None:
                displayed[work] = revision
                yield _decorate({"source": source, "proof": proof}, match)
                remaining -= 1
                if not remaining:
                    break


def assemble_response(request, trusted, *, relations=None, verified=(), overlay=None):
    parse_date(request["date"])
    relations = {} if relations is None else relations
    ctx = Context(trusted, relations, verified, overlay)
    candidates = [match for match in ctx.matches if _eligible(ctx, request, match)]
    answers = _answers(ctx, request, candidates)
    displayed = {(row["criterion"]["series"], row["criterion"]["item_id"]): row["revision_id"] for row in answers}
    discovery = []
    for row in _discovery(ctx, request, candidates, answers, displayed):
        discovery.append(row)
        if len(discovery) == _SPEC["discovery"]["cap"]:
            break
    missing, outside = feed_availability(ctx, request)
    response = {
        "record": "response", "request": request, "state": "answered" if displayed else "no_match",
        "uncovered_feeds": sorted(missing + outside), "answers": answers, "discovery": discovery,
        "context_editions": list(_other_editions(ctx, request, displayed)), "spec_version": _SPEC["version"],
    }
    if not displayed and (missing or outside):
        response["state"] = "uncovered"
        if missing:
            response["reason"] = missing_feed_reason(ctx, missing)
        else:
            day = request["date"]
            feeds = []
            for name in outside:
                feed = ctx.feeds[name]
                entry = {"feed": name, "window": {"from": feed["first_covered"], "until": feed["verified_through"]}}
                hole = next((hole for hole in feed["holes"] if hole["from"] <= day <= hole["until"]), None)
                if hole is not None:
                    entry["hole"] = {key: hole[key] for key in ("from", "until")}
                feeds.append(entry)
            response["reason"] = {"code": "outside_window", "feeds": feeds}
    response["sections"] = [name for name in _SPEC["sections"]["order"] if response[name]]
    errors = check_response_contract(RESPONSE_SCHEMA, relations, verified, response, trusted,
                                     latest_request=request, overlay=overlay)
    if errors:
        raise ValueError(", ".join(errors))
    return deepcopy(response)


def _response_rendition(row):
    source = row["source"]
    digest = source.get("attachment_sha256") or ""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    parser = source.get("parser_version") or "l1-ledger"
    if row["series"].startswith("mohw_"):
        locator = source.get("locator")
        sequence, ordinal = source.get("sequence"), source.get("attachment_ordinal")
        if isinstance(locator, str) and (parts := locator.split(":", 2)) and len(parts) == 3:
            if parts[0].isdecimal() and parts[1].isdecimal():
                sequence, ordinal = parts[0], int(parts[1])
        if not sequence or not str(sequence).isascii() or not str(sequence).isdigit() or type(ordinal) is not int or ordinal < 1:
            return None
        return {"kind": "mohw", "sequence": str(sequence), "ordinal": ordinal, "sha256": digest, "parser_version": parser}
    locator = source.get("locator")
    if isinstance(locator, dict) and locator:
        return {"kind": "hira", "locator": locator, "sha256": digest, "parser_version": parser}
    return None


def _span_position(text, query):
    if query not in norm(text):
        return None
    chars, offsets = [], []
    for index, char in enumerate(text):
        normalized = norm(char)
        chars.append(normalized)
        offsets.extend([index] * len(normalized))
    start = "".join(chars).find(query)
    if start >= 0:
        return offsets[start], offsets[start + len(query) - 1] + 1
    return 0, len(text)


def _candidate_span(row, rendition, field, text, query):
    bounds = _span_position(text, query)
    if bounds is None:
        return None
    start, end = bounds
    return {"revision_id": row["revision_id"], "rendition": rendition, "field": field,
            "start": start, "end": end, "field_sha256": sha(text), "quote_sha256": sha(text[start:end])}


def _add_grant(trusted, row, rendition, field, role, use, destination, transform):
    source = row["series"]
    try:
        require_source_role(source, role, use)
    except ValueError:
        return None
    grant = {"source": source, "edition": row["revision_id"], "artifact_sha256": rendition["sha256"],
             "locator": rendition_locator(rendition), "field": field, "role": role, "use": use,
             "destination": destination, "transform": transform}
    trusted["grants"].append(grant)
    return content_hash(grant)


def _span_permissions(field):
    return (("body", "snippet", "snippet_view", "excerpt") if field == "text"
            else (field, "result_label", "result_row", "label"))


def _add_evidence(trusted, row, request):
    rendition = _response_rendition(row)
    if rendition is None:
        return False
    identity = _identity(row)
    query = norm(request["query"])
    source = row["source"]
    fields = _ledger_fields(row)
    added = False
    words = set(lookup_words(request["query"])) if row["item_id"] in trusted["lexical_rank"] else set()
    for field, text in fields.items():
        if field == "link":
            continue
        span = _candidate_span(row, rendition, field, text, query)
        exact = span is not None
        if not exact:
            shared = words.intersection(lookup_words(text)) if words else set()
            if not shared:
                continue
            word = min(shared, key=lambda item: (-len(item), item))
            span = _candidate_span(row, rendition, field, text, word)
        role, use, destination, transform = _span_permissions(field)
        grant = _add_grant(trusted, row, rendition, field, role, use, destination, transform)
        if grant:
            match = {**identity, "matched_on": {"field": field, "span": span},
                     "required_exact": exact, "grant_ref": grant}
            if not exact:
                match["source"] = "lexical"
            trusted["matches"].append(match)
            added = True
    assigned = code_tokens(source.get("item") or "") if row["series"] == "mohw_benefit" else ()
    for code in dict.fromkeys(code for code in assigned if query_has_code(request["query"], code)):
        grant = _add_grant(trusted, row, rendition, "code", "assignment", "exact_route", "result_row", "label")
        if not grant:
            continue
        locator = {"item": source["item"], "assignment": rendition_locator(rendition)}
        trusted["assignments"].append({**identity, "code": code, "locator": locator, "rendition": rendition})
        trusted["matches"].append({**identity, "matched_on": {"code": code, "assignment_locator": locator},
                                   "required_exact": True, "grant_ref": grant})
        added = True
    if added:
        _register_rendition(trusted, row, rendition, fields)
    return added


def _relation_span(row, rendition, field, text, quote):
    start = text.find(quote)
    if not quote or start < 0:
        return None
    return {"revision_id": row["revision_id"], "rendition": rendition, "field": field,
            "start": start, "end": start + len(quote), "field_sha256": sha(text), "quote_sha256": sha(quote)}


def _ledger_fields(row):
    source = row["source"]
    text = "" if any(source.get(key) for key in ("merged_from", "restored_lines", "restored_from")) else row.get("text", "")
    return {"title": row["title"], "text": text, "link": source.get("url", "")}


def _register_rendition(trusted, row, rendition, fields):
    key = row["revision_id"], content_hash(rendition)
    trusted["renditions"][key] = {"revision_id": row["revision_id"], "rendition": rendition, "fields": fields}


def _add_relation_evidence(trusted, request, by_revision, by_work, relations, verified):
    query = norm(request["query"])
    works = set()
    for rid in verified:
        relation = relations[rid]
        subject, target = relation["subject"], relation["target"]
        if (relation["kind"] not in _SPEC["graph"]["relation_tier_kinds"]
                or subject["type"] != "revision" or target["type"] != "criterion"):
            continue
        endpoint = target["series"], target["id"]
        target_rows = by_work.get(endpoint, ())
        if not (query == norm(target.get("label", ""))
                or any(query == norm(title_core(row["title"])) for row in target_rows)):
            continue
        identity = subject["series"], subject["item_id"], subject["id"]
        row = by_revision.get(identity)
        if row is None or (rendition := _response_rendition(row)) is None:
            continue
        fields = _ledger_fields(row)
        if not fields["link"]:
            continue
        evidence = next((item for item in relation["evidence"] if item.get("revision_id") == row["revision_id"]
                         and item.get("publication", {}).get("mode") == "본문 게시 가능"
                         and item.get("field") in ("title", "text")
                         and item.get("quote") and item["quote"] in fields[item["field"]]), None)
        if evidence is None:
            continue
        field = evidence["field"]
        edge_span = _relation_span(row, rendition, field, fields[field], evidence["quote"])
        title_span = _relation_span(row, rendition, "title", fields["title"], fields["title"])
        if title_span is None:
            continue
        try:
            edge_source = relation_source(relation["evidence"][0].get("publisher"))
            require_source_role(edge_source, "locator", "relation")
        except (Fail, ValueError):
            continue
        trusted["grants"].append({"source": edge_source, "edition": rid, "artifact_sha256": content_hash(relation),
                                  "locator": {"relation": rid}, "field": "relation", "role": "locator", "use": "relation",
                                  "destination": "result_row", "transform": "label"})
        for name in {"title", "link", field}:
            role, use, destination, transform = _span_permissions(name)
            _add_grant(trusted, row, rendition, name, role, use, destination, transform)
        trusted["matches"].append({**_identity(row), "matched_on": {"relation": rid, "evidence_span": edge_span,
                                                                    "label_span": title_span}, "required_exact": True})
        _register_rendition(trusted, row, rendition, fields)
        works.update((identity[:2], endpoint))
    return works


def _inventory_row(row):
    ledger = {**row["source"], **{key: row[key] for key in ("valid_from", "valid_to", "status")}}
    if ledger.get("start_unknown") and ledger["valid_from"]:
        ledger["known_from"] = ledger["valid_from"]
    if ledger["valid_to"] and not ledger.get("end_unknown"):
        ledger["ended_by"] = "successor"
    successors = ledger.get("unverified_successors", ())
    if successors:
        cutoffs = [entry["effective"] for entry in successors if entry.get("effective")]
        if cutoffs:
            ledger["unverified_from"] = min(cutoffs + ([ledger["unverified_from"]] if ledger.get("unverified_from") else []))
    role = "replaced" if ledger.get("replaced") or ledger["status"] == "replaced" else "operative"
    if ledger.get("observation_kind") or ledger.get("partial"):
        role = "observation"
    return {**_identity(row), "ledger": ledger, "title": row["title"], "role": role}


def criterion_evidence(request, rows, feeds, *, requested_feeds=(), relations=None, verified=(), lexical_rank=(), facets=None):
    trusted = {"feeds": feeds, "requested_feeds": tuple(requested_feeds), "inventory": [], "matches": [],
               "grants": [], "renditions": {}, "assignments": [], "lexical_rank": tuple(lexical_rank)}
    selected_series = request["filters"].get("series") or SERIES_ORDER
    by_revision = {}
    by_work = {}
    works = set()
    for row in rows:
        work = row["series"], row["item_id"]
        by_revision[(*work, row["revision_id"])] = row
        by_work.setdefault(work, []).append(row)
        if row["series"] in selected_series and _add_evidence(trusted, row, request):
            works.add(work)
    works.update(_add_relation_evidence(trusted, request, by_revision, by_work, relations or {}, sorted(verified)))
    ranking = {item_id: rank for rank, item_id in enumerate(lexical_rank)}
    trusted["matches"].sort(key=lambda match: ranking.get(match["item_id"], len(ranking)))
    trusted["renditions"] = list(trusted["renditions"].values())
    trusted["inventory"] = [{**_inventory_row(row), "facets": (facets or {}).get(row["revision_id"], {})}
                            for row in rows if (row["series"], row["item_id"]) in works]
    return trusted
