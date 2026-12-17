import copy
import hashlib
import json
import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path

from jsonschema import Draft202012Validator

from .coverage_dates import member_state, parse_date, proven_state, state_label
from .relations import relation_id, validate as validate_relation
from .source_authorization import SOURCE_POLICY, FieldGrant, compile_field, content_hash, require_source_role


_SPEC = json.loads(Path(__file__).with_name("ranking_spec.json").read_text())
_SORT_ORDER = {entry["key"]: entry["order"] for entry in _SPEC["within_tier"]}
SERIES_SOURCE = {"mohw_drug": "mohw_drug", "mohw_benefit": "mohw_benefit", "hira_drug": "hira_drug",
                 "hira_onc": "hira_onc", "hira_guideline": "hira_guideline", "material": None, "mohw_drug_price": None}
SERIES_ORDER = _SORT_ORDER["series"]
ROLE_FIELDS = {
    "title": r"title",
    "heading": r"heading(\.[0-9]+)*",
    "body": r"text",
    "table": r"tables\.[0-9]+\.cells\.[0-9]+(\.nested\.[0-9]+\.cells\.[0-9]+)*\.text",
    "claim": r"text|tables\.[0-9]+\.cells\.[0-9]+(\.nested\.[0-9]+\.cells\.[0-9]+)*\.text",
    "assignment": r"code",
    "alias": r"alias",
    "name": r"name",
    "locator": r"relation",
    "link": r"link",
}
DESTINATIONS = {
    "result_row": {"verbatim", "label"},
    "snippet_view": {"excerpt"},
    "vector_index": {"embedding"},
    "typed_record": {"typed_value"},
    "target_index": {"reviewed-alias"},
}
FIELD_USE = {"title": ("result_label", "result_row"), "heading": ("result_label", "result_row"),
             "text": ("snippet", "snippet_view"), "tables": ("snippet", "snippet_view")}
TIER_RANK = {tier["id"]: index for index, tier in enumerate(_SPEC["tiers"])}
MATCH_ORDER = {tier["id"]: tier["match_order"] for tier in _SPEC["tiers"]}
STATE_RANK = {state: index for index, state in enumerate(_SORT_ORDER["state"])}
TRAVERSE = {kind for kind, direction in _SPEC["graph"]["traversal"].items() if direction != "reverse_label_only"}
RELATION_TIER = set(_SPEC["graph"]["relation_tier_kinds"])
ROUTE_TOKENS = tuple(sorted((("질좌제", "vaginal", "외용"), ("좌제", "rectal", "외용"), ("질정", "vaginal", "외용"),
                             ("흡입", "inhalation", "외용"), ("관류", "irrigation", "외용"), ("점안", "eye", "외용"),
                             ("점이", "ear", "외용"), ("점비", "nasal", "외용"), ("주사", "injection", "주사")),
                            key=lambda entry: -len(entry[0])))
FORM_ROUTE = {("TB", "내복"): "oral", ("CH", "내복"): "oral", ("CS", "내복"): "oral", ("IJ", "주사"): "injection"}
FIELD_ORDER = {field: index for index, field in enumerate(_SPEC["work_winner"]["proof_order"][1]["order"])}
CODE_FORMATS = (("standard9", r"[0-9]{4}[0-9A-Z]{2}[A-D][0-9A-Z]{2}"), ("legacy8", r"[A-Z][0-9]{7}"))
CHECK_FIELDS = ("maker", "name", "moieties", "route", "form", "strengths")


