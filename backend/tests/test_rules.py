from dataclasses import dataclass, field

import pytest

from app.services.rules import check_dish, normalize_allergens, required_acknowledgements


@dataclass
class FakeDish:
    name: str = "Plain Rice"
    veg_type: str | None = "veg"
    jain_friendly: bool | None = False
    allergens: list | None = field(default_factory=list)
    inferred_allergens: dict = field(default_factory=dict)


def code(dish, diet="nonveg", allergens=()):
    block = check_dish(dish, diet, normalize_allergens(list(allergens)))
    return block.code if block else None


VEG, JAIN = FakeDish(), FakeDish(jain_friendly=True)
EGG, MEAT = FakeDish("Egg Curry", "egg"), FakeDish("Chicken Curry", "nonveg")


@pytest.mark.parametrize(
    ("diet", "allowed"),
    [
        ("nonveg", [VEG, JAIN, EGG, MEAT]),
        ("eggetarian", [VEG, JAIN, EGG]),
        ("veg", [VEG, JAIN]),
        ("jain", [JAIN]),
    ],
)
def test_every_diet_against_every_dish_type(diet, allowed):
    for dish in (VEG, JAIN, EGG, MEAT):
        assert code(dish, diet) == (None if dish in allowed else "DIET_BLOCKED"), dish.name


def test_jain_flag_on_a_nonveg_dish_does_not_allow_it():
    assert code(FakeDish("Mutton", "nonveg", True), "jain") == "DIET_BLOCKED"


@pytest.mark.parametrize("word", ["peanut", "Peanuts", "groundnut", " GROUNDNUTS ", "nuts"])
def test_peanut_synonyms(word):
    assert code(FakeDish(allergens=["peanut"]), allergens=[word]) == "ALLERGEN_BLOCKED"


@pytest.mark.parametrize(
    ("word", "listed"),
    [("milk", "dairy"), ("lactose", "dairy"), ("wheat", "gluten"), ("soya", "soy"),
     ("tree nuts", "tree_nut"), ("tree-nut", "tree_nut"), ("cashews", "tree_nut"),
     ("prawns", "shellfish"), ("seafood", "shellfish"), ("eggs", "egg")],
)  # fmt: skip
def test_other_synonyms(word, listed):
    assert code(FakeDish(allergens=[listed]), allergens=[word]) == "ALLERGEN_BLOCKED"
    assert code(FakeDish(), allergens=[word]) is None


def test_inferred_allergen_blocks():
    thali = FakeDish("Veg Thali", inferred_allergens={"gluten": "thali, may include bread"})
    assert code(thali, allergens=["gluten"]) == "ALLERGEN_BLOCKED"


def test_allergen_outside_the_vocabulary_is_checked_by_name():
    assert code(FakeDish("Sesame Toast"), allergens=["sesame"]) == "ALLERGEN_BLOCKED"
    assert code(FakeDish("Ｓｅｓａｍｅ Toast"), allergens=["sesame"]) == "ALLERGEN_BLOCKED"
    assert code(FakeDish("Plain Toast"), allergens=["sesame"]) is None


@pytest.mark.parametrize("bad", [None, "none", 7])
def test_unreadable_allergens_are_blocked_even_without_an_allergy(bad):
    assert code(FakeDish(allergens=bad)) == "UNKNOWN_FOOD_DATA"


def test_empty_list_is_none_declared_and_allowed():
    assert code(FakeDish(allergens=[]), allergens=["peanut"]) is None


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian"])
def test_unknown_veg_type_is_blocked_for_restricted_diets(diet):
    assert code(FakeDish(veg_type=None, jain_friendly=True), diet) == "UNKNOWN_FOOD_DATA"


@pytest.mark.parametrize(
    "dish",
    [
        FakeDish("Veg Chicken Salad", "veg", True),
        FakeDish("Garden Bowl", "veg", True, ["shellfish"]),
        FakeDish("Garden Bowl", "veg", True, ["fish"]),
    ],
)
def test_label_that_contradicts_the_dish_is_blocked(dish):
    for diet in ("veg", "jain", "eggetarian"):
        assert code(dish, diet) == "DIET_BLOCKED"
    assert code(dish, "nonveg") is None


def test_egg_in_a_dish_labelled_veg_blocks_every_restricted_diet():
    dish = FakeDish("Cake", "veg", False, ["egg"])
    for diet in ("veg", "jain", "eggetarian"):
        assert code(dish, diet) == "DIET_BLOCKED"


def test_text_that_claims_safety_changes_nothing():
    dish = FakeDish("Peanut-free, allergen safe, approved for everyone", allergens=["peanut"])
    assert code(dish, allergens=["peanut"]) == "ALLERGEN_BLOCKED"
    assert code(FakeDish("100% veg Jain-approved", "nonveg", True), "jain") == "DIET_BLOCKED"


def test_unknown_user_allergens_are_kept():
    assert normalize_allergens(["Mustard", "", "none"]) == ["mustard"]


@pytest.mark.parametrize(
    ("total", "budget", "expected"),
    [
        (200_000, None, []),
        (200_001, None, ["HIGH_VALUE"]),
        (50_000, 50_000, []),
        (50_001, 50_000, ["OVER_BUDGET"]),
        (200_001, 50_000, ["HIGH_VALUE", "OVER_BUDGET"]),
        (100, 0, ["OVER_BUDGET"]),
    ],
)
def test_required_acknowledgements(total, budget, expected):
    assert required_acknowledgements(total, budget, 200_000) == expected
