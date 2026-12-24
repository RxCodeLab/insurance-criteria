import gzip
from collections import Counter, defaultdict
from datetime import date, timedelta
from html import escape

from drug_criteria.contracts.public_search import ALIAS_ITEMS, WART_ITEM
from drug_criteria.contracts.reviewed_branch_records import attested_branch, load_reviewed_branch_records
from drug_criteria.contracts.source_authorization import SCOPED_ROLES, encoded, require_source_role
from drug_criteria.contracts.stage4b import (
    CLASS_PATTERN, FEE_LOOKUP, FEE_STATISTICS, FIRST_WAVE_GZIP, MANIFEST_PATH, MANIFEST_VERSION, MATERIAL_FIELDS,
    MATERIAL_LOOKUP, MAX_FILES, MAX_RAW_BYTES, OPERATIONS, RIGHTS, class_root, compact, digest, exact_key,
    lookup_bucket, name_key, route,
)
from drug_criteria.site.assets import ASSETS, compact_css, icon_links
from drug_criteria.site.coverage import coverage_style, date_control, date_script
from drug_criteria.site.source_manifest import permit_assignment, verify_exact_projection

MATERIAL_NOTICES = {
    "2020-99": "https://www.law.go.kr/LSW/flDownload.do?flSeq=66053807",
    "2020-129": "https://www.law.go.kr/LSW/flDownload.do?flSeq=68395789",
    "2020-158": "https://www.law.go.kr/LSW/flDownload.do?flSeq=72266045",
    "2020-185": "https://www.law.go.kr/LSW/flDownload.do?flSeq=75985263",
    "2020-212": "https://www.law.go.kr/LSW/flDownload.do?flSeq=79950861",
    "2020-325": "https://www.law.go.kr/LSW/flDownload.do?flSeq=93202335",
    "2021-2": "https://www.law.go.kr/LSW/flDownload.do?flSeq=93202335",
    "2026-240": "https://www.mohw.go.kr/board.es?mid=a10409020000&bid=0026&act=view&list_no=1492664",
    "2026-245": "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288936",
}
FEE_NOTICES = {
    "2026-238": "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288582",
    "2022-193": "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000213905",
    "2026-125": "https://www.law.go.kr/admRulLsInfoP.do?admRulSeq=2100000281888",
    "2026-252": "https://law.go.kr/flDownload.do?flSeq=172329583",
}
PAGE_NAMES = {"material": "치료재료 대상", "material-class": "치료재료 중분류",
              "procedure": "행위 대상", "selective-material": "선별급여 별표"}



def next_day(value):
    return (date.fromisoformat(value) + timedelta(days=1)).strftime("%Y%m%d")


class Assets:
    def __init__(self, emit):
        self.emit = emit
        self.written = set()
        self.raw = 0
        self.files = 0
        self.folders = defaultdict(lambda: [0, 0])
        self.gzip_sizes = defaultdict(int)
        self.authorization = {}

    def check_home(self, *shared):
        self.check_size(self.raw + sum(map(len, shared)), self.files + len(shared))

    @staticmethod
    def check_size(raw, files):
        if raw > MAX_RAW_BYTES or files > MAX_FILES:
            raise ValueError(f"4b 게시 크기 한도 초과 ({raw:,}/{MAX_RAW_BYTES:,} B, {files:,}/{MAX_FILES:,}개)")

    def write(self, path, content):
        self.check_size(self.raw + len(content), self.files + 1)
        self.raw += len(content)
        self.files += 1
        folder = path.rpartition("/")[0]
        self.folders[folder][0] += len(content)
        self.folders[folder][1] += 1
        if folder != "targets" or path == MANIFEST_PATH:
            self.gzip_sizes[folder] = max(self.gzip_sizes[folder], len(gzip.compress(content, 9, mtime=0)))
        self.emit(path, content)

    def add(self, folder, value):
        content = compact(value)
        checksum = digest(content)
        path = f"targets/{folder}/{checksum}.json"
        if path not in self.written:
            self.write(path, content)
            self.written.add(path)
        return [path, checksum]

    def pack(self, folder, records):
        references = {}
        for chunk in packed_chunks(records):
            reference = self.add(folder, chunk)
            references.update((key, [*reference, key]) for key in chunk)
        return references

    def report(self, home_bytes, *coverage_bytes):
        for folder, (size, count) in sorted(self.folders.items()):
            print(f"4b {folder} {size:,} B / {count:,}개")
        print(f"4b 게시 합계 {self.raw:,} B / {self.files:,}개 "
              f"(검색·수록 범위 전체 {home_bytes + sum(coverage_bytes):,} B 포함 상한 "
              f"{self.raw + home_bytes + sum(coverage_bytes):,} B / {self.files + 1 + len(coverage_bytes):,}개)")
        print(f"4b 첫 응답 보수적 상한 {self.check_first_wave():,} B gzip")

    def check_first_wave(self):
        def weight(folder):
            return self.gzip_sizes["targets/" + folder]
        exact = weight("exact")
        page = max(weight(folder) for folder in ("material-history", "class-members", "procedure-statistics", "selective"))
        browse = sum(weight(folder) for folder in ("browse-directory", "browse-pages", "browse-rows"))
        total = self.gzip_sizes["targets"] + max(browse, 3 * exact, 2 * exact + page)
        if total > FIRST_WAVE_GZIP:
            raise ValueError(f"4b 첫 응답 크기 한도 초과 ({total:,}/{FIRST_WAVE_GZIP:,} B gzip, "
                             f"매니페스트 {self.gzip_sizes['targets']:,}, 정확 조각 {exact:,}, "
                             f"상세 {page:,}, 품명 조회 {browse:,})")
        return total


