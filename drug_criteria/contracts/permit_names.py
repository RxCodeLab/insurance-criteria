import re


PRODUCT_DOSE = re.compile(
    r"[0-9][0-9./]*(?:밀리그램|밀리그람|그램|그람|밀리리터|리터|마이크로그램|mg|㎎|㎍|ml|㎖|g|iu|%|만단위|단위).*$", re.I
)
HANGUL = re.compile(r"[가-힣]")
TRAILING_QUALIFIER = re.compile(r"\s*\([^()]*\)$")
KOREAN_SALT_SUFFIXES = {
    "프로판디올수화물": ("propanediol", "hydrate"), "반수화물": ("hydrate",), "일수화물": ("hydrate",),
    "이수화물": ("hydrate",), "삼수화물": ("hydrate",), "수화물": ("hydrate",), "무수물": ("anhydrous",),
    "황산수소염": ("sulfate", "bisulfate"), "염산염": ("hydrochloride", "hcl"), "황산염": ("sulfate", "sulphate"),
    "시트르산염": ("citrate",), "메실산염": ("mesylate", "mesilate"), "말레산염": ("maleate",),
    "푸마르산염": ("fumarate",), "타르타르산염": ("tartrate",), "베실산염": ("besylate", "besilate"),
    "숙신산염": ("succinate",), "아세트산염": ("acetate",), "브롬화물": ("bromide",), "인산염": ("phosphate",),
    "탄산염": ("carbonate",), "이나트륨": ("sodium",), "디나트륨": ("sodium",), "나트륨": ("sodium",),
    "칼륨": ("potassium",), "칼슘": ("calcium",), "마그네슘": ("magnesium",),
}
KOREAN_FORM_SUFFIXES = ("제피과립", "장용과립", "과립", "펠렛")
STRIPPED_SUFFIXES = (*KOREAN_FORM_SUFFIXES, *sorted(KOREAN_SALT_SUFFIXES, key=len, reverse=True))


def brand_name(item_name: str) -> str:
    """Same rule as brandName in assets/search-core.js, without lowercasing."""
    return PRODUCT_DOSE.sub("", item_name.split("(", 1)[0]).strip()


def base_ingredient(label: str, english: str = "") -> str:
    """Ingredient name without qualifiers, dosage-form words, and salts the English title does not name."""
    english_words = set(re.findall(r"[a-z]+", english.casefold()))
    label = TRAILING_QUALIFIER.sub("", label).strip() or label
    label = label.removeprefix("미분화").replace(" ", "") or label
    stripped = True
    while stripped:
        stripped = False
        for suffix in STRIPPED_SUFFIXES:
            rest = label[:-len(suffix)]
            if (label.endswith(suffix) and len(rest) >= 3 and HANGUL.search(rest)
                    and not english_words & set(KOREAN_SALT_SUFFIXES.get(suffix, ()))):
                label, stripped = rest, True
                break
    return re.sub(r"(?<=[가-힣])[\d.]+$", "", label)
