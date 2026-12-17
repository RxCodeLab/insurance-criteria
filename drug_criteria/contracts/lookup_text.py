import re
import unicodedata


POSTINGS = 64
BODY_TERM_DOCUMENTS = 2
BIGRAM_DOCUMENTS = 3
GENERIC_SHARE = 0.1
HANGUL = re.compile(r"[가-힣]")
IDENTIFIER = re.compile(r"(?=.*[a-z])(?=.*[0-9])[a-z0-9]+")
_WORD = re.compile(r"[a-z][가-힣]+|[가-힣]+|[a-z0-9]+")
_COMPLICATION = re.compile(r"(?<= )[가-힣]+[병증]성(?= [가-힣])")
_SENTENCE = re.compile(r"(?<=[.。])\s+")
_INCIDENTAL_CUES = ("주의사항", "경고", "금기", "위험인자", "위험 인자", "위험요인", "위험 요인", "고위험", "기왕력", "과거력",
                    "병력", "합병증", "동반질환", "제외대상", "제외 대상", "제외함", "제외한다", "인정하지 아니", "인정하지 않")


def lookup_words(text: str) -> list[str]:
    return _WORD.findall(unicodedata.normalize("NFKC", text).lower())


def form_bases(scoring: dict, word: str) -> set[str]:
    return {word} | {word[:-len(particle)] for particle in scoring["classes"]["particles"]
                     if word.endswith(particle) and len(word) > len(particle)}


def query_forms(scoring: dict, words: list[str] | set[str]) -> tuple[set[str], set[str]]:
    forms, form_words = set(), set()
    for word in words:
        bases = form_bases(scoring, word)
        for name, rule in scoring["forms"].items():
            if bases & set(rule["query"]):
                forms.add(name)
                form_words.add(word)
    return forms, form_words


def searchable_body(body):
    kept, scope = [], None
    for line in body.splitlines():
        indent = len(line) - len(line.lstrip())
        if scope is not None and (not line.strip() or indent > scope):
            continue
        scope = None
        sentences = _SENTENCE.split(line)
        incidental = [any(cue in sentence for cue in _INCIDENTAL_CUES) for sentence in sentences]
        if any(incidental) and all(skip for sentence, skip in zip(sentences, incidental) if HANGUL.search(sentence)):
            scope = indent
        kept.extend(sentence for sentence, skip in zip(sentences, incidental) if not skip)
    return "\n".join(kept)


def complications_removed(text):
    return _COMPLICATION.sub(" ", text)
