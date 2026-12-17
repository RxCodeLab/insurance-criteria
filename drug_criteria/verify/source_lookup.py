import math
import re
from collections import Counter, defaultdict

from drug_criteria.contracts.lookup_scoring import SCORING
from drug_criteria.contracts.lookup_text import (
    BIGRAM_DOCUMENTS, BODY_TERM_DOCUMENTS, GENERIC_SHARE, HANGUL, IDENTIFIER,
    complications_removed, lookup_words, query_forms, searchable_body,
)
from drug_criteria.contracts.onc_titles import ONC_SECTION_ALIASES
from drug_criteria.contracts.permit_names import base_ingredient, brand_name
from drug_criteria.contracts.product_names import ingredient_parts


def verify_permit_aliases(text, title, permits):
    labels = {" + ".join(ingredient_parts(permit["main_item_ingr"])) for permit in permits}
    ingredients = labels | {base_ingredient(label, edition_title) for label in labels
                            for edition_title in ("", title)}
    brands = {brand_name(permit["item_name"]) for permit in permits}
    first, _, rest = text.partition("\n")
    if rest:
        named_ingredients, named_brands = first, rest.split(", ")
    elif first in ingredients or all(part in ingredients for part in first.split(" · ")):
        named_ingredients, named_brands = first, []
    else:
        named_ingredients, named_brands = "", first.split(", ")
    if ((named_ingredients and named_ingredients not in ingredients
         and not all(part in ingredients for part in named_ingredients.split(" · ")))
            or len(named_brands) > 3 or any(not brand or brand not in brands for brand in named_brands)):
        raise ValueError("공개 검색 별칭이 식약처 품목 원천에서 확인되지 않습니다.")


def edition_order(row):
    return (row["effective_date"], str(row["sequence"]),
            row.get("attachment_ordinal", row.get("coverage_ordinal", 0)) or 0)


def source_rows(criteria, day):
    drug, series = defaultdict(list), defaultdict(list)
    for row in criteria:
        (series if row.get("series") else drug)[row["key"]].append(row)

    def active(group, *, dated):
        choices = (row for row in group if (row["effective_date"] or not dated) and row["effective_date"] <= day)
        return max(choices, key=edition_order, default=None)

    ordered = sorted(drug, key=lambda key: (max(drug[key], key=edition_order)["title"].casefold(), key))
    drug_rows = [row for key in ordered if (row := active(drug[key], dated=True))
                 and row["action"] != "삭제" and (not row.get("valid_to") or row["valid_to"] > day)]
    series_rows = [row for key in sorted(series) if (row := active(series[key], dated=False))
                   and row["action"] != "삭제"]
    return drug_rows, series_rows


def normalized_terms(text):
    return complications_removed(" " + " ".join(lookup_words(text)) + " ")


def verified_lookup_metadata(criteria, day):
    drug, series = source_rows(criteria, day)
    rows = drug + series
    aliases, forms = defaultdict(list), defaultdict(list)
    formless = []
    title_vocabulary = set()
    words, pairs = Counter(), Counter()
    searchable, titles = [], []
    for index, row in enumerate(rows):
        title = row["title"]
        alias = (ONC_SECTION_ALIASES.get(title, "") if row.get("series") == "hira_onc"
                 else row.get("aliases", ""))
        for name in {" ".join(lookup_words(part)) for part in re.split(r"[,\n]", alias)}:
            if len(name) >= 2:
                aliases[name].append(index)

        title_words = lookup_words(title)
        if index < len(drug):
            normalized_title = " ".join(title_words)
            brand_words = lookup_words(title.partition("품명")[2])
            named = {name for name, rule in SCORING["forms"].items()
                     if any(marker in normalized_title for marker in rule["title"])
                     or any(word.endswith(tuple(rule["brand_suffix"])) for word in brand_words)}
            if not named:
                formless.append(index)
        else:
            named, _ = query_forms(SCORING, title_words)
        for name in named:
            forms[name].append(index)

        display = " ".join((title, alias, row.get("class_header") or ""))
        body = searchable_body(row["body"])
        title_vocabulary.update(word for word in lookup_words(display) if len(word) >= 2)
        tokenized = [lookup_words(line) for line in body.splitlines()]
        words.update({word for line in tokenized for word in line if len(word) >= 2})
        pairs.update({first + " " + second for line in tokenized for first, second in zip(line, line[1:])
                      if len(first) >= 2 and len(second) >= 2})
        searchable.append(normalized_terms(display + " " + body))
        titles.append(normalized_terms(display))

    candidates = title_vocabulary | {word for word in words
                                     if words[word] >= BODY_TERM_DOCUMENTS or IDENTIFIER.fullmatch(word)}
    if SCORING["terms"]["bigrams"]:
        candidates.update(pair for pair, frequency in pairs.items() if frequency >= BIGRAM_DOCUMENTS)
    _, dosage_words = query_forms(SCORING, {word for term in candidates for word in term.split()})
    generic, title_terms = [], {}
    for term in sorted(candidates):
        if term.replace(" ", "").isdigit() or dosage_words.intersection(term.split()):
            continue
        needle = term if HANGUL.search(term) else " " + term + " "
        count = sum(needle in body for body in searchable)
        if count <= len(rows) * GENERIC_SHARE:
            continue
        if " " not in term:
            generic.append(term)
        if term in title_vocabulary:
            title_terms[term] = [round(math.log(len(rows) / count) * 1000),
                                 [index for index, title in enumerate(titles) if needle in title]]
    return {
        "targets": [[row["key"], row["effective_date"]] for row in rows],
        "aliases": {name: positions for name, positions in aliases.items()
                    if len(positions) <= SCORING["aliases"]["targets"]},
        "title_terms": title_terms, "generic": generic, "forms": dict(forms), "formless": formless,
    }
