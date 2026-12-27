"""Official address of a Ministry notice, from the identifier its version record carries."""
import re
from urllib.parse import quote


LAW_SEQUENCE = re.compile(r"[0-9]+")
BOARD_SEQUENCE = re.compile(r"mohw-([0-9]+)")
LAW_PAGE = "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq="
BOARD_FILE = "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no="
BOARD_VIEW = "https://www.mohw.go.kr/board.es?mid=a10409020000&bid=0026&act=view&list_no="


def board_post(sequence):
    match = BOARD_SEQUENCE.fullmatch(sequence)
    return match and match[1]


def notice_sequence(sequence):
    return bool(LAW_SEQUENCE.fullmatch(sequence) or BOARD_SEQUENCE.fullmatch(sequence))


def notice_url(sequence):
    post = board_post(sequence)
    return BOARD_VIEW + post if post else f"https://www.law.go.kr/admRulInfoP.do?admRulSeq={sequence}"


def notice_page(sequence):
    """The page of a notice with its attachments: the law centre's, or the Ministry board's for a notice only found there."""
    sequence = str(sequence)
    return notice_url(sequence) if board_post(sequence) else LAW_PAGE + quote(sequence, safe="")


def board_file(sequence, url):
    """Whether the address is an attachment of this board notice."""
    post = board_post(sequence)
    return bool(post and re.fullmatch(re.escape(f"{BOARD_FILE}{post}&seq=") + "[0-9]+", url))