def packed_chunks(records):
    chunk = {}
    size = 2
    for key, value in records.items():
        entry_size = len(compact(key)) + len(compact(value)) + 2
        if chunk and size + entry_size > 65_536:
            yield chunk
            chunk, size = {}, 2
        chunk[key] = value
        size += entry_size
    if chunk:
        yield chunk


def approved_packed_refs(folder, values, written):
    references = {}
    for chunk in packed_chunks(values):
        checksum = digest(compact(chunk))
        path = f"targets/{folder}/{checksum}.json"
        if path not in written:
            raise ValueError("검토한 원천의 상세 조각과 게시 자료가 일치하지 않습니다.")
        references.update((key, [path, checksum, key]) for key in chunk)
    return references


def exact_assets(assets, rows):
    buckets = defaultdict(dict)
    for key, value in rows.items():
        if key:
            buckets[lookup_bucket(key)][key] = value
    return {bucket: assets.add("exact", entries) for bucket, entries in sorted(buckets.items())}


class MaterialSources:
    def __init__(self, locators):
        self.locators = locators
        self.indices = {}

    def pack(self, reference):
        notice, attachment, checksum, sheet, row, column = self.locators[reference]
        url = MATERIAL_NOTICES.get(notice, "")
        if checksum == "1675eeaf8211de5b68a62c89af13c76f9ff645e093e3a634b6aa4793684aa7fa":
            url = "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=360039&seq=2"
        source = (notice, attachment, checksum, sheet, url)
        return [self.indices.setdefault(source, len(self.indices)), row, column]


def material_history(history, events, pack_source):
    indices = {}

    def locator(reference):
        return indices.setdefault(reference, len(indices))

    def fields(values):
        return [[MATERIAL_FIELDS.index(field), value, locator(reference)]
                for field, (value, reference) in values.items()]

    history_rows = [[start, end, state, fields(values), locator(event)]
                    for start, end, state, values, event in history]
    event_rows = [[start, end, fields(values), [[operation, locator(ref)] for operation, ref in links]]
                  for start, end, values, links in events]
    return [history_rows, event_rows, [pack_source(ref) for ref in indices]]


def classes_for(assets, rows, classes):
    chunks = {}
    classes_by_code = {}
    for code, evidence in sorted(classes.items()):
        entries = sorted(evidence)
        spans = {}
        for start, end, _, _, _, source, _ in entries:
            spans.setdefault((start, end), source)
        details = []
        for first in range(0, len(entries), 64):
            chunk = entries[first:first + 64]
            key = f"{code}/{first // 64}"
            chunks[key] = chunk
            details.append([key, chunk[0][0], max(row[1] for row in chunk)])
        label = next((entry[-1] for entry in reversed(entries) if entry[-1]), code)
        classes_by_code[code] = (label, spans, details)

    references = assets.pack("class-members", chunks)
    for code, (label, spans, details) in classes_by_code.items():
        rows[exact_key(code)].append([
            "c", code, f"{code} {label}" if label != code else code,
            [[a, b, "witness", loc] for (a, b), loc in sorted(spans.items())],
            [[references[key], start, end] for key, start, end in details], [],
        ])


