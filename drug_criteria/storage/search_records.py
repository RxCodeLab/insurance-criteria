import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from enum import Enum
from functools import partial
from html.parser import HTMLParser
from pathlib import Path

from drug_criteria.contracts.coverage_dates import feed_horizon, parse_date, valid_feed_window
from drug_criteria.contracts.coverage_display import BENEFIT_SERIES
from drug_criteria.contracts.stage4b import MANIFEST_VERSION
from drug_criteria.contracts.source_authorization import REVIEWED_CLAIMS_PATH, valid_reviewed_claim
from drug_criteria.contracts.criteria_constants import MAX_BODY_CHARS, ROLE_ORDER
from drug_criteria.contracts.hira_products import PRODUCT_DIGEST_LENGTH, PRODUCT_INDEX_FILE, product_route, product_shard_path
from drug_criteria.contracts.ingredient_keys import SOUNDS_LIKE, sound_key
from drug_criteria.contracts.paths import BASE, DB_PATH
from drug_criteria.contracts.collection import FEED_SOURCES
from drug_criteria.storage.collection import derived_feed_windows, read_collection, source_date
from drug_criteria.storage.fingerprints import file_sha256, matches_ingest_run
from drug_criteria.storage.hira_snapshot import digest


PUBLIC = BASE / "public"
_COVERAGE_PATH = "coverage/phase1.json"
_LOOKUP_PATH = "search-lookup.json"


RESPONSE_CRITERION_FEEDS = ("mohw_drug", "mohw_benefit", "hira_drug", "hira_onc", "hira_guideline")


def response_feed_coverage(coverage, collection, observations):
    explicit = collection.get("feeds", {})
    feeds = {}
    for feed, source in FEED_SOURCES.items():
        entry = explicit.get(feed)
        marker = source_date(collection, source)
        if not isinstance(entry, dict) or not marker:
            continue
        first, checked = entry.get("first_covered"), entry.get("verified_through")
        if "observed_days" not in entry and isinstance(first, str) and isinstance(checked, str):
            dates = sorted(set(observations.get(feed, ())))
            entry = {**entry, "observed_days": [day for day in dates if first <= day <= checked]}
        if valid_feed_window(feed, entry) and checked <= marker:
            feeds[feed] = dict(entry)
    for feed in ("hira_drug", "mfds"):
        if dates := sorted(set(observations.get(feed, ()))):
            entry = {"feed": feed, "scope": feed, "first_covered": dates[0], "verified_through": dates[-1],
                     "holes": [], "historical": "unknown", "observed_days": dates, "last_success": dates[-1]}
            if valid_feed_window(feed, entry):
                feeds[feed] = entry
    return feeds


def _reviewed_hira_rows(snapshot):
    if snapshot is None:
        return []
    rows, manifest = snapshot
    return [{
        "series": "hira_drug", "item_id": row["item_id"], "revision_id": digest(row)[:16],
        "title": row["title"], "text": row["text"], "valid_from": row["effective"], "valid_to": row["valid_to"],
        "status": "in_force", "path": [], "source": {
            "attachment_sha256": row["popup_sha256"], "locator": {"popup_id": row["popup_id"]},
            "url": row["popup_url"], "observed_on": manifest["as_of"], "snapshot": row["valid_to"] is None,
        },
    } for row in rows]


