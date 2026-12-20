PERMIT_DETAIL_URL = "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq="


def permit_detail_url(item_seq):
    return f"{PERMIT_DETAIL_URL}{item_seq}"


def cancelled_permit(record):
    return bool(record.get("cancel_date") or (record.get("status") or "").strip() not in {"정상", ""})