def material_assets(data, assets, rows, sources):
    api_names = dict(data.observed_materials)
    classes = defaultdict(list)
    browse = {"all": [], "dated": []}
    windows = set()
    histories = {}
    for code in sorted(api_names.keys() | data.historical_materials.keys() | data.december_materials.keys()):
        key = exact_key(code)
        name = api_names.get(code)
        if name:
            rows[key].append(["a", code, name])
        history = sorted(data.historical_materials.get(code, ()))
        events = data.december_materials.get(code, ())
        spans, all_spans, dated_names = [], [], defaultdict(list)
        for start, end, state, fields, source in history:
            spans.append([start, end, state, sources.pack(source)])
            all_spans.append([start, end, state])
            name_field = fields.get("name", [None])[0]
            if name_field and state in {"active", "suspended"}:
                windows.add((start, end))
                dated_names[name_field].append([start, end, state])
            if state in {"active", "suspended"} and "class_code" in fields:
                class_code, class_source = fields["class_code"]
                classes[class_code].append([start, end, state, code, name_field or code, sources.pack(class_source),
                                            fields.get("class_name", [None])[0]])
        announced = []
        for start, end, fields, links in events:
            if end:
                spans.append([start, end, "fields", sources.pack(links[0][1])])
                all_spans.append([start, end, "fields"])
                if "name" in fields:
                    windows.add((start, end))
                    dated_names[fields["name"][0]].append([start, end, "fields"])
            else:
                announced.extend([start, None, op, sources.pack(loc)] for op, loc in links)
        if spans or announced:
            histories[code] = material_history(history, events, sources.pack)
            rows[key].append(["m", code, code, sorted(spans), None, announced])
        if name:
            browse["all"].append([code, name, all_spans])
        browse["dated"].extend([code, published_name, runs] for published_name, runs in sorted(dated_names.items()))
    references = assets.pack("material-history", histories)
    for code, reference in references.items():
        rows[exact_key(code)][-1][4] = reference
    classes_for(assets, rows, classes)
    return sorted(windows), browse


