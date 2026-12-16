import hashlib
import json
import math
import re
import shutil
import sqlite3
import struct
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

from drug_criteria.contracts.criterion_text import criterion_text
from drug_criteria.contracts.lookup_scoring import SCORING, packed_terms, unpack_terms
from drug_criteria.contracts.onc_titles import ONC_SECTION_ALIASES
from drug_criteria.infra.common import file_sha256
from drug_criteria.search.local import LOOKUP_VERSION, lookup_words, query_forms
from drug_criteria.search.semantic.build import (
    CACHE_FORMAT, COMMIT, DIM, FILE_HASHES, MAX_TOKENS, MODEL, WEIGHTS, Encoder, digest, model_files, quantize_vector,
)
from drug_criteria.site.urls import official_hira_url, page_slugs
from drug_criteria.storage.semantic import safe_url


POSTINGS = 64
BODY_TERM_DOCUMENTS = 2
BIGRAM_DOCUMENTS = 3
GENERIC_SHARE = 0.1
BM25_K1 = 1.2
BM25_B = 0.75
_HANGUL = re.compile(r"[가-힣]")
_IDENTIFIER = re.compile(r"(?=.*[a-z])(?=.*[0-9])[a-z0-9]+")
_COMPLICATION = re.compile(r"(?<= )[가-힣]+[병증]성(?= [가-힣])")
_SENTENCE = re.compile(r"(?<=[.。])\s+")
INCIDENTAL_CUES = ("주의사항", "경고", "금기", "위험인자", "위험 인자", "위험요인", "위험 요인", "고위험", "기왕력", "과거력",
                   "병력", "합병증", "동반질환", "제외대상", "제외 대상", "제외함", "제외한다", "인정하지 아니", "인정하지 않")


def model_cache(cache):
    return cache / "models" / COMMIT


def fetch_model(cache):
    target = model_cache(cache)
    for name, expected in FILE_HASHES.items():
        source = target / name
        if source.is_file():
            continue
        source.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=source.parent, delete=False) as temp:
            temporary = Path(temp.name)
            try:
                with urlopen(f"https://huggingface.co/{MODEL}/resolve/{COMMIT}/{name}", timeout=60) as response:
                    shutil.copyfileobj(response, temp)
                temp.close()
                if file_sha256(temporary) != expected:
                    raise ValueError(f"의미 검색 모델 파일의 SHA-256이 다릅니다 ({name})")
                temporary.replace(source)
            finally:
                temporary.unlink(missing_ok=True)
    return model_files(target, None)


def in_force(row, as_of):
    return row["action"] != "삭제" and not (row.get("valid_to") and row["valid_to"] <= as_of)


def span_receipt(item):
    return ({key: value for key, value in item.items() if key not in {"text", "path"}},
            tuple(item["path"]), digest(item["text"].encode()))


def source_item(identity, record, page):
    source = record.get("hira_url")
    notice = (official_hira_url(source) if source else
              "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=" + quote(str(record["sequence"])))
    if not safe_url(notice):
        raise ValueError(f"의미 검색에 필요한 공식 출처 주소가 없습니다 ({identity})")
    return {
        "item_id": identity, "title": record["title"], "text": record.get("source_body", record["body"]),
        "path": [page["class_header"]], "page": page["path"], "url": notice,
        "valid_from": record["effective_date"], "hira": bool(source),
    }


def approved_criterion_spans(inputs, as_of):
    newest, active = {}, {}
    for document in (*inputs.documents, *inputs.hira_documents):
        version = document["version"]
        order = version["시행일자"], version["행정규칙일련번호"]
        attachments = {row["ordinal"]: row for row in document["attachments"]}
        for row in document["entries"]:
            if not row["class_no"] or row.get("series") or row.get("link_only"):
                continue
            identity = row["block_identity"]
            if identity not in newest or order > newest[identity][0]:
                newest[identity] = order, row["class_no"]
            if order[0] and order[0] <= as_of and (identity not in active or order > active[identity][0]):
                active[identity] = order, row, attachments[row["attachment_ordinal"]]
    series_ids = {row["block_identity"] for document in inputs.series_documents for row in document["entries"]
                  if row["class_no"]}
    slugs = page_slugs([*newest, *series_ids])
    headings = {**inputs.class_headings, "일반원칙": "일반원칙"}
    approved = {}
    for identity, (order, row, attachment) in active.items():
        if not in_force(row, as_of):
            continue
        record = {**criterion_text(row, attachment), "effective_date": order[0], "sequence": order[1]}
        class_no = newest[identity][1]
        page = {"path": f"criteria/{quote(slugs[identity])}.html",
                "class_header": headings.get(class_no, f"[{class_no}]")}
        approved[identity] = span_receipt(source_item(identity, record, page))
    return approved


