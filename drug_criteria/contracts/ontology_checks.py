import copy
import hashlib
import json
import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path

from jsonschema import Draft202012Validator

from .code_tokens import query_has_code
from .coverage_dates import feed_horizon, member_state, parse_date, proven_state, state_label, valid_feed_window
from .lookup_text import lookup_words
from .portable_patterns import expand, python_pattern
from .quantity_terms import quantity_in_span, token_in
from .relations import relation_id, validate as validate_relation
from .source_authorization import SOURCE_POLICY, FieldGrant, compile_field, content_hash, require_source_role
from .treatment_line import line_covers


RANKING_SPEC_PATH = Path(__file__).with_name("ranking_spec.json")
_SPEC = json.loads(RANKING_SPEC_PATH.read_text(encoding="utf-8"))
_SORT_ORDER = {entry["key"]: entry["order"] for entry in _SPEC["within_tier"]}
SERIES_SOURCE = _SPEC["checker_tables"]["series_source"]
SERIES_ORDER = _SORT_ORDER["series"]
ROLE_FIELDS = _SPEC["checker_tables"]["role_fields"]
DESTINATIONS = _SPEC["checker_tables"]["destinations"]
FIELD_USE = _SPEC["checker_tables"]["field_use"]
TIER_RANK = {tier["id"]: index for index, tier in enumerate(_SPEC["tiers"])}
MATCH_ORDER = {tier["id"]: tier["match_order"] for tier in _SPEC["tiers"]}
STATE_RANK = {state: index for index, state in enumerate(_SORT_ORDER["state"])}
TRAVERSE = {kind for kind, direction in _SPEC["graph"]["traversal"].items() if direction != "reverse_label_only"}
RELATION_TIER = set(_SPEC["graph"]["relation_tier_kinds"])
ROUTE_TOKENS = sorted(_SPEC["checker_tables"]["route_tokens"], key=lambda entry: -len(entry[0]))
FORM_ROUTE = {(form, billing): route for form, billing, route in _SPEC["checker_tables"]["form_route"]}
FIELD_ORDER = {field: index for index, field in enumerate(_SPEC["work_winner"]["proof_order"][1]["order"])}
CODE_FORMATS = _SPEC["checker_tables"]["code_formats"]
CHECK_FIELDS = _SPEC["checker_tables"]["check_fields"]
RESPONSE_SCHEMA_PATH = Path(__file__).with_name("response.schema.json")
RESPONSE_SCHEMA = json.loads(RESPONSE_SCHEMA_PATH.read_text(encoding="utf-8"))


def ranking_spec():
    return copy.deepcopy(_SPEC)


def relation_source(publisher):
    sources = _SPEC["checker_tables"]["relation_sources"]
    source = sources.get(publisher)
    need(source is not None, "relation_publication")
    return source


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
    if rendition["kind"] in {"hira", "mfds"}:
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
        seen = [observed for observed in feed.get("observed_days", []) if observed < day and covers(feed, observed)]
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
    elif ledger.get("known_from"):
        member["known_from"] = ledger["known_from"]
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
    if member and member["kind"] == "snapshot" and member["valid_from"]:
        member["proof"] = [proof for proof in member["proof"]
                           if member["valid_from"] <= proof["checked_through"]]
    if member is None or day is None or "first_covered" not in feed or covers(feed, day):
        return member
    if member_state(member, day) == _SPEC["date_adapter"]["uncovered_member_state"]:
        return member
    if not member["proof"]:
        return {**member, "kind": "snapshot"}
    start, end = member["valid_from"], member["valid_to"]
    runs = [[start, end], [end, None, "ended"]] if end else [[start, None]]
    return {**member, "intervals": runs}


def active_runs(member):
    if member["kind"] != "operative":
        return []
    if member.get("intervals"):
        return [run for run in member["intervals"] if len(run) == 2]
    return [[member["valid_from"], member["valid_to"]]]


def operative_or_proven(member, day):
    if known_future(member, day):
        return False
    if member["valid_to"] and member["valid_to"] <= day:
        return False
    if any(run[0] <= day and (run[1] is None or day < run[1])
           for run in member.get("intervals", ()) if len(run) > 2):
        return False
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
    if fact == "price_basis" and value.get("amount"):
        return value["amount"], value.get("unit", "")
    return None


def proof_key(matched):
    if "code" in matched:
        return f"code:{matched['code']}"
    if "alias_id" in matched:
        return f"alias:{matched['alias_id']}"
    if "relation" in matched:
        return f"relation:{matched['relation']}"
    span = matched["span"]
    return f"{content_hash(span['rendition'])}:{span['field']}:{span['start']}:{span['end']}"


