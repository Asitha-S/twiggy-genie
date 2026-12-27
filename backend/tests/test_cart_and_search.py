import threading

import pytest

from app.db import transaction
from app.errors import AppError
from app.models import Restaurant
from app.services import cart, search
from app.services.eta import distance_km


def add(user_id, dish_id, *args, **kwargs):
    with transaction() as db:
        return cart.add_to_cart(db, user_id, dish_id, *args, **kwargs)


def error_code(call, *args, **kwargs):
    with pytest.raises(AppError) as caught:
        call(*args, **kwargs)
    return caught.value.code


def find(user_id, **filters):
    with transaction() as db:
        result = search.search_restaurants(db, user_id, limit=20, **filters)
    return {d["dish_id"] for r in result["restaurants"] for d in r["dishes"]}, result


def test_search_applies_the_profile(make_user):
    dishes, result = find(make_user("veg", ["peanut"]), query="curry")
    assert dishes == set()
    assert result["hidden_by_your_profile"] == {"DIET_BLOCKED": 1, "UNKNOWN_FOOD_DATA": 1}
    assert "BHEL" not in find(make_user("veg", ["groundnut"]), query="bhel")[0]
    assert "BHEL" in find(make_user("veg"), query="bhel")[0]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"query": "biryanis"}, {"PANEER"}),
        ({"cuisine": "dessert"}, {"SWEET"}),
        ({"query": "desserts"}, {"SWEET"}),
        ({"max_price": 90}, {"BHEL", "SWEET"}),
        ({"max_price": 89}, {"SWEET"}),
        ({"min_spice": 4}, {"BHEL", "CHICKEN"}),
        ({"max_spice": 0}, {"LIAR", "SWEET"}),
        ({"min_spice": 4, "veg_only": True}, {"BHEL"}),
        ({"min_rating": 4.4, "query": "curry"}, {"CHICKEN"}),
        ({"min_rating": 4.6}, set()),
        ({"query": "nothing like this"}, set()),
    ],
)
def test_filters(make_user, filters, expected):
    assert find(make_user(), **filters)[0] == expected


def test_search_stays_in_the_city_and_hides_closed_restaurants(make_user):
    _, result = find(make_user())
    assert [r["restaurant_id"] for r in result["restaurants"]] == ["T1", "T2"]
    _, named = find(make_user(), query="Closed Cafe")
    assert [r["is_open"] for r in named["restaurants"]] == [False]


def test_no_match_offers_real_dishes_this_user_may_order(make_user):
    def names(user, **filters):
        _, result = find(user, **filters)
        assert result["restaurants"] == []
        return [d["name"] for d in result["alternatives"]]

    # Closest first. Blocked, closed and far away dishes are never offered.
    user = make_user("nonveg", ["egg"])
    offered = names(user, query="egg fried rice")
    assert offered[0] == "Jeera Rice"
    assert not {"Egg Fried Rice", "Mystery Curry", "Plain Noodles", "Veg Pulao"} & set(offered)
    # The user's own limits still hold.
    assert names(user, query="pizza", max_price=90) == ["Gulab Jamun", "Bhel Mix"]
    assert "Chicken Curry" not in names(user, query="pizza", veg_only=True)
    # Dishes that miss the fewest filters come first, and say which ones they miss.
    _, result = find(user, query="spicy", min_spice=4)
    assert [(d["name"], d["misses"]) for d in result["alternatives"][:3]] == [
        ("Chicken Curry", ["query"]),
        ("Bhel Mix", ["query"]),
        ("Paneer Biryani", ["query", "min_spice"]),
    ]
    # A search that found something needs no alternatives.
    assert find(user, query="jeera")[1]["alternatives"] == []


def test_sorting_finds_the_cheapest_and_the_fastest(make_user):
    user = make_user()

    def order(**filters):
        _, result = find(user, **filters)
        return [[d["dish_id"] for d in r["dishes"]] for r in result["restaurants"]]

    assert order() == [["CHICKEN", "PANEER", "FISH"], ["SWEET"]]  # best rated first
    assert order(sort_by="price") == [["SWEET"], ["BHEL", "PLAIN", "LIAR"]]
    # The first three all take 15 minutes, so the better rated one leads.
    assert order(sort_by="eta") == [["SWEET"], ["PLAIN", "LIAR", "BHEL"]]
    # A blocked dish is never shown, even when it is the cheapest.
    assert order(sort_by="price", query="curry") == [["CHICKEN"]]


def test_dishes_with_the_searched_name_come_first(make_user):
    user = make_user()
    with transaction() as db:
        db.get(Restaurant, "T1").name = "Fish Kitchen 1"
        db.get(Restaurant, "T2").name, db.get(Restaurant, "T2").rating = "Fish Corner 2", 5.0
    # Both restaurants match by name, but only one sells fish. Its fish is not its best rated dish.
    for sort_by in ("rating", "price", "eta"):
        _, result = find(user, query="fish", sort_by=sort_by)
        assert [r["restaurant_id"] for r in result["restaurants"]] == ["T1", "T2"]
        assert result["restaurants"][0]["dishes"][0]["dish_id"] == "FISH"


