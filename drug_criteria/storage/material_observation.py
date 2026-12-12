import gzip
import json
import re
import zlib
from pathlib import Path
from tempfile import NamedTemporaryFile

from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.contracts.stage4b import (
    DATASET, FORMAT, MATERIAL_SOURCE, RIGHTS, TRANSPORT, compact, digest,
)

CURRENT = "material-observation-receipt.json"
RECEIPT_FIELDS = {
    "kind", "dataset", "fetched_on_kst", "transport", "page_count", "source_row_count", "projected_row_count",
    "ordered_page_receipts_sha256", "source", "official_lookup", "rights", "provider_fields", "projection_format",
    "projection", "pages",
}


def strict_json(content):
    def object_from(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("게시 자료의 JSON 키가 중복됩니다.")
        return value

    return json.loads(content, object_pairs_hook=object_from)


def require_fields(value, fields):
    if not isinstance(value, dict) or value.keys() != fields:
        raise ValueError("관측판 게시 필드가 허용 목록과 다릅니다.")


def zipped(value):
    data = gzip.compress(compact(value), compresslevel=9, mtime=0)
    return data[:9] + b"\xff" + data[10:]


def approved_gzip(data):
    # Require a single member and a fixed header independent of the host OS.
    if not data.startswith(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff"):
        raise ValueError("게시용 gzip 헤더가 허용 형식과 다릅니다.")
    decoder = zlib.decompressobj(wbits=31)
    try:
        content = decoder.decompress(data)
    except zlib.error:
        raise ValueError("게시용 gzip 자료를 읽을 수 없습니다.") from None
    if not decoder.eof or decoder.unused_data:
        raise ValueError("게시용 gzip 자료에는 한 개의 완전한 압축 단위만 허용됩니다.")
    return content


def pin(name, content):
    return {"name": name, "bytes": len(content), "sha256": digest(content)}


def read_pinned(directory, reference):
    require_fields(reference, {"name", "bytes", "sha256"})
    name = reference["name"]
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name) or name in {".", ".."}:
        raise ValueError("관측판 파일명이 올바르지 않습니다.")
    path = directory / name
    if path.is_symlink() or directory.is_symlink():
        raise ValueError("관측판 파일은 심볼릭 링크를 사용할 수 없습니다.")
    content = path.read_bytes()
    if pin(name, content) != reference:
        raise ValueError("관측판 파일의 크기 또는 해시가 다릅니다.")
    return content


def validate_edition(receipt, compressed):
    require_fields(receipt, RECEIPT_FIELDS)
    if any(type(receipt[field]) is not int for field in ("page_count", "source_row_count", "projected_row_count")):
        raise ValueError("치료재료 관측판 집계 형식이 올바르지 않습니다.")
    parse_date(receipt["fetched_on_kst"])
    if (receipt["kind"] != "observation" or receipt["dataset"] != DATASET
            or receipt["transport"] != TRANSPORT or receipt["provider_fields"] != ["mcatCd", "itmNm"]
            or receipt["rights"] != RIGHTS or receipt["official_lookup"] != MATERIAL_SOURCE
            or receipt["source"] != "건강보험심사평가원" or receipt["projection_format"] != FORMAT):
        raise ValueError("치료재료 관측판의 출처나 공개 필드가 다릅니다.")
    if receipt["projection"] != pin(f"material-code-name-{digest(compressed)}.json.gz", compressed):
        raise ValueError("치료재료 관측판 투영 파일명이 해시와 다릅니다.")
    rows = strict_json(approved_gzip(compressed))
    if not isinstance(rows, list):
        raise ValueError("치료재료 관측판 품목 목록 형식이 올바르지 않습니다.")
    total = len(rows)
    if total <= 0 or total != receipt["source_row_count"] or total != receipt["projected_row_count"]:
        raise ValueError("치료재료 관측판 품목 수가 다릅니다.")
    keys = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 2 or not all(isinstance(field, str) for field in row):
            raise ValueError("치료재료 관측판 품목 형식이 올바르지 않습니다.")
        code, name = row
        if not name.strip() or not re.fullmatch(r"[A-Z0-9]{8,9}", code):
            raise ValueError("치료재료 관측판 품목 형식이 올바르지 않습니다.")
        keys.append(code)
    if keys != sorted(set(keys)):
        raise ValueError("치료재료 관측판 코드가 정렬되어 있지 않거나 중복됩니다.")
    pages = receipt["pages"]
    page_size = TRANSPORT["page_size"]
    if not isinstance(pages, list) or len(pages) != receipt["page_count"] or len(pages) != (total + page_size - 1) // page_size:
        raise ValueError("치료재료 관측판 페이지 수가 다릅니다.")
    if digest(compact(pages)) != receipt["ordered_page_receipts_sha256"]:
        raise ValueError("치료재료 관측판 페이지 영수증 해시가 다릅니다.")
    for number, page in enumerate(pages, 1):
        start, end = (number - 1) * page_size, min(number * page_size, total)
        expected = ["material", number, end - start, total, keys[start], keys[end - 1]]
        if (not isinstance(page, list) or len(page) != 7 or page[:6] != expected
                or not all(type(page[index]) is int for index in (1, 2, 3))
                or not isinstance(page[6], str) or not re.fullmatch(r"[0-9a-f]{64}", page[6])):
            raise ValueError("치료재료 관측판 페이지 범위가 다릅니다.")
    return rows


def load_material_observation(directory):
    path = directory / CURRENT
    if path.is_symlink() or directory.is_symlink():
        raise ValueError("치료재료 관측판 영수증은 심볼릭 링크를 사용할 수 없습니다.")
    receipt = strict_json(path.read_bytes())
    require_fields(receipt, RECEIPT_FIELDS)
    return receipt, validate_edition(receipt, read_pinned(directory, receipt["projection"]))


def material_edition_paths(directory):
    receipt, _ = load_material_observation(directory)
    projection = receipt["projection"]
    content_for_active = read_pinned(directory, projection)
    paths = {directory / CURRENT, directory / projection["name"]}
    for path in directory.glob("material-observation-*.json"):
        if path == directory / CURRENT:
            continue
        if path.is_symlink():
            raise ValueError("관측판 영수증은 심볼릭 링크를 사용할 수 없습니다.")
        content = path.read_bytes()
        old = strict_json(content)
        require_fields(old, RECEIPT_FIELDS)
        if path.name != f"material-observation-{old['fetched_on_kst']}-{digest(content)}.json":
            raise ValueError("치료재료 관측판 영수증의 파일명이 해시와 다릅니다.")
        if old["projection"] == projection:
            validate_edition(old, content_for_active)
            paths.add(path)
    return paths


def write_atomically(path: Path, content: bytes):
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def promote(directory, fetched_on, rows, pages):
    content = zipped(rows)
    name = f"material-code-name-{digest(content)}.json.gz"
    receipt = {
        "kind": "observation", "dataset": DATASET, "fetched_on_kst": fetched_on,
        "transport": TRANSPORT, "page_count": len(pages), "source_row_count": len(rows),
        "projected_row_count": len(rows), "ordered_page_receipts_sha256": digest(compact(pages)),
        "source": "건강보험심사평가원", "official_lookup": MATERIAL_SOURCE, "rights": RIGHTS,
        "provider_fields": ["mcatCd", "itmNm"], "projection_format": FORMAT,
        "projection": pin(name, content), "pages": pages,
    }
    validate_edition(receipt, content)
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("치료재료 관측판 디렉터리는 심볼릭 링크를 사용할 수 없습니다.")
    projection = directory / name
    if not projection.exists():
        write_atomically(projection, content)
    read_pinned(directory, receipt["projection"])
    encoded = compact(receipt)
    archive = directory / f"material-observation-{fetched_on}-{digest(encoded)}.json"
    if not archive.exists():
        write_atomically(archive, encoded)
    write_atomically(directory / CURRENT, encoded)
    return receipt
