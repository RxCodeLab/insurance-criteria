import json as _json
from pathlib import Path as _Path
from dataclasses import dataclass


VERIFIED_THROUGH = "20261208"
LIST_ROLES = {"list": "annex2", "list_2_2": "annex2-2"}
BOARD = "https://www.mohw.go.kr"


@dataclass(frozen=True)
class Attachment:
    ordinal: int
    file_id: str
    sha256: str
    role: str
    layout: str | None = None
    board: str | None = None

    @property
    def filename(self):
        return f"mohw-{self.board}-{self.file_id}" if self.board else f"fl-{self.file_id}"

    @property
    def url(self):
        if self.board:
            return f"{BOARD}/boardDownload.es?bid=0026&list_no={self.board}&seq={self.file_id}"
        return f"https://www.law.go.kr/LSW/flDownload.do?flSeq={self.file_id}"


@dataclass(frozen=True)
class RowDate:
    level: str
    value: str
    date: str
    operation: str = "apply"


@dataclass(frozen=True)
class Proviso:
    clause: str
    rows: tuple[RowDate, ...] = ()


@dataclass(frozen=True)
class Delisting:
    attachment: int
    quote: str
    disposition: str
    keys: tuple[tuple[str, str], ...]
    destination: tuple[int, str] | None = None


@dataclass(frozen=True)
class AmendTable:
    index: int
    scope: str
    group: str
    replaces_item: bool = False


@dataclass(frozen=True)
class AmendDelete:
    level: str
    value: str
    quote: str


@dataclass(frozen=True)
class OwnAmendment:
    attachment: int
    tables: tuple[AmendTable, ...] = ()
    deletions: tuple[AmendDelete, ...] = ()


@dataclass(frozen=True)
class Carried:
    notice: str
    effective: str
    keys: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class FieldCorrection:
    key: str
    field: str
    printed: str | None
    corrected: str | None
    quote: str | None = None


@dataclass(frozen=True)
class Remark:
    key: str
    field: str
    value: str
    notice: str
    other: str
    amendments: tuple[str, ...]
    annexes: tuple[str, str]
    text: str


@dataclass(frozen=True)
class UnsourcedListing:
    key: str
    notice: str
    field: str
    quotes: tuple[tuple[str, str], ...]
    text: str


@dataclass(frozen=True)
class Excluded:
    id: str
    notice: str
    issued: str
    effective: str
    attachments: tuple[tuple[int, str, str], ...]
    reason: str


@dataclass(frozen=True)
class Source:
    id: str
    notice: str
    issued: str
    effective: str
    rows: int
    attachments: tuple[Attachment, ...]
    deferred: tuple[tuple[str, int], ...] = ()
    proviso: Proviso | None = None
    delistings: tuple[Delisting, ...] = ()
    listed_effective: str | None = None
    label: str | None = None
    supersedes_scheduled: bool = False
    own: OwnAmendment | None = None
    listed_issued: str | None = None
    rewrite: tuple[int, str] | None = None
    carried: tuple[Carried, ...] = ()
    stale: tuple[str, ...] = ()
    board: str | None = None
    amendment: tuple[int, ...] = ()
    corrections: tuple[FieldCorrection, ...] = ()
    remarks: tuple[Remark, ...] = ()

    @property
    def url(self):
        if self.board:
            return f"{BOARD}/board.es?mid=a10409020000&bid=0026&act=view&list_no={self.board}"
        return f"https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq={self.id}"


_REGISTRY_PATH = _Path(__file__).resolve().parents[1] / "contracts" / "selective_benefit_registry.json"
_SCHEMA_PATH = _REGISTRY_PATH.with_suffix(".schema.json")

_RECORD_CLASSES = {
    record.__name__: record
    for record in (Attachment, RowDate, Proviso, Delisting, AmendTable, AmendDelete, OwnAmendment, Carried,
                   FieldCorrection, Remark, UnsourcedListing, Excluded, Source)
}
_TUPLE_FIELDS = {
    "RowKey": ("level", "value"),
    "Destination": ("attachment", "quote"),
    "AnnexRange": ("first", "last"),
    "NoticeQuote": ("notice", "quote"),
    "ExcludedAttachment": ("ordinal", "file_id", "sha256"),
    "DeferredDate": ("date", "rows"),
    "Rewrite": ("attachment", "quote"),
    "ReviewedEntry": ("notice", "kind", "key"),
    "CheckEntry": ("scope", "kind", "key"),
    "ReasonEntry": ("notice", "kind", "key", "reason"),
    "MissingNotice": ("notice", "reason"),
}
_JSON_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}


def _load_registry(path=_REGISTRY_PATH):
    def unique_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Selective-benefit registry has a duplicate JSON property")
        return obj

    def decode(value, shape, location):
        if "$ref" in shape:
            name = shape["$ref"].removeprefix("#/$defs/")
            record = decode(value, schema["$defs"][name], location)
            if name in _RECORD_CLASSES:
                return _RECORD_CLASSES[name](**record)
            return tuple(record[field] for field in _TUPLE_FIELDS[name])
        if "anyOf" in shape:
            non_null, null = shape["anyOf"]
            return decode(value, null if value is None else non_null, location)

        kind = shape["type"]
        if type(value) is not _JSON_TYPES[kind]:
            raise ValueError(f"{location}: expected {kind}")
        if kind == "object":
            unknown = value.keys() - shape["properties"].keys()
            missing = set(shape["required"]).difference(value)
            if unknown or missing:
                raise ValueError(f"{location}: unknown properties {sorted(unknown)}, missing properties {sorted(missing)}")
            return {key: decode(item, shape["properties"][key], f"{location}.{key}") for key, item in value.items()}
        if kind == "array":
            items = tuple(decode(item, shape["items"], f"{location}[{index}]") for index, item in enumerate(value))
            if shape.get("uniqueItems") and len(set(items)) != len(items):
                raise ValueError(f"{location}: duplicate record")
            return items
        return value

    schema = _json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    data = _json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    tables = decode(data, schema, "selective-benefit registry")
    for name in ("MISSING_NOTICES", "INCOMPLETE_ROWS", "TEXT_DIFFERENCES"):
        entries = tables[name]
        if name == "MISSING_NOTICES":
            table = dict(entries)
        else:
            table = {(notice, kind, key): reason for notice, kind, key, reason in entries}
        if len(table) != len(entries):
            raise ValueError(f"{name}: duplicate record key")
        tables[name] = table
    for name in ("REVIEWED_EXCEPTIONS", "REVIEWED_CHECKS"):
        tables[name] = frozenset(tables[name])
    return tables


_tables = _load_registry()
SOURCES = _tables["SOURCES"]
EXCLUDED = _tables["EXCLUDED"]
MISSING_NOTICES = _tables["MISSING_NOTICES"]
REMARKS = _tables["REMARKS"]
UNSOURCED_LISTINGS = _tables["UNSOURCED_LISTINGS"]
INCOMPLETE_ROWS = _tables["INCOMPLETE_ROWS"]
TEXT_DIFFERENCES = _tables["TEXT_DIFFERENCES"]
REVIEWED_EXCEPTIONS = _tables["REVIEWED_EXCEPTIONS"]
REVIEWED_CHECKS = _tables["REVIEWED_CHECKS"]
del _tables
