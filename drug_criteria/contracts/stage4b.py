import json
import re
import unicodedata
from hashlib import sha256
from urllib.parse import quote, urlencode

DIRECTORY = "stage4b"
MANIFEST_PATH = "targets/stage4b.json"
MANIFEST_VERSION = 2
MAX_RAW_BYTES = 150_000_000
MAX_FILES = 12_000
FIRST_WAVE_GZIP = 96 * 1024
MATERIAL_FIELDS = ("name", "specification", "billing_unit", "manufacturer", "material", "supplier", "amount",
                   "rate", "class_code", "class_name", "coverage_category")
DATASET = "3074384"
OPERATION = "getPaymentNonPaymentList1.2"
ENDPOINT = f"https://apis.data.go.kr/B551182/mcatInfoService1.2/{OPERATION}"
MATERIAL_SOURCE = "https://www.data.go.kr/data/3074384/openapi.do"
MATERIAL_LOOKUP = "https://biz.hira.or.kr/contents/pdf/User_Manual.pdf#page=80"
FEE_LOOKUP = "https://www.data.go.kr/data/15021028/openapi.do"
FEE_STATISTICS = "https://www.data.go.kr/data/15077713/fileData.do"
RIGHTS = "제3자 권리 포함 : 저작권 표시, 공공저작물 : 출처표시 (제 1유형)"
TRANSPORT = {
    "method": "GET", "operation": OPERATION, "endpoint": ENDPOINT, "filter": {"itmNm": "%"},
    "page_parameter": "pageNo", "page_size_parameter": "numOfRows", "page_size": 5000,
}
FORMAT = "compact UTF-8 JSON code/name pairs; gzip-9 mtime=0"
OPERATIONS = {"diagnosis": "진료", "korean_medicine": "한방", "pharmacy": "약국"}
UNKNOWN = "해당일 확인 불가"
STATES = {
    "active": "시행 중", "suspended": "급여중지", "ended": "종료", "fields": "별지 근거",
    "witness": "고시 근거", "selective": "선별급여 목록 근거", "special": "산정특례 목록 근거",
}
_DASHES = str.maketrans("‐‑‒–—−", "------")
CLASS_PATTERN = re.compile(r"[가-힣][0-9]{1,4}(?:-[0-9]+)?(?:[가-힣0-9-]|\([가-힣0-9]+\))*\Z")
FEE_PATTERN = re.compile(r"(?=[A-Z0-9]*\d)[A-Z0-9]{5}(?:[A-Z0-9]{3,4})?\Z", re.I)


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def digest(content):
    return sha256(content).hexdigest()


def exact_key(value):
    return unicodedata.normalize("NFKC", value).translate(_DASHES).strip().lower()


def known_code(key):
    return bool(CLASS_PATTERN.fullmatch(key) or FEE_PATTERN.fullmatch(key)
                or re.fullmatch(r"[0-9]{6}", key) or key == "v193")


def name_key(value):
    return " ".join(exact_key(value).split())


def class_root(code):
    match = re.match(r"^[가-힣][0-9]{1,4}(?:-[0-9]+)?", code)
    if match:
        return match[0]
    return code


def route(page, code, operation=""):
    query = {"code": code}
    if operation:
        query["operation"] = operation
    return f"targets/{page}.html?{urlencode(query)}"


def dated_path(path, day):
    page, marker, fragment = path.partition("#")
    divider = "&" if "?" in page else "?"
    return f"{page}{divider}date={quote(day, safe='')}{marker}{fragment}"


def day_before(day):
    year, month, date = int(day[:4]), int(day[4:6]), int(day[6:])
    if date > 1:
        date -= 1
    else:
        month -= 1
        if month == 0:
            month, year = 12, year - 1
        leap = year % 400 == 0 or year % 4 == 0 and year % 100 != 0
        date = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[month - 1]
    return f"{year:04d}{month:02d}{date:02d}"


def resolve_proof(spans, day):
    last = None
    for start, end, state, locator in spans:
        if start <= day < end:
            return {"state": STATES[state], "proof": [start, end, locator]}
        if end <= day:
            candidate = [day_before(end), STATES[state], locator]
            if last is None or candidate[0] > last[0]:
                last = candidate
    return {"state": UNKNOWN, "last": last}


def browse_mode(windows, day, chosen=""):
    available = any(start <= day < end for start, end in windows)
    return chosen if chosen in {"dated", "all"} else "dated" if available else "all"


def lookup_bucket(key):
    checksum = digest(key.encode())
    return checksum[:2] + str(int(checksum[2], 16) // 8)


def material_locator(sources, packed):
    source, row, column = packed
    if type(source) is not int or not 0 <= source < len(sources):
        raise ValueError("치료재료 근거의 고시 식별자가 올바르지 않습니다.")
    notice, attachment, checksum, sheet, url = sources[source]
    return [notice, attachment, checksum, sheet, row, column, url]


def decode_exact_rows(rows, manifest):
    for raw in rows:
        if isinstance(raw, dict):
            yield raw
            continue
        kind, code, *values = raw
        if kind == "a":
            name, = values
            edition = manifest["material"]
            yield {"namespace": DATASET, "label": name, "code": code, "area": "치료재료", "state": "품명 관측",
                   "path": route("material", code), "source": edition["official_lookup"],
                   "observed": edition["fetched_on_kst"], "rights": edition["rights"],
                   "locator": [edition["endpoint"], code]}
            continue
        if kind not in {"m", "c"}:
            raise ValueError("치료재료 대상 레코드 형식이 올바르지 않습니다.")
        label, spans, detail, events = values
        page = "material" if kind == "m" else "material-class"
        row = {"namespace": "28658", "scope": "item" if kind == "m" else "class", "label": label,
               "area": "치료재료", "path": route(page, code), "detail": detail,
               "spans": [[start, end, state, material_locator(manifest["material_sources"], locator)]
                         for start, end, state, locator in spans]}
        if kind == "m":
            row.update(code=code, events=[[day, end, operation, material_locator(manifest["material_sources"], locator)]
                                         for day, end, operation, locator in events])
        yield row


def decode_material_history(packed, sources):
    history, events, locations = packed

    def fields(values):
        return {MATERIAL_FIELDS[field]: [value, ref] for field, value, ref in values}

    return {
        "history": [[start, end, state, fields(values), event] for start, end, state, values, event in history],
        "events": [[start, end, fields(values), links] for start, end, values, links in events],
        "locations": [material_locator(sources, ref) for ref in locations],
    }
