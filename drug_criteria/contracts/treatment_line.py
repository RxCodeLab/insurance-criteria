import re


def line_covers(line, asked):
    """HIRA files a regimen under "1차", "1차 이상" or "1차 또는 1차 이상". Asking for a line finds every regimen open at that line."""
    if line == asked:
        return True
    return bool(line and line.endswith("이상") and re.fullmatch(r"\d+차", asked) and int(line.split("차")[0]) <= int(asked[:-1]))
