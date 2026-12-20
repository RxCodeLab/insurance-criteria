from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path

from drug_criteria.contracts.hira_products import valid_product_date
from drug_criteria.contracts.mfds_permits import permit_detail_url
from drug_criteria.infra.common import validate_credential_fields
from drug_criteria.storage.hira_products import read_products


CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "permit_link_rules.json"
DETAIL_CACHE = Path("raw/mfds/permit_link_details.json")
DETAIL_PINS = Path("mfds/permit_link_pins.json")
DETAIL_ENDPOINT = "https://apis.data.go.kr/1471000/DrugPrdtPrmsnInfoService08/getDrugPrdtPrmsnDtlInq08"
PERMIT_ITEMS = Path("mfds/items")
_DETAIL_FIELDS = {
    "item_seq": "ITEM_SEQ", "item_name": "ITEM_NAME", "entp_name": "ENTP_NAME",
    "edi_code": "EDI_CODE", "permit_date": "ITEM_PERMIT_DATE", "cancel_date": "CANCEL_DATE",
    "main_item_ingr": "MAIN_ITEM_INGR", "main_item_ingr_eng": "MAIN_INGR_ENG",
    "material": "MATERIAL_NAME", "package": "PACK_UNIT", "chart": "CHART", "usage": "usage",
}


def stored_permits(data, codes):
    fields = {field for field in _DETAIL_FIELDS if field not in {"material", "package", "chart", "usage"}}
    for path in sorted((data / PERMIT_ITEMS).glob("*.json")):
        doc = json.loads(path.read_bytes())
        if doc.get("item_seq") != path.stem:
            raise ValueError(f"MFDS item identifier differs from filename {path.name}")
        usage, usage_on, usage_locator = "", None, None
        revisions = doc.get("usage_revisions") or ()
        if revisions and any(
                code.strip().upper() in codes for code in (doc.get("edi_code") or "").split(",")):
            revision = revisions[0]
            if observed := revision.get("last_observed_at"):
                timestamp = datetime.fromisoformat(observed)
                if timestamp.tzinfo is not None:
                    usage_on = timestamp.astimezone(timezone(timedelta(hours=9))).strftime("%Y%m%d")
                    usage = revision.get("text") or ""
                    usage_locator = f"usage_revisions/{revision['revision_id']}/text"
        yield {key: doc.get(key) or "" for key in fields} | {
            "material": doc.get("material_name") or "", "package": doc.get("pack_unit") or "",
            "chart": doc.get("chart") or "", "usage": usage, "usage_on": usage_on,
            "usage_locator": usage_locator,
            "source": permit_detail_url(path.stem),
            "observed_on": None, "evidence_kind": "tracked",
            "status": doc.get("status") or "",
        }


def _read_details(path):
    if not path.is_file():
        return {}, None
    raw = path.read_bytes()
    cache = json.loads(raw)
    pin_fields = {"source", "observed_on", "details"}
    if not isinstance(cache, dict) or cache.keys() not in (pin_fields, pin_fields | {"universe_count"}):
        raise ValueError(f"Invalid MFDS detail envelope {path.name}")
    details = cache.get("details")
    observed = cache.get("observed_on")
    if (cache.get("source") != DETAIL_ENDPOINT or not isinstance(details, dict)
            or not isinstance(observed, str) or not valid_product_date(observed)
            or ("universe_count" in cache and
                (type(cache["universe_count"]) is not int or cache["universe_count"] < len(details)))):
        raise ValueError(f"Invalid MFDS detail evidence {path.name}")
    permits = {}
    for seq, detail in details.items():
        if (not seq.isascii() or not seq.isdigit() or not isinstance(detail, dict)
                or detail.get("ITEM_SEQ") != seq or detail.keys() != set(_DETAIL_FIELDS.values())
                or any(not isinstance(value, str) for value in detail.values())):
            raise ValueError(f"Invalid MFDS detail record in {path.name}")
        permit = {field: detail[key] for field, key in _DETAIL_FIELDS.items()}
        validate_credential_fields(permit)
        permits[seq] = permit | {"source": DETAIL_ENDPOINT, "observed_on": observed, "evidence_kind": "api"}
    return permits, sha256(raw).hexdigest()


def read_permit_link_inputs(data, *, products=None):
    data = Path(data)
    manifest = json.loads((data / "hira_products.manifest.json").read_bytes())
    if products is None:
        products = read_products(data, required=True)
    by_code = {row["insurance_code"]: row for row in products}
    if len(by_code) != len(products):
        raise ValueError("Duplicate HIRA product code in permit crosswalk")
    tracked = {permit["item_seq"]: permit for permit in stored_permits(data, by_code.keys())}
    if not tracked:
        raise ValueError("No stored MFDS permit records")
    digest = sha256()
    for permit in tracked.values():
        digest.update(json.dumps(permit, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    tracked_sha256 = digest.hexdigest()
    return by_code, tracked, {
        "catalogue_sha256": manifest["sha256"],
        "catalogue_on": manifest["fetched_on"],
        "tracked_permits_sha256": tracked_sha256,
        "tracked_permit_count": len(tracked),
        "api_detail_cache_sha256": None,
        "api_detail_count": 0,
        "api_detail_observed_dates": [],
        "api_pins_sha256": None,
    }, json.loads(CONTRACT.read_bytes())


def read_permit_link_replay_inputs(data, detail_cache):
    products, tracked, observations, rules = read_permit_link_inputs(data)
    pins, pins_sha256 = _read_details(Path(data) / DETAIL_PINS)
    details, cache_sha256 = _read_details(detail_cache)
    if cache_sha256 is None:
        raise ValueError(f"MFDS audit replay cache is missing: {detail_cache.name}")
    return products, tracked | pins | details, observations | {
        "api_detail_cache_sha256": cache_sha256,
        "api_detail_count": len(details),
        "api_detail_observed_dates": sorted({permit["observed_on"] for permit in details.values()}),
        "api_pins_sha256": pins_sha256,
    }, rules
