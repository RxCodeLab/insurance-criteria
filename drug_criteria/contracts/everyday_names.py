"""Everyday words the notices do not use, each with the official name for the same thing.

Every row of the table names the drug permit, or the public health page, that gives both words.
"""
import json
import re
from pathlib import Path


ROWS = json.loads(Path(__file__).with_name("everyday_names.json").read_text(encoding="utf-8"))
EVERYDAY_NAMES = {row["word"]: row["official"] for row in ROWS}
# Whole words only: 간질약 is a drug for epilepsy, but 간질성 폐질환 is a lung disease. An ending that names a drug, a test or
# an operation stays as its own word. The same rule is in search-core.js.
_NAME = re.compile(
    "(?<![가-힣])(" + "|".join(" ?".join(name) for name in sorted(EVERYDAY_NAMES, key=lambda name: (-len(name), name)))
    + ")(?: ?(?:치료비|치료|환자)|(약|치료약|치료제|검사|수술|시술|이식|발치))?(?![가-힣])")


def everyday_names(phrase: str) -> list[list[str]]:
    """The everyday words in a query, each with its official name."""
    return [[match[1], EVERYDAY_NAMES[match[1].replace(" ", "")]] for match in _NAME.finditer(phrase)]


def official_phrase(phrase: str) -> str:
    return _NAME.sub(lambda match: EVERYDAY_NAMES[match[1].replace(" ", "")] + (f" {match[2]}" if match[2] else ""), phrase)
