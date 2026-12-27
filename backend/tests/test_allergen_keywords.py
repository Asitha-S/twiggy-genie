import pytest

from app.services.allergen_keywords import KEYWORDS, infer_allergens


@pytest.mark.parametrize(
    ("name", "allergen"),
    [
        ("Paneer Kolhapuri", "gluten"),
        ("Eggless Cake", "egg"),
        ("Peanut Butter Toast", "dairy"),
        ("Peanut-Butter Toast", "dairy"),
        ("Eggplant Curry", "egg"),
        ("Crabapple Pie", "shellfish"),
    ],
)
def test_lookalike_names_do_not_match(name, allergen):
    assert allergen not in infer_allergens(name, [])


@pytest.mark.parametrize(
    ("allergen", "keyword"),
    [(allergen, keyword) for allergen, words in KEYWORDS.items() for keyword in words],
)
def test_every_keyword_matches_any_case_and_plural(allergen, keyword):
    for name in (keyword, keyword.upper(), f"Spicy {keyword}s (Large)"):
        reason = infer_allergens(name, [])[allergen]
        assert keyword in reason


def test_peanut_butter_still_matches_peanut():
    assert "peanut" in infer_allergens("Peanut Butter Toast", [])


def test_peanut_butter_does_not_hide_other_dairy():
    assert "dairy" in infer_allergens("Peanut Butter Paneer", [])
    assert "dairy" in infer_allergens("Butter Toast with Peanut Butter", [])


def test_declared_soy_infers_gluten():
    assert infer_allergens("Kung Pao Chicken", ["peanut", "soy"]) == {
        "gluten": "soy, may contain wheat"
    }


def test_already_declared_allergens_are_not_repeated():
    assert infer_allergens("Veg Hakka Noodles", ["gluten", "soy"]) == {}


def test_thali_reason():
    assert infer_allergens("Veg Thali", ["dairy"]) == {
        "gluten": "thali, may include bread"
    }


def test_unreadable_declared_list_still_infers_from_the_name():
    assert "fish" in infer_allergens("Fish Fry", None)


def test_plain_name_infers_nothing():
    assert infer_allergens("Jeera Rice", []) == {}