def clipped_lineage(ctx, regions, start, end):
    clipped = []
    position = start
    for region in sorted(regions, key=lambda region: region["start"]):
        left, right = max(start, region["start"]), min(end, region["end"])
        need(left == position, "lineage_required")
        offset = region["start"]
        for piece in region["pieces"]:
            stop = offset + piece["end"] - piece["start"]
            if offset < right and left < stop:
                lo = piece["start"] + max(left - offset, 0)
                hi = piece["end"] - max(stop - right, 0)
                entry = ctx.rendition(piece["rendition"], piece.get("revision_id"))
                need(entry is not None, "lineage_rendition")
                text = entry["fields"][piece["field"]]
                clipped.append({**piece, "start": lo, "end": hi, "quote_sha256": sha(text[lo:hi])})
            offset = stop
        need(offset == region["end"], "lineage_required")
        position = right
    need(position == end, "lineage_required")
    return clipped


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
        windows = {name: feed for name, feed in raw.get("feeds", {}).items() if valid_feed_window(name, feed)}
        self.retained_feeds = {name: feed for name, feed in windows.items() if feed.get("ledger_missing")}
        self.feeds = {name: feed for name, feed in windows.items() if name not in self.retained_feeds}
        self.rows = raw.get("inventory", [])
        self.inventory = {(row["series"], row["item_id"], row["revision_id"]): row for row in self.rows}
        self.renditions = {}
        canonical_fields = {}
        for entry in raw.get("renditions", []):
            rendition = entry["rendition"]
            for field, value in entry["fields"].items():
                key = (entry["revision_id"], rendition["sha256"], content_hash(rendition_locator(rendition)), field)
                need(canonical_fields.setdefault(key, value) == value, "rendition_conflict")
            key = (content_hash(rendition), entry["revision_id"])
            need(self.renditions.setdefault(key, entry) == entry, "rendition_conflict")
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
        self.alias_canaries = self.registered_canaries()

    def registered_canaries(self):
        canaries = []
        for alias in self.aliases.values():
            if not alias.get("canaries"):
                continue
            grant = self.grants.get(alias["grant_ref"])
            reviewed = self.alias_reviews.get(alias["id"]) == alias["resolves_to"]
            source_name = self.source_text(grant) if reviewed and grant else None
            for canary in alias["canaries"]:
                query = norm(canary["query"])
                names = {query}
                product = None
                if source_name and query == norm(alias["name"]):
                    names.add(norm(source_name))
                    product = self.alias_source_identity(alias)
                canaries.append((names, product, canary["must_not_resolve_to"]))
        return canaries

    def alias_source_identity(self, alias):
        grant = self.grants.get(alias.get("grant_ref"))
        return (grant["source"], content_hash(grant["locator"])) if grant else None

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
        need(result == [content_hash(value), grant["use"], grant["transform"], [field_grant.evidence()]],
             "receipt_compile")
        return result

    def matches_grant(self, ref, part):
        try:
            self.grant(ref, **{key: value for key, value in part.items() if key != "value"})
        except Fail:
            return False
        return True

    def receipt(self, refs, parts):
        need(isinstance(refs, list) and refs, "receipt_required")
        for ref in refs:
            need(ref in self.grants, "grant_missing")
        emitted, used = [], set()
        for part in parts:
            arguments = {key: value for key, value in part.items() if key != "value"}
            options = [ref for ref in refs if self.grants[ref]["field"] == part["field"]
                       and self.grants[ref]["use"] == part["use"]]
            need(options, "receipt_incomplete")
            ref = next((ref for ref in options if self.matches_grant(ref, part)), options[0])
            emitted.append(self.compiled(self.grant(ref, **arguments), part["value"]))
            used.add(ref)
        need(used == set(refs) and len(refs) == len(used), "receipt_extra")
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
        registered = entry.get("lineage", {}).get(span["field"], [])
        required = [region for region in registered
                    if span["start"] < region["end"] and region["start"] < span["end"]]
        need(not required or lineage, "lineage_required")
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
            need(not required or clipped_lineage(self, required, span["start"], span["end"]) == lineage,
                 "lineage_required")
        return piece

    def field_text(self, span):
        entry = self.rendition(span["rendition"], span["revision_id"])
        return entry["fields"][span["field"]]

    def branch_of(self, span):
        text = self.field_text(span)
        tables = _SPEC["checker_tables"]
        if span["field"] == "title":
            return []
        inline = all(separator not in text for separator in "\r\n\u2028\u2029")
        classes = _SPEC["normalization"]["regex_classes"]
        patterns = tables["branch_patterns"]
        prefix = expand(patterns["inline_start" if inline else "line_start"], **classes)
        boundary = expand(patterns["inline_end" if inline else "line_end"], **classes)
        enumerator = python_pattern(f"{prefix}(?:{tables['branch_enumerator']}){boundary}")
        markers = [(match.start(match.lastgroup), match.lastgroup, match[match.lastgroup])
                   for match in re.finditer(enumerator, text)]
        article = expand(tables["branch_article"], **classes)
        markers.extend((match.start(1), "article", match[1]) for match in re.finditer(article, text))
        composite = expand(tables["branch_composite"], **classes)
        for match in re.finditer(composite, text):
            markers.extend([
                (match.start(1), "subnumber", match[1]),
                (match.start(2), "parenthesized", match[2]),
            ])
        path = {}
        levels = tables["branch_levels"]
        for offset, kind, marker in sorted(markers):
            if offset >= span["end"]:
                break
            if span["start"] < offset:
                return []
            if kind == "article":
                path.clear()
                levels = tables["article_branch_levels"]
            level = levels.index(kind)
            path = {depth: name for depth, name in path.items() if depth < level}
            path[level] = marker
        return list(path.values())

    def feed_names(self, row):
        return row.get("feeds") or [row.get("feed", row["series"])]

    def member_feeds(self, row):
        names = self.feed_names(row)
        need(all(name in self.feeds for name in names), "feed_unknown")
        return [self.feeds[name] for name in names]

    def member(self, row, day=None):
        if any(name not in self.feeds for name in self.feed_names(row)):
            member = expected_member(row["series"], row["ledger"], {"verified_through": None})
            return {**member, "kind": "snapshot"} if member is not None else None
        feeds = self.member_feeds(row)
        feed = feeds[0]
        if len(feeds) > 1:
            snapshots = [set(item.get("observed_days", ())) for item in feeds if item["historical"] != "verified"]
            feed = {"first_covered": max(item["first_covered"] for item in feeds),
                    "verified_through": min(item["verified_through"] for item in feeds),
                    "holes": [hole for item in feeds for hole in item["holes"]],
                    "historical": "snapshot" if snapshots else "verified",
                    "observed_days": sorted(set.intersection(*snapshots)) if snapshots else []}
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
                category = "in_force"
            elif operative_or_proven(member, day):
                category = "unknown_proven_in_force"
            else:
                category = "latest_started" if start <= int(day) else "earliest_future"
            order = _SPEC["work_winner"]["edition_order"]
            return (order.index(category), start if category == "earliest_future" else -start, row["revision_id"])

        return min(rows, key=edition_rank)[0]["revision_id"]

    def source_records(self, grant):
        fields = ("source", "locator", "field", "edition", "artifact_sha256")
        for entry in self.sources:
            payload = entry.get("artifact_record")
            if (isinstance(payload, dict) and all(entry.get(key) == grant[key] for key in fields)
                    and all(payload.get(key) == entry[key] for key in (*fields[:-1], "text"))
                    and content_hash(payload) == grant["artifact_sha256"]):
                yield entry

    def source_text(self, grant):
        texts = {entry["text"] for entry in self.source_records(grant)}
        return next(iter(texts)) if len(texts) == 1 else None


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
    try:
        ctx = Context(validation_input, corpus, verified, overlay)
        codes = check_response(ctx, response)
        if codes:
            return codes
        for row in response["answers"] + response["discovery"]:
            check_wire_row(ctx, row, request)
        sections = [key for key in _SPEC["sections"]["order"] if response[key]]
        need(response["sections"] == sections, "section_order")
        if response["state"] == "uncovered" and response["reason"]["code"] == "outside_window":
            feeds = [item["feed"] for item in response["reason"]["feeds"]]
            need(len(feeds) == len(set(feeds)) and set(feeds) == set(response["uncovered_feeds"]), "uncovered_feeds")
        if not check_delivery(response, latest_request):
            codes.append("stale_generation")
        return codes
    except Fail as failure:
        return [failure.code]
    except (KeyError, TypeError, IndexError) as error:
        return [f"malformed:{type(error).__name__}"]


