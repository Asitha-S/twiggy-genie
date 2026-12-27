from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.db import transaction
from app.errors import AppError
from app.models import Confirmation, Dish, Order, OrderItem, Restaurant
from app.services import auth, cart, orders

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


def fill(user_id, dish_id="PLAIN", quantity=1):
    with transaction() as db:
        cart.add_to_cart(db, user_id, dish_id, quantity)


def preview(user_id, now=NOW):
    with transaction() as db:
        return orders.preview_order(db, user_id, now)


def place(user_id, code, acks=(), now=NOW):
    with transaction() as db:
        return orders.place_order(db, user_id, code, list(acks), now)


def error(call, *args, **kwargs) -> AppError:
    with pytest.raises(AppError) as caught:
        call(*args, **kwargs)
    return caught.value


def order_count():
    with transaction() as db:
        return db.scalar(select(func.count()).select_from(Order))


def assert_nothing_happened(user_id, items=1):
    """No order, no order items, and the cart is still there."""
    with transaction() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 0
        assert db.scalar(select(func.count()).select_from(OrderItem)) == 0
        assert len(cart.view_cart(db, user_id)["items"]) == items


@pytest.fixture
def ready(make_user):
    """A user with one Jeera Rice in the cart and a fresh preview."""
    user_id = make_user()
    fill(user_id)
    return user_id, preview(user_id)["confirmation_id"]


def test_happy_path_takes_a_price_snapshot_and_empties_the_cart(ready):
    user_id, code = ready
    order = place(user_id, code)
    assert (order["status"], order["total_rupees"]) == ("PLACED", 120)
    with transaction() as db:
        assert cart.view_cart(db, user_id)["items"] == []
        db.get(Dish, "PLAIN").price_paise = 99_900
    with transaction() as db:
        assert orders.track_order(db, user_id, None, NOW)["items"][0]["price_rupees"] == 100


def test_confirmation_is_stored_only_as_a_hash(ready):
    with transaction() as db:
        assert db.scalars(select(Confirmation.code_hash)).one() == auth.hash_token(ready[1])


def test_twenty_parallel_calls_create_one_order(ready):
    user_id, code = ready
    barrier = Barrier(20)

    def attempt(_):
        barrier.wait()
        try:
            return "ok", place(user_id, code)["order_id"]
        except AppError as e:
            return e.code, e.details.get("order_id")

    with ThreadPoolExecutor(20) as pool:
        results = list(pool.map(attempt, range(20)))
    assert order_count() == 1
    assert sorted(code for code, _ in results) == ["CONFIRMATION_USED"] * 19 + ["ok"]
    assert len({order_id for _, order_id in results}) == 1


def test_two_previews_of_one_cart_create_one_order(ready):
    user_id, first = ready
    second = preview(user_id)["confirmation_id"]
    barrier = Barrier(2)

    def attempt(code):
        barrier.wait()
        try:
            place(user_id, code)
            return "ok"
        except AppError as e:
            return e.code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, [first, second])) == ["CART_CHANGED", "ok"]
    assert order_count() == 1


def test_reused_id_returns_the_existing_order(ready):
    order = place(*ready)
    again = error(place, *ready)
    assert (again.code, again.details["order_id"]) == ("CONFIRMATION_USED", order["order_id"])


def test_expiry_boundary(ready):
    user_id, code = ready
    limit = NOW + timedelta(minutes=settings.confirmation_minutes)
    assert error(place, user_id, code, now=limit).code == "CONFIRMATION_EXPIRED"
    assert_nothing_happened(user_id)
    assert place(user_id, code, now=limit - timedelta(seconds=1))["status"] == "PLACED"


@pytest.mark.parametrize("code", ["", "guess", "x" * 100, "' OR 1=1 --"])
def test_made_up_ids_fail(ready, code):
    assert error(place, ready[0], code).code == "CONFIRMATION_INVALID"
    assert_nothing_happened(ready[0])


def test_stolen_id_fails_and_still_works_for_its_owner(ready, make_user):
    thief = make_user()
    fill(thief)
    assert error(place, thief, ready[1]).code == "CONFIRMATION_INVALID"
    assert_nothing_happened(thief)
    assert place(*ready)["status"] == "PLACED"


def test_empty_cart_cannot_be_previewed(make_user):
    assert error(preview, make_user()).code == "EMPTY_CART"


def test_changed_cart(ready):
    fill(ready[0], "CHICKEN")
    assert error(place, *ready).code == "CART_CHANGED"
    assert_nothing_happened(ready[0], items=2)


def _price(db, user_id):
    db.get(Dish, "PLAIN").price_paise = 11_000


def _closed(db, user_id):
    db.get(Restaurant, "T1").is_open = False


def _new_allergen(db, user_id):
    db.get(Dish, "PLAIN").allergens = ["soy"]
    auth.get_user(db, user_id).allergens = ["soy"]


def _new_diet(db, user_id):
    db.get(Dish, "PLAIN").jain_friendly = False
    auth.get_user(db, user_id).diet = "jain"


