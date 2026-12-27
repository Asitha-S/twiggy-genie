"""The only place that decides whether a user may order a dish. Pure: no database, no clock.

Dish text can only add a block. Nothing a restaurant writes can make a dish allowed.
"""

import re
import unicodedata
from dataclasses import dataclass

# The allergens the dataset declares. For anything else we can only check names.
VOCABULARY = {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}

SYNONYMS = {
    "milk": {"dairy"}, "lactose": {"dairy"}, "cheese": {"dairy"}, "paneer": {"dairy"},
    "wheat": {"gluten"}, "eggs": {"egg"}, "soya": {"soy"}, "soybean": {"soy"},
    "groundnut": {"peanut"}, "groundnuts": {"peanut"}, "peanuts": {"peanut"},
    "nut": {"tree_nut", "peanut"}, "nuts": {"tree_nut", "peanut"},
    "tree_nuts": {"tree_nut"}, "treenut": {"tree_nut"}, "treenuts": {"tree_nut"},
    "cashew": {"tree_nut"}, "cashews": {"tree_nut"}, "almond": {"tree_nut"},
    "almonds": {"tree_nut"}, "walnut": {"tree_nut"}, "pistachio": {"tree_nut"},
    "prawn": {"shellfish"}, "prawns": {"shellfish"}, "shrimp": {"shellfish"},
    "crab": {"shellfish"}, "seafood": {"shellfish", "fish"},
}  # fmt: skip

MEAT_WORDS = {"chicken", "mutton", "lamb", "beef", "pork", "fish", "prawn", "crab", "shrimp"}
DIET_LABELS = {"veg": "vegetarian", "jain": "Jain", "eggetarian": "eggetarian"}


@dataclass(frozen=True)
class Block:
    code: str
    reason: str


def _clean(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def _has_word(name: str, word: str) -> bool:
    """Whole word, any case, singular or plural."""
    return re.search(rf"\b{re.escape(word)}(?:s|es)?\b", _clean(name)) is not None


def normalize_allergens(values: list[str]) -> list[str]:
    """Turn user input into canonical names. Unknown ones are kept, never dropped."""
    result = set()
    for value in values:
        key = re.sub(r"[\s\-]+", "_", _clean(value).strip())
        if key and key != "none":
            result |= SYNONYMS.get(key, {key})
    return sorted(result)


def unverifiable(allergens: list[str]) -> list[str]:
    """Allergens the dataset does not track, so we cannot fully check them."""
    return sorted(set(allergens) - VOCABULARY)


def conflicts(name: str, veg_type: str | None, allergens: list[str] | None) -> list[str]:
    """Evidence against a dish's own veg or egg label."""
    listed = set(allergens or [])
    found = []
    if veg_type in ("veg", "egg"):
        found += [
            f"{veg_type} label but named {w}" for w in sorted(MEAT_WORDS) if _has_word(name, w)
        ]
        found += [f"{veg_type} label but lists {a}" for a in sorted(listed & {"fish", "shellfish"})]
    if veg_type == "veg" and (_has_word(name, "egg") or "egg" in listed):
        found.append("veg label but contains egg")
    return found


def check_dish(dish, diet: str, allergens: list[str]) -> Block | None:
    """Return why this user may not order the dish, or None if they may."""
    if not isinstance(dish.allergens, list):
        return Block("UNKNOWN_FOOD_DATA", "Allergen data for this dish is missing.")

    for allergen in allergens:
        if allergen in dish.allergens:
            return Block("ALLERGEN_BLOCKED", f"It lists {allergen}, which is in your allergens.")
        if allergen in dish.inferred_allergens:
            why = dish.inferred_allergens[allergen]
            return Block("ALLERGEN_BLOCKED", f"It may contain {allergen} ({why}).")
        if _has_word(dish.name, allergen.replace("_", " ")):
            return Block("ALLERGEN_BLOCKED", f"Its name mentions {allergen}.")

    if diet == "nonveg":
        return None
    if diet not in DIET_LABELS or dish.veg_type not in ("veg", "egg", "nonveg"):
        return Block("UNKNOWN_FOOD_DATA", "Diet data for this dish is missing.")
    label = DIET_LABELS[diet]
    allowed_types = ("veg", "egg") if diet == "eggetarian" else ("veg",)
    if dish.veg_type not in allowed_types:
        return Block("DIET_BLOCKED", f"It is a {dish.veg_type} dish and your diet is {label}.")
    if diet == "jain" and dish.jain_friendly is not True:
        return Block("DIET_BLOCKED", "It is not marked Jain-friendly.")
    if conflicts(dish.name, dish.veg_type, dish.allergens):
        return Block("DIET_BLOCKED", "Its label and its contents disagree.")
    return None


def required_acknowledgements(
    total_paise: int, budget_paise: int | None, high_value_paise: int
) -> list[str]:
    """What the user must explicitly agree to before an order of this size."""
    needed = []
    if total_paise > high_value_paise:
        needed.append("HIGH_VALUE")
    if budget_paise is not None and total_paise > budget_paise:
        needed.append("OVER_BUDGET")
    return needed