def check_wire_row(ctx, row, request):
    proof = row["proof"]
    matched = proof["matched_on"]
    key = (proof["series"], proof["item_id"], proof["revision_id"])
    if "code" in matched:
        assignment = assignment_for(ctx, matched, key, request["date"])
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
             and grant["locator"] == rendition_locator(proof["rendition"])
             and any(entry.get("rendition") == proof["rendition"] for entry in ctx.source_records(grant)),
             "proof_rendition")
        return
    span = matched.get("span") or matched["label_span"]
    need(proof["rendition"] == span["rendition"], "proof_rendition")


def assignment_for(ctx, matched, key, day):
    return next((entry for entry in ctx.assignments
                 if (entry["series"], entry["item_id"], entry["revision_id"]) == key
                 and entry["code"] == matched["code"] and entry["locator"] == matched["assignment_locator"]
                 and assignment_interval(entry.get("interval"), day)), None)


def supported(ctx, request, matched):
    query = request["query"]
    if "code" in matched:
        return {"code"} if query_has_code(query, matched["code"]) else set()
    if "alias_id" in matched:
        alias = ctx.aliases.get(matched["alias_id"])
        if not alias or not assignment_interval(alias.get("interval"), request["date"]):
            return set()
        return ({"title_alias", "phrase"} if norm(alias["name"]) == norm(query)
                else {"phrase"} if norm(query) in norm(alias["name"]) else set())
    if "relation" in matched:
        return {"relation"}
    piece = ctx.span(matched["span"], matched["span"]["revision_id"])
    text = ctx.field_text(matched["span"])
    if norm(query) not in norm(piece):
        return set()
    if matched["span"]["field"] == "title" and norm(query) == norm(title_core(text)):
        return {"phrase", "title_alias"}
    return {"phrase"}


def match_is_eligible(ctx, request, match):
    key = (match["series"], match["item_id"], match["revision_id"])
    source = match.get("source")
    if source and source not in _SPEC["discovery"]["sources_by_mode"][request["mode"]]:
        return False
    row = ctx.inventory.get(key)
    if row is None or ctx.operative_edition(*key[:2], request["date"]) != key[2]:
        return False
    member = ctx.member(row, request["date"])
    try:
        row_filters(ctx, request, key, row, member_state(member, request["date"]))
        check_ledger_qualifier(ctx, row, request["date"])
    except Fail:
        return False
    if source == "semantic":
        return operative_or_proven(member, request["date"])
    if source in {"graph", "lexical"} and known_future(member, request["date"]):
        return False
    return True


