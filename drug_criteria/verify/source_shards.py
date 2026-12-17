from collections import defaultdict
from hashlib import sha256
import re

from drug_criteria.contracts.source_authorization import SCOPED_ROLES, SOURCE_POLICY, content_hash, require_source_role
from drug_criteria.contracts.stage4b import (
    FEE_LOOKUP, MANIFEST_PATH, MANIFEST_VERSION, MATERIAL_FIELDS, MATERIAL_LOOKUP, compact, digest, name_key,
)


FOLDERS = ("exact", "material-history", "class-members", "procedure-statistics", "selective",
           "browse-rows", "browse-pages", "browse-directory", "routes")


def verify_shards(site, files, authority, read_json):
    public_paths = {path for path in files if path.startswith(tuple(f"targets/{folder}/" for folder in FOLDERS))}
    visited = set()
    decoded = {}

    def read_reference(folder, reference):
        path, checksum = reference
        if (not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum)
                or path != f"targets/{folder}/{checksum}.json" or files.get(path, (None,))[0] != checksum):
            raise ValueError("공개 조각의 경로 또는 지문이 인가된 참조와 일치하지 않습니다.")
        if path not in visited:
            decoded[path] = read_json((site / path).read_bytes())
            visited.add(path)
        return decoded[path]

    manifest = read_json((site / MANIFEST_PATH).read_bytes())
    expected_fields = {"version", "collected", "exact", "browse", "windows", "material", "material_sources",
                       "compound_references", "procedure_witnesses", "material_lookup", "fee_lookup", "criterion_routes"}
    material_fields = ("source", "fetched_on_kst", "official_lookup", "rights", "ordered_page_receipts_sha256",
                       "projection", "endpoint")
    if (manifest.keys() != expected_fields or type(manifest["version"]) is not int
            or manifest["version"] != MANIFEST_VERSION or manifest["collected"] != authority["collected"]
            or manifest["material"] != dict(zip(material_fields, authority["material-receipt"], strict=True))
            or manifest["procedure_witnesses"] != authority["procedure-witnesses"]
            or manifest["compound_references"] != [[["자658주1", "v193"], ["250650", "250651"]]]
            or manifest["material_lookup"] != MATERIAL_LOOKUP or manifest["fee_lookup"] != FEE_LOOKUP):
        raise ValueError("정확 조회 매니페스트의 필드가 인가 목록과 일치하지 않습니다.")
    if compact(manifest["windows"]) != compact(authority["windows"]):
        raise ValueError("품명 조회의 시행 구간이 인가 목록과 일치하지 않습니다.")
    sources = manifest["material_sources"]
    if sorted(compact(row).decode() for row in sources) != authority["material-sources"]:
        raise ValueError("치료재료 자료의 판본 또는 시트가 인가 목록과 일치하지 않습니다.")

    exact, histories, classes = {}, {}, {}
    routes = set()
    for bucket, reference in manifest["exact"].items():
        row_number = 0
        for key, rows in read_reference("exact", reference).items():
            hashed = sha256(key.encode()).hexdigest()
            if key in exact or hashed[:2] + str(int(hashed[2], 16) // 8) != bucket:
                raise ValueError("정확 조회의 조각 또는 키가 중복되거나 잘못되었습니다.")
            exact[key] = digest(compact(sorted(map(content_hash, rows))))
            for row in rows:
                row_number += 1
                source = row.get("namespace") if isinstance(row, dict) else None
                if isinstance(row, dict) and source not in ("criterion", "15021028"):
                    role = SCOPED_ROLES.get(source) if isinstance(source, str) else None
                    try:
                        require_source_role(source, role, "exact_route")
                        if "detail" in row:
                            require_source_role(source, role, "detail")
                    except ValueError:
                        raise ValueError(f"원천 역할에 해당하는 게시 인가가 없습니다 ({reference[0]}, 행 {row_number}).") from None
                    if source == "15077713" and row.get("source") != SOURCE_POLICY[source]["url"]:
                        raise ValueError("행위 통계의 공식 출처 주소가 일치하지 않습니다.")
                if isinstance(row, list) and row[0] == "m":
                    path, checksum, selector = row[4]
                    history = read_reference("material-history", [path, checksum])
                    if selector in histories or selector != row[1]:
                        raise ValueError("치료재료 상세 선택자가 인가 목록과 일치하지 않습니다.")
                    histories[selector] = history[selector]
                elif isinstance(row, list) and row[0] == "c":
                    for (path, checksum, selector), _, _ in row[4]:
                        members = read_reference("class-members", [path, checksum])
                        if selector in classes:
                            raise ValueError("치료재료 분류 선택자가 중복되었습니다.")
                        classes[selector] = digest(compact(members[selector]))
                elif isinstance(row, dict) and row["namespace"] == "criterion":
                    routes.update(f"{member['page_path']}#revision-{member['revision_id']}"
                                  for member in row["revisions"])
                elif isinstance(row, dict) and "detail" in row:
                    if row["namespace"] not in {"15077713", "43592"}:
                        raise ValueError("인가되지 않은 상세 조회의 출처입니다.")
                    folder = "procedure-statistics" if row["namespace"] == "15077713" else "selective"
                    read_reference(folder, row["detail"])
    if exact != authority["exact"] or classes != authority["class-members"]:
        raise ValueError("정확 조회의 필드 또는 분류 상세가 인가 목록과 일치하지 않습니다.")
    if {code: history_digest(history, sources) for code, history in histories.items()} != authority["material-history"]:
        raise ValueError("치료재료 상세의 셀 값 또는 원문 위치가 인가 목록과 일치하지 않습니다.")
    for folder, selectors in (("material-history", histories), ("class-members", classes)):
        actual = [key for path, rows in decoded.items() if path.startswith(f"targets/{folder}/") for key in rows]
        if sorted(actual) != sorted(selectors):
            raise ValueError("공개 상세 조각에 인가되지 않은 선택자가 있습니다.")
    for path, checksum in authority["scoped-details"].items():
        if path not in visited or files[path][0] != checksum:
            raise ValueError("행위·선별급여의 상세가 인가 목록과 일치하지 않습니다.")
    route_rows = read_reference("routes", manifest["criterion_routes"])
    if route_rows != sorted(routes):
        raise ValueError("기준 조회 경로가 인가 목록과 일치하지 않습니다.")

    browse = manifest["browse"]
    if browse.keys() != authority["browse-rows"].keys():
        raise ValueError("품명 조회의 사용 범위가 인가 목록과 일치하지 않습니다.")
    for mode, directory in browse.items():
        verify_browse(directory, authority["browse-rows"][mode], read_reference)
    if visited != public_paths:
        raise ValueError("인가 목록에 연결되지 않은 공개 조각이 있습니다.")
    return visited | {MANIFEST_PATH}


def history_digest(packed, sources):
    history, events, references = packed
    used = set()

    def checked_index(value, length):
        if type(value) is not int or not 0 <= value < length:
            raise ValueError("치료재료 상세 원문 위치를 해석할 수 없습니다.")
        return value

    def locator(index):
        index = checked_index(index, len(references))
        used.add(index)
        edition, row, column = references[index]
        return [sources[checked_index(edition, len(sources))], row, column]

    def fields(pairs):
        values = {}
        for index, value, reference in pairs:
            name = MATERIAL_FIELDS[checked_index(index, len(MATERIAL_FIELDS))]
            if name in values:
                raise ValueError("치료재료 상세의 필드가 중복되었습니다.")
            values[name] = [value, locator(reference)]
        return values

    result = digest(compact([
        [[start, end, state, fields(values), locator(reference)] for start, end, state, values, reference in history],
        [[start, end, fields(values), [[op, locator(reference)] for op, reference in links]]
         for start, end, values, links in events],
    ]))
    if len(used) != len(references) or len({compact(row) for row in references}) != len(references):
        raise ValueError("치료재료 상세의 원문 위치가 중복되거나 쓰이지 않았습니다.")
    return result


def verify_browse(directory, expected, read_reference):
    if directory.keys() != {"pages", "grams"}:
        raise ValueError("품명 조회의 디렉터리 형식이 일치하지 않습니다.")
    checksums, postings, order = [], defaultdict(set), []
    pages = read_reference("browse-pages", directory["pages"])
    for slot, checksum in enumerate(pages):
        rows = read_reference("browse-rows", [f"targets/browse-rows/{checksum}.json", checksum])
        if not rows or len(rows) > 192 or (slot + 1 < len(pages) and len(rows) != 192):
            raise ValueError("품명 조회의 페이지 구성이 일치하지 않습니다.")
        for code, name, spans in rows:
            checksums.append(digest(compact([code, name, spans])))
            term = name_key(name)
            order.append((term, code))
            for offset in range(len(term)):
                for length in range(1, min(3, len(term) - offset) + 1):
                    postings[term[offset:offset + length]].add(slot)
    if order != sorted(order) or digest(compact(sorted(checksums))) != expected:
        raise ValueError("품명 조회의 필드 또는 행 순서가 인가 목록과 일치하지 않습니다.")
    if pages:
        postings[""] = set(range(len(pages)))
    seen = {}
    for bucket, reference in directory["grams"].items():
        for gram, slots in read_reference("browse-directory", reference).items():
            prefix = int(sha256(gram.encode()).hexdigest()[:2], 16) % 64
            if bucket != f"{prefix:02x}" or gram in seen:
                raise ValueError("품명 조회의 색인어 경로가 일치하지 않습니다.")
            seen[gram] = slots
    if seen != {gram: sorted(slots) for gram, slots in postings.items()}:
        raise ValueError("품명 조회의 색인어가 인가된 행과 일치하지 않습니다.")