def current_criteria(groups, catalog, as_of):
    pages = {entry["identity"]: entry for entry in catalog}
    for records in groups:
        record = next((row for row in records if row["effective_date"] and row["effective_date"] <= as_of), None)
        if record is None or not in_force(record, as_of):
            continue
        identity = record["identity"]
        yield source_item(identity, record, pages[identity])


def vector_model(purpose):
    return f"{COMMIT}/{purpose}/" + "/".join(FILE_HASHES.values())


def vector_cache(cache, purpose, model, authority, source, compute):
    cache.execute("""CREATE TABLE IF NOT EXISTS publication_vectors (
        purpose TEXT, model TEXT, authority TEXT, source TEXT, checksum TEXT NOT NULL, vector BLOB NOT NULL,
        PRIMARY KEY (purpose, model, authority, source))""")
    key = purpose, model, authority, source
    record = cache.execute("""SELECT checksum, vector FROM publication_vectors
        WHERE purpose=? AND model=? AND authority=? AND source=?""", key).fetchone()
    if record is not None:
        checksum, vector = record
        if checksum != digest(vector):
            raise ValueError("게시용 의미 검색 캐시의 벡터 지문이 다릅니다.")
        return vector, True
    vector = compute()
    cache.execute("INSERT OR IGNORE INTO publication_vectors VALUES (?, ?, ?, ?, ?, ?)",
                  (*key, digest(vector), vector))
    return vector, False