def match_proof(ctx, request, match, kind, answers=(), *, wire=False):
    series, item, revision = (match[field] for field in ("series", "item_id", "revision_id"))
    matched = match["matched_on"]
    key = {"series": series, "item_id": item, "revision_id": revision, "matched_on": matched}
    if "relation" in matched:
        try:
            relation = relation_record(ctx, matched["relation"])
            seed = check_graph(ctx, request, relation, matched, series, item, revision, answers) if kind == "graph" else (
                series, item, revision)
            parts = relation_parts(ctx, relation, matched, seed[0], seed[2], series, revision)
            refs = match.get("receipt") or [ref for part in parts for ref in ctx.grants if ctx.matches_grant(ref, part)]
            proof = {**key, "receipt": list(dict.fromkeys(refs))}
            if wire:
                proof["rendition"] = matched["label_span"]["rendition"]
                proof["output"] = dict(zip(("relation", "evidence", "title", "destination"),
                                           (part["value"] for part in parts[:4]), strict=True))
            check_proof(ctx, request, proof, series, item, revision, kind, answers)
            return proof
        except Fail:
            return None
    refs = [match["grant_ref"]] if "grant_ref" in match else ctx.grants
    for ref in refs:
        try:
            proof = {**key, "grant_ref": ref}
            if match.get("lineage_grants"):
                proof["lineage_grants"] = match["lineage_grants"]
            check_proof(ctx, request, proof, series, item, revision, kind, answers)
            if wire:
                if "code" in matched:
                    proof["rendition"] = assignment_for(ctx, matched, (series, item, revision), request["date"])["rendition"]
                elif "alias_id" in matched:
                    renditions = {content_hash(entry["rendition"]): entry["rendition"]
                                  for entry in ctx.source_records(ctx.grants[ref]) if "rendition" in entry}
                    need(len(renditions) == 1, "proof_rendition")
                    proof["rendition"] = next(iter(renditions.values()))
                else:
                    proof["rendition"] = matched["span"]["rendition"]
                row = {"proof": proof}
                if "code" in matched:
                    assignment = assignment_for(ctx, matched, (series, item, revision), request["date"])
                    if "navigation" in assignment:
                        row["navigation"] = assignment["navigation"]
                check_wire_row(ctx, row, request)
            return proof
        except Fail:
            continue
    return None


def valid_match_proof(ctx, request, match, kind, answers=()):
    return match_proof(ctx, request, match, kind, answers) is not None


def valid_answer_witness(ctx, request, match):
    return match.get("source") in (None, "lexical") and valid_match_proof(ctx, request, match, "answer")


def requires_answer(ctx, request, match):
    if not valid_answer_witness(ctx, request, match):
        return False
    tiers = supported(ctx, request, match["matched_on"])
    return bool(tiers and (match.get("required_exact") or tiers & {"code", "title_alias"}))


def eligible_matches(ctx, request, key):
    return [match for match in ctx.matches if (match["series"], match["item_id"]) == key
            and match_is_eligible(ctx, request, match) and valid_answer_witness(ctx, request, match)]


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
    edge_source = relation_source(publisher)
    evidence = matched["evidence_span"]
    use, destination = FIELD_USE[field_family(evidence["field"])]
    label = matched["label_span"]
    pinned = ctx.pinned.get(relation["id"])
    need(pinned is not None, "graph_unknown")
    reached = ctx.rendition(label["rendition"], reached_revision)
    need(reached is not None and "link" in reached["fields"], "relation_destination")
    parts = [
        {"source": edge_source, "field": "relation", "use": "relation", "destination": "result_row",
         "locator": {"relation": relation["id"]}, "edition": relation["id"], "artifact": content_hash(pinned),
         "value": relation["id"]},
        {"source": SERIES_SOURCE.get(evidence_series), "field": evidence["field"], "use": use,
         "destination": destination, "edition": evidence_revision, "rendition": evidence["rendition"],
         "value": ctx.span(evidence, evidence_revision)},
        {"source": SERIES_SOURCE.get(reached_series), "field": "title", "use": "result_label",
         "destination": "result_row", "edition": reached_revision, "rendition": label["rendition"],
         "value": ctx.span(label, reached_revision)},
        {"source": SERIES_SOURCE.get(reached_series), "field": "link", "use": "result_label",
         "destination": "result_row", "edition": reached_revision, "rendition": label["rendition"],
         "value": reached["fields"]["link"]},
    ]
    return parts + lineage_parts(ctx, evidence, SERIES_SOURCE.get(evidence_series), use, destination) + lineage_parts(
        ctx, label, SERIES_SOURCE.get(reached_series), "result_label", "result_row")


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


def assignment_interval(interval, day):
    return not interval or (interval.get("start") is None and interval.get("end") is None) or in_interval(interval, day)


def check_edge(ctx, relation, seed_span, day, *, other_spans=()):
    scopes = []
    native = _SPEC["graph"]["native_citation_branch"]
    attributes = relation["attributes"]
    explicit = ctx.raw.get("relation_patch", {}).get(relation["id"], {}).get("attributes", {})
    for key in _SPEC["graph"]["scope_keys"]:
        if (key == native["field"] and relation["method"] == native["method"]
                and all(name in attributes for name in native["attributes"])):
            if "branch" not in explicit:
                continue
        scope = relation
        for part in key.split("."):
            need(isinstance(scope, dict), "graph_scope")
            scope = scope.get(part, {})
        if scope:
            need(isinstance(scope, list) and all(isinstance(marker, str) for marker in scope), "graph_scope")
            scopes.append(scope)
    if scopes:
        paths = [ctx.branch_of(span) for span in (seed_span, *other_spans) if span is not None]
        need(any(all(path[:len(scope)] == scope for scope in scopes) for path in paths), "graph_scope")
    need(in_interval(relation["interval"], day), "graph_interval")


def dated_target(ctx, target, day):
    entries = [entry for entry in ctx.raw.get("relation_endpoints", [])
               if entry["target"] == target and in_interval(entry["interval"], day)]
    need(len(entries) <= 1, "relation_endpoint")
    return entries[0] if entries else None


