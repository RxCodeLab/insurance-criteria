"""Everyday words and abbreviations, each with the name the notices use for the same thing.

Every row of the table names the drug permit, or the public health page, that gives both words.
"""
import json
import re
from pathlib import Path


ROWS = json.loads(Path(__file__).with_name("everyday_names.json").read_text(encoding="utf-8"))
EVERYDAY_NAMES = {row["word"]: row["official"] for row in ROWS}
# Notices write these words too, so a search keeps the criteria that hold what was typed.
ALSO_WRITTEN = [row["word"] for row in ROWS if row.get("also_written")]
# Whole words only: 간질약 is a drug for epilepsy, but 간질성 폐질환 is a lung disease. An ending that names a drug, a test or
# an operation stays as its own word. An abbreviation is read in either case, but not inside FDG-PET, CAD/CAM or
# tenofovir AF, nor in MS Contin or PE tube, which name another thing. PET-CT is also written PET/CT and PET CT. The same rule is in search-core.js.
_NAME = re.compile(
    "(?<![가-힣])(" + "|".join(rf"(?<![0-9a-z/+-])(?<!tenofovir ){name.replace('-', '[ /-]?')}(?![0-9a-z/+-]| cam| contin| tube)" if name.isascii() else " ?".join(name)
                              for name in sorted(EVERYDAY_NAMES, key=lambda name: (-len(name), name)))
    + ")(?: ?(?:치료비|치료|환자|(약|치료약|치료제|주사|검사|촬영|수술|시술|이식|발치|요법|입원료)))?(?![가-힣])", re.IGNORECASE | re.ASCII)
_IN_BRACKETS = re.compile(r"(.*[가-힣]) ?\(([0-9a-z/ -]+)\)", re.IGNORECASE | re.ASCII)


def _key(word: str) -> str:
    return re.sub("[ /-]", "", word).upper()


_OFFICIAL = {_key(word): official for word, official in EVERYDAY_NAMES.items()}


def everyday_words() -> set[str]:
    return set(_OFFICIAL)


def everyday_names(phrase: str) -> list[list[str]]:
    """The everyday words in a query, each with its official name."""
    return [[match[1].upper(), _OFFICIAL[_key(match[1])]] for match in _NAME.finditer(phrase)]


def official_phrase(phrase: str) -> str:
    typed = _key(phrase)
    # 유전성 혈관부종(HAE) says the same thing twice, and the title 난포자극호르몬 (FSH) 주사제 is written so.
    # 백혈병(AML) means the leukemia the abbreviation names, while B형간염 (HBV) means the disease and not only its virus.
    if (match := _IN_BRACKETS.fullmatch(phrase)) and (name := _OFFICIAL.get(_key(match[2]))):
        full, named = _key(name), _key(match[1])
        if full.endswith(named) and full != named:
            return name.lower()
        if full in named or full.startswith(named) or len(named) > 1 and named in full:
            return match[1]

    def official(match):
        # A search phrase is in lower case: HBV is b형간염 바이러스.
        name, ending = _OFFICIAL[_key(match[1])].lower(), match[2] or ""
        if match[1].isascii() and _key(name) in typed:
            return match[0]
        # ITI 요법 is 면역관용요법, and PCI 시술 is 관상동맥중재술.
        said = name.endswith(ending) or ending in ("수술", "시술") and name.endswith("술")
        return name if said else f"{name} {ending}"

    return _NAME.sub(official, phrase)