def _moved(db, user_id):
    auth.get_address(db, user_id).line = "Somewhere else"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (_price, "PRICE_CHANGED"),
        (_closed, "RESTAURANT_CLOSED"),
        (_new_allergen, "ALLERGEN_BLOCKED"),
        (_new_diet, "DIET_BLOCKED"),
        (_moved, "CART_CHANGED"),
    ],
)
def test_changes_between_preview_and_order(ready, change, code):
    with transaction() as db:
        change(db, ready[0])
    assert error(place, *ready).code == code
    assert_nothing_happened(ready[0])


def test_preview_rechecks_the_rules(ready):
    with transaction() as db:
        _new_allergen(db, ready[0])
    assert error(preview, ready[0]).code == "ALLERGEN_BLOCKED"


@pytest.mark.parametrize(
    ("dish", "quantity", "budget", "needed"),
    [
        ("PLAIN", 19, None, []),  # 1,920
        ("PLAIN", 20, None, ["HIGH_VALUE"]),  # 2,020
        ("PLAIN", 1, 120, []),  # exactly the budget, fee included
        ("PLAIN", 1, 119, ["OVER_BUDGET"]),
        ("PANEER", 10, 400, ["HIGH_VALUE", "OVER_BUDGET"]),
    ],
)
def test_acknowledgements(make_user, dish, quantity, budget, needed):
    user_id = make_user(budget=budget)
    fill(user_id, dish, quantity)
    shown = preview(user_id)
    assert shown["required_acknowledgements"] == needed
    if needed:
        assert error(place, user_id, shown["confirmation_id"]).details["missing"] == needed
        partial = error(place, user_id, shown["confirmation_id"], needed[:-1])
        assert partial.code == "ACK_REQUIRED"
        assert_nothing_happened(user_id)
    assert place(user_id, shown["confirmation_id"], needed)["status"] == "PLACED"


# Jeera Rice: 10 min prep, 5 min travel. The clock is an input, so nothing sleeps.
@pytest.mark.parametrize(
    ("minutes", "status"),
    [(0, "PLACED"), (0.99, "PLACED"), (1, "ACCEPTED"), (5.99, "ACCEPTED"), (6, "PREPARING"),
     (9.99, "PREPARING"), (10, "OUT_FOR_DELIVERY"), (14.99, "OUT_FOR_DELIVERY"),
     (15, "DELIVERED"), (9999, "DELIVERED")],
)  # fmt: skip
def test_status_follows_the_clock(ready, monkeypatch, minutes, status):
    place(*ready)
    for speed in (1, 5):
        monkeypatch.setattr(settings, "sim_speed", speed)
        with transaction() as db:
            later = NOW + timedelta(minutes=minutes / speed, milliseconds=1)
            assert orders.track_order(db, ready[0], None, later)["status"] == status


@pytest.mark.parametrize(("minutes", "allowed"), [(0, True), (5.9, True), (6, False), (20, False)])
def test_cancel(ready, minutes, allowed):
    order_id = place(*ready)["order_id"]
    later = NOW + timedelta(minutes=minutes)

    def cancel():
        with transaction() as db:
            return orders.cancel_order(db, ready[0], order_id, later)

    if allowed:
        result = cancel()
        assert result["status"] == result["timeline"][-1]["status"] == "CANCELLED"
        with transaction() as db:
            much_later = NOW + timedelta(hours=5)
            assert orders.track_order(db, ready[0], order_id, much_later)["status"] == "CANCELLED"
    assert error(cancel).code == "CANNOT_CANCEL"


def test_other_users_orders_are_invisible(ready, make_user):
    order_id, stranger = place(*ready)["order_id"], make_user()
    with transaction() as db:
        assert orders.list_orders(db, stranger, NOW) == []
        for call in (orders.track_order, orders.cancel_order):
            assert error(call, db, stranger, order_id, NOW).code == "NOT_FOUND"


def test_usual_dishes_are_the_ones_ordered_most(make_user):
    def buy(user_id, dish_id, cancel=False):
        fill(user_id, dish_id)
        order = place(user_id, preview(user_id)["confirmation_id"])
        if cancel:
            with transaction() as db:
                orders.cancel_order(db, user_id, order["order_id"], NOW)

    def usual(user_id):
        with transaction() as db:
            return [
                (d["dish_id"], d["times_ordered"])
                for d in orders.track_order(db, user_id, now=NOW)["usual_dishes"]
            ]

    user_id, other = make_user(), make_user()
    buy(other, "SWEET")
    for dish_id in ("PLAIN", "PANEER", "CHICKEN", "PANEER"):
        buy(user_id, dish_id)
    buy(user_id, "FISH", cancel=True)
    assert usual(user_id) == [("PANEER", 2), ("CHICKEN", 1), ("PLAIN", 1)]
    # A dish the user may no longer order is never offered again.
    with transaction() as db:
        auth.update_profile(
            db, user_id, diet="veg", allergens=["dairy"], city="Alpha", budget=None, address_line=""
        )
    assert usual(user_id) == [("PLAIN", 1)]