def check_relation_answer(ctx, request, relation, matched, series, item_id, revision_id):
    day = request["date"]
    need(relation["kind"] in RELATION_TIER, "relation_kind")
    subject, target = relation["subject"], relation["target"]
    need(subject["type"] == "revision" and (subject["series"], subject["item_id"], subject["id"])
         == (series, item_id, revision_id), "relation_subject")
    names = {norm(str(target.get(key))) for key in ("id", "value", "label") if target.get(key)}
    if target["type"] == "criterion":
        reached = ctx.operative_edition(target["series"], target["id"], day)
        need(reached is not None and member_state(ctx.member(
            ctx.member_row(target["series"], target["id"], reached), day), day) == "시행 중", "relation_endpoint")
        for entry in ctx.renditions.values():
            title = entry["fields"].get("title")
            if entry["revision_id"] != reached or not title:
                continue
            part = {"source": SERIES_SOURCE[target["series"]], "edition": reached, "field": "title",
                    "rendition": entry["rendition"], "use": "result_label", "destination": "result_row"}
            if any(ctx.matches_grant(ref, part) for ref in ctx.grants):
                names.add(norm(title_core(title)))
    else:
        need(dated_target(ctx, target, day) is not None, "relation_endpoint")
    need(norm(request["query"]) in names, "relation_target")
    check_edge(ctx, relation, matched["evidence_span"], day)
    need(operative_or_proven(ctx.member(ctx.member_row(series, item_id, revision_id), day), day), "relation_endpoint")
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
        if target["type"] == "criterion":
            reached = {"series": target["series"], "item_id": target["id"]}
        else:
            resolved = dated_target(ctx, target, day)
            need(resolved is not None and "criterion" in resolved, "relation_endpoint")
            reached = resolved["criterion"]
        seeds = [answer for answer in answers
                 if subject["type"] == "revision" and (reached["series"], reached["item_id"]) == (series, item_id)
                 and answer["revision_id"] == subject["id"]
                 and (answer["criterion"]["series"], answer["criterion"]["item_id"])
                 == (subject["series"], subject["item_id"])]
    need(seeds, "graph_direction")
    seed = seeds[0]
    seed_key = (seed["criterion"]["series"], seed["criterion"]["item_id"], seed["revision_id"])
    need(operative_or_proven(ctx.member(ctx.member_row(*seed_key), day), day), "graph_seed")
    matched_seed = seed["proof"]["matched_on"]
    spans = [match["matched_on"].get("span") or match["matched_on"].get("evidence_span")
             for match in eligible_matches(ctx, request, seed_key[:2]) if match["revision_id"] == seed_key[2]]
    check_edge(ctx, relation, matched_seed.get("span") or matched_seed.get("evidence_span"), day, other_spans=spans)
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
    if row_kind == "answer" and ctx.alias_canaries:
        query = norm(request["query"])
        target = {"type": "criterion", "id": f"{series}:{item_id}"}
        product = ctx.alias_source_identity(ctx.aliases.get(matched.get("alias_id"), {}))
        need(not any(target == forbidden and (
                         (product is not None and product == blocked_product)
                         or any(query == name or query.startswith((f"{name}(", f"{name}_")) for name in names))
                     for names, blocked_product, forbidden in ctx.alias_canaries), "alias_canary")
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
        compiled = ctx.receipt(proof["receipt"], parts)
        if "rendition" in proof or "output" in proof:
            output = proof.get("output")
            fields = ("relation", "evidence", "title", "destination")
            need(output is not None and all(content_hash(output.get(field)) == receipt[0]
                                          for field, receipt in zip(fields, compiled[:len(fields)], strict=True)), "receipt_output")
    elif "span" in matched:
        need(row_kind in ("answer", "lexical", "semantic"), "proof_kind")
        need("grant_ref" in proof, "receipt_required")
        need(matched["field"] == matched["span"]["field"], "span_field")
        text = ctx.span(matched["span"], revision_id)
        if row_kind == "semantic":
            use, destination = "vector", "vector_index"
        else:
            lexical = row_kind == "lexical" and item_id in ctx.raw.get("lexical_rank", ())
            need(norm(request["query"]) in norm(text) or
                 (lexical and bool(set(lookup_words(request["query"])) & set(lookup_words(text)))), "query_absent")
            use, destination = FIELD_USE[field_family(matched["field"])]
        compile_span(ctx, matched["span"], source, proof["grant_ref"], use, destination, revision_id,
                     proof.get("lineage_grants", ()))
    elif "code" in matched:
        need(row_kind == "answer", "proof_kind")
        need("grant_ref" in proof, "receipt_required")
        need(query_has_code(request["query"], matched["code"]), "code_unproven")
        assignment = assignment_for(ctx, matched, (series, item_id, revision_id), request["date"])
        need(assignment is not None, "code_unproven")
        grant = ctx.grant(proof["grant_ref"], source=source, field="code", use="exact_route", destination="result_row",
                          edition=revision_id, rendition=assignment["rendition"])
        ctx.compiled(grant, matched["code"])
    else:
        need(row_kind == "answer", "proof_kind")
        need("grant_ref" in proof, "receipt_required")
        alias = ctx.aliases.get(matched["alias_id"])
        need(alias is not None and alias["resolves_to"] == {"type": "criterion", "id": f"{series}:{item_id}"}
             and supported(ctx, request, matched), "alias_unproven")
        need(proof["grant_ref"] == alias["grant_ref"], "alias_grant")
        check_alias_source(ctx, alias)
    need(any(match["series"] == series and match["item_id"] == item_id and match["revision_id"] == revision_id
             and match["matched_on"] == matched for match in ctx.matches), "proof_unmatched")