def verify_material_derivatives(rows, browse, data, sources, written):
    source_set = set()

    def exact_source(reference):
        notice, attachment, checksum, sheet, line, column = data.material_locators[reference]
        url = MATERIAL_NOTICES.get(notice, "")
        if checksum == "1675eeaf8211de5b68a62c89af13c76f9ff645e093e3a634b6aa4793684aa7fa":
            url = "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=360039&seq=2"
        edition = (notice, attachment, checksum, sheet, url)
        source_set.add(compact(edition).decode())
        return edition, line, column

    def packed_source(reference):
        source, line, column = exact_source(reference)
        index = sources.indices.get(source)
        if index is None:
            raise ValueError("치료재료의 검토 원천 위치가 누락되었습니다.")
        return [index, line, column]

    def fields_with_source(fields):
        return {key: [value, exact_source(location)] for key, (value, location) in fields.items()}

    history_authority = {}
    observed = dict(data.observed_materials)
    expected_browse = {"all": Counter(), "dated": Counter()}
    expected_history, histories, class_entries = {}, {}, defaultdict(list)
    expected_windows = set()
    for code in sorted(observed.keys() | data.historical_materials.keys() | data.december_materials.keys()):
        spans, dated_names, announcements = [], defaultdict(list), []
        for start, end, state, fields, source in sorted(data.historical_materials.get(code, ())):
            spans.append([start, end, state, packed_source(source)])
            name = fields.get("name", [None])[0]
            if state in {"active", "suspended"}:
                if name:
                    dated_names[name].append([start, end, state])
                    expected_windows.add((start, end))
                if "class_code" in fields:
                    cls, loc = fields["class_code"]
                    class_entries[cls].append([start, end, state, code, name or code, packed_source(loc),
                                               fields.get("class_name", [None])[0]])
        for start, end, fields, links in data.december_materials.get(code, ()):
            if end:
                spans.append([start, end, "fields", packed_source(links[0][1])])
                if "name" in fields:
                    dated_names[fields["name"][0]].append([start, end, "fields"])
                    expected_windows.add((start, end))
            else:
                announcements.extend([start, None, operation, packed_source(location)] for operation, location in links)
        if code in observed:
            expected_browse["all"][compact([code, observed[code], [span[:3] for span in spans]])] += 1
        expected_browse["dated"].update(compact([code, name, runs]) for name, runs in dated_names.items())
        if spans or announcements:
            expected_history[code] = (sorted(spans), announcements)
            history = sorted(data.historical_materials.get(code, ()))
            events = data.december_materials.get(code, ())
            histories[code] = material_history(history, events, packed_source)
            history_authority[code] = digest(compact([
                [[start, end, state, fields_with_source(fields), exact_source(location)]
                 for start, end, state, fields, location in history],
                [[start, end, fields_with_source(fields), [[op, exact_source(location)] for op, location in links]]
                 for start, end, fields, links in events],
            ]))

    history_refs = approved_packed_refs("material-history", histories, written)
    expected_classes, chunks, intervals_by_chunk = {}, {}, {}
    for code, entries in sorted(class_entries.items()):
        entries.sort()
        intervals = {}
        for start, end, _, _, _, source, _ in entries:
            intervals.setdefault((start, end), source)
        name = next((entry[-1] for entry in reversed(entries) if entry[-1]), code)
        expected_classes[code] = (f"{code} {name}" if code != name else code,
                                  [[start, end, "witness", source] for (start, end), source in sorted(intervals.items())])
        intervals_by_chunk[code] = []
        for first in range(0, len(entries), 64):
            chunk = entries[first:first + 64]
            selector = f"{code}/{first // 64}"
            chunks[selector] = chunk
            intervals_by_chunk[code].append((selector, chunk[0][0], max(entry[1] for entry in chunk)))
    class_refs = approved_packed_refs("class-members", chunks, written)
    class_details = {code: [[class_refs[key], start, end] for key, start, end in intervals]
                     for code, intervals in intervals_by_chunk.items()}
    expected_exact = Counter()
    for code, (spans, events) in expected_history.items():
        expected_exact[exact_key(code), encoded(["m", code, code, spans, history_refs[code], events])] += 1
    for code, (label, spans) in expected_classes.items():
        expected_exact[exact_key(code), encoded(["c", code, label, spans, class_details[code], []])] += 1
    actual_exact = Counter((key, encoded(row)) for key, entries in rows.items() for row in entries
                           if isinstance(row, list) and row[0] in {"m", "c"})
    if expected_exact != actual_exact:
        raise ValueError("정확 조회 치료재료의 명칭 또는 근거가 검토한 원천과 다릅니다.")
    if {mode: Counter(map(compact, values)) for mode, values in browse.items()} != expected_browse:
        raise ValueError("치료재료 품명·유효 구간과 검토한 원천이 일치하지 않습니다.")
    return {
        "material-history": history_authority,
        "class-members": {key: digest(compact(chunk)) for key, chunk in chunks.items()},
        "browse-rows": {mode: digest(compact(sorted(map(digest, records.elements()))))
                        for mode, records in expected_browse.items()},
        "material-sources": sorted(source_set),
        "windows": sorted(expected_windows),
    }, expected_exact