def criterion_vectors(cache_db, items, encoder, *, approved_spans=None, authority=None):
    items = list(items)
    if approved_spans is not None:
        actual = {item["item_id"]: span_receipt(item) for item in items}
        if len(actual) != len(items) or actual != approved_spans:
            raise ValueError("의미 검색 입력이 허용된 약제 급여기준 원문과 다릅니다.")
    vectors = bytearray()
    counts = []
    hits = added = 0
    model_key = vector_model(CACHE_FORMAT)
    with closing(sqlite3.connect(cache_db)) as cache:
        cache.execute("""CREATE TABLE IF NOT EXISTS chunks (
            model TEXT, tokens TEXT, vector BLOB NOT NULL, PRIMARY KEY (model, tokens))""")
        for item in items:
            start = len(vectors) // DIM
            for tokens in encoder.passage(item):
                key = (model_key, hashlib.sha256(struct.pack(f"<{len(tokens)}I", *tokens)).hexdigest())
                if authority:
                    span = digest(json.dumps(span_receipt(item), ensure_ascii=False, sort_keys=True).encode())
                    vector, hit = vector_cache(cache, "criterion-passage-v1", model_key, authority,
                                               digest(f"{span}/{key[1]}".encode()),
                                               lambda: quantize_vector(encoder.vector(tokens)))
                else:
                    result = cache.execute("SELECT vector FROM chunks WHERE model=? AND tokens=?", key).fetchone()
                    hit = result is not None
                    vector = result[0] if hit else quantize_vector(encoder.vector(tokens))
                    if not hit:
                        cache.execute("INSERT OR IGNORE INTO chunks VALUES (?, ?, ?)", (*key, vector))
                if len(vector) != DIM or not any(vector):
                    raise ValueError("의미 검색 벡터가 올바르지 않습니다.")
                hits += hit
                added += not hit
                vectors.extend(vector)
            counts.append(len(vectors) // DIM - start)
            cache.commit()
    if not items:
        raise ValueError("의미 검색에 색인할 시행 중인 약제 기준이 없습니다.")
    print(f"의미 검색 기준 {len(items)}개 · 청크 {len(vectors) // DIM}개 · 캐시 적중 {hits}개 · 신규 추론 {added}개",
          flush=True)
    return items, counts, bytes(vectors)


def term_vectors(cache_db, terms, encoder, *, authority=None):
    import numpy as np

    model_key = vector_model("query")
    rows = []

    def infer(term):
        tokens = encoder.tokenizer.encode(f"query: {term}").ids[:MAX_TOKENS]
        vector = np.asarray(encoder.vector(tokens), dtype="<f4")
        if vector.shape != (DIM,) or not np.isfinite(vector).all() or not vector.any():
            raise ValueError("유사 기준 용어 벡터가 올바르지 않습니다.")
        return vector.tobytes()

    with closing(sqlite3.connect(cache_db)) as cache:
        cache.execute("""CREATE TABLE IF NOT EXISTS queries (
            model TEXT, text TEXT, vector BLOB NOT NULL, PRIMARY KEY (model, text))""")
        for term in terms:
            if authority:
                raw, _ = vector_cache(cache, "lookup-query-v1", model_key, authority, digest(term.encode()),
                                      lambda: infer(term))
            else:
                result = cache.execute("SELECT vector FROM queries WHERE model=? AND text=?", (model_key, term)).fetchone()
                raw = result[0] if result else infer(term)
                if result is None:
                    cache.execute("INSERT OR IGNORE INTO queries VALUES (?, ?, ?)", (model_key, term, raw))
            vector = np.frombuffer(raw, dtype="<f4")
            if vector.shape != (DIM,) or not np.isfinite(vector).all() or not vector.any():
                raise ValueError("저장된 유사 기준 용어 벡터가 올바르지 않습니다.")
            rows.append(vector)
        cache.commit()
    return np.stack(rows) if rows else np.zeros((0, DIM), dtype="<f4")


def audit_vector_cache(cache_db, authority, index_sha256):
    import numpy as np

    query_authority = digest(f"{authority}/{index_sha256}".encode())
    current = {"criterion-passage-v1": authority, "lookup-query-v1": query_authority}
    models = {"criterion-passage-v1": vector_model(CACHE_FORMAT), "lookup-query-v1": vector_model("query")}
    counts = Counter()
    with closing(sqlite3.connect(cache_db.resolve().as_uri() + "?mode=ro", uri=True)) as cache:
        if cache.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("게시용 의미 검색 캐시의 SQLite 무결성을 확인할 수 없습니다.")
        for purpose, model, scope, source, checksum, vector in cache.execute(
                "SELECT purpose, model, authority, source, checksum, vector FROM publication_vectors"):
            if (purpose not in models or models[purpose] != model or checksum != digest(vector)
                    or any(re.fullmatch(r"[0-9a-f]{64}", value) is None for value in (scope, source))):
                raise ValueError("게시용 의미 검색 캐시의 원천·모델·산출물 지문이 다릅니다.")
            values = np.frombuffer(vector, dtype="i1" if purpose == "criterion-passage-v1" else "<f4")
            if values.shape != (DIM,) or not np.isfinite(values).all() or not values.any():
                raise ValueError("게시용 의미 검색 캐시의 벡터 형태가 올바르지 않습니다.")
            if current[purpose] == scope:
                counts[purpose] += 1
    if counts.keys() != current.keys():
        raise ValueError("현재 게시판에 필요한 의미 검색 캐시 영수증이 없습니다.")
    return counts


def _document(row):
    return {"title": row["title"], "aliases": row.get("aliases") or "", "class_header": row.get("class_header") or "",
            "body": row["body"]}


def lookup_documents(items, index):
    rows = defaultdict(list)
    for row in index:
        if row["class_no"] and not row.get("series") and row["action"] != "삭제":
            rows[row["key"], row["effective_date"], row["title"]].append(row)
    documents = []
    for item in items:
        matching = rows[item["item_id"], item["valid_from"], item["title"]]
        if not matching:
            raise ValueError(f"유사 기준 대상의 게시 행을 찾을 수 없습니다 ({item['item_id']})")
        documents.append(_document(max(matching, key=lambda candidate: (candidate["sequence"], candidate["ordinal"]))))
    return documents


def series_targets(index, as_of, *, enforce_link_fields=False):
    current = {}
    for row in index:
        if not row.get("series") or not row["class_no"] or (row["effective_date"] and row["effective_date"] > as_of):
            continue
        if enforce_link_fields and row["series"] in {"hira_onc", "hira_guideline"}:
            aliases = ONC_SECTION_ALIASES.get(row["title"], "") if row["series"] == "hira_onc" else ""
            if row["body"] or not row.get("link_only") or (row.get("aliases") or "") != aliases:
                raise ValueError("심평원 링크 자료에는 허용된 제목과 별칭만 색인할 수 있습니다.")
        order = row["effective_date"], str(row["sequence"]), row["ordinal"]
        if row["key"] not in current or order > current[row["key"]][0]:
            current[row["key"]] = order, row
    return [(key, row["effective_date"], _document(row)) for key, (_, row) in sorted(current.items())
            if row["action"] != "삭제"]


def _indent(line):
    return len(line) - len(line.lstrip())


def searchable_body(body):
    kept, scope = [], None
    for line in body.splitlines():
        if scope is not None and (not line.strip() or _indent(line) > scope):
            continue
        scope = None
        sentences = _SENTENCE.split(line)
        incidental = [any(cue in sentence for cue in INCIDENTAL_CUES) for sentence in sentences]
        if any(incidental) and all(skip for sentence, skip in zip(sentences, incidental) if _HANGUL.search(sentence)):
            scope = _indent(line)
        kept.extend(sentence for sentence, skip in zip(sentences, incidental) if not skip)
    return "\n".join(kept)


def complications_removed(text):
    return _COMPLICATION.sub(" ", text)


def title_text(document):
    return " ".join((document["title"], document["aliases"], document["class_header"]))


def title_forms(documents, products):
    forms, formless = defaultdict(list), []
    for index, document in enumerate(documents[:products]):
        title = " ".join(lookup_words(document["title"]))
        brand = " ".join(lookup_words(document["title"].partition("품명")[2]))
        for name, rule in sorted(SCORING["forms"].items()):
            if (any(part in title for part in rule["title"])
                    or any(word.endswith(suffix) for word in brand.split() for suffix in rule["brand_suffix"])):
                forms[name].append(index)
        if not any(index in targets for targets in forms.values()):
            formless.append(index)
    for index, document in enumerate(documents[products:], products):
        named, _ = query_forms(SCORING, lookup_words(document["title"]))
        for name in sorted(named):
            forms[name].append(index)
    return dict(forms), formless


def _joined(text):
    return " " + " ".join(lookup_words(text)) + " "


def occurrences(term, text):
    return text.count(term) if _HANGUL.search(term) else text.count(f" {term} ")


def vocabulary(documents):
    title_words, body_df, bigram_df = set(), Counter(), Counter()
    for document in documents:
        title_words.update(word for word in lookup_words(title_text(document)) if len(word) >= 2)
        words, pairs = set(), set()
        for line in searchable_body(document["body"]).splitlines():
            tokens = lookup_words(line)
            words.update(word for word in tokens if len(word) >= 2)
            pairs.update(f"{first} {second}" for first, second in zip(tokens, tokens[1:])
                         if len(first) >= 2 and len(second) >= 2)
        body_df.update(words)
        bigram_df.update(pairs)
    candidates = title_words | {word for word, count in body_df.items()
                                if count >= BODY_TERM_DOCUMENTS or _IDENTIFIER.fullmatch(word)}
    if SCORING["terms"]["bigrams"]:
        candidates |= {pair for pair, count in bigram_df.items() if count >= BIGRAM_DOCUMENTS}
    _, form_words = query_forms(SCORING, sorted({part for term in candidates for part in term.split(" ")}))
    return sorted(term for term in candidates if not term.replace(" ", "").isdigit()
                  and not form_words & set(term.split(" "))), title_words


def alias_postings(documents):
    targets = defaultdict(set)
    for index, document in enumerate(documents):
        for name in re.split(r"[,\n]", document["aliases"]):
            name = " ".join(lookup_words(name))
            if len(name) >= 2:
                targets[name].add(index)
    limit = SCORING["aliases"]["targets"]
    return {name: sorted(indexes) for name, indexes in sorted(targets.items()) if len(indexes) <= limit}


def term_counts(documents, terms, title_words):
    texts = [complications_removed(_joined(title_text(document) + " " + searchable_body(document["body"])))
             for document in documents]
    titles = [complications_removed(_joined(title_text(document))) for document in documents]
    content, title_terms, generic = {}, {}, []
    for term in terms:
        counts = [occurrences(term, text) for text in texts]
        found = sum(count > 0 for count in counts)
        if not found:
            continue
        if found > GENERIC_SHARE * len(documents):
            if " " not in term:
                generic.append(term)
            if term in title_words:
                title_terms[term] = [round(math.log(len(documents) / found) * 1000),
                                     [index for index, title in enumerate(titles) if occurrences(term, title)]]
            continue
        content[term] = counts, [occurrences(term, title) > 0 for title in titles]
    lengths = [len(text.split()) for text in texts]
    return content, title_terms, generic, lengths


def term_postings(content, scores, documents, dates, lengths):
    import numpy as np

    dates = np.array([int(date or 0) for date in dates])
    lengths = np.array(lengths, dtype=np.float64)
    norm = BM25_K1 * (1 - BM25_B + BM25_B * lengths / lengths.mean())
    order = np.arange(len(documents))
    postings = {}
    for term, (counts, titled) in content.items():
        counts = np.array(counts, dtype=np.float64)
        impact = counts * (BM25_K1 + 1) / (counts + norm)
        similarity = np.zeros(len(documents))
        if term in scores:
            similarity[:len(scores[term])] = scores[term]
        ranked = [int(index) for index in np.lexsort((order, -dates, -similarity, -impact, ~np.array(titled)))
                  if counts[index]][:POSTINGS]
        postings[term] = [round(math.log(len(documents) / int((counts > 0).sum())) * 1000), ranked]
    return postings


def term_similarity(cache_db, terms, encoder, chunk_vectors, counts, *, authority=None):
    import numpy as np

    if not terms:
        return {}
    vectors = np.frombuffer(chunk_vectors, dtype="i1").reshape(-1, DIM).astype(np.float64)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    starts = np.cumsum([0, *counts[:-1]])
    matrix = term_vectors(cache_db, terms, encoder, authority=authority).astype(np.float64)
    return dict(zip(terms, np.maximum.reduceat(matrix @ vectors.T, starts, axis=1)))


def verify_lookup_terms(serialized, content, targets, title_terms, generic):
    value = json.loads(serialized)
    terms = unpack_terms(value["terms"])
    if (value["targets"] != targets or terms.keys() != content.keys() or value["title_terms"] != title_terms
            or value["generic"] != sorted(generic) or value["codes"] or value["relations"]):
        raise ValueError("유사 기준 조회가 승인된 대상 및 용어와 일치하지 않습니다.")
    for term, (weight, rows) in terms.items():
        counts, _ = content[term]
        found = sum(count > 0 for count in counts)
        if (weight != round(math.log(len(targets) / found) * 1000)
                or len(set(rows)) != min(found, POSTINGS) or len(rows) != len(set(rows))
                or any(type(row) is not int or not 0 <= row < len(targets) or not counts[row] for row in rows)):
            raise ValueError("유사 기준 용어 위치에 승인된 본문 근거가 없습니다.")


def build_lookup(items, index, cache, threads, as_of, index_sha256, *, approved_spans=None, authority=None):
    encoder = Encoder(model_files(model_cache(cache), None), threads)
    items, counts, chunk_vectors = criterion_vectors(cache / "vectors.sqlite", items, encoder,
                                                     approved_spans=approved_spans, authority=authority)
    series = series_targets(index, as_of, enforce_link_fields=bool(authority))
    documents = [*lookup_documents(items, index), *(document for _, _, document in series)]
    targets = [*([item["item_id"], item["valid_from"]] for item in items), *([key, date] for key, date, _ in series)]
    terms, title_words = vocabulary(documents)
    content, title_terms, generic, lengths = term_counts(documents, terms, title_words)
    shared = [term for term, (found, _) in content.items() if sum(count > 0 for count in found[:len(items)]) > 1]
    query_authority = {"authority": digest(f"{authority}/{index_sha256}".encode())} if authority else {}
    scores = term_similarity(cache / "vectors.sqlite", shared, encoder, chunk_vectors, counts, **query_authority)
    forms, formless = title_forms(documents, len(items))
    lookup = {
        "version": LOOKUP_VERSION, "as_of": as_of, "model": MODEL, "commit": COMMIT,
        "onnx_sha256": FILE_HASHES[WEIGHTS], "index_sha256": index_sha256, "scoring": SCORING,
        "targets": targets,
        "codes": {}, "relations": {},
        "aliases": alias_postings(documents),
        "title_terms": title_terms,
        "generic": sorted(generic),
        "forms": forms,
        "formless": formless,
        "terms": packed_terms(term_postings(content, scores, documents, [date for _, date in targets], lengths)),
    }
    content_bytes = (json.dumps(lookup, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if authority:
        verify_lookup_terms(content_bytes, content, targets, title_terms, generic)
    print(f"유사 기준 조회 대상 {len(targets)}개 · 용어 {len(lookup['terms'])}개 · 제목 용어 {len(title_terms)}개 · "
          f"별칭 {len(lookup['aliases'])}개 · {len(content_bytes):,}바이트", flush=True)
    return content_bytes


def lookup_builder(cache, threads, as_of, approved_spans=None):
    built = {}

    def build(groups, catalog, index, index_sha256, *, authority=None):
        items = list(current_criteria(groups, catalog, as_of))
        receipt = digest(json.dumps([[span_receipt(item) for item in items], index_sha256, authority],
                                    ensure_ascii=False).encode())
        if "content" not in built:
            built.update(receipt=receipt, content=build_lookup(items, index, cache, threads, as_of, index_sha256,
                                                               approved_spans=approved_spans, authority=authority))
            built["sha256"] = digest(built["content"])
        elif built["receipt"] != receipt or digest(built["content"]) != built["sha256"]:
            raise ValueError("유사 기준 조회 입력이 빌드 중에 바뀌었습니다.")
        return built["content"]

    return build