def check_alias_source(ctx, alias):
    need(ctx.alias_reviews.get(alias["id"]) == alias["resolves_to"], "alias_target")
    source = ctx.grants.get(alias["grant_ref"], {}).get("source")
    field = _SPEC["checker_tables"]["mfds_alias_source_field"] if source == "mfds" else "name"
    grant = ctx.grant(alias["grant_ref"], source=source, field=field, use="target-name", destination="target_index")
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
    facets = row.get("facets", {})
    for key in _SPEC["filters"]["facets"]:
        if key in filters and filters[key] != _SPEC["filters"]["all_values"].get(key):
            need(facets.get(key) == filters[key] or key == "line" and line_covers(facets.get(key), filters[key]), "filter_facet")


def check_ledger_qualifier(ctx, row, day):
    basis = row["ledger"].get("applies_basis")
    if basis not in ("claim_date", "prescription_date"):
        return
    fact = next((fact for fact in ctx.branch_facts
                 if fact["criterion"] == {"series": row["series"], "item_id": row["item_id"]}
                 and fact["revision_id"] == row["revision_id"] and fact["fact"] == "applies_basis"
                 and in_interval(fact["interval"], day)
                 and fact["value"] == {"basis": basis}), None)
    need(fact is not None, "qualifier_missing")
    check_branch_fact(ctx, fact)


def known_future(member, day):
    start = member.get("valid_from")
    return start is not None and day < start and not member.get("earlier_unknown")


def check_discovery_order(rows):
    graph = _SPEC["discovery"]["graph"]
    sources = [row["source"] for row in rows]
    need(sources.count("graph") <= graph["cap"], "graph_cap")
    if graph["position"] == "after_lexical" and "graph" in sources:
        need("lexical" not in sources[sources.index("graph"):], "discovery_order")


def requested_feeds(ctx, request):
    explicit_series = request["filters"].get("series")
    mapped_feeds = ctx.raw.get("series_feeds", {})
    requested = set(ctx.raw.get("requested_feeds", ()))
    for name in explicit_series or _SPEC["filters"]["criterion_feeds"]:
        requested.add(name)
        contributors = {feed for row in ctx.rows if row["series"] == name for feed in ctx.feed_names(row)}
        contributors.update(mapped_feeds.get(name, ()))
        requested.update(contributors)
    return requested


def unplaced_reason(ctx, request):
    counts = {name: ctx.feeds[name].get("unplaced", 0) for name in requested_feeds(ctx, request) if name in ctx.feeds}
    feeds = sorted(name for name, count in counts.items() if count != 0)
    if not feeds:
        return None
    known = [counts[name] for name in feeds]
    return {"code": "unplaced_revisions", "count": None if None in known else sum(known), "feeds": feeds}


def feed_availability(ctx, request):
    requested = requested_feeds(ctx, request)
    missing = sorted(requested - ctx.feeds.keys())
    outside = sorted(name for name in requested & ctx.feeds.keys()
                     if not covers(ctx.feeds[name], request["date"]))
    return missing, outside


def missing_feed_reason(ctx, missing):
    horizons = [feed_horizon(ctx.retained_feeds[name]) for name in missing if name in ctx.retained_feeds]
    return {"code": "feed_missing", "checked_through": None if None in horizons else min(horizons, default=None)}