def read_response_inputs(data, coverage, *, reviewed_hira=None):
    rows = []
    present = set()
    for feed in RESPONSE_CRITERION_FEEDS:
        path = data / "items" / (feed + ".jsonl")
        group = (_reviewed_hira_rows(reviewed_hira) if feed == "hira_drug" else
                 [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
                 if path.is_file() else [])
        if not group or any(row.get("series") != feed for row in group):
            continue
        rows.extend(group)
        present.add(feed)
    reviewed = reviewed_hira[1]["as_of"] if reviewed_hira is not None else None
    return rows, response_feed_windows(data, coverage, present, hira_reviewed_through=reviewed)


def response_feed_windows(data, coverage, present, *, hira_reviewed_through=None):
    collection = read_collection(data / "collection.json")
    observations = {feed: [] for feed in present if feed != "hira_drug"}
    if "hira_drug" in present and hira_reviewed_through:
        observations["hira_drug"] = [hira_reviewed_through]
    sync_path = data / "mfds" / "sync.json"
    sync = json.loads(sync_path.read_text(encoding="utf-8")) if sync_path.is_file() else {}
    if (full := sync.get("last_full_run")) and len(full) >= 10:
        observed = full[:10].replace("-", "")
        try:
            parse_date(observed)
        except ValueError:
            pass
        else:
            observations["mfds"] = [observed]
    derived, _ = derived_feed_windows(data, collection)
    feeds = response_feed_coverage(coverage, {**collection, "feeds": derived}, observations)
    for feed in feeds.keys() - observations.keys():
        feeds[feed]["ledger_missing"] = True
    for feed in feeds.keys() & set(RESPONSE_CRITERION_FEEDS) - {"hira_drug"}:
        feeds[feed]["unplaced"] = unplaced_revisions(data, feed)
    return feeds


def collection_window_mismatches(data):
    return sorted(derived_feed_windows(data, read_collection(data / "collection.json"))[1])


def unplaced_revisions(data, feed):
    try:
        with (data / "items" / f"{feed}.unplaced.jsonl").open(encoding="utf-8") as rows:
            return sum(1 for line in rows if line.strip())
    except OSError:
        return None


def feed_coverage_gaps(feeds, day, names=RESPONSE_CRITERION_FEEDS):
    gaps = {}
    for name in names:
        feed = feeds.get(name)
        if feed is None:
            gaps[name] = ("no_window", None)
        elif feed.get("ledger_missing"):
            gaps[name] = ("ledger_missing", feed_horizon(feed))
        elif day < feed["first_covered"]:
            gaps[name] = ("before_window", feed["first_covered"])
        elif any(hole["from"] <= day <= hole["until"] for hole in feed["holes"]):
            gaps[name] = ("hole", feed_horizon(feed))
        elif day > feed["verified_through"]:
            gaps[name] = ("after_window", feed_horizon(feed))
        elif feed["historical"] != "verified" and day not in feed.get("observed_days", ()):
            gaps[name] = ("not_observed", feed_horizon(feed))
    return gaps


class SearchFallback(Enum):
    DATABASE_UNREADABLE = "database_unreadable"
    INDEX_UNPAIRED = "index_unpaired"
    INGEST_REQUIRED = "ingest_required"


class LookupProblem(Enum):
    CHECKSUM = "checksum"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class SearchSnapshot:
    records: list[dict]
    published: bool
    fallback: SearchFallback | None = None
    index_hashes: dict[str, str] | None = None


class _PinParser(HTMLParser):
    def __init__(self, name: str | None) -> None:
        super().__init__()
        self.name = name
        self.pin: dict[str, str | None] | None = None
        self.collected = ""

    def read(self, public: Path) -> None:
        # Pins usually precede the full catalogue and embedded scripts. Keep
        # HTMLParser state across the split for older pages and partial tags.
        home = (public / "index.html").read_text(encoding="utf-8")
        prefix = 8192
        self.feed(home[:prefix])
        if self.pin is None and not self.collected and len(home) > prefix:
            self.feed(home[prefix:])

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta" and self.name is not None and self.pin is None:
            attributes = dict(reversed(attrs))
            if attributes.get("name") == self.name:
                self.pin = attributes
        if tag == "div" and self.name is None and not self.collected:
            attributes = dict(reversed(attrs))
            if attributes.get("id") == "care-date-control":
                self.collected = attributes.get("data-collected") or ""


def published_request_day(public: Path, today: str) -> str:
    parser = _PinParser(None)
    parser.read(public)
    try:
        parse_date(parser.collected)
    except ValueError:
        return today
    return min(today, parser.collected)


def _pinned_bytes(public: Path, name: str, path: str) -> bytes | None:
    parser = _PinParser(name)
    parser.read(public)
    if parser.pin is None or parser.pin.get("content") != path:
        return None
    content = (public / path).read_bytes()
    return content if parser.pin.get("data-sha256") == hashlib.sha256(content).hexdigest() else None


def _read_search_asset(public: Path | None, name: str, filename: str, *, pin=None) -> tuple[object | None, LookupProblem | None]:
    public = PUBLIC if public is None else public
    if pin is None:
        parser = _PinParser(name)
        try:
            parser.read(public)
        except (OSError, ValueError):
            return None, None
        pin = parser.pin
    if pin is None:
        return None, None
    try:
        if pin.get("content") != filename:
            return None, LookupProblem.UNREADABLE
        content = (public / filename).read_bytes()
        if pin.get("data-sha256") != hashlib.sha256(content).hexdigest():
            return None, LookupProblem.CHECKSUM
        return json.loads(content.decode("utf-8-sig")), None
    except (OSError, ValueError):
        return None, LookupProblem.UNREADABLE


def read_published_stage4b(public: Path | None, filename: str):
    value, problem = _read_search_asset(public, "search-stage4b", filename)
    if value is not None and (not isinstance(value, dict) or value.get("version") not in (1, MANIFEST_VERSION)):
        return None, LookupProblem.UNREADABLE
    return value, problem


def read_published_lookup(public: Path | None = None) -> tuple[object | None, LookupProblem | None]:
    return _read_search_asset(public, "search-lookup", _LOOKUP_PATH)


def _product_shard(public, shard, digest):
    content = (public / product_shard_path(shard)).read_bytes()
    if len(digest) < PRODUCT_DIGEST_LENGTH or not hashlib.sha256(content).hexdigest().startswith(digest):
        raise ProductChecksumError()
    return json.loads(content)


def published_product_key_hits(public, keys):
    """Read only the verified name buckets touched by this review batch."""
    index, problem = _read_search_asset(public, "search-products", PRODUCT_INDEX_FILE)
    if problem or not isinstance(index, dict) or index.get("version") != 2 or not isinstance(index.get("routes"), dict):
        raise ValueError("약가 품목 색인을 확인할 수 없습니다.")
    buckets = {}
    for key in keys:
        buckets.setdefault(product_route(key), set()).add(key)
    hits = set()
    for route, names in buckets.items():
        if route in index["routes"]:
            section = _product_shard(public, route, index["routes"][route])
            if not isinstance(section, dict) or not isinstance(section.get("queries"), dict):
                raise ValueError("약가 품목 이름 자료를 확인할 수 없습니다.")
            hits.update(names.intersection(section["queries"]))
    return hits


def read_published_finder(public: Path | None = None):
    """The criterion keys by position and a reader of the finder's files, or nothing on a site without them."""
    root = (PUBLIC if public is None else public) / "search-slices"
    if not (root / "find").is_dir():
        return [], None
    read = lambda path: json.loads((root / path).read_text(encoding="utf-8"))
    return read("keys.json")["keys"], lambda number: read(f"find/{number}.json")


def read_published_products(public: Path | None = None, *, key="", route="", exact_key="") -> tuple[object | None, LookupProblem | None]:
    index, problem = _read_search_asset(public, "search-products", PRODUCT_INDEX_FILE)
    if not isinstance(index, dict) or index.get("version") != 2:
        return index, problem
    public = PUBLIC if public is None else public

    read = partial(_product_shard, public)
    try:
        if not route:
            return None, None
        routes = index["routes"]
        if route.startswith("codes/"):
            return ({"version": 1, "aliases": {}, "names": {}, **read(route, routes[route])}
                    if route in routes else None), None
        exact_key = exact_key or key
        for selected in dict.fromkeys((exact_key, key, SOUNDS_LIKE + sound_key(key))):
            named_route = product_route(selected)
            result = read(named_route, routes[named_route]) if named_route in routes else None
            if result is not None and selected in result["queries"]:
                break
        else:
            return None, None
        canonical, base, group, codes, ordinary, *_ = result["queries"][selected]
        data = read(f"groups/{group}", group) if group else {"rows": [], "links": {}, "criteria": {}}
        wanted = set(codes)
        permits = {**data.get("permits", {}), **result.get("permits", {})}
        return {
            "version": 1, "aliases": {key: canonical, base: canonical}, "names": {key: codes, base: codes},
            "rows": [*data["rows"], *(row for row in result["rows"] if row[0] in wanted)],
            "links": {**data["links"], **result["links"]}, "criteria": {**data["criteria"], **result["criteria"]},
            **({"permits": permits} if permits else {}), **({"ordinary": True} if ordinary else {}),
        }, None
    except ProductChecksumError:
        return None, LookupProblem.CHECKSUM
    except (KeyError, OSError, TypeError, ValueError):
        return None, LookupProblem.UNREADABLE


def read_published_targets(public: Path | None, index_path: str, shard_path: str = "", shard: str = ""
                           ) -> tuple[dict | None, dict, LookupProblem | None]:
    index, problem = _read_search_asset(public, "search-targets", index_path)
    if not isinstance(index, dict) or index.get("version") != 1:
        return None, {}, problem if index is None else LookupProblem.UNREADABLE
    public = PUBLIC if public is None else public
    try:
        if not shard or not (digest := index["shards"].get(shard)):
            return index, {}, None
        content = (public / shard_path).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            return None, {}, LookupProblem.CHECKSUM
        return index, {shard: json.loads(content)}, None
    except (KeyError, OSError, TypeError, ValueError):
        return None, {}, LookupProblem.UNREADABLE


class ProductChecksumError(ValueError):
    pass


def _coverage_classes(public: Path, view: dict | None = None) -> dict[tuple[str, str], str]:
    try:
        if view is None:
            content = _pinned_bytes(public, "coverage-phase1", _COVERAGE_PATH)
            if content is None:
                return {}
            view = json.loads(content)
        if not isinstance(view, dict) or view.get("schema_version") != 1:
            return {}
        members = view.get("benefit_members")
        if not isinstance(members, list):
            return {}
        classes = {}
        for member in members:
            item, revision, path = member["item_id"], member["revision_id"], member["path_display"]
            if (not isinstance(item, str) or not isinstance(revision, str)
                    or not isinstance(path, list) or not all(isinstance(part, str) for part in path)):
                return {}
            classes[item, revision] = " › ".join(path)
        return classes
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        return {}


def read_published_coverage(public: Path) -> tuple[dict, dict]:
    view, problem = _read_search_asset(public, "coverage-phase1", _COVERAGE_PATH)
    if problem is not None:
        raise ValueError("수록 범위 색인을 확인할 수 없습니다.")
    if view is None:
        return {}, {}
    if not isinstance(view, dict) or view.get("schema_version") != 1:
        raise ValueError("수록 범위 색인 형식을 확인할 수 없습니다.")
    claims_by_revision = view.get("reviewed_claims", {})
    parser = _PinParser("reviewed-claims")
    try:
        parser.read(public)
    except (OSError, ValueError):
        pass
    unavailable = set()
    if parser.pin is not None:
        pinned_revisions = (parser.pin.get("data-revisions") or "").split()
        revisions = set(pinned_revisions)
        claims, problem = _read_search_asset(public, "reviewed-claims", REVIEWED_CLAIMS_PATH, pin=parser.pin)
        if (problem is not None or len(revisions) != len(pinned_revisions)
                or not isinstance(claims, dict) or claims.keys() != revisions
                or not all(isinstance(rows, list) and rows and all(map(valid_reviewed_claim, rows)) for rows in claims.values())):
            claims_by_revision = {}
            unavailable = revisions
        else:
            claims_by_revision = claims
    members = {}
    for member in (*view["benefit_members"], *view.get("date_members", ())):
        key = member["item_id"], member["revision_id"]
        claims = claims_by_revision.get(key[1])
        if claims:
            member = {**member, "claims": claims}
        elif key[1] in unavailable:
            member = {**member, "claims_state": "unavailable"}
        members[(*key, member.get("attachment_ordinal"))] = member
    return view, members


def coverage_record(record, members):
    sequence = record["sequence"]
    if record.get("series") == BENEFIT_SERIES:
        sequence = sequence.rsplit(":", 1)[-1]
    key = record["key"], sequence
    member = members.get((*key, record.get("coverage_ordinal"))) or members.get((*key, None))
    if member is None:
        return record
    return {**record, "title": member.get("title_display") or record["title"],
            "classDisplay": " › ".join(member.get("path_display", ())), "coverageMember": member}


def _apply_coverage_classes(records: list[dict], classes: dict[tuple[str, str], str]) -> None:
    for row in records:
        if row.get("series") == BENEFIT_SERIES and not row.get("role"):
            key = row["key"], row["sequence"].rsplit(":", 1)[-1]
            if key in classes:
                row["classDisplay"] = classes[key]


def indexes_match_database(database_hash: str, index_hashes: dict[str, str]) -> bool:
    try:
        build = json.loads(DB_PATH.with_name("site-build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return build == {"db_sha256": database_hash, "index_sha256": index_hashes}


def read_published_indexes(public: Path | None = None, *, coverage: dict | None = None) -> tuple[list[dict], dict[str, str]] | None:
    public = PUBLIC if public is None else public
    try:
        directory = public.stat()
        records = []
        hashes = {}
        for filename, is_document in (
            ("search-index.json", False),
            ("documents-index.json", True),
        ):
            contents = (public / filename).read_bytes()
            rows = json.loads(contents.decode("utf-8"))
            text_fields = ("role",) if is_document else ("key", "action")
            required = ("title", "body", "effective_date", "notice_number", "sequence", *text_fields)
            if not isinstance(rows, list) or any(
                not isinstance(row, dict)
                or any(not isinstance(row.get(key), str) for key in required)
                or any(row.get(key) is not None and not isinstance(row[key], str)
                       for key in ("class_header", "aliases", "hira_url", "source_name"))
                or (is_document and (row["role"] not in ROLE_ORDER or type(row.get("ordinal")) is not int))
                or (not is_document and (row.get("role", "") != ""
                    or not isinstance(row.get("cited_codes", []), list)
                    or any(not isinstance(code, str) for code in row.get("cited_codes", []))))
                for row in rows
            ):
                return None
            records.extend(rows)
            hashes[filename] = hashlib.sha256(contents).hexdigest()
        _apply_coverage_classes(records, _coverage_classes(public, coverage))
        current_directory = public.stat()
        if (directory.st_dev, directory.st_ino) != (current_directory.st_dev, current_directory.st_ino):
            return None
        return records, hashes
    except (OSError, ValueError):
        return None


def read_database() -> list[dict]:
    try:
        DB_PATH.stat()
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            has_sources = con.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'qa_sources'"
            ).fetchone()
            provenance_columns = ", q.source_page, q.attribution, q.source_ordinal AS qa_source_ordinal" if has_sources else ""
            provenance_join = "LEFT JOIN qa_sources q ON q.attachment_id = a.attachment_id" if has_sources else ""
            rows = con.execute(f"""
                SELECT e.*, v.효력일, v.발령번호, v.일련번호,
                       a.original_name AS source_name, a.sha256 AS source_sha256,
                       a.role AS source_role, a.ordinal AS source_ordinal{provenance_columns}
                FROM entries e
                JOIN versions v ON v.ver_id = e.ver_id
                JOIN attachments a ON a.attachment_id = e.attachment_id
                {provenance_join}
                ORDER BY e.block_identity, v.효력일, v.일련번호, a.sha256, e.id
            """)
            return [record_from_row(row) for row in rows]
    except FileNotFoundError as exc:
        raise RuntimeError(f"검색 DB가 없습니다: {DB_PATH} (`python ingest.py`를 먼저 실행하세요)") from exc
    except (OSError, sqlite3.DatabaseError, IndexError) as exc:
        raise RuntimeError("검색 DB를 읽을 수 없습니다. `python ingest.py`로 다시 생성하세요") from exc


def search_records() -> SearchSnapshot:
    published = read_published_indexes()
    if published is None:
        return SearchSnapshot(read_database(), published=False)
    records, index_hashes = published
    try:
        try:
            database_hash = file_sha256(DB_PATH)
        except FileNotFoundError:
            return SearchSnapshot(records, published=True, index_hashes=index_hashes)
        if indexes_match_database(database_hash, index_hashes):
            with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
                con.execute("SELECT 1 FROM versions LIMIT 1").fetchone()
            return SearchSnapshot(records, published=True, index_hashes=index_hashes)
        database_records = read_database()
    except (OSError, sqlite3.DatabaseError, RuntimeError):
        return SearchSnapshot(records, published=True, fallback=SearchFallback.DATABASE_UNREADABLE,
                              index_hashes=index_hashes)
    fallback = (
        SearchFallback.INDEX_UNPAIRED
        if matches_ingest_run(DB_PATH, DB_PATH.parent / "normalized", database_hash)
        else SearchFallback.INGEST_REQUIRED
    )
    return SearchSnapshot(database_records, published=False, fallback=fallback)


def database_body(row: sqlite3.Row) -> str:
    body = row["search_body"] if "search_body" in row.keys() else None
    return row["body"] if body is None else body


def record_from_row(row: sqlite3.Row) -> dict:
    body = database_body(row)
    truncated = bool(row["class_no"]) and len(body) > MAX_BODY_CHARS
    return {
        "key": row["block_identity"],
        "title": row["title"],
        "body": body[:MAX_BODY_CHARS] if truncated else body,
        **({"truncated": True} if truncated else {}),
        "action": row["action"],
        "class_no": row["class_no"],
        "class_header": row["class_header"],
        "effective_date": row["효력일"],
        "notice_number": row["발령번호"],
        "sequence": row["일련번호"],
        "source_name": row["source_name"],
        "source_sha256": row["source_sha256"],
        "role": "" if row["class_no"] else row["source_role"],
        "ordinal": row["source_ordinal"],
        **({"source_page": row["source_page"], "attribution": row["attribution"],
            "source_ordinal": row["qa_source_ordinal"]}
           if "source_page" in row.keys() and row["source_page"] else {}),
    }


def latest_notice() -> tuple[str, str] | None:
    """DB에 수록된 가장 최근 발령 고시의 (발령일자, 발령번호)."""
    try:
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            row = con.execute(
                "SELECT 발령일자, 발령번호 FROM versions ORDER BY 발령일자 DESC, 일련번호 DESC LIMIT 1"
            ).fetchone()
    except sqlite3.DatabaseError:
        return None
    return (row[0], row[1]) if row else None


def restore_truncated_bodies(records: list[dict]) -> list[dict]:
    if not any(record.get("truncated") for record in records):
        return records
    restored = records.copy()
    try:
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            for index, record in enumerate(records):
                if not record.get("truncated"):
                    continue
                rows = con.execute("""
                    SELECT e.*
                    FROM entries e JOIN versions v USING (ver_id) JOIN attachments a USING (attachment_id)
                    WHERE v.일련번호 = :sequence AND e.title = :title AND (
                        (e.class_no = '' AND a.role = :role AND a.ordinal = :ordinal) OR
                        (e.class_no != '' AND e.block_identity = :key AND e.action = :action
                         AND a.original_name = :source_name)
                    )
                """, {field: record.get(field) for field in
                      ("sequence", "title", "role", "ordinal", "key", "action", "source_name")})
                prefix = record["body"]
                bodies = {body for row in rows if len(body := database_body(row)) > len(prefix) and body.startswith(prefix)}
                if len(bodies) == 1:
                    restored[index] = {**record, "body": bodies.pop(), "truncated": False}
    except sqlite3.DatabaseError:
        pass
    return restored


def published_labels(public, groups, day):
    """Read only explicitly requested label bundles for the selected editions."""
    raw = _pinned_bytes(public, "permit-labels", "mfds/labels/index.json")
    if not raw:
        raise ValueError("허가사항 목록을 확인할 수 없습니다.")
    routes = json.loads(raw)
    result = {}
    for group in groups:
        record = group.records[0]
        key = record["key"]
        if key not in routes:
            continue
        route = routes[key]
        labels = []
        if route.get("digest") and route["sequence"] == record["sequence"]:
            checksum = route["digest"]
            if len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
                raise ValueError("허가사항 지문이 잘못되었습니다.")
            content = (public / "mfds/labels" / (checksum + ".json")).read_bytes()
            if hashlib.sha256(content).hexdigest() != checksum:
                raise ValueError("허가사항 지문이 다릅니다.")
            labels = json.loads(content)
            for item in labels:
                for field in ("efficacy", "usage"):
                    item[field] = next((r for r in item[field] if r[0][:10].replace("-", "") <= day), None)
        result[key] = {field: route[field] for field in ("target", "label", "successors") if field in route}
        result[key]["items"] = labels
    return result