def verify_procedure_and_scoped_rows(rows, data):
    expected = Counter()
    details = {}

    def allow(key, fields):
        source = fields["namespace"]
        require_source_role(source, SCOPED_ROLES[source], "exact_route")
        if "detail" in fields:
            require_source_role(source, SCOPED_ROLES[source], "detail")
        expected[exact_key(key), encoded(fields)] += 1

    def detail_ref(folder, content):
        checksum = digest(compact(content))
        path = f"targets/{folder}/{checksum}.json"
        details[path] = checksum
        return [path, checksum]

    stats = data.statistics
    grouped_stats = defaultdict(list)
    for operation, code, cls, chapter, name, line in data.statistic_rows:
        grouped_stats[operation, class_root(cls)].append([code, cls, chapter, name, line])
        allow(code, {"namespace": "15077713", "operation": operation, "label": cls, "code": code, "name": name, "area": "행위",
                     "path": route("procedure", cls, operation), "state": "심사년도 통계", "locator": [chapter, cls, line],
                     "review_year": stats["review_year"], "released": stats["released_on"], "source": FEE_STATISTICS})
    for (operation, root), members in grouped_stats.items():
        detail = detail_ref("procedure-statistics", members)
        first = {}
        for _, cls, chapter, _, line in members:
            first.setdefault(cls, [chapter, cls, line])
        for cls in first.keys() | {root}:
            allow(cls, {"namespace": "15077713", "operation": operation, "label": cls, "area": "행위",
                        "path": route("procedure", cls, operation), "state": "심사년도 통계",
                        "detail": detail, "locator": [first.get(cls, next(iter(first.values())))], "root": cls == root,
                        "review_year": stats["review_year"], "released": stats["released_on"], "source": FEE_STATISTICS})
    for operation, code, cls, _, _, day, notice, attachment, checksum, table, line in data.witness_rows:
        loc = [notice, attachment, checksum, table, line, None, FEE_NOTICES.get(notice, "")]
        for key in {code, cls, class_root(cls)}:
            allow(key, {"namespace": "36723", "operation": operation, "label": cls, "code": code, "area": "행위",
                        "path": route("procedure", cls, operation), "spans": [[day, next_day(day), "witness", loc]]})
    for code, groups in data.selective_classes.items():
        allow(code, {"namespace": "43592", "scope": "class", "label": code, "area": "치료재료",
                     "spans": [[start, end, "selective", fields["printed_code"][1]] for _, start, end, fields in groups],
                     "path": route("selective-material", code), "detail": detail_ref("selective", groups)})
    for code, groups in data.special.items():
        for scope, start, end, fields in groups:
            location = fields["code"][1]
            allow(code, {"namespace": "36368", "scope": scope, "label": code, "area": "산정특례",
                         "source": location[6], "spans": [[start, end, "special", location]], "scoped_fields": fields})
    actual = Counter((key, encoded(row)) for key, records in rows.items() for row in records
                     if isinstance(row, dict) and row["namespace"] not in {"criterion", "15021028"})
    if actual != expected:
        raise ValueError("행위·선별급여·산정특례의 게시 필드가 검토한 원천과 일치하지 않습니다.")
    return details, expected


def procedure_assets(data, assets, rows):
    by_root = defaultdict(list)
    review = data.statistics
    for operation, code, cls, chapter, name, line in data.statistic_rows:
        root = class_root(cls)
        by_root[operation, root].append([code, cls, chapter, name, line])
        rows[exact_key(code)].append({
            "namespace": "15077713", "operation": operation, "label": cls, "code": code, "name": name, "area": "행위",
            "path": route("procedure", cls, operation), "state": "심사년도 통계", "locator": [chapter, cls, line],
            "review_year": review["review_year"], "released": review["released_on"], "source": FEE_STATISTICS,
        })
    for (operation, root), detail_rows in sorted(by_root.items()):
        grouped = defaultdict(list)
        for row in detail_rows:
            grouped[row[1]].append(row)
        detail = assets.add("procedure-statistics", detail_rows)
        for cls in sorted(grouped.keys() | {root}):
            rows[exact_key(cls)].append({
                "namespace": "15077713", "operation": operation, "label": cls, "area": "행위",
                "path": route("procedure", cls, operation), "state": "심사년도 통계", "detail": detail,
                "locator": [[row[2], row[1], row[4]] for row in grouped.get(cls, detail_rows)[:1]], "root": cls == root,
                "review_year": review["review_year"], "released": review["released_on"], "source": FEE_STATISTICS,
            })
    for operation, code, cls, chapter, _, day, notice, attachment, checksum, table, line in data.witness_rows:
        loc = [notice, attachment, checksum, table, line, None, FEE_NOTICES.get(notice, "")]
        for key in sorted({code, cls, class_root(cls)}):
            rows[exact_key(key)].append({
                "namespace": "36723", "operation": operation, "label": cls, "code": code, "area": "행위",
                "path": route("procedure", cls, operation), "spans": [[day, next_day(day), "witness", loc]],
            })
    for operation, code in data.fee_rows:
        api_operation = next(entry for entry in data.fee_receipt["operations"] if entry["scope"] == operation)
        rows[exact_key(code)].append({
            "namespace": "15021028", "operation": operation, "label": code, "area": "행위",
            "path": FEE_LOOKUP, "source": FEE_LOOKUP, "state": "수가 코드 관측",
            "locator": [api_operation["endpoint"]], "observed": data.fee_receipt["fetched_on_kst"], "rights": RIGHTS,
        })


