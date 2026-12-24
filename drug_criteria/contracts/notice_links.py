"""Official address of a Ministry notice, from the identifier its version record carries."""
import re


LAW_SEQUENCE = re.compile(r"[0-9]+")
BOARD_SEQUENCE = re.compile(r"mohw-([0-9]+)")
BOARD_VIEW = "https://www.mohw.go.kr/board.es?mid=a10409020000&bid=0026&act=view&list_no="


def board_post(sequence):
    match = BOARD_SEQUENCE.fullmatch(sequence)
    return match and match[1]


def notice_sequence(sequence):
    return bool(LAW_SEQUENCE.fullmatch(sequence) or BOARD_SEQUENCE.fullmatch(sequence))


def notice_url(sequence):
    post = board_post(sequence)
    return BOARD_VIEW + post if post else f"https://www.law.go.kr/admRulInfoP.do?admRulSeq={sequence}"