class Fail(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def need(condition, code):
    if not condition:
        raise Fail(code)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def norm(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def title_core(text):
    return re.sub(r"\s*\(품명\s*[:：].*\)\s*$", "", text)


def next_day(value):
    day = date(int(value[:4]), int(value[4:6]), int(value[6:])) + timedelta(days=1)
    return day.strftime("%Y%m%d")


def rendition_locator(rendition):
    if rendition["kind"] == "mohw":
        return {"sequence": rendition["sequence"], "ordinal": rendition["ordinal"]}
    if rendition["kind"] == "hira":
        return rendition["locator"]
    return {"edition_id": rendition["edition_id"], "attachment": rendition["attachment"]}


def field_family(field):
    return "tables" if field.startswith("tables.") else field.split(".")[0]


def previous_day(value):
    day = date(int(value[:4]), int(value[4:6]), int(value[6:])) - timedelta(days=1)
    return day.strftime("%Y%m%d")


def horizon(feed, day):
    if day is None or "first_covered" not in feed:
        return feed["verified_through"]
    if covers(feed, day):
        return day if feed["historical"] != "verified" else feed["verified_through"]
    if feed["historical"] != "verified":
        seen = [observed for observed in feed.get("observed_days", []) if observed < day]
        return max(seen) if seen else None
    candidate = min(previous_day(day), feed["verified_through"])
    moved = True
    while moved:
        moved = False
        for hole in feed["holes"]:
            if hole["from"] <= candidate <= hole["until"]:
                candidate, moved = previous_day(hole["from"]), True
    return candidate if candidate >= feed["first_covered"] else None


def expected_member(series, ledger, feed, day=None):
    if ledger.get("observation_kind") or ledger.get("partial") or ledger.get("replaced"):
        return None
    segments = ledger.get("segments")
    start = ledger.get("known_from") if ledger.get("start_unknown") else ledger.get("valid_from")
    if start is None and not segments:
        return None
    checked = horizon(feed, day)
    proof = [{"checked_through": checked}] if checked else []
    unverified = ledger.get("unverified_from")
    if ledger.get("snapshot"):
        return {"kind": "snapshot", "valid_from": start, "valid_to": None, "unverified_from": None, "proof": proof}
    if ledger.get("grace_until"):
        stop = next_day(ledger["grace_until"])
        if ledger.get("successor_from") and ledger["successor_from"] < stop:
            stop = ledger["successor_from"]
        return {"kind": "operative", "valid_from": start, "valid_to": None, "unverified_from": unverified,
                "proof": proof, "intervals": [[start, stop], [stop, None, "ended"]]}
    if ledger.get("status") == "deleted":
        return {"kind": "deletion", "valid_from": start, "valid_to": None, "unverified_from": unverified, "proof": proof}
    member = {"kind": "operative", "valid_from": start, "valid_to": ledger.get("valid_to"),
              "unverified_from": unverified, "proof": proof}
    if ledger.get("applies_from") and ledger.get("applies_basis") == "care_date":
        member["valid_from"] = ledger["applies_from"]
    if ledger.get("start_unknown"):
        member.update(earlier_unknown=True, known_from=ledger["known_from"])
    end = member["valid_to"]
    if segments:
        member.update(valid_from=min(segment[0] for segment in segments), valid_to=None,
                      intervals=[list(segment) for segment in segments])
    elif end and ledger.get("ended_by") in ("deletion", "successor"):
        member.update(valid_to=None, intervals=[[member["valid_from"], end], [end, None, "ended"]])
    elif ledger.get("end_unknown") or (end and series == "hira_guideline"):
        member.update(valid_to=None, intervals=[[member["valid_from"], end]])
    if ledger.get("conflicts"):
        member["conflicts"] = [list(conflict) for conflict in ledger["conflicts"]]
    return member


def covers(feed, day):
    if not feed["first_covered"] <= day <= feed["verified_through"]:
        return False
    if any(hole["from"] <= day <= hole["until"] for hole in feed["holes"]):
        return False
    return feed["historical"] == "verified" or day in feed.get("observed_days", [])


def adapted_member(series, ledger, feed, day):
    member = expected_member(series, ledger, feed, day)
    if member is None or day is None or "first_covered" not in feed or covers(feed, day):
        return member
    if member_state(member, day) == _SPEC["date_adapter"]["uncovered_member_state"]:
        return member
    return {**member, "kind": "snapshot", "proof": []}


def active_runs(member):
    if member["kind"] != "operative":
        return []
    if member.get("intervals"):
        return [run for run in member["intervals"] if len(run) == 2]
    return [[member["valid_from"], member["valid_to"]]]


def operative_or_proven(member, day):
    state = member_state(member, day)
    if state == "시행 중":
        return True
    proven = proven_state(member, day) if state == "해당일 확인 불가" else None
    return bool(proven) and proven[0] == "시행 중"


def value_token(fact, value):
    if fact == "patient_share":
        return value["percent"], "%"
    if fact == "ceiling":
        return value["amount"], value["unit"]
    if fact == "quantity_limit":
        return value["count"], value["unit"]
    if fact == "price_basis" and value.get("amount"):
        return value["amount"], value.get("unit", "")
    return None


def token_in(text, token):
    number, unit = token
    return re.search(rf"(?<![0-9.]){re.escape(number)}(?![0-9.])\s*{re.escape(unit)}", text) is not None


def proof_key(matched):
    if "code" in matched:
        return f"code:{matched['code']}"
    if "alias_id" in matched:
        return f"alias:{matched['alias_id']}"
    if "relation" in matched:
        return f"relation:{matched['relation']}"
    span = matched["span"]
    return f"{content_hash(span['rendition'])}:{span['field']}:{span['start']}:{span['end']}"


class Context:
    def __init__(self, raw, corpus, verified, overlay=None):
        self.raw = raw
        self.overlay = (overlay or {}).get("roles", {}) if raw.get("policy_overlay") == "vector" else {}
        self.corpus = corpus
        self.pinned = corpus
        for rid, patch in raw.get("relation_patch", {}).items():
            changed = copy.deepcopy(corpus[rid])
            changed["attributes"].update(patch.get("attributes", {}))
            self.corpus = {**self.corpus, rid: changed}
        self.verified = verified
        self.feeds = raw.get("feeds", {})
        self.rows = raw.get("inventory", [])
        self.inventory = {(row["series"], row["item_id"], row["revision_id"]): row for row in self.rows}
        self.renditions = {(content_hash(entry["rendition"]), entry["revision_id"]): entry
                           for entry in raw.get("renditions", [])}
        self.grants = {content_hash(grant): grant for grant in raw.get("grants", [])}
        self.matches = raw.get("matches", [])
        self.aliases = {alias["id"]: alias for alias in raw.get("aliases", [])}
        self.assignments = raw.get("assignments", [])
        self.branch_facts = raw.get("branch_facts", [])
        self.catalogue = set(raw.get("catalogue", []))
        self.sources = raw.get("sources", [])
        self.records = raw.get("records", {})
        self.registered = raw.get("registered", [])
        self.alias_reviews = raw.get("alias_reviews", {})

    def rendition(self, rendition, revision_id):
        if revision_id is not None:
            return self.renditions.get((content_hash(rendition), revision_id))
        found = [entry for (digest, _), entry in self.renditions.items() if digest == content_hash(rendition)]
        return found[0] if len(found) == 1 else None

    def grant(self, ref, *, source, field, use, destination, edition=None, rendition=None, locator=None,
              artifact=None):
        grant = self.grants.get(ref)
        need(grant is not None, "grant_missing")
        entry = SOURCE_POLICY.get(grant["source"])
        need(isinstance(entry, dict) and isinstance(entry.get("roles"), dict), "grant_denied")
        need(source is not None and grant["source"] == source, "grant_series")
        pattern = ROLE_FIELDS.get(grant["role"])
        need(pattern is not None and re.fullmatch(pattern, field) and grant["field"] == field, "grant_field")
        try:
            require_source_role(grant["source"], grant["role"], use)
        except ValueError:
            need(use == "vector" and use in self.overlay.get(grant["source"], {}).get(grant["role"], ()),
                 "grant_denied")
        need(grant["use"] == use, "grant_use")
        if edition is not None:
            need(grant["edition"] == edition, "grant_rendition")
        if rendition is not None:
            need(grant["artifact_sha256"] == rendition["sha256"]
                 and grant["locator"] == rendition_locator(rendition), "grant_rendition")
        if locator is not None:
            need(grant["locator"] == locator, "grant_rendition")
        if artifact is not None:
            need(grant["artifact_sha256"] == artifact, "grant_rendition")
        need(grant["destination"] == destination, "grant_destination")
        need(grant["transform"] in DESTINATIONS.get(destination, ()), "grant_transform")
        return grant

    def compiled(self, grant, value):
        entry = SOURCE_POLICY[grant["source"]]
        try:
            field_grant = FieldGrant(grant["source"], grant["edition"], grant["artifact_sha256"], grant["locator"],
                                     entry.get("owner") or entry.get("reuse"),
                                     entry.get("attribution") or entry.get("reuse"),
                                     frozenset({grant["use"]}), frozenset({grant["transform"]}))
            result = compile_field(value, use=grant["use"], transform=grant["transform"], grants=[field_grant])
        except (ValueError, TypeError):
            raise Fail("receipt_compile")
        need(result[0] == content_hash(value) and result[3][0][1:4] == [grant["edition"], grant["artifact_sha256"],
                                                                     grant["locator"]], "receipt_compile")
        return result

    def receipt(self, refs, parts):
        need(isinstance(refs, list) and refs, "receipt_required")
        for ref in refs:
            need(ref in self.grants, "grant_missing")
        emitted, used = [], set()
        for part in parts:
            part = dict(part)
            value = part.pop("value")
            options = [ref for ref in refs if self.grants[ref]["field"] == part["field"]
                       and self.grants[ref]["use"] == part["use"]]
            need(options, "receipt_incomplete")
            emitted.append(self.compiled(self.grant(options[0], **part), value))
            used.add(options[0])
        need(used == set(refs), "receipt_extra")
        return emitted

    def span(self, span, revision_id):
        need(span["revision_id"] == revision_id, "span_revision")
        entry = self.rendition(span["rendition"], span["revision_id"])
        need(entry is not None and entry["revision_id"] == span["revision_id"], "span_rendition")
        text = entry["fields"].get(span["field"])
        need(text is not None and sha(text) == span["field_sha256"], "span_field")
        need(0 <= span["start"] < span["end"] <= len(text), "span_bounds")
        piece = text[span["start"]:span["end"]]
        need(sha(piece) == span["quote_sha256"], "span_quote")
        lineage = span.get("lineage")
        if lineage:
            pieces = []
            for part in lineage:
                source = self.rendition(part["rendition"], part.get("revision_id"))
                need(source is not None, "lineage_rendition")
                body = source["fields"].get(part["field"])
                need(body is not None and sha(body) == part["field_sha256"]
                     and 0 <= part["start"] < part["end"] <= len(body)
                     and sha(body[part["start"]:part["end"]]) == part["quote_sha256"], "lineage_piece")
                pieces.append(body[part["start"]:part["end"]])
            need("".join(pieces) == piece, "lineage_text")
        return piece

    def field_text(self, span):
        entry = self.rendition(span["rendition"], span["revision_id"])
        return entry["fields"][span["field"]]

    def branch_of(self, span):
        entry = self.rendition(span["rendition"], span["revision_id"])
        regions = [region for region in entry.get("branches", {}).get(span["field"], [])
                   if region["start"] <= span["start"] and span["end"] <= region["end"]]
        return max(regions, key=lambda region: len(region["path"]))["path"] if regions else []

    def member(self, row, day=None):
        feed = self.feeds.get(row.get("feed", row["series"]))
        need(feed is not None, "feed_unknown")
        return adapted_member(row["series"], row["ledger"], feed, day)

    def member_row(self, series, item_id, revision_id):
        row = self.inventory.get((series, item_id, revision_id))
        need(row is not None, "not_in_inventory")
        return row

    def operative_edition(self, series, item_id, day):
        rows = [(row, self.member(row, day)) for row in self.rows
                if (row["series"], row["item_id"]) == (series, item_id) and row["role"] == "operative"]
        rows = [(row, member) for row, member in rows if member is not None]
        if not rows:
            return None
        def edition_rank(pair):
            row, member = pair
            start = int(member["valid_from"] or 0)
            state = member_state(member, day)
            if state == "시행 중":
                return (0, -start, row["revision_id"])
            if operative_or_proven(member, day):
                return (1, -start, row["revision_id"])
            if start <= int(day):
                return (2, -start, row["revision_id"])
            return (3, start, row["revision_id"])

        return min(rows, key=edition_rank)[0]["revision_id"]

    def source_text(self, grant):
        for entry in self.sources:
            if entry["source"] == grant["source"] and entry["locator"] == grant["locator"] \
                    and entry["field"] == grant["field"]:
                return entry["text"]
        return None


def check_delivery(response, latest_request):
    return all(response["request"][key] == latest_request[key] for key in _SPEC["request_identity"]["fields"])


def check_response_contract(schema, corpus, verified, response, raw, *, latest_request, overlay=None):
    errors = list(Draft202012Validator(schema).iter_errors(response))
    if errors:
        return ["schema:" + "/".join(map(str, error.absolute_path)) for error in errors]
    request = response["request"]
    identity_fields = _SPEC["request_identity"]["fields"][:-1]
    validation_input = {**raw, "latest": {"identity": [request[key] for key in identity_fields],
                                         "generation": request["generation"]}}
    ctx = Context(validation_input, corpus, verified, overlay)
    try:
        codes = check_response(ctx, response)
        if codes:
            return codes
        for row in response["answers"] + response["discovery"]:
            check_wire_row(ctx, row)
        sections = [key for key in _SPEC["sections"]["order"] if response[key]]
        need(response["sections"] == sections, "section_order")
        if response["state"] == "uncovered":
            feeds = [item["feed"] for item in response["reason"]["feeds"]]
            need(len(feeds) == len(set(feeds)) and set(feeds) == set(response["uncovered_feeds"]), "uncovered_feeds")
        if not check_delivery(response, latest_request):
            codes.append("stale_generation")
        return codes
    except Fail as failure:
        return [failure.code]


def check_wire_row(ctx, row):
    proof = row["proof"]
    matched = proof["matched_on"]
    key = (proof["series"], proof["item_id"], proof["revision_id"])
    if "code" in matched:
        assignment = next((entry for entry in ctx.assignments
                           if (entry["series"], entry["item_id"], entry["revision_id"]) == key
                           and entry["code"] == matched["code"]
                           and entry["locator"] == matched["assignment_locator"]), None)
        need(assignment is not None and proof["rendition"] == assignment["rendition"], "proof_rendition")
        expected = assignment.get("navigation")
        need(row.get("navigation") == expected, "navigation_assignment")
        if expected is not None:
            need(expected["matched_code"] == matched["code"], "navigation_assignment")
        return
    if "alias_id" in matched:
        alias = ctx.aliases[matched["alias_id"]]
        grant = ctx.grants[alias["grant_ref"]]
        need(grant["artifact_sha256"] == proof["rendition"]["sha256"]
             and grant["locator"] == rendition_locator(proof["rendition"]), "proof_rendition")
        return
    span = matched.get("span") or matched["label_span"]
    need(proof["rendition"] == span["rendition"], "proof_rendition")


def supported(ctx, request, matched):
    query = request["query"]
    if "code" in matched:
        return {"code"} if matched["code"] in query.split() else set()
    if "alias_id" in matched:
        alias = ctx.aliases.get(matched["alias_id"])
        return {"title_alias"} if alias and norm(alias["name"]) == norm(query) else set()
    if "relation" in matched:
        return {"relation"}
    entry = ctx.rendition(matched["span"]["rendition"], matched["span"]["revision_id"])
    if entry is None or matched["span"]["field"] not in entry["fields"]:
        return set()
    text = entry["fields"][matched["span"]["field"]]
    piece = text[matched["span"]["start"]:matched["span"]["end"]]
    tiers = set()
    if norm(query) in norm(piece):
        tiers.add("phrase")
        if matched["span"]["field"] == "title" and norm(query) == norm(title_core(text)):
            tiers.add("title_alias")
    return tiers


def eligible_matches(ctx, request, key):
    operative = ctx.operative_edition(*key, request["date"])
    return [match for match in ctx.matches if (match["series"], match["item_id"]) == key
            and match["revision_id"] == operative]


def best_tier(ctx, request, key):
    ranks = [TIER_RANK[tier] for match in eligible_matches(ctx, request, key)
             for tier in supported(ctx, request, match["matched_on"])]
    return min(ranks) if ranks else None


def match_order(ctx, tier, matched):
    order = MATCH_ORDER[tier]
    if not order:
        return 0
    kind = next((entry.get("match_kind") for entry in ctx.matches if entry["matched_on"] == matched), None)
    if kind is None:
        kind = "other_field" if tier == "phrase" and matched.get("field") != "title" and "alias_id" not in matched else order[0]
    need(kind in order, "match_kind")
    return order.index(kind)


def witness_rank(ctx, request, match):
    tiers = supported(ctx, request, match["matched_on"])
    tier = min((TIER_RANK[name] for name in tiers), default=len(TIER_RANK))
    matched = match["matched_on"]
    span = matched.get("span") or matched.get("evidence_span")
    if span is None:
        return (tier, -1, -1, -1, proof_key(matched))
    return (tier, FIELD_ORDER[field_family(span["field"])], span["start"], span["end"], proof_key(matched))


def winner(ctx, request, key):
    pool = eligible_matches(ctx, request, key)
    return min(pool, key=lambda match: witness_rank(ctx, request, match)) if pool else None


def relation_parts(ctx, relation, matched, evidence_series, evidence_revision, reached_series, reached_revision):
    publisher = relation["evidence"][0].get("publisher")
    edge_source = "mohw_relation" if publisher == "보건복지부" else "hira_relation"
    evidence = matched["evidence_span"]
    use, destination = FIELD_USE[field_family(evidence["field"])]
    label = matched["label_span"]
    pinned = ctx.pinned.get(relation["id"])
    need(pinned is not None, "graph_unknown")
    return [
        {"source": edge_source, "field": "relation", "use": "relation", "destination": "result_row",
         "locator": {"relation": relation["id"]}, "edition": relation["id"], "artifact": content_hash(pinned),
         "value": relation["id"]},
        {"source": SERIES_SOURCE.get(evidence_series), "field": evidence["field"], "use": use,
         "destination": destination, "edition": evidence_revision, "rendition": evidence["rendition"],
         "value": evidence["quote_sha256"]},
        {"source": SERIES_SOURCE.get(reached_series), "field": "title", "use": "result_label",
         "destination": "result_row", "edition": reached_revision, "rendition": label["rendition"],
         "value": label["quote_sha256"]},
        {"source": SERIES_SOURCE.get(reached_series), "field": "link", "use": "result_label",
         "destination": "result_row", "edition": reached_revision, "rendition": label["rendition"],
         "value": [reached_series, reached_revision]},
    ]


def relation_record(ctx, rid):
    relation = ctx.corpus.get(rid)
    need(relation is not None, "graph_unknown")
    need(relation["review"]["status"] == "confirmed" and rid in ctx.verified, "graph_unpublished")
    try:
        validate_relation(copy.deepcopy(relation))
    except ValueError:
        raise Fail("relation_invalid")
    return relation


def check_evidence_span(ctx, relation, matched, revision_id):
    piece = ctx.span(matched["evidence_span"], revision_id)
    need(any(item.get("revision_id") == revision_id and item.get("quote") == piece
             for item in relation["evidence"]), "evidence_span")


def in_interval(interval, day):
    return interval.get("start") is not None and interval["start"] <= day and (
        interval.get("end") is None or day < interval["end"])


def check_edge(ctx, relation, seed_span, day):
    scope = relation["attributes"].get("scope", {}).get("branch")
    if scope:
        need(seed_span is not None and ctx.branch_of(seed_span)[:len(scope)] == scope, "graph_scope")
    need(in_interval(relation["interval"], day), "graph_interval")


def check_relation_answer(ctx, request, relation, matched, series, item_id, revision_id):
    day = request["date"]
    need(relation["kind"] in RELATION_TIER, "relation_kind")
    subject, target = relation["subject"], relation["target"]
    need(subject["type"] == "revision" and (subject["series"], subject["item_id"], subject["id"])
         == (series, item_id, revision_id), "relation_subject")
    names = {norm(str(target.get(key))) for key in ("id", "value", "label") if target.get(key)}
    need(norm(request["query"]) in names, "relation_target")
    check_edge(ctx, relation, matched["evidence_span"], day)
    need(operative_or_proven(ctx.member(ctx.member_row(series, item_id, revision_id), day), day), "relation_endpoint")
    if target["type"] == "criterion":
        reached = ctx.operative_edition(target["series"], target["id"], day)
        need(reached is not None and member_state(ctx.member(
            ctx.member_row(target["series"], target["id"], reached), day), day) == "시행 중", "relation_endpoint")
    check_evidence_span(ctx, relation, matched, revision_id)
    ctx.span(matched["label_span"], revision_id)
    need(matched["label_span"]["field"] == "title", "span_field")


def check_graph(ctx, request, relation, matched, series, item_id, revision_id, answers):
    day = request["date"]
    need(relation["kind"] in TRAVERSE, "graph_kind")
    subject, target = relation["subject"], relation["target"]
    if relation["kind"] == "succeeds":
        pairs = [(subject, target), (target, subject)]
        seeds = [answer for near, far in pairs if far["type"] == "criterion" and near["type"] == "criterion"
                 and (far["series"], far["id"]) == (series, item_id)
                 for answer in answers
                 if (answer["criterion"]["series"], answer["criterion"]["item_id"]) == (near["series"], near["id"])]
    else:
        seeds = [answer for answer in answers
                 if subject["type"] == "revision" and target["type"] == "criterion"
                 and (target["series"], target["id"]) == (series, item_id)
                 and answer["revision_id"] == subject["id"]
                 and (answer["criterion"]["series"], answer["criterion"]["item_id"])
                 == (subject["series"], subject["item_id"])]
    need(seeds, "graph_direction")
    seed = seeds[0]
    seed_key = (seed["criterion"]["series"], seed["criterion"]["item_id"], seed["revision_id"])
    need(operative_or_proven(ctx.member(ctx.member_row(*seed_key), day), day), "graph_seed")
    matched_seed = seed["proof"]["matched_on"]
    check_edge(ctx, relation, matched_seed.get("span") or matched_seed.get("evidence_span"), day)
    need(ctx.operative_edition(series, item_id, day) == revision_id, "graph_edition")
    need(member_state(ctx.member(ctx.member_row(series, item_id, revision_id), day), day) == "시행 중", "graph_endpoint")
    check_evidence_span(ctx, relation, matched, seed_key[2])
    ctx.span(matched["label_span"], revision_id)
    need(matched["label_span"]["field"] == "title", "span_field")
    return seed_key


def check_proof(ctx, request, proof, series, item_id, revision_id, row_kind, answers):
    need((proof["series"], proof["item_id"], proof["revision_id"]) == (series, item_id, revision_id), "proof_revision")
    matched = proof["matched_on"]
    source = SERIES_SOURCE.get(series)
    if "relation" in matched:
        need(row_kind in ("graph", "answer"), "proof_kind")
        need("receipt" in proof, "receipt_required")
        relation = relation_record(ctx, matched["relation"])
        if row_kind == "graph":
            seed = check_graph(ctx, request, relation, matched, series, item_id, revision_id, answers)
            parts = relation_parts(ctx, relation, matched, seed[0], seed[2], series, revision_id)
        else:
            check_relation_answer(ctx, request, relation, matched, series, item_id, revision_id)
            parts = relation_parts(ctx, relation, matched, series, revision_id, series, revision_id)
        ctx.receipt(proof["receipt"], parts)
    elif "span" in matched:
        need(row_kind in ("answer", "lexical", "semantic"), "proof_kind")
        need("grant_ref" in proof, "receipt_required")
        need(matched["field"] == matched["span"]["field"], "span_field")
        text = ctx.span(matched["span"], revision_id)
        if row_kind == "semantic":
            use, destination = "vector", "vector_index"
        else:
            need(norm(request["query"]) in norm(text), "query_absent")
            use, destination = FIELD_USE[field_family(matched["field"])]
        grant = ctx.grant(proof["grant_ref"], source=source, field=matched["field"], use=use, destination=destination,
                          edition=revision_id, rendition=matched["span"]["rendition"])
        ctx.compiled(grant, text)
    elif "code" in matched:
        need(row_kind == "answer", "proof_kind")
        need("grant_ref" in proof, "receipt_required")
        need(matched["code"] in request["query"].split(), "code_unproven")
        assignment = next((entry for entry in ctx.assignments
                           if (entry["code"], entry["series"], entry["item_id"], entry["revision_id"])
                           == (matched["code"], series, item_id, revision_id)
                           and entry["locator"] == matched["assignment_locator"]), None)
        need(assignment is not None, "code_unproven")
        grant = ctx.grant(proof["grant_ref"], source=source, field="code", use="exact_route", destination="result_row",
                          edition=revision_id, rendition=assignment["rendition"])
        ctx.compiled(grant, matched["code"])
    else:
        need(row_kind == "answer", "proof_kind")
        need("grant_ref" in proof, "receipt_required")
        alias = ctx.aliases.get(matched["alias_id"])
        need(alias is not None and alias["resolves_to"] == {"type": "criterion", "id": f"{series}:{item_id}"}
             and norm(alias["name"]) == norm(request["query"]), "alias_unproven")
        need(proof["grant_ref"] == alias["grant_ref"], "alias_grant")
        check_alias_source(ctx, alias)
    need(any(match["series"] == series and match["item_id"] == item_id and match["revision_id"] == revision_id
             and match["matched_on"] == matched for match in ctx.matches), "proof_unmatched")


def check_alias_source(ctx, alias):
    need(ctx.alias_reviews.get(alias["id"]) == alias["resolves_to"], "alias_target")
    grant = ctx.grant(alias["grant_ref"], source=ctx.grants.get(alias["grant_ref"], {}).get("source"), field="name",
                      use="target-name", destination="target_index")
    text = ctx.source_text(grant)
    need(text is not None and norm(alias["name"]) in norm(text), "alias_unsourced")
    ctx.compiled(grant, alias["name"])


def row_filters(ctx, request, key, row, state):
    filters = request["filters"]
    need(key[0] in (filters.get("series") or SERIES_SOURCE), "filter_series")
    if filters.get("kinds"):
        need(row.get("work_kind") in filters["kinds"], "filter_kind")
    if filters.get("state") and state is not None:
        need(state in filters["state"], "filter_state")


def response_state(ctx, record, requested, outside):
    rows = record["answers"] + record["discovery"]
    state = record["state"]
    day = record["request"]["date"]
    if state == "uncovered":
        if rows:
            return ["uncovered_rows"]
        if not outside:
            return ["uncovered_window"]
        listed = {entry["feed"]: entry for entry in record["reason"]["feeds"]}
        if set(listed) != set(outside):
            return ["uncovered_feeds"]
        for name in outside:
            feed, entry = ctx.feeds[name], listed[name]
            if entry["window"] != {"from": feed["first_covered"], "until": feed["verified_through"]}:
                return ["uncovered_feeds"]
            holes = [hole for hole in feed["holes"] if hole["from"] <= day <= hole["until"]]
            if entry.get("hole") not in (holes or [None]):
                return ["uncovered_window"]
        return []
    if state == "answered":
        if not rows:
            return ["state_answered_empty"]
        if sorted(record.get("uncovered_feeds", [])) != sorted(outside):
            return ["uncovered_feeds"]
        return []
    if rows:
        return ["state_no_match_rows"]
    return ["no_match_uncovered"] if outside else []


def check_response(ctx, record):
    request = record["request"]
    day = request["date"]
    try:
        parse_date(day)
    except ValueError:
        return ["invalid_date"]
    codes = []
    latest = ctx.raw.get("latest")
    if latest is None:
        codes.append("latest_missing")
    requested = request["filters"].get("series") or sorted(key for key in ctx.feeds if key in SERIES_SOURCE)
    if any(name not in ctx.feeds for name in requested):
        return codes + ["feed_unknown"]
    outside = [name for name in requested if not covers(ctx.feeds[name], day)]
    codes += response_state(ctx, record, requested, outside)
    seen, failed, order = [], set(), []
    for answer in record["answers"]:
        key = (answer["criterion"]["series"], answer["criterion"]["item_id"])
        try:
            need(key not in seen, "answer_duplicate")
            seen.append(key)
            row = ctx.member_row(*key, answer["revision_id"])
            row_filters(ctx, request, key, row, None)
            member = ctx.member(row, day)
            need(member is not None, "replaced_answer" if row["role"] == "replaced" else "observation_answer")
            need(ctx.operative_edition(*key, day) == answer["revision_id"], "edition_not_operative")
            need(member_state(member, day) == answer["state"], "date_state")
            need(state_label(member, day) == answer["label"], "state_label")
            row_filters(ctx, request, key, row, answer["state"])
            check_proof(ctx, request, answer["proof"], *key, answer["revision_id"], "answer", record["answers"])
            need(answer["tier"] in supported(ctx, request, answer["proof"]["matched_on"]), "tier_proof")
            need(best_tier(ctx, request, key) == TIER_RANK[answer["tier"]], "tier_not_highest")
            order.append((TIER_RANK[answer["tier"]], match_order(ctx, answer["tier"], answer["proof"]["matched_on"]),
                          STATE_RANK[answer["state"]], -int(member["valid_from"] or 0),
                          SERIES_ORDER.index(key[0]), key[1]))
        except Fail as failure:
            failed.add(key)
            codes.append(failure.code)
    if [entry[0] for entry in order] != sorted(entry[0] for entry in order):
        codes.append("tier_order")
    elif order != sorted(order):
        codes.append("answer_order")
    for found in record["discovery"]:
        key = (found["criterion"]["series"], found["criterion"]["item_id"])
        try:
            need(key not in seen, "discovery_duplicate")
            seen.append(key)
            need(found["source"] in _SPEC["discovery"]["sources_by_mode"][request["mode"]], "semantic_mode")
            row = ctx.member_row(*key, found["revision_id"])
            row_filters(ctx, request, key, row, None)
            member = ctx.member(row, day)
            need(member is not None, "discovery_not_member")
            state = member_state(member, day)
            need(state != "시행 전", "discovery_future")
            if found["source"] == "semantic":
                need(operative_or_proven(member, day), "semantic_ineligible")
            row_filters(ctx, request, key, row, state)
            check_proof(ctx, request, found["proof"], *key, found["revision_id"], found["source"], record["answers"])
        except Fail as failure:
            failed.add(key)
            codes.append(failure.code)
    displayed = {(row["criterion"]["series"], row["criterion"]["item_id"]): row["revision_id"]
                 for row in record["answers"] + record["discovery"]}
    context_seen = set()
    for edition in record["context_editions"]:
        key = (edition["criterion"]["series"], edition["criterion"]["item_id"])
        member_key = (*key, edition["revision_id"])
        row = ctx.inventory.get(member_key)
        if row is None:
            codes.append("context_unknown")
        elif key not in displayed:
            codes.append("context_foreign")
        elif key not in failed and (displayed[key] == edition["revision_id"] or member_key in context_seen):
            codes.append("context_duplicate")
        else:
            focus = ctx.inventory.get((*key, displayed[key]))
            start = row["ledger"].get("valid_from") or day
            focus_start = focus["ledger"].get("valid_from") if focus else day
            role = "replaced" if row["role"] == "replaced" else "future" if start > (focus_start or day) else "prior"
            if edition["label"] != _SPEC["labels"]["context_editions"][role]:
                codes.append("context_label")
        context_seen.add(member_key)
    answered = {(a["criterion"]["series"], a["criterion"]["item_id"]): a for a in record["answers"]}
    discovered = {(d["criterion"]["series"], d["criterion"]["item_id"]) for d in record["discovery"]}
    required = []
    for match in ctx.matches:
        key = (match["series"], match["item_id"])
        if key in failed:
            continue
        if request["mode"] == "lexical_only" and match.get("source") == "semantic":
            continue
        row = ctx.inventory.get((*key, match["revision_id"]))
        if row is not None and (row["ledger"].get("valid_from") or day) > day and (
                ctx.operative_edition(*key, day) != match["revision_id"]):
            continue
        if match.get("required_exact"):
            if key not in required:
                required.append(key)
        elif key not in set(answered) | discovered:
            codes.append("match_missing")
    for key in required:
        answer = answered.get(key)
        if answer is None:
            codes.append("exact_demoted" if key in discovered else "match_missing")
            continue
        best = winner(ctx, request, key)
        tiers = supported(ctx, request, best["matched_on"]) if best else set()
        best_tier_name = min(tiers, key=TIER_RANK.get) if tiers else None
        if best is None or (answer["revision_id"], proof_key(answer["proof"]["matched_on"]), answer["tier"]) != (
                best["revision_id"], proof_key(best["matched_on"]), best_tier_name):
            codes.append("required_mismatch")
    identity = [request[name] for name in _SPEC["request_identity"]["fields"][:-1]]
    if latest is not None and (request["generation"] != latest["generation"] or identity != latest["identity"]):
        codes.append("stale_generation")
    return codes


def check_branch_fact(ctx, record):
    source = SERIES_SOURCE.get(record["criterion"]["series"])
    span = record["span"]
    ctx.grant(record["grant_ref"], source=source, field=span["field"], use="typed_evidence",
              destination="typed_record", edition=record["revision_id"], rendition=span["rendition"])
    text = ctx.span(span, record["revision_id"])
    row = ctx.inventory.get((record["criterion"]["series"], record["criterion"]["item_id"], record["revision_id"]))
    need(row is not None, "fact_work")
    member = ctx.member(row)
    need(member is not None, "fact_work")
    runs = active_runs(member)
    derived = ctx.branch_of(span)
    need(span.get("branch", derived) == derived, "branch_derived")
    parent = record.get("inherits_from")
    if parent is not None:
        need(record["branch"][:len(parent)] == parent and len(parent) < len(record["branch"])
             and derived == parent, "branch_scope")
        need(any(other["criterion"] == record["criterion"] and other["revision_id"] == record["revision_id"]
                 and other["fact"] == record["fact"] and other["branch"] == parent and other["value"] == record["value"]
                 for other in ctx.branch_facts), "inherit_missing")
    else:
        need(derived == record["branch"], "branch_scope")
    interval = record["interval"]
    need(interval["start"] is None or interval["end"] is None or interval["start"] < interval["end"], "interval_order")
    cap = member.get("unverified_from")
    need(interval["start"] is not None and any(
        interval["start"] >= run[0] and (run[1] is None or (interval["end"] is not None and interval["end"] <= run[1]))
        for run in runs) and (cap is None or (interval["end"] is not None and interval["end"] <= cap)), "fact_interval")
    token = value_token(record["fact"], record["value"])
    if token is not None:
        need(token_in(text, token), "value_not_in_span")
    elif record["fact"] == "unresolved_reference":
        need(record["value"]["cited_text"] in text, "value_not_in_span")
    carried = record.get("carried_from")
    if carried is not None:
        earlier = ctx.inventory.get((record["criterion"]["series"], record["criterion"]["item_id"], carried["revision_id"]))
        earlier_member = ctx.member(earlier) if earlier is not None else None
        need(earlier_member is not None and (earlier_member["valid_from"] or "") < member["valid_from"], "carry_edition")
        ctx.grant(carried["grant_ref"], source=source, field=carried["span"]["field"], use="typed_evidence",
                  destination="typed_record", edition=carried["revision_id"], rendition=carried["span"]["rendition"])
        previous = ctx.span(carried["span"], carried["revision_id"])
        need(token is None or token_in(previous, token), "carry_value")


def check_alias(ctx, record):
    check_alias_source(ctx, record)
    need(all(canary["must_not_resolve_to"] != record["resolves_to"] for canary in record["canaries"]), "canary_self")


def code_format(code):
    return next((name for name, pattern in CODE_FORMATS if re.fullmatch(pattern, code)), "other")


def expected_route(raw):
    name, present = raw["name"], []
    for token, route, billing in ROUTE_TOKENS:
        if token in name:
            present.append((route, billing))
            name = name.replace(token, " ")
    agreeing = [route for route, billing in present if billing == raw["injcPthNm"]]
    if agreeing:
        return agreeing[0], False
    code = raw["ingredient_code"]
    form = code[7:9] if code_format(code) == "standard9" else None
    if (form, raw["injcPthNm"]) in FORM_ROUTE:
        return FORM_ROUTE[(form, raw["injcPthNm"])], False
    return "unknown", True


def check_product(ctx, record):
    raw = record["raw"]
    need(record["billing_route"] == raw["injcPthNm"], "billing_route")
    route, review = expected_route(raw)
    need(record["clinical_route"] == route, "clinical_route")
    need(bool(record.get("route_review")) == review, "route_review")
    fmt = code_format(raw["ingredient_code"])
    need(record["code_format"] == fmt, "code_format")
    need(record["form"] == (raw["ingredient_code"][7:9] if fmt == "standard9" else "unknown"), "form")
    after = raw.get("chgAfMdsCd") or None
    if after == record["insurance_code"]:
        need(record["code_successor"] is None and record.get("successor_reason") == "self", "code_successor")
    else:
        need(record["code_successor"] == after and record.get("successor_reason") is None, "code_successor")
        need(after is None or bool(record.get("dangling")) == (after not in ctx.catalogue), "code_successor")
    for strength in record["strengths"] if isinstance(record["strengths"], list) else ():
        need(bool(strength.get("source")), "strength_source")


def check_permit(ctx, record):
    product = ctx.records.get("products", {}).get(record["insurance_code"])
    permit = ctx.records.get("permits", {}).get(record["item_seq"])
    need(product is not None and permit is not None, "permit_identity")
    for name in CHECK_FIELDS:
        check = record["checks"][name]
        need(check["product_value"] == product.get(name) and check["other_value"] == permit.get(name), "permit_value")
        if check["product_value"] is None or check["other_value"] is None:
            computed = "unknown"
        else:
            computed = "match" if norm(check["product_value"]) == norm(check["other_value"]) else "mismatch"
        need(check["state"] == computed, "permit_check")
    need(record["state"] != "exact" or all(record["checks"][name]["state"] == "match" for name in CHECK_FIELDS),
         "permit_exact")
    if "valid_from" in record:
        evidence = record.get("valid_from_evidence")
        need(evidence is not None and evidence in ctx.registered and evidence["date"] == record["valid_from"]
             and evidence["locator"].get("item_seq") == record["item_seq"]
             and evidence["locator"].get("insurance_code") == record["insurance_code"], "permit_valid_from")


def check_member_case(ctx, record):
    try:
        parse_date(record["day"])
    except ValueError:
        raise Fail("invalid_date")
    member = expected_member(record["series"], record["ledger"], record["feed"], record["day"])
    if member is None:
        need(record["state"] == "none", "date_state")
        return
    need(member_state(member, record["day"]) == record["state"], "date_state")
    if "label" in record:
        need(state_label(member, record["day"]) == record["label"], "state_label")


RELATION_MESSAGES = (("식별자", "relation_id"), ("게시 조건", "relation_publication"), ("발행기관", "relation_publication"),
                     ("방향", "relation_direction"), ("자기 자신", "relation_direction"))


def check_relation(ctx, record):
    try:
        validate_relation(copy.deepcopy(record))
    except ValueError as error:
        raise Fail(next((code for text, code in RELATION_MESSAGES if text in str(error)), "relation_invalid"))
    for item in record["evidence"]:
        if "span" in item:
            ctx.span(item["span"], item.get("revision_id"))


CHECKS = {"response": check_response, "branch_fact": check_branch_fact, "alias": check_alias,
          "product_identity": check_product, "permit_link": check_permit, "relation": check_relation,
          "member_case": check_member_case}


def dispatch(record):
    if isinstance(record, dict) and "schema_version" in record and "record" not in record:
        return "relation"
    if isinstance(record, dict) and record.get("record") in CHECKS:
        return record["record"]
    return None


def schema_codes(schema, kind, record):
    if kind is None:
        return ["schema:root"]
    codes = []
    entry = {key: value for key, value in schema.items() if key != "oneOf"}
    for error in Draft202012Validator({**entry, "$ref": f"#/$defs/{kind}"}).iter_errors(record):
        where = "/".join(map(str, error.absolute_path))
        if error.validator == "required":
            where = (where + "/" if where else "") + error.message.split("'")[1]
        elif error.validator == "additionalProperties":
            where = (where + "/" if where else "") + "extra:" + ",".join(sorted(
                set(error.instance) - set(error.schema.get("properties", {}))))
        codes.append(f"schema:{where}")
    if not codes and list(Draft202012Validator(schema).iter_errors(record)):
        codes.append("schema:root")
    return list(dict.fromkeys(codes))


def apply(target, op):
    name, path = op[0], op[1]
    if name == "replace" and not path:
        return op[2]
    holder = target
    for key in path[:-1]:
        holder = holder[key]
    if name == "set":
        holder[path[-1]] = op[2]
    elif name == "del":
        del holder[path[-1]]
    elif name == "append":
        holder[path[-1]].append(op[2])
    else:
        raise ValueError(f"unknown patch op {name}")
    return target


def build(bundle, example):
    base = bundle["bases"][example["base"]]
    record, context = copy.deepcopy(base["record"]), copy.deepcopy(base.get("context", {}))
    for op in example.get("patch", []):
        if op[0] == "ctx":
            context = apply(context, op[1:])
        else:
            record = apply(record, op)
    return record, context


def corpus_gate(rows, verification):
    ids = {row["id"] for row in rows}
    report_ids = {entry["id"] for entry in verification}
    if not rows or len(ids) != len(rows) or ids != report_ids or len(report_ids) != len(verification):
        return False
    for row in rows:
        extended = copy.deepcopy(row)
        for evidence in extended["evidence"]:
            evidence["span"] = {"revision_id": "0" * 16, "field": "text", "start": 0, "end": 1}
        extended["attributes"]["scope"] = {"branch": ["1."]}
        try:
            validate_relation(copy.deepcopy(row))
            validate_relation(extended)
        except ValueError:
            return False
        if relation_id(extended) != row["id"]:
            return False
    return True


def run_example(schema, corpus, verified, record, raw, *, overlay=None):
    kind = dispatch(record)
    codes = schema_codes(schema, kind, record)
    if codes:
        return codes
    ctx = Context(raw, corpus, verified, overlay)
    try:
        return CHECKS[kind](ctx, record) or []
    except Fail as failure:
        return [failure.code]
    except (KeyError, TypeError, IndexError) as error:
        return [f"malformed:{type(error).__name__}"]