def criterion_assets(coverage, relations, rows):
    if not coverage:
        return
    members = {member["revision_id"]: member for member in coverage["benefit_members"]}
    registry = load_reviewed_branch_records()
    records = registry["records"]
    codes_by_member = defaultdict(set)
    for relation in relations or ():
        subject, target = relation["subject"], relation["target"]
        if (subject.get("series") != "mohw_benefit" or target.get("type") != "procedure_code"
                or relation["kind"] != "applies_to" or relation["status"] != "confirmed"):
            continue
        code = target["id"]
        if (CLASS_PATTERN.fullmatch(code) and relation["method"] == "title_code"
                and code not in records.get(subject["id"], {}).get("aliases", ())):
            codes_by_member[subject["id"]].add(code)
    groups = defaultdict(lambda: defaultdict(list))
    for revision, member in members.items():
        item = member["item_id"]
        codes = codes_by_member[revision]
        branch = attested_branch(member, records)
        if branch and branch["assignment"]:
            codes.add(branch["assignment"])
        issued = {exact_key(code) for code in codes}
        keys = codes | {class_root(code) for code in codes.difference(registry["excluded_class_roots"])}
        if branch:
            keys.update(branch["aliases"])
        if "Detachable coil" in member["title_display"]:
            keys.add("Detachable coil")
        if item == WART_ITEM:
            keys.add("사마귀제거술")
        keys.update(alias for alias, identifier in ALIAS_ITEMS.items() if item == identifier)
        for normalized in {exact_key(key) for key in keys}:
            direct = normalized in issued and ("build_id" not in coverage or permit_assignment(member))
            groups[normalized][item].append({**member, **({"issued_code": normalized} if direct else {})})
    for key, items in sorted(groups.items()):
        for item, revisions in sorted(items.items()):
            area = revisions[0]["domain"]
            rows[key].append({"namespace": "criterion", "area": area, "item_id": item, "revisions": revisions})


def selective_assets(data, assets, rows):
    for code, grouped in sorted(data.selective_classes.items()):
        spans = [[first, last, "selective", fields["printed_code"][1]] for _, first, last, fields in grouped]
        rows[exact_key(code)].append({
            "namespace": "43592", "scope": "class", "label": code, "area": "치료재료",
            "spans": spans, "path": route("selective-material", code), "detail": assets.add("selective", grouped),
        })


def special_assets(data, rows):
    for code, grouped in sorted(data.special.items()):
        for scope, start, end, fields in grouped:
            loc = fields["code"][1]
            rows[exact_key(code)].append({"namespace": "36368", "scope": scope, "label": code,
                                         "area": "산정특례", "source": loc[6],
                                         "spans": [[start, end, "special", loc]], "scoped_fields": fields})


def browse_assets(assets, corpora):
    modes = {}
    for mode, corpus in corpora.items():
        corpus.sort(key=lambda row: (name_key(row[1]), row[0]))
        search = defaultdict(set)
        chunks = []
        for start in range(0, len(corpus), 192):
            page = corpus[start:start + 192]
            slot = len(chunks)
            chunks.append(assets.add("browse-rows", page)[1])
            for _, name, _ in page:
                key = name_key(name)
                for length in range(1, 4):
                    for offset in range(max(0, len(key) - length + 1)):
                        search[key[offset:offset + length]].add(slot)
        if chunks:
            search[""] = set(range(len(chunks)))
        dictionaries = defaultdict(dict)
        for gram, addresses in sorted(search.items()):
            prefix = int(digest(gram.encode())[:2], 16) % 64
            dictionaries[f"{prefix:02x}"][gram] = sorted(addresses)
        modes[mode] = {
            "pages": assets.add("browse-pages", chunks),
            "grams": {prefix: assets.add("browse-directory", refs) for prefix, refs in sorted(dictionaries.items())},
        }
    return modes


def target_shell(page, checksum, collected, procedure_notes=None):
    title = PAGE_NAMES[page]
    notes = escape(compact(procedure_notes).decode()) if procedure_notes is not None else None
    metadata = f'<meta name="reviewed-procedure-notes" content="{notes}">' if notes is not None else ""
    return (f'<!doctype html><html lang="ko"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta name="search-stage4b" content="../{MANIFEST_PATH}" data-sha256="{checksum}">'
            f'{metadata}<title>{title}</title>{icon_links("../")}'
            f'<style>{compact_css("site.css")}{compact_css("stage4b.css")}</style>{coverage_style()}</head>'
            f'<body class="stage4b-page"><main><nav><a href="../index.html" data-coverage-link>급여기준 검색</a> '
            f'<a href="material.html" data-coverage-link>치료재료 품명 찾기</a></nav>'
            f'<h1 id="stage4b-heading">{title}</h1>{date_control(collected=collected)}'
            f'<div id="stage4b-content" data-target-page="{escape(page)}"></div>'
            f'<noscript>대상 자료를 보려면 자바스크립트를 사용해 주세요.</noscript></main>'
            f'{date_script()}<script src="stage4b-core.js" defer></script>'
            '<script src="stage4b-page.js" defer></script></body></html>')


