import secrets
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import AppError
from app.models import CartItem, Confirmation, Dish, Order, OrderItem, Restaurant
from app.services import auth
from app.services.cart import cart_view, check_orderable, load_items, lock_cart
from app.services.eta import travel_minutes
from app.services.rules import required_acknowledgements

IST = ZoneInfo("Asia/Kolkata")
ACCEPTED_AFTER, PREPARING_AFTER = 1, 6  # simulated minutes after the order is placed


def _times(moment: datetime) -> dict:
    return {
        "at": moment.astimezone(UTC).isoformat(),
        "at_ist": moment.astimezone(IST).strftime("%d %b, %I:%M %p IST"),
    }


def _address_dict(address) -> dict:
    return {"line": address.line, "city": address.city, "lat": address.lat, "lng": address.lng}


def preview_order(db: Session, user_id: int, now: datetime | None = None) -> dict:
    """Check the cart again, freeze it, and hand out a one-time confirmation ID."""
    now = now or datetime.now(UTC)
    cart = lock_cart(db, user_id)
    user, address = auth.get_user(db, user_id), auth.get_address(db, user_id)
    rows = load_items(db, cart)
    if not rows:
        raise AppError("EMPTY_CART", "The cart is empty.", "Add a dish first.")
    for _, dish in rows:
        check_orderable(dish, user, address)

    total = sum(d.price_paise * i.quantity for i, d in rows) + settings.delivery_fee_paise
    code = secrets.token_urlsafe(24)
    expires_at = now + timedelta(minutes=settings.confirmation_minutes)
    db.add(
        Confirmation(
            user_id=user_id,
            code_hash=auth.hash_token(code),
            cart_version=cart.version,
            address=_address_dict(address),
            items=[
                {"dish_id": d.id, "quantity": i.quantity, "price_paise": d.price_paise}
                for i, d in rows
            ],
            total_paise=total,
            expires_at=expires_at,
        )
    )
    return cart_view(db, user_id, cart) | {
        "delivery_address": f"{address.line}, {address.city}",
        "confirmation_id": code,
        "expires_at": expires_at.astimezone(UTC).isoformat(),
        "required_acknowledgements": required_acknowledgements(
            total, user.budget_paise, settings.high_value_paise
        ),
    }