def response_state(ctx, record, missing, outside):
    rows = record["answers"] + record["discovery"]
    state = record["state"]
    day = record["request"]["date"]
    if state == "uncovered":
        if rows:
            return ["uncovered_rows"]
        if "uncovered_feeds" in record and sorted(record["uncovered_feeds"]) != sorted(missing + outside):
            return ["uncovered_feeds"]
        if missing:
            return [] if record["reason"] == missing_feed_reason(ctx, missing) else ["feed_unknown"]
        if record["reason"].get("code", "outside_window") != "outside_window" or not outside:
            return ["uncovered_window"]
        listed = {entry["feed"]: entry for entry in record["reason"]["feeds"]}
        if set(listed) != set(outside):
            return ["uncovered_feeds"]
        for name in outside:
            feed, entry = ctx.feeds[name], listed[name]
            if entry["window"] != {"from": feed["first_covered"], "until": feed["verified_through"]}:
                return ["uncovered_feeds"]
            holes = [{key: hole[key] for key in ("from", "until")}
                     for hole in feed["holes"] if hole["from"] <= day <= hole["until"]]
            if entry.get("hole") not in (holes or [None]):
                return ["uncovered_window"]
        return []
    if state == "answered":
        if not rows:
            return ["state_answered_empty"]
        if sorted(record.get("uncovered_feeds", [])) != sorted(missing + outside):
            return ["uncovered_feeds"]
        return []
    if rows:
        return ["state_no_match_rows"]
    if missing:
        return ["feed_unknown"]
    if outside:
        return ["no_match_uncovered"]
    unplaced = unplaced_reason(ctx, record["request"])
    if state == "partial":
        return [] if unplaced is not None and record.get("reason") == unplaced else ["partial_unplaced"]
    return ["no_match_unplaced"] if unplaced is not None else []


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
    missing, outside = feed_availability(ctx, request)
    codes += response_state(ctx, record, missing, outside)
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
            check_ledger_qualifier(ctx, row, request["date"])
            check_proof(ctx, request, answer["proof"], *key, answer["revision_id"], "answer", record["answers"])
            need(answer["tier"] in supported(ctx, request, answer["proof"]["matched_on"]), "tier_proof")
            need(best_tier(ctx, request, key) == TIER_RANK[answer["tier"]], "tier_not_highest")
            if "representative_of" in answer:
                need(answer["representative_of"] == row.get("representative_of"), "representative_unproven")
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
            need(state != "시행 전" and not known_future(member, day), "discovery_future")
            if found["source"] == "semantic":
                need(operative_or_proven(member, day), "semantic_ineligible")
            row_filters(ctx, request, key, row, state)
            check_ledger_qualifier(ctx, row, request["date"])
            check_proof(ctx, request, found["proof"], *key, found["revision_id"], found["source"], record["answers"])
            if found["source"] in ("lexical", "semantic"):
                need("title_alias" not in supported(ctx, request, found["proof"]["matched_on"]), "exact_demoted")
            need(not any(requires_answer(ctx, request, match) for match in eligible_matches(ctx, request, key)),
                 "exact_demoted")
        except Fail as failure:
            failed.add(key)
            codes.append(failure.code)
    try:
        check_discovery_order(record["discovery"])
    except Fail as failure:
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
    missing_context = {(*key, row["revision_id"]) for key, revision in displayed.items() if key not in failed
                       for row in ctx.rows if (row["series"], row["item_id"]) == key
                       and row["revision_id"] != revision} - context_seen
    if missing_context and not codes:
        codes.append("context_missing")
    required, discovery_pool = [], {}
    source_order = _SPEC["discovery"]["sources_by_mode"][request["mode"]]
    for index, match in enumerate(ctx.matches):
        key = (match["series"], match["item_id"])
        if key in failed or not match_is_eligible(ctx, request, match):
            continue
        if requires_answer(ctx, request, match):
            if key not in required:
                required.append(key)
        elif key not in answered:
            source = match.get("source", "lexical")
            if valid_match_proof(ctx, request, match, source, record["answers"]):
                rank = (source_order.index(source), index, source)
                discovery_pool[key] = min(rank, discovery_pool.get(key, rank))
    ranked = sorted(discovery_pool, key=discovery_pool.get)
    graph_keys = [key for key in ranked if discovery_pool[key][2] == "graph"]
    allowed_graph = set(graph_keys[:_SPEC["discovery"]["graph"]["cap"]])
    visible = [key for key in ranked if discovery_pool[key][2] != "graph" or key in allowed_graph]
    for key in visible[:_SPEC["discovery"]["cap"]]:
        if key not in discovered:
            codes.append("match_missing")
    emitted = [((row["criterion"]["series"], row["criterion"]["item_id"]), row["source"])
               for row in record["discovery"]]
    expected = [(key, discovery_pool[key][2]) for key in visible[:_SPEC["discovery"]["cap"]]]
    if not codes and emitted != expected:
        codes.append("discovery_order")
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


def fact_in_span(fact, value, text):
    if fact == "quantity_limit":
        return quantity_in_span(value, text)
    token = value_token(fact, value)
    if token is None and value.get("comparator") is not None:
        return False
    if token is not None and not token_in(text, token, value.get("comparator")):
        return False
    if fact == "applies_basis":
        phrases = _SPEC["checker_tables"]["basis_phrases"]
        mentioned = {basis for basis, options in phrases.items() if any(option in norm(text) for option in options)}
        return mentioned == {value["basis"]}
    if fact == "unresolved_reference":
        return value["cited_text"] in text
    values = {key: item for key, item in value.items()
              if key not in {"percent", "amount", "count", "unit", "comparator"}}
    for item in values.values():
        for term in item if isinstance(item, list) else [item]:
            if term is not None:
                if norm(str(term)) not in norm(text):
                    return False
    return True


def lineage_parts(ctx, span, source, use, destination):
    parts = []
    for piece in span.get("lineage", []):
        entry = ctx.rendition(piece["rendition"], piece.get("revision_id"))
        need(entry is not None, "lineage_rendition")
        part = {**piece, "revision_id": entry["revision_id"]}
        parts.append({"source": entry.get("source", source), "field": piece["field"], "use": use,
                      "destination": destination, "edition": entry["revision_id"], "rendition": piece["rendition"],
                      "value": ctx.span(part, entry["revision_id"])})
    return parts


def compile_span(ctx, span, source, ref, use, destination, revision, lineage_refs=()):
    text = ctx.span(span, revision)
    grant = ctx.grant(ref, source=source, field=span["field"], use=use,
                      destination=destination, edition=revision, rendition=span["rendition"])
    parts = lineage_parts(ctx, span, source, use, destination)
    if parts:
        ctx.receipt(list(lineage_refs), parts)
    else:
        need(not lineage_refs, "receipt_extra")
    ctx.compiled(grant, text)
    return text


