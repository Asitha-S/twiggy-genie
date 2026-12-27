"""The reviewed list of dish name words that suggest an allergen.

This is the only copy of the list. After changing it, run the seed script again.
A match can only add a block. It never shows that a dish is safe.
"""

import re

# allergen -> {keyword: reason}. Keywords are singular and lower case.
KEYWORDS = {
    "fish": {"fish": "fish, named in the dish"},
    "shellfish": {
        "prawn": "prawn, is shellfish",
        "crab": "crab, is shellfish",
    },
    "egg": {"egg": "egg, named in the dish"},
    "dairy": {
        "paneer": "paneer, made from milk",
        "butter": "butter, made from milk",
        "custard": "custard, usually made with milk",
        "rasmalai": "rasmalai, made from milk",
    },
    "peanut": {"peanut": "peanut, named in the dish"},
    "gluten": {
        "paratha": "paratha, usually wheat bread",
        "bhature": "bhature, wheat bread",
        "pav": "pav, wheat bread",
        "noodle": "noodle, usually made from wheat",
        "roll": "roll, usually wrapped in wheat bread",
        "rava": "rava, made from wheat",
        "brownie": "brownie, usually made with wheat flour",
        "puri": "puri, usually made from wheat",
        "thali": "thali, may include bread",
    },
}
SOY_REASON = "soy, may contain wheat"

# Peanut butter is not dairy.
NOT_AFTER = {"butter": r"(?<!peanut[ -])"}


def _matches(keyword: str, name: str) -> bool:
    """Match the whole word, in any case, singular or plural."""
    pattern = rf"{NOT_AFTER.get(keyword, '')}\b{keyword}(?:s|es)?\b"
    return re.search(pattern, name, re.IGNORECASE) is not None


def infer_allergens(name: str, declared: list[str] | None) -> dict[str, str]:
    """Return {allergen: reason} for likely allergens that the dish does not declare."""
    declared = declared or []
    inferred = {}
    for allergen, keywords in KEYWORDS.items():
        reasons = [why for word, why in keywords.items() if _matches(word, name)]
        if reasons and allergen not in declared:
            inferred[allergen] = "; ".join(reasons)
    if "soy" in declared and "gluten" not in declared:
        reasons = [inferred["gluten"]] if "gluten" in inferred else []
        inferred["gluten"] = "; ".join([*reasons, SOY_REASON])
    return inferred