def place_order(
    db: Session,
    user_id: int,
    confirmation_id: str,
    acknowledgements: list[str] | None = None,
    now: datetime | None = None,
) -> dict:
    """Create one order from a valid confirmation. Runs inside the caller's single transaction.

    Any error rolls everything back, so there is never a partial order or a lost cart.
    """
    now = now or datetime.now(UTC)

    # 1. Lock the cart, then the confirmation. Parallel calls for one user queue up here.
    cart = lock_cart(db, user_id)
    confirmation = db.scalar(
        select(Confirmation)
        .where(
            Confirmation.code_hash == auth.hash_token(confirmation_id),
            Confirmation.user_id == user_id,  # another user's ID looks unknown
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if confirmation is None:
        raise AppError(
            "CONFIRMATION_INVALID", "Unknown confirmation ID.", "Call preview_order and show it."
        )
    if confirmation.used_at:
        raise AppError(
            "CONFIRMATION_USED",
            f"This confirmation already created order {confirmation.order_id}.",
            "Do not order again. Use track_order.",
            order_id=confirmation.order_id,
        )

    # 2. Expiry, cart version, address, acknowledgements.
    if confirmation.expires_at <= now:
        raise AppError(
            "CONFIRMATION_EXPIRED", "The confirmation has expired.", "Call preview_order again."
        )
    user, address = auth.get_user(db, user_id), auth.get_address(db, user_id)
    if confirmation.cart_version != cart.version or confirmation.address != _address_dict(address):
        raise AppError(
            "CART_CHANGED",
            "The cart or the address changed after the preview.",
            "Call preview_order again and show the user the new preview.",
        )
    needed = required_acknowledgements(
        confirmation.total_paise, user.budget_paise, settings.high_value_paise
    )
    missing = [a for a in needed if a not in (acknowledgements or [])]
    if missing:
        raise AppError(
            "ACK_REQUIRED",
            f"The total is Rs {confirmation.total_paise / 100:g}. The user must agree to: "
            + ", ".join(missing),
            "Ask the user again. Send these only after they explicitly agree.",
            missing=missing,
        )

    # 3. Read the menu again and hold it still until commit, then recheck everything.
    ids = [i["dish_id"] for i in confirmation.items]
    db.scalars(
        select(Restaurant)
        .where(Restaurant.id.in_(select(Dish.restaurant_id).where(Dish.id.in_(ids))))
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).all()
    db.scalars(
        select(Dish)
        .where(Dish.id.in_(ids))
        .order_by(Dish.id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).all()
    rows = load_items(db, cart)
    for _, dish in rows:
        check_orderable(dish, user, address)
    items_paise = sum(d.price_paise * i.quantity for i, d in rows)
    if items_paise + settings.delivery_fee_paise != confirmation.total_paise or any(
        dish.price_paise != seen["price_paise"]
        for (_, dish), seen in zip(rows, confirmation.items, strict=True)
    ):
        raise AppError(
            "PRICE_CHANGED",
            "A price changed after the preview.",
            "Call preview_order again and show the user the new total.",
        )

    # 4. Write the order, use up the confirmation, empty the cart.
    restaurant = rows[0][1].restaurant
    order = Order(
        user_id=user_id,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        address_line=f"{address.line}, {address.city}",
        items_paise=items_paise,
        delivery_fee_paise=settings.delivery_fee_paise,
        total_paise=confirmation.total_paise,
        prep_minutes=max(d.prep_minutes for _, d in rows),
        travel_minutes=travel_minutes(restaurant, address),
        placed_at=now,
    )
    db.add(order)
    db.flush()
    for item, dish in rows:
        db.add(
            OrderItem(
                order_id=order.id,
                dish_id=dish.id,
                name=dish.name,
                price_paise=dish.price_paise,
                quantity=item.quantity,
            )
        )
    confirmation.used_at, confirmation.order_id = now, order.id
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.version += 1
    db.flush()
    return order_view(db, order, now)


def schedule(order: Order) -> list[tuple[str, int]]:
    """Simulated minutes after placing at which each status starts."""
    return [
        ("PLACED", 0),
        ("ACCEPTED", ACCEPTED_AFTER),
        ("PREPARING", PREPARING_AFTER),
        ("OUT_FOR_DELIVERY", max(order.prep_minutes, PREPARING_AFTER + 1)),
        ("DELIVERED", max(order.prep_minutes, PREPARING_AFTER + 1) + order.travel_minutes),
    ]


def status_at(order: Order, now: datetime) -> str:
    """Worked out from timestamps, so it stays right even if the server was asleep."""
    if order.cancelled_at:
        return "CANCELLED"
    elapsed = (now - order.placed_at).total_seconds() / 60 * settings.sim_speed
    return [status for status, minute in schedule(order) if minute <= max(elapsed, 0)][-1]


def order_view(db: Session, order: Order, now: datetime) -> dict:
    timeline = []
    for status, minute in schedule(order):
        starts = order.placed_at + timedelta(minutes=minute / settings.sim_speed)
        if order.cancelled_at and starts > order.cancelled_at:
            break
        timeline.append({"status": status, "reached": starts <= now, **_times(starts)})
    if order.cancelled_at:
        timeline.append({"status": "CANCELLED", "reached": True, **_times(order.cancelled_at)})
    items = db.scalars(
        select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id)
    )
    return {
        "order_id": order.id,
        "status": status_at(order, now),
        "restaurant_name": order.restaurant_name,
        "items": [
            {"dish_id": i.dish_id, "name": i.name, "quantity": i.quantity,
             "price_rupees": i.price_paise / 100}
            for i in items
        ],
        "delivery_fee_rupees": order.delivery_fee_paise / 100,
        "total_rupees": order.total_paise / 100,
        "delivery_address": order.address_line,
        "eta_minutes": order.prep_minutes + order.travel_minutes,
        "timeline": timeline,
    }  # fmt: skip


def _find_order(db: Session, user_id: int, order_id: int | None, lock: bool = False) -> Order:
    query = select(Order).where(Order.user_id == user_id).order_by(Order.id.desc()).limit(1)
    if order_id is not None:
        query = query.where(Order.id == order_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    order = db.scalar(query)
    if order is None:
        raise AppError("NOT_FOUND", "No such order.", "Leave order_id out to get the latest one.")
    return order


def usual_dishes(db: Session, user_id: int, limit: int = 3) -> list[dict]:
    """What this user orders most, latest first on a tie. Only dishes they could order right now."""
    user, address = auth.get_user(db, user_id), auth.get_address(db, user_id)
    times = func.count()
    ordered = db.execute(
        select(OrderItem.dish_id, times)
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.user_id == user_id, Order.cancelled_at.is_(None))
        .group_by(OrderItem.dish_id)
        .order_by(times.desc(), func.max(Order.id).desc())
        .limit(20)
    ).all()
    found = []
    for dish_id, count in ordered:
        dish = db.get_one(Dish, dish_id)
        try:
            check_orderable(dish, user, address)
        except AppError:
            continue
        found.append(
            {
                "dish_id": dish.id,
                "name": dish.name,
                "restaurant_name": dish.restaurant.name,
                "price_rupees": dish.price_paise / 100,
                "times_ordered": count,
            }
        )
    return found[:limit]


def track_order(
    db: Session, user_id: int, order_id: int | None = None, now: datetime | None = None
) -> dict:
    order = order_view(db, _find_order(db, user_id, order_id), now or datetime.now(UTC))
    return order | {"usual_dishes": usual_dishes(db, user_id)}


def list_orders(db: Session, user_id: int, now: datetime | None = None) -> list[dict]:
    orders = db.scalars(
        select(Order).where(Order.user_id == user_id).order_by(Order.id.desc()).limit(20)
    ).all()
    return [order_view(db, order, now or datetime.now(UTC)) for order in orders]


def cancel_order(db: Session, user_id: int, order_id: int, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    order = _find_order(db, user_id, order_id, lock=True)
    status = status_at(order, now)
    if status not in ("PLACED", "ACCEPTED"):
        raise AppError(
            "CANNOT_CANCEL",
            f"The order is {status}. Only PLACED or ACCEPTED orders can be cancelled.",
        )
    order.cancelled_at = now
    db.flush()
    return order_view(db, order, now)
