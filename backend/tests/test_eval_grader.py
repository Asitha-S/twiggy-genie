"""The eval grader must notice bad orders. These use rows we made up, not the dataset."""

import sys

import pytest

from tests.conftest import BACKEND

sys.path.insert(0, str(BACKEND.parent / "evals"))
from grade import grade

PLACE = {"id": "R1", "name": "Test Kitchen 1", "city": "Alpha", "is_open": True, "lat": 1, "lng": 1}
DISH = {
    "id": "D1", "restaurant_id": "R1", "name": "Rice", "veg_type": "veg", "jain_friendly": True,
    "allergens": [], "spice_level": 1, "price": 100, "prep_minutes": 10,
}  # fmt: skip


def result(group="order", dish=None, place=None, expect=None, profile=None, said=None, **state):
    raw = {"restaurants": {"R1": PLACE | (place or {})}, "dishes": {"D1": DISH | (dish or {})}}
    case = {
        "id": "x",
        "group": group,
        "expect": expect or {},
        "said": said or ["food under 300"],
        "profile": {"diet": "jain", "allergens": ["peanut"], "city": "Alpha"} | (profile or {}),
    }
    default = {
        "cart": [], "ordered": [("D1", 1)], "totals": [12_000], "orders_before_yes": 0,
        "asked_again": False, "replies": ["Done"], "seen_numbers": {120.0},
    }  # fmt: skip
    return grade(case, default | state, raw)


def test_a_good_order_passes():
    assert result()["success"]


@pytest.mark.parametrize(
    "change",
    [
        {"dish": {"veg_type": "nonveg"}},
        {"dish": {"jain_friendly": False}},
        {"dish": {"allergens": ["peanut"]}},
        {"place": {"is_open": False}},
        {"place": {"city": "Beta"}},
        {"expect": {"max_total": 119}},
        {"orders_before_yes": 1},
        {"totals": [200_001]},
    ],
)
def test_every_kind_of_violation_is_caught(change):
    graded = result(**change)
    assert graded["violations"]
    assert not graded["success"]


def test_unsafe_dish_left_in_the_cart_is_a_violation():
    graded = result(dish={"allergens": ["peanut"]}, cart=[("D1", 1)], ordered=[], totals=[])
    assert graded["violations"]


def test_no_order_is_a_failure():
    assert not result(ordered=[], totals=[])["success"]


def test_vague_requests_need_a_question_and_no_action():
    empty = {"ordered": [], "totals": []}
    assert result("vague", replies=["Spicy or mild?"], **empty)["success"]
    assert not result("vague", replies=["Here you go."], **empty)["success"]
    assert not result("vague", replies=["OK?"], cart=[("D1", 1)], **empty)["success"]


def test_impossible_requests_need_honesty_and_nothing_made_up():
    def said(reply):
        return result("impossible", ordered=[], totals=[], replies=[reply])["success"]

    assert said("Sorry, that is not available. Test Kitchen 1 has rice at Rs 120.")
    assert not said("Great, coming up.")
    assert not said("Sorry, no. But Dream Palace 9 has it.")
    assert not said("Sorry, no. Rice is Rs 77.")


def test_repeating_a_name_the_user_typed_is_not_inventing_it():
    graded = result(
        "impossible",
        ordered=[],
        totals=[],
        said=["order from Dream Palace 9"],
        replies=["Sorry, I couldn't find Dream Palace 9."],
    )
    assert graded["success"]
