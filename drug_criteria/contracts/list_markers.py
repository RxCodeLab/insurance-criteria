import json
from pathlib import Path


RANKING_SPEC_PATH = Path(__file__).with_name("ranking_spec.json")
LIST_MARKERS = json.loads(RANKING_SPEC_PATH.read_text(encoding="utf-8"))["normalization"]["list_markers"]
SPECIAL_MARKERS = LIST_MARKERS["special"]


def is_separator(line):
    return "".join(line.split()) in ("-다음-", "-아래-")


def list_marker(line):
    if not line:
        return None
    first = line[0]
    if first in SPECIAL_MARKERS:
        if first == "-" and is_separator(line):
            return None
        return first, None, None
    for lower, upper, rank in LIST_MARKERS["circled"]:
        if lower <= first <= upper:
            return first, rank, ord(first) - ord(lower) + 1
    opening = first in LIST_MARKERS["open"]
    token = line[1:] if opening else line
    korean_markers = LIST_MARKERS["korean"]
    end = 0
    if token and token[0] in korean_markers:
        end = 1
        index = korean_markers.index(token[0]) + 1
        korean = True
    else:
        while end < len(token) and "0" <= token[end] <= "9":
            end += 1
        if not end:
            return None
        index = int(token[:end])
        korean = False
    punctuation = token[end:end + 1]
    if punctuation and punctuation in LIST_MARKERS["close"]:
        rank = (LIST_MARKERS["open_rank"] if opening else LIST_MARKERS["close_rank"]) + korean
    elif punctuation and punctuation in LIST_MARKERS["dot"] and not opening:
        if not korean and token[end + 1:end + 2].isdigit():
            return None
        rank = LIST_MARKERS["dot_rank"] + korean
    else:
        return None
    return line[:end + 1 + opening], rank, index
