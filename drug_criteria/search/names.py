from __future__ import annotations

import collections
import re

from drug_criteria.contracts.criteria_constants import CLASS_HEADER, term_groups_from_titles
from drug_criteria.contracts.permit_names import HANGUL, STRIPPED_SUFFIXES, base_ingredient, brand_name
from drug_criteria.contracts.product_names import ingredient_parts
from drug_criteria.search import mfds_match


SECOND_INGREDIENT_SHARE = 0.25
FORM_MARKERS = {
    "주사제": re.compile(r"주"),
    "경구제": re.compile(r"정|캡슐|시럽|과립|현탁|내용액|산$|환$"),
    "흡입제": re.compile(r"흡입|레스피맷|엘립타|디스커스|에어로|헬러"),
    "점안제": re.compile(r"점안"),
    "외용제": re.compile(r"점안|크림|연고|겔|로션|외용|패취|패치|스프레이|액$"),
}


PRODUCT_SUFFIXES = ("무수유당혼합물", "비스L-프롤린", "2L-프롤린", "L-프롤린", "포르메이트", "시트르산", "고체분산체",
                    "이토실산염", "토실산염", "브롬화수소산염", "아스파르트산염", "니코틴산염", "살리실산염", "히벤즈산염",
                    "마그네슘염", "나트륨염", "칼륨염", "칼슘염", "사수화물", "오수화물", "육수화물", "칠수화물", "팔수화물", "구수화물", "십수화물")
PRODUCT_STRIPPED = tuple(sorted({*STRIPPED_SUFFIXES, *PRODUCT_SUFFIXES}, key=lambda suffix: (-len(suffix), suffix)))


def korean_ingredient(labels: collections.Counter, english: str = "") -> str:
    """The base name covering most matched products (a shorter base covers its salt variants)."""
    bases: collections.Counter = collections.Counter()
    for label, count in labels.items():
        if label and " + " not in label:
            bases[base_ingredient(label, english)] += count
    if not bases:
        return next((label for label, _ in labels.most_common() if label), "")
    support = {base: sum(count for other, count in bases.items() if other.startswith(base)) for base in bases}
    ranked = sorted(support, key=lambda base: (-support[base], len(base)))
    named = [ranked[0]]
    total = sum(bases.values())
    for base in ranked[1:]:
        if support[base] >= total * SECOND_INGREDIENT_SHARE and not any(base.startswith(n) for n in named):
            named.append(base)
    return " · ".join(named)


def title_form(title: str) -> str:
    return next((form for form in FORM_MARKERS if form in title_head(title)), "")


def criteria_names(groups: list[list[dict]], products: list[dict], *, witnesses=None) -> dict[str, dict]:
    """Korean ingredient and product names per criterion, from the MFDS items its title matches.

    Uses the same title-to-item matching as MFDS collection (fetch_mfds, mfds_match).
    """
    if not products:
        return {}
    index = mfds_match.build_index([
        {"ITEM_SEQ": item["item_seq"], "ITEM_NAME": item["item_name"], "MAIN_INGR_ENG": item["main_item_ingr_eng"]}
        for item in products
    ])
    by_seq = {item["item_seq"]: item for item in products}
    names: dict[str, dict] = {}
    for items in groups:
        newest = items[0]
        matching_title = newest.get("matching_title", newest["title"])
        terms = term_groups_from_titles([matching_title])
        if not terms or matching_title.count("(품명") > 1:
            continue
        matched = [by_seq[seq] for seq in sorted(mfds_match.match_terms(index, terms).matched) if seq in by_seq]
        form = title_form(matching_title)
        if form:
            matched = [item for item in matched if FORM_MARKERS[form].search(brand_name(item["item_name"]) or item["item_name"])] or matched
        if not matched:
            continue
        labels = collections.Counter(" + ".join(ingredient_parts(item["main_item_ingr"])) for item in matched)
        single = [item for item in matched if len(ingredient_parts(item["main_item_ingr"])) == 1] or matched
        statuses: dict[str, str] = {}
        for item in sorted(single, key=lambda item: (item["permit_date"] or "99999999", item["item_name"])):
            brand = brand_name(item["item_name"])
            if not brand:
                continue
            label = withdrawal_label(item)
            if brand not in statuses or not label:
                statuses[brand] = label
        ordered = list(statuses.items())
        brands = ordered[:1] + [(brand, state) for brand, state in ordered[1:] if not state]
        names[newest["identity"]] = {
            "ingredient": korean_ingredient(labels, title_head(matching_title)),
            "brands": brands,
        }
        if witnesses is not None:
            witnesses[newest["identity"]] = tuple(item["item_seq"] for item in matched)
    return names


def iso_date(value: str) -> str:
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if len(value) >= 8 else ""


def title_head(title: str) -> str:
    """The title without the class header and the '(품명 …)' example list."""
    return CLASS_HEADER.sub("", title.split("(품명", 1)[0]).strip()


def withdrawal_label(record: dict) -> str:
    """'허가 취하 2024-04-25' for products whose permit ended; empty while it is valid.

    The MFDS status is kept as written; '허가' says it is the permit that ended, so '유효기간만료' is not read
    as the drug's shelf life.
    """
    status = record.get("status") or ""
    if status in ("", "정상"):
        return ""
    subject = "업체" if status == "폐업" else "허가"
    return f"{subject} {status} {iso_date(str(record.get('cancel_date') or ''))}".strip()
