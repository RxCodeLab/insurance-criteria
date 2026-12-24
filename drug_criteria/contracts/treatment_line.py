import re


def _span(line):
    match = re.match(r"(\d+)차", line or "")
    return (int(match[1]), 99 if line.endswith("이상") else int(match[1])) if match else None


def line_covers(line, asked):
    """HIRA files a regimen under "1차", "1차 이상" or "1차 또는 1차 이상". Asking for a line finds every regimen open at that line."""
    held, wanted = _span(line), _span(asked)
    return line == asked or bool(held and wanted and held[0] <= wanted[1] and wanted[0] <= held[1])


def facet_matches(facets, key, value):
    """폐암 means the chapters 비소세포폐암 and 소세포폐암. Every other name is one chapter."""
    held = facets.get(key)
    return held == value or key == "line" and line_covers(held, value) or (
        key == "cancer" and value == "폐암" and bool(held and held.endswith(value)))
