from __future__ import annotations

import collections
import hashlib
import json
import re
from dataclasses import dataclass

from drug_criteria.contracts.mfds_permits import permit_detail_url
from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.search.names import brand_name, withdrawal_label
from drug_criteria.search.query_shape import (compact_name, incomplete_combination_dose, normalize_query_text, permit_base, permit_label,
                                             permit_search_term, product_form, product_query)


MFDS_INDEX_FIELDS = (
    "item_seq", "item_name", "entp_name", "main_item_ingr", "main_item_ingr_eng",
    "permit_date", "revision_count", "content_key", "withdrawn", "detail_version",
)
MFDS_INDEX_DICT_FIELDS = ("entp_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "withdrawn")
PERMIT_FORMS = {"정", "필름코팅정", "캡슐", "경질캡슐", "연질캡슐", "산", "과립", "시럽", "액", "내복액",
                "현탁액", "주", "주사", "주사액", "점안액", "점비액", "크림", "연고", "겔", "패취", "패치", "좌약"}

PERMIT_NOTICE = re.compile(r"(?:\d{4}-\d{2}-\d{2}|\d{8}|(?:고시 )?제?\d{4}-\d+호?)\Z")


SHORT_LATIN = re.compile(r"[a-z]{2,4}\Z")


def term_in(term, text):
    """A short Latin term counts only at the start of a Latin word; termIn in search-core.js agrees."""
    if term not in text:
        return False
    return not SHORT_LATIN.match(term) or bool(re.search(r"(?<![a-zà-öø-ɏ])" + term, text))


def published_permits(path, phrase, aliases):
    term = permit_search_term(phrase, aliases)
    if len(term) < 2 or PERMIT_NOTICE.fullmatch(term) or not path.is_file():
        return [], [], False, set()
    index = json.loads(path.read_bytes())
    names = [normalize_query_text(name) for name in index["item_name"]]
    brands = [brand_name(name) for name in names]
    fields = ("entp_name", "main_item_ingr", "main_item_ingr_eng")
    term_hits = {name: {i for i, text in enumerate(index["dicts"][name])
                        if term_in(term, normalize_query_text(str(text)))} for name in fields}
    matches = []
    for index_row, brand in enumerate(brands):
        for tier, hit in enumerate((brand == term, brand.startswith(term),
                                   term_in(term, names[index_row]) and not (re.fullmatch("[가-힣]주", term)
                                       and re.match(r"(?:$|[0-9(\s])", names[index_row].partition(term)[2])),
                                   any(index[name][index_row] in term_hits[name] for name in fields))):
            if hit:
                matches.append((tier, index_row))
                break
    matches.sort()
    labels = [permit_label(names[row]) for _, row in matches]
    permits = [[str(index["item_seq"][row]), dose, permit_detail_url(index["item_seq"][row])]
               for (_, row), (_, dose) in zip(matches, labels, strict=True)]
    name, wanted = product_query(phrase)
    if not wanted:
        base_rows = [row for tier, row in matches if tier < 2
                     and (not brands[row][len(phrase):].strip() or brands[row][len(phrase):].strip() in PERMIT_FORMS)
                     and all(phrase not in normalize_query_text(index["dicts"][key][index[key][row]])
                             for key in ("main_item_ingr", "main_item_ingr_eng"))]
        if base_rows:
            return permits, [], True, {compact_name(brands[row]) for row in base_rows}
        if matches and (len(matches) <= 8 or len(matches) <= 16 and all(tier < 2 for tier, _ in matches)):
            tier, row = matches[0]
            if tier < 3 and all(phrase not in normalize_query_text(index["dicts"][key][index[key][row]])
                                for key in ("main_item_ingr", "main_item_ingr_eng")):
                return permits, [], True, set()
        return permits, [], False, set()
    requested, form = permit_base(name), product_form(name)

    candidates = []
    for match, (tier, row), (stem, dose) in zip(permits, matches, labels, strict=True):
        formulation = product_form(stem)
        named = permit_base(stem) == requested and (not form or formulation == form)
        ingredients = ingredient_parts(index["dicts"]["main_item_ingr"][index["main_item_ingr"][row]])
        ingredient = not form and any(compact_name(part).removesuffix("장용과립") == requested for part in ingredients)
        exact = (named or ingredient) and bool(dose) and not wanted.startswith(":") and wanted in dose.split(",")
        family = (formulation, *sorted(set(ingredients))) if named and formulation and ingredients else ()
        candidates.append((match, tier, named, ingredient, family, exact, stem))
    anchor = next((family for _, _, _, _, family, exact, _ in candidates if exact and family), ())
    anchor = anchor or next((family for match, _, _, _, family, _, _ in candidates if match[1] and family), ())
    groups = {name: [] for name in ("exact", "incomplete", "different", "similar")}
    ingredient_exact, related_form, exact_brands = [], [], set()
    for match, tier, named, ingredient, family, exact, stem in candidates:
        if exact:
            (groups["exact"] if family else ingredient_exact).append([*match, "exact"])
            exact_brands.add(stem)
        elif (named or ingredient) and incomplete_combination_dose(match[1], wanted):
            groups["incomplete"].append([*match, "incomplete"])
        elif match[1] and anchor and family == anchor:
            groups["different"].append([*match, "different"])
        elif tier < 3 or named or ingredient:
            (related_form if form and named else groups["similar"]).append([*match, "similar"])
    groups["exact"].extend(ingredient_exact)
    groups["similar"][:0] = related_form
    strengths = [row for rows in groups.values() for row in rows]
    return permits, strengths, bool(matches), exact_brands


MFDS_BLOCK_ROWS = 128
MFDS_GRAM_BUCKETS = 256
MFDS_GRAM = re.compile(r"[0-9a-z²³¹¼-¾à-öø-ɏα-ωℓⅰ-ⅿ①-⑳ㄱ-ㆎ一-鿿가-힣]{2}")
MFDS_SHARD_FORMAT_VERSION = 1
PRODUCT_FIELDS = ("item_seq", "item_name", "main_item_ingr", "main_item_ingr_eng", "permit_date", "status", "cancel_date")


@dataclass(frozen=True)
class MfdsLayout:
    block_rows: int
    gram_buckets: int
    gram: re.Pattern
    shard_format_version: int


def mfds_layout() -> MfdsLayout:
    return MfdsLayout(MFDS_BLOCK_ROWS, MFDS_GRAM_BUCKETS, MFDS_GRAM, MFDS_SHARD_FORMAT_VERSION)


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def encode_mfds_index(rows: list[list[object]]) -> dict:
    """Column-oriented index: one array per field, which compresses better than rows.

    Product numbers become integers, and each current-indication hash becomes a small group id
    (the browser only compares them).
    """
    columns: dict[str, list[object]] = {field: [row[i] for row in rows] for i, field in enumerate(MFDS_INDEX_FIELDS)}
    dicts: dict[str, list[object]] = {}
    for field in MFDS_INDEX_DICT_FIELDS:
        ids: dict[object, int] = {}
        columns[field] = [ids.setdefault(value, len(ids)) for value in columns[field]]
        dicts[field] = list(ids)
    groups: dict[object, int] = {}
    columns["content_group"] = [groups.setdefault(value, len(groups)) for value in columns.pop("content_key")]
    columns["item_seq"] = [int(value) for value in columns["item_seq"]]
    return {**columns, "dicts": dicts}


def gram_bucket(gram: str, buckets: int = MFDS_GRAM_BUCKETS) -> int:
    """Same formula as gramBucket in drug_criteria/site/assets/search-core.js."""
    return (ord(gram[0]) * 65599 + ord(gram[1])) % buckets


def row_texts(row: list[object]) -> list[str]:
    """The lowercased texts matchMfds searches: product name, ingredients, English ingredients, maker."""
    return [str(row[1]).lower(), str(row[3]).lower(), str(row[4]).lower(), str(row[2]).lower()]


def mfds_build_id(encoded: dict, settings: MfdsLayout) -> str:
    layout = {
        "block_rows": settings.block_rows,
        "gram_buckets": settings.gram_buckets,
        "gram_pattern": settings.gram.pattern,
        "gram_flags": settings.gram.flags,
        "shard_format_version": settings.shard_format_version,
    }
    return hashlib.sha256(_compact_json({"layout": layout, "index": encoded}).encode("utf-8")).hexdigest()[:12]


def mfds_shards(rows, encoded, build, layout):
    """Blocks of product rows plus, per two-character fragment, the blocks that contain it.

    Every block holding a term holds all of the term's fragments, so the blocks listed for all of them
    are a complete candidate set. Only fragments of letters and digits are listed; punctuation and spaces
    are not searched for. Each file carries the build id so the browser never mixes builds.
    """
    order = sorted(range(len(rows)), key=lambda r: (rows[r][3], r))
    grams: list[dict[str, set[int]]] = [collections.defaultdict(set) for _ in range(layout.gram_buckets)]
    for block, start in enumerate(range(0, len(order), layout.block_rows)):
        ids = order[start:start + layout.block_rows]
        payload = {"build": build, "row": ids,
                   **{field: [encoded[field][r] for r in ids]
                      for field in ("item_seq", "item_name", "revision_count", "content_group", "detail_version")},
                   **{field: [rows[r][MFDS_INDEX_FIELDS.index(field)] for r in ids] for field in MFDS_INDEX_DICT_FIELDS}}
        yield f"blocks/{block}.json", _compact_json(payload).encode()
        for r in ids:
            for text in row_texts(rows[r]):
                for i in range(len(text) - 1):
                    gram = text[i:i + 2]
                    if layout.gram.fullmatch(gram):
                        grams[gram_bucket(gram, layout.gram_buckets)][gram].add(block)
    for bucket, table in enumerate(grams):
        payload = {"build": build, "grams": {gram: sorted(blocks) for gram, blocks in table.items()}}
        yield f"grams/{bucket}.json", _compact_json(payload).encode()


def mfds_index(rows, layout):
    encoded = encode_mfds_index(rows)
    build = mfds_build_id(encoded, layout)
    return encoded, build, _compact_json({**encoded, "build": build}).encode()


def product_summary(record: dict) -> dict:
    return {key: record.get(key) or "" for key in PRODUCT_FIELDS}


def project_mfds(items, emit):
    layout = mfds_layout()
    rows = mfds_item_rows(items, emit)
    encoded, build, content = mfds_index(rows, layout)
    emit("search-index.json", content)
    for path, content in mfds_shards(rows, encoded, build, layout):
        emit(path, content)
    return rows, build


def mfds_item_rows(items, emit):
    rows = []
    for filename, record in items or ():
        revisions = record.get("revisions") or []
        detail_version = hashlib.sha256(_compact_json(record).encode("utf-8")).hexdigest()[:16]
        rows.append([
            record["item_seq"],
            record["item_name"],
            record["entp_name"],
            "|".join(ingredient_parts(record["main_item_ingr"])),
            record.get("main_item_ingr_eng", ""),
            record["permit_date"],
            len(revisions),
            revisions[0]["content_sha256"] if revisions else "",
            withdrawal_label(record),
            detail_version,
        ])
        emit(f"items/{filename}", _compact_json({**record, "detail_version": detail_version}).encode())
    rows.sort(key=lambda r: (r[1], r[0]))
    return rows