def check_branch_fact(ctx, record):
    source = SERIES_SOURCE.get(record["criterion"]["series"])
    span = record["span"]
    text = compile_span(ctx, span, source, record["grant_ref"], "typed_evidence", "typed_record",
                        record["revision_id"], record.get("lineage_grants", ()))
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
        ancestor = next((other for other in ctx.branch_facts if other["criterion"] == record["criterion"]
                         and other["revision_id"] == record["revision_id"] and other["fact"] == record["fact"]
                         and other["branch"] == parent and other["value"] == record["value"]), None)
        need(ancestor is not None, "inherit_missing")
        check_branch_fact(ctx, ancestor)
    else:
        need(derived == record["branch"], "branch_scope")
    interval = record["interval"]
    start, end = interval["start"], interval["end"]
    try:
        for boundary in (start, end):
            if boundary is not None:
                parse_date(boundary)
    except ValueError:
        raise Fail("fact_interval") from None
    need(start is None or end is None or start < end, "interval_order")
    cap = member.get("unverified_from")
    need(start is not None and any(
        start >= run[0] and (run[1] is None or (end is not None and end <= run[1]))
        for run in runs) and (cap is None or (end is not None and end <= cap)), "fact_interval")
    need(parent is None or (ancestor["interval"]["start"] <= start and
         (ancestor["interval"]["end"] is None or end is not None and end <= ancestor["interval"]["end"])),
         "fact_interval")
    need(not any((end is None or left < end) and (right is None or start < right)
                 for left, right in member.get("conflicts", [])), "fact_interval")
    feeds = ctx.member_feeds(row)
    last = previous_day(end) if end else min(feed["verified_through"] for feed in feeds)
    for feed in feeds:
        need(start <= last and covers(feed, start) and covers(feed, last)
             and not any(hole["from"] <= last and start <= hole["until"] for hole in feed["holes"]),
             "fact_interval")
        if feed["historical"] != "verified":
            observed = {day for day in feed.get("observed_days", ()) if start <= day <= last}
            need(len(observed) == (parse_date(last) - parse_date(start)).days + 1, "fact_interval")
    need(fact_in_span(record["fact"], record["value"], text), "value_not_in_span")
    if record["fact"] == "applies_basis" and "applies_basis" in row["ledger"]:
        need(row["ledger"]["applies_basis"] == record["value"]["basis"], "value_not_in_span")
    value_ref = record.get("value_grant_ref")
    need(value_ref is not None, "fact_receipt")
    grant = ctx.grant(value_ref, source=source, field=f"fact.{record['fact']}", use="typed_evidence",
                      destination="typed_record", edition=record["revision_id"], rendition=span["rendition"])
    ctx.compiled(grant, record["value"])
    carried = record.get("carried_from")
    if carried is not None:
        earlier = ctx.inventory.get((record["criterion"]["series"], record["criterion"]["item_id"], carried["revision_id"]))
        earlier_member = ctx.member(earlier) if earlier is not None else None
        need(earlier_member is not None and (earlier_member["valid_from"] or "") < member["valid_from"], "carry_edition")
        previous = compile_span(ctx, carried["span"], source, carried["grant_ref"], "typed_evidence", "typed_record",
                                carried["revision_id"], carried.get("lineage_grants", ()))
        need(fact_in_span(record["fact"], record["value"], previous), "carry_value")


def check_alias(ctx, record):
    check_alias_source(ctx, record)
    need(all(canary["must_not_resolve_to"] != record["resolves_to"] for canary in record["canaries"]), "canary_self")


def code_format(code):
    return next((name for name, pattern in CODE_FORMATS
                 if name in _SPEC["checker_tables"]["product_code_formats"] and re.fullmatch(pattern, code)), "other")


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
    def normalized(value):
        if isinstance(value, list):
            return sorted(norm(term) for term in value)
        return norm(value) if isinstance(value, str) else value

    for name in CHECK_FIELDS:
        check = record["checks"][name]
        need(check["product_value"] == product.get(name) and check["other_value"] == permit.get(name), "permit_value")
        if check["product_value"] is None or check["other_value"] is None:
            computed = "unknown"
        else:
            computed = "match" if normalized(check["product_value"]) == normalized(check["other_value"]) else "mismatch"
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
    member = adapted_member(record["series"], record["ledger"], record["feed"], record["day"])
    if member is None:
        need(record["state"] == "none", "date_state")
        return
    need(member_state(member, record["day"]) == record["state"], "date_state")
    if "label" in record:
        need(state_label(member, record["day"]) == record["label"], "state_label")


RELATION_MESSAGES = _SPEC["checker_tables"]["relation_messages"]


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


def corpus_gate(rows, verification, *, raw_files=None):
    pin = _SPEC["corpus_pins"]["release" if raw_files is not None else "fixture"]
    if raw_files is not None:
        digests = tuple(hashlib.sha256(data).hexdigest() for data in raw_files)
        if any([json.loads(line) for line in data.splitlines()] != values
               for data, values in zip(raw_files, (rows, verification), strict=True)):
            return False
    else:
        digests = (content_hash(rows), content_hash(verification))
    ids = {row["id"] for row in rows}
    report_ids = {entry["id"] for entry in verification}
    if (len(rows) != pin["rows"] or digests != (pin["relations"], pin["verification"])
            or len(ids) != len(rows) or not report_ids <= ids or len(report_ids) != len(verification)
            or any(row["review"]["status"] == "confirmed" and row["id"] not in report_ids for row in rows)):
        return False
    return corpus_ids_stable(rows)


def corpus_ids_stable(rows):
    for row in rows:
        extended = copy.deepcopy(row)
        for evidence in extended["evidence"]:
            evidence["span"] = {"revision_id": "0" * 16, "field": "text", "start": 0, "end": 1}
        extended["attributes"]["scope"] = {"branch": ["1."]}
        try:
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
    try:
        ctx = Context(raw, corpus, verified, overlay)
        return CHECKS[kind](ctx, record) or []
    except Fail as failure:
        return [failure.code]
    except (KeyError, TypeError, IndexError) as error:
        return [f"malformed:{type(error).__name__}"]