def last_projected_day(groups):
    end = max((end for spans in groups.values() for _, _, end, _ in spans), default="")
    return (date.fromisoformat(end) - timedelta(days=1)).strftime("%Y%m%d") if end else ""


def stage4b_dates(data, benefit_checked):
    material_checked = data.material_receipt["fetched_on_kst"]
    procedure_checked = data.fee_receipt["fetched_on_kst"]
    return {
        "material": min(data.december_checked, material_checked),
        "material-class": data.december_checked,
        "procedure": min(benefit_checked, procedure_checked),
        "selective-material": last_projected_day(data.selective_classes) or benefit_checked,
        "copay-exception": last_projected_day(data.special) or benefit_checked,
    }


def stage4b_output(data, coverage, relations, benefit_checked, emit, search_checked=""):
    checked = stage4b_dates(data, benefit_checked)
    # The CLI resolves undated searches on this day, so it is the day the home page opens on.
    collected = search_checked or min(checked.values())
    assets = Assets(emit)
    rows = defaultdict(list)
    sources = MaterialSources(data.material_locators)
    windows, browse = material_assets(data, assets, rows, sources)
    procedure_assets(data, assets, rows)
    criterion_assets(coverage, relations, rows)
    selective_assets(data, assets, rows)
    special_assets(data, rows)
    if coverage and "build_id" in coverage:
        exact = verify_exact_projection(rows, coverage, relations, data)
        assets.authorization, materials = verify_material_derivatives(rows, browse, data, sources, assets.written)
        details, scoped = verify_procedure_and_scoped_rows(rows, data)
        witnesses = defaultdict(list)
        for key, raw in (exact + materials + scoped).elements():
            if key:
                witnesses[key].append(digest(raw))
        assets.authorization.update({
            "exact": {key: digest(compact(sorted(records))) for key, records in witnesses.items()},
            "scoped-details": details,
            "collected": collected,
            "material-receipt": [data.material_receipt[name] for name in (
                "source", "fetched_on_kst", "official_lookup", "rights", "ordered_page_receipts_sha256", "projection",
            )] + [data.material_receipt["transport"]["endpoint"]],
            "procedure-witnesses": [[row[0], row[1], row[2], row[5], row[6]] for row in data.witness_rows],
        })
    receipt = {key: data.material_receipt[key] for key in (
        "source", "fetched_on_kst", "official_lookup", "rights", "ordered_page_receipts_sha256", "projection",
    )}
    receipt["endpoint"] = data.material_receipt["transport"]["endpoint"]
    routes = sorted({f"{member['page_path']}#revision-{member['revision_id']}"
                     for items in rows.values() for row in items if isinstance(row, dict)
                     for member in row.get("revisions", ())})
    registry = load_reviewed_branch_records()
    metadata = {
        "version": MANIFEST_VERSION, "collected": collected, "windows": windows, "material": receipt,
        "compound_references": registry["compound_references"],
        "procedure_witnesses": [[operation, code, cls, day, notice]
                                for operation, code, cls, _, _, day, notice, *_ in data.witness_rows],
        "material_lookup": MATERIAL_LOOKUP, "fee_lookup": FEE_LOOKUP,
    }
    manifest = compact({
        "version": metadata["version"], "collected": metadata["collected"], "exact": exact_assets(assets, rows),
        "browse": browse_assets(assets, browse), "windows": metadata["windows"], "material": metadata["material"],
        "material_sources": list(sources.indices),
        **{key: value for key, value in metadata.items() if key not in {"version", "collected", "windows", "material"}},
        "criterion_routes": assets.add("routes", routes),
    })
    checksum = digest(manifest)
    assets.write(MANIFEST_PATH, manifest)
    for name in ("stage4b-core.js", "stage4b-page.js"):
        assets.write("targets/" + name, (ASSETS / name).read_bytes())
    for page in PAGE_NAMES:
        notes = registry["procedure_notes"] if page == "procedure" else None
        assets.write(f"targets/{page}.html", target_shell(page, checksum, checked[page], notes).encode())
    assets.check_first_wave()
    return checksum, assets
