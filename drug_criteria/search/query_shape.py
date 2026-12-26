import re
import unicodedata
from functools import lru_cache

from drug_criteria.contracts.criteria_constants import PUMMYEONG
from drug_criteria.contracts.criterion_codes import code_key
from drug_criteria.contracts.coverage_dates import parse_date
from drug_criteria.contracts.everyday_names import ALSO_WRITTEN, everyday_names, everyday_words, official_phrase
from drug_criteria.contracts.procedure_names import name_key
from drug_criteria.contracts.stage4b import exact_key, known_code
from drug_criteria.contracts.text_normalization import compact_name
from drug_criteria.contracts.treatment_line import facet_matches


_PRODUCT_FORM_END = re.compile(r"(?:장용코팅정|필름코팅정|구강붕해정|서방정|서방캡슐|연질캡슐|프리필드주|주사액|주사제|캡슐|시럽|과립|점안액|흡입액|주|정)$")
_PERMIT_FORM_END = re.compile(r"(?:장용코팅정|필름코팅정|구강붕해정|서방정|서방캡슐|연질캡슐|프리필드주|주사액|주사제|캡슐|시럽|과립|점안액|흡입액|현탁액|내복액|점비액|경질캡슐|흡입제|주사|크림|연고|겔|패취|패치|좌약|산|액|주|정)$")
_SEARCH_WHITESPACE = re.compile(r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")
_GAP = _SEARCH_WHITESPACE.pattern[:-1] + "*"
_DOSE_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_DOSE_WORD = r"마이크로그램|밀리그램|밀리그람|그램|그람|mcg|μg|ug|mg|g|단위|iu|%"
_VOLUME_WORD = r"밀리리터|리터|ml|l"
_AMOUNT = re.compile(rf"({_DOSE_NUMBER})\s*({_DOSE_WORD})?")
_VOLUME = re.compile(rf"({_DOSE_NUMBER})?\s*({_VOLUME_WORD})")
_ATOM = rf"{_DOSE_NUMBER}(?:\s*(?:{_DOSE_WORD}))?"
_DOSE = re.compile(rf"(?<![\d./]){_ATOM}(?:\s*/\s*{_ATOM})*(?:\s*/\s*(?:{_DOSE_NUMBER}\s*)?(?:{_VOLUME_WORD}))?(?![a-z가-힣\d.]|\s*/)")
_HIRA_PUBLICATION_DOSE = re.compile(rf"(?<![\d./])(?P<value>{_DOSE_NUMBER}(?:\s*/\s*{_DOSE_NUMBER})*)\s*"
                                    rf"(?P<unit>{_DOSE_WORD})(?![a-z가-힣])")
_HIRA_PUBLICATION_VECTOR = re.compile(rf"(?<![\d./])({_DOSE_NUMBER}(?:\s*/\s*{_DOSE_NUMBER})+)$")
_DOSE_SIGNATURE = re.compile(rf"{_DOSE_NUMBER}\s*(?:{_DOSE_WORD})(?![a-z가-힣])")
_DOSE_UNIT = {"마이크로그램": ("mg", .001), "mcg": ("mg", .001), "μg": ("mg", .001), "ug": ("mg", .001),
              "밀리그램": ("mg", 1), "밀리그람": ("mg", 1), "그램": ("mg", 1000), "그람": ("mg", 1000),
              "g": ("mg", 1000), "단위": ("iu", 1)}
_QUERY_DATE = re.compile(r"(?<!\S)(?:([12][0-9]{3})([-/.])([0-9]{2})\2([0-9]{2})|([12][0-9]{7})|"
                         r"([12][0-9]{3})년 +([0-9]{1,2})월 +([0-9]{1,2})일)(?!\S)")
_CANCER = re.compile(r"(?<!\S)((?:비?소세포폐|폐|유방|위|대장|직결장|간|췌장|담도|식도|신장|요로상피|갑상선|자궁)암|n?sclc)(?!\S)")
_CANCER_SHORT = {"nsclc": "비소세포폐암", "sclc": "소세포폐암"}
# HIRA files 대장암, cancer of the colon and the rectum, under "직결장암(Colon and Rectal Cancer)".
CANCER_CHAPTERS = {"대장암": "직결장암"}
# The chapter a drug for these cancers is filed in. The chapter is wider, so the name alone is not replaced.
CANCER_FILED = CANCER_CHAPTERS | {"방광암": "요로상피암", "자궁내막암": "자궁암", "뇌종양": "중추신경계암", "신경내분비종양": "신경내분비 신생물"}
_LINE = re.compile(r"(?<!\S)([1-9]차(?: 이상)?)(?!\S)")
_LINE_TREATMENT = re.compile(r"(?<!\S)([1-9]차(?: 이상)?) ?(?:치료(?:제|약)?|항암(?:제|약|요법)|약제?)(?!\S)")
_WART = re.compile(r"(?<!\S)사마귀\s*제거(?:술)?(?!\S)")

def collapse_search_whitespace(text: str) -> str:
    return _SEARCH_WHITESPACE.sub(" ", text).strip(" ")


def normalize_search_text(text: str) -> str:
    return collapse_search_whitespace(text.lower())


# One search reads the same criterion texts once for every word that was typed.
@lru_cache(maxsize=1 << 16)
def normalize_query_text(text: str) -> str:
    return collapse_search_whitespace(exact_key(text))


# Every record here is a 급여기준, so "키트루다 급여기준" asks for 키트루다.
_ASKED_NAME = re.compile(r"(?!(?:비?급여|선별급여|(?:건강)?보험|요양급여|인정|기준) )(\S*[a-z가-힣]\S*) "
                         r"(?:(?:건강)?보험 ?)?(?:(?:요양)?급여 ?(?:인정 ?)?기준|급여|(?:인정 ?)?기준)")


# 유방 암 is the one word 유방암, and 비소세포 폐암 is 비소세포폐암, but 양성자 암 치료 is two words.
_CANCER_APART = re.compile("(?<![가-힣])(유방|비?소세포폐|폐|간|간세포|위|식도|대장|직장|결장|직결장|소장|항문|담도|담낭|췌장|두경부|구강|인두|후두|갑상선|자궁|자궁경부|자궁내막|난소|난관|복막|전립선|고환|방광|신장|신우|요관|요로상피|피부|혈액|골|설|부신|음경|중추신경계|메르켈세포|일차복막|고형) (?=암(?![가-힣]))|(?<=소세포)(?: |성 ?)(?=폐 ?암(?![가-힣]))")


# What a reader asks about a criterion, and no criterion is named by: 임플란트 가격, 성장호르몬 보험 되나요.
_QUESTION = re.compile(r"(?<=\S)(?<!요양급여)(?<!국민)(?: (?:(?:건강)?보험 ?)?(?:적용|처리|급여)? ?(?:되나요?|될까요?|되는지|가능한가요|가격|비용|얼마(?:인가요|예요)?)| (?:건강)?보험(?: ?(?:적용|처리))?| (?:[0-9]+ ?(?:년|달|개월|주|일)에 )?몇 ?(?:개|번|회|년|살|세|개월|일|주|차)(?: ?(?:까지|마다|부터|동안|이상|이내|에))?(?: ?(?:한 ?번|가능))?| (?:언제|어디)(?: ?(?:까지|부터))?)+$")
# A cancer and the word typed against it are two words: 폐암키트루다, 유방암유전자검사.
_CANCER_JOINED = re.compile(r"(?<![가-힣])((?:비?소세포폐|폐|유방|위|대장|직결장|간|췌장|담도|식도|신장|요로상피|갑상선|자궁|자궁경부|자궁내막|난소|전립선|방광|두경부|신)암)(?!종|성|세포)(?=[가-힣]{2})")
_CODE_TYPED = re.compile(r"([가-힣]) ?-?([0-9]{1,4}(?:-[0-9]+)?) ?-?([가나다라마바사아자차카타파하]) ?-?\(?([0-9]{1,2})\)?")


def code_form(text: str) -> str:
    """자71가3, 자71가 3 and 자-71-가-(3) are 자71가(3). 자658주1 is the first note of 자658."""
    match = _CODE_TYPED.fullmatch(text)
    return f"{match[1]}{match[2]}{match[3]}({match[4]})" if match else text


def asked_name(text: str) -> str:
    text = _QUESTION.sub("", text)
    match = _ASKED_NAME.fullmatch(text)
    return match[1] if match else text


def parse_query(text: str, day: str = "") -> dict:
    normalized = normalize_query_text(text)
    matches = list(_QUERY_DATE.finditer(normalized)) if len(normalized) <= 512 else []
    inline = len(matches) == 1 and matches[0][0] != normalized
    if inline:
        match = matches[0]
        candidate = match[5] or (match[1] + match[3] + match[4] if match[1]
                                 else match[6] + match[7].zfill(2) + match[8].zfill(2))
        try:
            parse_date(candidate)
        except ValueError:
            inline = False
        else:
            day = candidate
            normalized = collapse_search_whitespace(normalized[:match.start()] + " " + normalized[match.end():])
    normalized = re.sub(r"[?!\s]+$", "", normalized) or normalized
    normalized = asked_name(_CANCER_JOINED.sub(r"\1 ", _CANCER_APART.sub(lambda match: match[1] or "", code_form(normalized))))
    filters = {}
    literal = normalized
    if len(normalized) <= 512 and (cancer := _CANCER.search(normalized)) and (line := _LINE.search(normalized)):
        name = _CANCER_SHORT.get(cancer[1], cancer[1])
        filters = {"cancer": CANCER_CHAPTERS.get(name, name), "line": line[1]}
        literal = asked_name(collapse_search_whitespace(_LINE.sub(" ", _CANCER.sub(" ", _LINE_TREATMENT.sub(r"\1", normalized), count=1), count=1)))
    route_text = normalized
    if re.search(r"[0-9]", normalized):
        route_text = _QUERY_DATE.sub(" ", _DOSE.sub(lambda match: " " if _DOSE_SIGNATURE.search(match[0]) else match[0], normalized))
    tokens = route_text.split()
    whole = (code_key(normalized) or (normalized if known_code(normalized) else "")) if route_text == normalized else ""
    codes = ([whole] if whole else list(dict.fromkeys(
        key for token in tokens if (key := code_key(token) or (token if known_code(token) else "")))))
    if len(normalized) > 512 or len(codes) > 8:
        codes = []
    routes = ["사마귀제거술"] if len(normalized) <= 512 and _WART.search(normalized) else []
    return {"query": normalized, "literal": literal, "codes": codes, "routes": routes, "day": day, "inline": inline,
            "filters": filters}


def finder_phrase(text: str) -> str:
    """What was typed besides the filters."""
    parsed = parse_query(text)
    return parse_query(parsed["literal"])["query"] if parsed["filters"] and parsed["literal"] else parsed["query"]


def criterion_facets(record):
    series = record.get("series")
    book = {"hira_onc": "심평원 항암요법", "hira_guideline": "심평원 심사지침"}.get(series)
    label = record.get("series_label")
    source = book or (f"보건복지부 {label} 고시" if label else
                      "심평원 약제 기준" if record.get("hira_url") else "보건복지부 약제 고시")
    path = (record.get("class_header") or "").split(" › ")
    facets = {"type": f"급여기준 · {source}", "area": "약제"}
    if series == "mohw_benefit":
        facets["area"] = record.get("coverageMember", {}).get("domain", "")
    if series == "hira_guideline":
        root = path[0]
        facets["area"] = (root if root in {"치료재료", "요양병원", "질병군"}
                          else "행위" if re.match(r"^제\d+장", root) else "미분류")
    if series == "hira_onc":
        if len(path) > 2 and path[1] == "주요 암종별 항암요법":
            facets["cancer"] = re.sub(r"^[\d-]+\.\s*", "", path[2]).split("(")[0].strip()
        for segment in path:
            if match := re.search(r"(?:^|\.\s*)투여단계\s*:\s*(\d+차(?: [이아]상| 또는 \d+차 이상)?)(?=\s*\(|\s*$)", segment):
                facets["line"] = match[1].replace("아상", "이상")
                break
    return facets


def korean_phrase(text: str) -> bool:
    return bool(re.fullmatch(r"[가-힣 ]+", text))


_OPPOSITE = re.compile("(?:(?:(?<![가-힣])|(?<=성))비 ?|(?<![a-z])non[- ]?)$")


_OF_THE_NOSE = re.compile("중격|강|부비동|점막|인두|갑개|출혈(?!성)|폐색|충혈|용종|용적|성형|변형|골절|분비물|캐뉼라|내시경")


def _is_opposite(text: str, at: int) -> bool:
    """비소세포폐암 is the opposite of 소세포폐암, and 비호지킨림프종 of 호지킨림프종. The 비 of 마비환자 ends a word,
    and the one of 비중격 is the nose."""
    return bool(_OPPOSITE.search(text[max(at - 5, 0):at])) and not _OF_THE_NOSE.match(text, at)


def _runs_on(text: str, end: int, phrase: str) -> bool:
    """자71 is not in 자714: the number of a code ends where the phrase ends."""
    return bool(re.search("[가-힣][0-9]+$", phrase)) and text[end:end + 1].isdigit()


def text_in(text: str, phrase: str) -> bool:
    """CT must not match injeCTion: two to four Latin letters count at the start of a word, or closing one as in eGFR or uACR.
    간 수술 must not match 장시간 수술."""
    at, alone = text.find(phrase), _starts_alone(phrase)
    while at >= 0 and (_runs_on(text, at + len(phrase), phrase) or at > 0 and (
            _is_opposite(text, at) or alone and text[at - 1] != "성" and re.match("[가-힣]", text[at - 1]))):
        at = text.find(phrase, at + 1)
    if at < 0 or not re.fullmatch(r"[a-z]{2,4}", phrase):
        return at >= 0
    return bool(re.search(rf"(?<![a-zà-öø-ɏ])(?:{phrase}|[emu]{phrase}(?![a-zà-öø-ɏ]))", text))


def _opens_apart(phrase: str) -> bool:
    return bool(re.match("[가-힣] ", phrase))


def _starts_alone(phrase: str) -> bool:
    """귀 질환 typed apart is not in 희귀질환: a lone syllable typed as the first word has to start one, or to follow
    an adjective as in 울혈성심부전. 암 ends the name of a cancer, so 암 검사 is in 자궁경부암검사."""
    return _opens_apart(phrase) and phrase[0] != "암"


def _joins_others(parts: list[str], before: str, phrase: str) -> bool:
    """중환자 is not in 6항목 중 환자, nor 손등 in 손 등: there 중 and 등 are words of the sentence."""
    typed = phrase.split(" ")
    if _starts_alone(phrase) and before != "성" and re.match("[가-힣]", before):
        return True
    return len(parts) > 1 and (parts[0] in tuple("중시후이등") and typed[0] != parts[0]
                               or parts[-1] == "등" and typed[-1] != "등")


def spaced_in(text: str, phrase: str) -> bool:
    """Korean spacing varies, but 게실 must not match 환자에게 실시: a lone syllable that opens the match
    has to start a word, and when the match is all lone syllables the last one has to end one."""
    typed, phrase = phrase, compact_name(phrase)
    if phrase not in compact_name(text):
        return False
    text = unicodedata.normalize("NFKC", text).lower()
    for match in re.finditer(_GAP.join(map(re.escape, phrase)), text):
        parts = _SEARCH_WHITESPACE.split(match[0])
        if _is_opposite(text, match.start()) or _runs_on(text, match.end(), phrase) or _joins_others(parts, text[:match.start()][-1:], typed):
            continue
        if (len(parts) < 2 or (len(parts[0]) > 1 or not re.match("[가-힣]", text[:match.start()][-1:]))
                and (max(map(len, parts)) > 1 or not re.match("[가-힣]", text[match.end():]))):
            return True
    return False


_BESIDE_KOREAN = re.compile("(?<=[가-힣]) | (?=[가-힣])")


def squeezed(phrase: str) -> str:
    """The phrase without the spaces beside Korean, which vary: 비타민 D is also written 비타민D."""
    return _BESIDE_KOREAN.sub("", phrase)


# Notices write 다발성 경화증 and 다발경화증, 강직성 척추염 and 강직척추염.
_LINKING = re.compile("(?<=[가-힣]{2})성(?=[가-힣]{2})")
# Official names of one disease that differ in more than that.
SAME_NAMES = (("만성신질환", "만성신장질환", "만성신장병", "만성콩팥병"), ("골수형성이상증후군", "골수이형성증후군"),
              ("이식편대숙주질환", "이식편대숙주병"), ("선천성심장질환", "선천성심장병"))


def plain_name(name: str) -> str:
    """A name without spaces, and without the 성 that some notices leave out."""
    return _LINKING.sub("", squeezed(name))


def spellings(phrase: str) -> list[str]:
    """The plain name typed, then the other official names of the same disease."""
    typed = squeezed(phrase)
    others = (typed.replace(name, other) for names in SAME_NAMES for name in names if name in typed for other in names if other != name)
    return list(dict.fromkeys(map(plain_name, (typed, *others))))


@lru_cache(maxsize=64)
def _prose_pattern(phrase: str):
    def spaced(name):
        def gap(at):
            if re.fullmatch("[가-힣]{4}", name[max(at - 2, 0):at + 2]):
                return "성? ?"
            return " ?" if re.search("[가-힣]", name[at - 1:at + 1]) else ""
        return re.escape(name[0]) + "".join(gap(at) + re.escape(name[at]) for at in range(1, len(name)))
    return re.compile("|".join(map(spaced, spellings(phrase))))


def prose_spots(text: str, phrase: str):
    """Where a phrase stands in a normalized text, whatever the spaces beside its Korean: 만성 폐쇄성 폐질환 is in 만성폐쇄성폐질환.
    Where spaces split the match, a lone character at either end has to be a whole word: 에도반 is not in 에도 반드시.
    A letter or digit that opens the phrase has to start a word: 2형 당뇨병 is not in 제12형당뇨병."""
    for match in _prose_pattern(phrase).finditer(text):
        parts, before, after = match[0].split(" "), text[:match.start()][-1:], text[match.end():match.end() + 1]
        if re.match("[0-9a-z]", match[0]) and re.match("[0-9a-z]", before) or _is_opposite(text, match.start()) or _runs_on(
                text, match.end(), phrase) or _joins_others(parts, before, phrase):
            continue
        # Another spelling has to start a word: 안정성 협심증 is not 불안정 협심증.
        if re.match("[가-힣]", before) and squeezed(match[0]) != squeezed(phrase):
            continue
        if (len(parts) < 2 or (len(parts[0]) > 1 or not re.match("[가-힣]", before))
                and (len(parts[-1]) > 1 or not re.match("[가-힣]", after))):
            yield match.start()


def prose_in(text: str, phrase: str) -> bool:
    return text_in(text, phrase) or (len(phrase) <= 512 and bool(re.search("[가-힣]", phrase))
                                     and any(True for _ in prose_spots(text, phrase)))


def phrase_in(field: str, phrase: str) -> bool:
    return prose_in(normalize_query_text(field), phrase) or (korean_phrase(phrase) and spaced_in(field, phrase))


def starts_word(field: str, phrase: str, end: str = "") -> bool:
    """고혈압약 starts a word in "고혈압약제", not in "폐동맥고혈압 약제"."""
    text = unicodedata.normalize("NFKC", field).lower()
    return bool(re.search(r"(?:(?<![가-힣a-z])|(?<=[0-9][가-힣]))" + _GAP.join(map(re.escape, compact_name(phrase))) + end, text))


def inside_word(field: str, phrase: str) -> bool:
    """의치 stands only in the middle of a word in 모의치료."""
    word = re.escape(compact_name(phrase))
    text = unicodedata.normalize("NFKC", field).lower()
    return len(compact_name(phrase)) == 2 and bool(re.search(f"[가-힣]{word}[가-힣]", text)) and not re.search(
        f"(?<![가-힣]){word}|{word}(?![가-힣])", text)


def product_base(text: str) -> str:
    return _PRODUCT_FORM_END.sub("", text)


def product_form(text):
    found = _PERMIT_FORM_END.search(compact_name(text))
    form = found[0] if found else ""
    return "주" if form in {"주사", "주사액", "주사제"} else form


def permit_base(text):
    return _PERMIT_FORM_END.sub("", text)


def permit_search_term(phrase, aliases):
    name, wanted = product_query(phrase)
    if wanted:
        return permit_base(name)
    return product_query_key(phrase, aliases) if query_shape(phrase, aliases) == "product" else phrase


def dose_key(expression, unitless=False):
    parts = re.split(r"\s*/\s*", expression)
    volume = _VOLUME.fullmatch(parts[-1]) if len(parts) > 1 else None
    if volume:
        parts.pop()
    quantities = [_AMOUNT.fullmatch(part) for part in parts]
    if not all(quantities):
        return ""
    unit = quantities[-1][2]
    if not unit and (volume or any(amount[2] for amount in quantities)):
        return ""
    values = []
    for amount in quantities:
        kind = amount[2] or unit or ""
        kind, factor = _DOSE_UNIT.get(kind, (kind, 1))
        values.append((kind, format(round(float(amount[1]) * factor, 9), ".12g")))
    if unitless:
        return (":" + "/".join(format(float(amount[1]), ".12g") for amount in quantities)
                if not volume and len({kind for kind, _ in values}) == 1 else "")
    if len({kind for kind, _ in values}) == 1:
        key = values[0][0] + ":" + "/".join(value for _, value in values)
    else:
        key = "/".join(kind + ":" + value for kind, value in values)
    if volume:
        ml = float(volume[1] or 1) * (1000 if volume[2] in {"리터", "l"} else 1)
        key += "/ml:" + format(ml, ".12g")
    return key


def product_query(text: str):
    text = unicodedata.normalize("NFKC", text).lower().strip()
    if text and (text[-1].isdigit() or _DOSE_SIGNATURE.search(text)):
        for match in _DOSE.finditer(text):
            prefix = text[:match.start()].rstrip()
            if match.end() == len(text) and not prefix.endswith("/") and re.search(r"[a-z가-힣]", prefix):
                value = dose_key(match[0])
                if value and (not value.startswith(":") or "/" in value):
                    return compact_name(prefix), value
    return compact_name(text), ""


def permit_label(name, unitless=False):
    title, _, package = unicodedata.normalize("NFKC", name).lower().partition("_(")
    label = title.split("(", 1)[0].strip()
    title_dose = bool(_DOSE_SIGNATURE.search(label))
    text = label if title_dose else re.sub(r"/\s*1\s*(?:정|캡슐|포|병|앰플|바이알)\s*\)?$", "", package)
    for match in _DOSE.finditer(text):
        prefix = text[:match.start()].rstrip()
        if not _DOSE_SIGNATURE.search(match[0]) or prefix.endswith("/"):
            continue
        stem = compact_name(prefix if title_dose else label)
        tail = text[match.end():].lstrip()
        if prefix.endswith(",") or tail.startswith((";", "·")):
            return stem, ""
        if "," not in tail:
            return stem, dose_key(match[0], unitless)
        amounts = [part.strip() for part in text[match.start():].split(",")]
        if all(_DOSE.fullmatch(part) and _DOSE_SIGNATURE.search(part) for part in amounts):
            doses = [dose_key(part, unitless) for part in amounts]
            if all(doses):
                return stem, ",".join(dict.fromkeys(doses))
        return stem, ""
    return compact_name(label), ""


def permit_dose(name, unitless=False):
    return permit_label(name, unitless)[1]


def product_dose_matches(name, wanted):
    return bool(wanted and wanted in permit_dose(name, wanted.startswith(":")).split(","))


def incomplete_combination_dose(dose, wanted):
    prefix = wanted + "/"
    return bool(wanted and any(amount.startswith(prefix) and not amount[len(prefix):].startswith("ml:")
                               for amount in dose.split(",")))


def product_name_matches(name, requested):
    product, _ = permit_label(name)
    form = product_form(requested)
    return permit_base(product) == permit_base(requested) and (not form or product_form(product) == form)


def hira_publication_product_query(text):
    text = unicodedata.normalize("NFKC", text).lower().strip()
    match = next((match for match in _HIRA_PUBLICATION_DOSE.finditer(text) if match.end() == len(text)), None)
    if match and re.search(r"[a-z가-힣]", text[:match.start()]):
        unit, factor = _DOSE_UNIT.get(match["unit"], (match["unit"], 1))
        return compact_name(text[:match.start()]), (unit, tuple(round(float(value) * factor, 9)
                                                              for value in match["value"].split("/")))
    if (vector := _HIRA_PUBLICATION_VECTOR.search(text)) and re.search(r"[a-z가-힣]", text[:vector.start()]):
        return compact_name(text[:vector.start()]), ("", tuple(float(value) for value in vector[1].split("/")))
    return compact_name(text), None


def product_alias_key(key, names):
    base = product_base(key)
    return base if key in names and base in names and names[base] == names[key] else key


def hira_publication_product_key(text, names):
    return product_alias_key(hira_publication_product_query(text)[0], names)


def product_query_key(text: str, names: dict) -> str:
    return product_alias_key(product_query(text)[0], names)


def query_shape(phrase: str, names=(), product_codes=(), citations=()) -> str:
    code = code_key(phrase)
    if code and (code in product_codes or code in citations):
        return "code"
    return "product" if product_query(phrase)[0] in names else "general"


def procedure_name(phrase: str, lookup: dict | None):
    names = lookup and lookup.get("procedure_map")
    return names.get(name_key(phrase)) if names else None


# "유방암 항암제" asks for the drugs filed under 유방암. No official list sets the targeted or immune drugs apart.
_CANCER_DRUGS = re.compile(r"(\S+(?:암|종|종양)|\S*백혈병) ?(?:((?:표적|면역) ?(?:치료제|치료|항암제))|"
                           r"항암 ?(?:제|약|주사|치료|요법)|항암|치료제|치료약|치료|약)")


def names_cancer(record: dict, phrase: str) -> bool:
    """폐암 names the chapters 비소세포폐암 and 소세포폐암, and 소세포폐암 only the second."""
    names, asked = criterion_facets(record).get("cancer", "").split("/"), plain_name(compact_name(phrase))
    return len(asked) > 1 and any(re.search(f"(?<!비){re.escape(asked)}$", plain_name(compact_name(name))) for name in names)


def files_opposite(record: dict, phrase: str) -> bool:
    """A regimen for 비소세포폐암 is not similar to "소세포폐암 키트루다", nor the other way round."""
    asked = compact_name(phrase)
    return any(name.startswith("비") and text_in(asked, name[1:]) and name not in asked
               or name and f"비{name}" in asked and not text_in(asked, name)
               for name in map(compact_name, criterion_facets(record).get("cancer", "").split("/")))


def words_apart(lookup: dict, phrase: str) -> str:
    """Read "무릎인공관절" as "무릎 인공관절": the fewest words that criteria or everyday names write, the longest first.
    Matching ignores spaces, so nothing the joined word finds is lost. A word with an unknown part, or a part of one
    syllable, stays as it is."""
    scoring = lookup["scoring"]
    others = {*lookup["generic"], *scoring["classes"]["ignored"], *scoring["classes"]["words"], *everyday_words(),
              *(word for form in scoring["forms"].values() for word in form["query"])}

    def known(word):
        return word in lookup["terms"] or word in lookup["title_terms"] or word in others or any(
            word.endswith(end) and word[:-len(end)] in lookup["terms"] for end in scoring["classes"]["ignored"])

    def parts(word):
        if not re.fullmatch(r"[가-힣]{4,}", word) or known(word):
            return [word]
        best: dict[int, list[str]] = {0: []}
        for end in range(1, len(word) + 1):
            found = [[*best[start], word[start:end]] for start in range(end - 1) if start in best and known(word[start:end])]
            if found:
                best[end] = min(found, key=lambda split: (len(split), [-len(part) for part in split]))
        split = best.get(len(word), [word])
        return split if len(split) < 5 else [word]
    return " ".join(part for word in phrase.split(" ") for part in parts(word))


def criteria_phrase(phrase: str, aliases: dict, lookup: dict | None) -> str:
    key, _ = product_query(phrase)
    if canonical := aliases.get(key):
        return canonical
    if lookup:
        phrase = asked_name(words_apart(lookup, phrase))
    phrase = official_phrase(phrase)
    if cancer := _CANCER_DRUGS.fullmatch(phrase):
        phrase = cancer[1]
    phrase = CANCER_CHAPTERS.get(phrase, phrase)
    key, _ = product_query(phrase)
    if pair := procedure_name(phrase, lookup):
        phrase = words_apart(lookup, normalize_query_text(pair[1]))  # Arthroscopy finds what 관절경검사 finds.
        key, _ = product_query(phrase)
    if lookup and korean_phrase(phrase) and not _opens_apart(phrase) and (key in lookup["terms"] or key in lookup["title_terms"]):
        return key
    return phrase


ASKING = {"급여", "기준", "급여기준", "보험"}


def solid_cancer(phrase: str) -> str:
    """A criterion for 고형종양 covers a cancer of any organ: 유방암 양전자방출단층촬영 is also in the criterion for FDG-PET."""
    words = phrase.split()
    general = ["고형종양" if re.search("[가-힣]암$", word) and word != "혈액암" else word for word in words]
    return " ".join(general) if len(words) > 1 and general != words else ""


_CANCER_NAME = re.compile("(?:암|종양|백혈병|림프종|골수종|흑색종|육종|세포종|중피종|기스트)$")


def beside_cancer(phrase: str) -> list[str]:
    """The words of "폐암 키트루다" that may each name a drug: notices file a regimen under the cancer by its ingredient."""
    words = [word for word in official_phrase(phrase).split() if word not in ASKING]
    others = [word for word in words if not _CANCER_NAME.search(word)]
    return [word for word in others if len(word) > 1][:3] if len(others) < len(words) else []


def with_ingredients(phrase: str, drugs: dict) -> str:
    """폐암 키트루다 is searched as 폐암 pembrolizumab."""
    return " ".join(drugs.get(word, word) for word in official_phrase(phrase).split() if word not in ASKING)


def cancer_part(phrase: str) -> list[str]:
    """The cancer and the group of drugs in "폐암 표적치료제", which is answered with every drug for the cancer."""
    match = _CANCER_DRUGS.fullmatch(official_phrase(phrase))
    return [match[1], match[2]] if match and match[2] else []


def typed_name(phrase: str, aliases: dict, lookup: dict | None = None) -> str:
    """와파린 is searched as warfarin and Cystostomy as 방광루설치술, but a criterion that writes 와파린 or Cystostomy
    holds what was typed. So does one that writes 무릎, which is searched as 슬관절. An abbreviation is read as its
    Korean term, and some criteria print only the abbreviation."""
    key, _ = product_query(phrase)
    if aliases.get(key):
        return key if len(key) > 1 and aliases[key] != key else ""
    if procedure_name(phrase, lookup):
        return name_key(phrase)
    return phrase if any(word.isascii() or word.replace(" ", "") in ALSO_WRITTEN for word, _ in everyday_names(phrase)) else ""


def writes_name(record: dict, typed: str) -> bool:
    # 틀니 is also in 완전틀니, but the drug 로사 is not in 칼로사.
    if any(word in typed.replace(" ", "") for word in ALSO_WRITTEN):
        return any(phrase_in(name, typed) for name in (record["title"], record.get("aliases") or "")) or prose_in(normalize_search_text(record["body"]), typed)
    # RA is not in "radiation".
    end = "(?![0-9a-z])" if re.search("[0-9a-z]$", typed) else ""
    return bool(typed) and any(starts_word(field, typed, end) for field in (record["title"], record["body"], record.get("aliases") or ""))


def brand_query(index, phrase):
    if not index:
        return None
    key = product_query_key(phrase, index["aliases"])
    codes = set(index["names"].get(key, ()))
    rows = [row for row in index["rows"] if row[0] in codes]
    if not rows:
        return None
    current = [row for row in rows if row[4] != "삭제"] or rows
    classes = {row[11] for row in current if len(row) > 11 and row[11]}
    if re.search(r"[가-힣]", key):
        return product_base(key), classes
    # Criteria name the Korean product, so an English name goes by the shortest one it stands for.
    names = {product_base(product_query(re.split(r"[_(]", row[1])[0])[0]) for row in current} - {""}
    return min(names, key=lambda name: (len(name), name), default=key), classes


def title_names_brand(title, brand):
    return any(product_base(product_query(name)[0]) == brand
               for clause in PUMMYEONG.findall(title)
               for name in re.split(r"[,，;]|\s+(?:및|등)\b", clause)
               if name.strip())


def criterion_matches_brand(record, brand):
    name, classes = brand
    class_no = "421" if record.get("series") == "hira_onc" else record.get("class_no")
    return class_no in classes or title_names_brand(record["title"], name)


def products_first(shape: str, exact_criterion: bool) -> bool:
    return shape == "product" or (shape == "code" and not exact_criterion)


def search_phrase(terms: list[str]) -> str:
    phrase = normalize_query_text(" ".join(terms))
    return phrase if any(unicodedata.category(char)[0] in "LN" for char in phrase) else ""
