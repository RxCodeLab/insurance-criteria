"""Pinned 2018-50 notice for the procedure-name refresh."""

from pathlib import Path

from drug_criteria.sources.law.drug import download_attachment

NOTICE_URL = "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000118314"
ATTACHMENT = {
    "flSeq": 33854858,
    "name": "(2018-50, 18.3.26)건강보험 행위 급여 비급여 목록표 및 급여 상대가치점수.hwp",
    "bytes": 2686976,
    "sha256": "a9a01dcb86e6146189fcc1ec265e7e08d927762926a190ecf2e65cc1333b134b",
}


def fetch_fee_list(folder: Path) -> Path:
    url = f"https://www.law.go.kr/flDownload.do?flSeq={ATTACHMENT['flSeq']}"
    metadata, path = download_attachment(folder, 1, url, ATTACHMENT["name"])
    if (metadata["size"], metadata["sha256"]) != (ATTACHMENT["bytes"], ATTACHMENT["sha256"]):
        path.unlink()
        raise ValueError("2018-50호 첨부 크기 또는 해시가 다릅니다.")
    return path