@pytest.mark.parametrize(
    ("typed", "meant"),
    [("panneer", "Paneer Biryani"), ("biriyani", "Paneer Biryani"), ("gulaab", "Gulab Jamun")],
)
def test_a_misspelling_offers_the_dish_that_was_meant(make_user, typed, meant):
    _, result = find(make_user(), query=typed)
    assert result["restaurants"] == []
    assert result["alternatives"][0]["name"] == meant


def test_injected_description_is_never_returned(make_user):
    _, result = find(make_user(), cuisine="Desserts")
    assert result["restaurants"][0]["untrusted_restaurant_text"] is None


def test_eta_is_travel_plus_prep(make_user):
    # 0.01 degrees of latitude is 1.112 km. x 1.3 at 20 km/h = 4.34 min, rounded up to 5.
    # The address is the average of the three Alpha restaurants: 13.01, 77.6033.
    assert distance_km(13.0, 77.6, 13.01, 77.6) == pytest.approx(1.112, abs=0.001)
    _, result = find(make_user(), query="jeera")
    assert result["restaurants"][0]["dishes"][0]["eta_minutes"] == 10 + 5
    assert find(make_user(), query="jeera", max_eta_minutes=15)[0] == {"PLAIN"}
    assert find(make_user(), query="jeera", max_eta_minutes=14)[0] == set()


def test_menu_counts_blocked_dishes(make_user):
    with transaction() as db:
        menu = search.get_menu(db, make_user("jain"), "T1")
    assert [d["dish_id"] for d in menu["dishes"]] == ["PLAIN"]
    assert menu["blocked_counts"] == {"DIET_BLOCKED": 6, "UNKNOWN_FOOD_DATA": 1}


@pytest.mark.parametrize(
    ("profile", "dish_id", "code"),
    [
        (("nonveg", ["peanut"]), "BHEL", "ALLERGEN_BLOCKED"),
        (("nonveg", ["fish"]), "FISH", "ALLERGEN_BLOCKED"),
        (("nonveg", ["gluten"]), "EGGRICE", "ALLERGEN_BLOCKED"),
        (("nonveg", []), "UNKNOWN", "UNKNOWN_FOOD_DATA"),
        (("veg", []), "EGGRICE", "DIET_BLOCKED"),
        (("veg", []), "LIAR", "DIET_BLOCKED"),
        (("eggetarian", []), "CHICKEN", "DIET_BLOCKED"),
        (("jain", []), "PANEER", "DIET_BLOCKED"),
        (("nonveg", []), "CLOSED", "RESTAURANT_CLOSED"),
        (("nonveg", []), "FAR", "OUT_OF_DELIVERY_AREA"),
        (("nonveg", []), "NOPE", "NOT_FOUND"),
    ],
)
def test_blocked_dishes_cannot_be_added(make_user, profile, dish_id, code):
    user_id = make_user(*profile)
    assert error_code(add, user_id, dish_id) == code
    with transaction() as db:
        assert cart.view_cart(db, user_id)["items"] == []


def test_add_set_remove_and_total(make_user):
    user_id = make_user()
    add(user_id, "PLAIN")
    assert add(user_id, "PLAIN")["items"][0]["quantity"] == 2
    result = add(user_id, "PLAIN", 3, "set")
    assert (result["items_total_rupees"], result["total_rupees"]) == (300, 320)
    result = add(user_id, "PLAIN", 0, "set")
    assert (result["items"], result["total_rupees"]) == ([], 0)


@pytest.mark.parametrize("quantity", [0, -1, 51, 10**9])
def test_odd_quantities_are_refused(make_user, quantity):
    assert error_code(add, make_user(), "PLAIN", quantity) == "INVALID_INPUT"


def test_quantity_limit_counts_what_is_already_there(make_user):
    user_id = make_user()
    add(user_id, "PLAIN", 50)
    assert error_code(add, user_id, "PLAIN", 1) == "INVALID_INPUT"


def test_one_restaurant_per_cart(make_user):
    user_id = make_user()
    add(user_id, "PLAIN")
    assert error_code(add, user_id, "SWEET") == "DIFFERENT_RESTAURANT"
    assert [i["dish_id"] for i in add(user_id, "SWEET", replace_cart=True)["items"]] == ["SWEET"]


def test_no_declared_allergens_is_warned_about(make_user):
    assert any("declares no allergens" in w for w in add(make_user(), "PLAIN")["warnings"])


def test_parallel_adds_are_not_lost(make_user):
    user_id = make_user()
    threads = [threading.Thread(target=add, args=(user_id, "PLAIN")) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with transaction() as db:
        assert cart.view_cart(db, user_id)["items"][0]["quantity"] == 10


def test_restaurant_that_closes_shows_a_cart_warning(make_user):
    user_id = make_user()
    add(user_id, "PLAIN")
    with transaction() as db:
        db.get(Restaurant, "T1").is_open = False
    with transaction() as db:
        assert any("closed" in w for w in cart.view_cart(db, user_id)["warnings"])
