import json
import time
from http.client import IncompleteRead
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree

from drug_criteria.contracts.coverage_dates import today_kst
from drug_criteria.contracts.stage4b import ENDPOINT, TRANSPORT, digest


def request_page(number, key):
    params = {"serviceKey": key, "itmNm": "%", "numOfRows": TRANSPORT["page_size"], "pageNo": number}
    with urlopen(f"{ENDPOINT}?{urlencode(params)}", timeout=45) as response:
        return response.read()


def response_rows(raw, number):
    if raw.lstrip().startswith(b"<"):
        response = ElementTree.fromstring(raw)
        if response.findtext(".//resultCode") not in {"00", "0"}:
            raise ValueError("치료재료 API에서 오류를 반환했습니다.")
        body = response.find("body")
        if body is None:
            raise ValueError("치료재료 API 응답 본문이 없습니다.")
        total, returned_page = int(body.findtext("totalCount")), int(body.findtext("pageNo"))
        pairs = [[item.findtext("mcatCd"), item.findtext("itmNm")] for item in body.findall("./items/item")]
    else:
        response = json.loads(raw)["response"]
        if str(response["header"]["resultCode"]) not in {"00", "0"}:
            raise ValueError("치료재료 API에서 오류를 반환했습니다.")
        body = response["body"]
        total, returned_page = int(body["totalCount"]), int(body["pageNo"])
        items = body["items"]["item"]
        pairs = [[item["mcatCd"], item["itmNm"]] for item in (items if isinstance(items, list) else [items])]
    if returned_page != number or total <= 0 or not pairs or any(
            not isinstance(code, str) or not isinstance(name, str) or not name.strip() for code, name in pairs):
        raise ValueError("치료재료 API의 페이지 형식이 올바르지 않습니다.")
    return total, pairs


def fetch_page(number, key, *, request=request_page, sleep=time.sleep):
    for attempt in range(4):
        try:
            raw = request(number, key)
            total, pairs = response_rows(raw, number)
            return pairs, ["material", number, len(pairs), total, pairs[0][0], pairs[-1][0], digest(raw)]
        except (IncompleteRead, URLError, OSError, ValueError, KeyError, TypeError, ElementTree.ParseError):
            if attempt == 3:
                raise ValueError(f"치료재료 API {number}페이지 수집에 실패했습니다.") from None
            sleep(2 ** attempt)


def collect(key, *, fetch=fetch_page, clock=today_kst):
    day = clock()
    size = TRANSPORT["page_size"]
    rows, first = fetch(1, key)
    total = first[3]
    count = (total + size - 1) // size
    pages = [first]
    for number in range(2, count + 1):
        batch, page = fetch(number, key)
        if page[3] != total or len(rows) != (number - 1) * size or rows[-1][0] >= batch[0][0]:
            raise ValueError("수집 중 치료재료 API의 페이지 범위가 바뀌었습니다.")
        rows.extend(batch)
        pages.append(page)
    if len(rows) != total:
        raise ValueError("치료재료 API 수집 품목 수가 다릅니다.")
    for boundary in (pages[:1] if count == 1 else [pages[0], pages[-1]]):
        _, check = fetch(boundary[1], key)
        if check != boundary:
            raise ValueError("수집 중 치료재료 API의 경계 페이지가 바뀌었습니다.")
    if clock() != day:
        raise ValueError("치료재료 API 수집이 자정 전에 완료되지 않았습니다.")
    return day, rows, pages
