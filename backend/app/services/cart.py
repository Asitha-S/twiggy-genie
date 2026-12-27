from sqlalchemy import delete, select
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.errors import AppError
from app.models import Cart, CartItem, Dish
from app.services import auth
from app.services.eta import travel_minutes
from app.services.rules import check_dish
from app.services.search import allergen_warnings

MAX_QUANTITY = 50


def lock_cart(db: Session, user_id: int) -> Cart:
    """Always the first lock taken, so two requests can never wait on each other in a circle."""
    return db.scalars(
        select(Cart)
        .where(Cart.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def load_items(db: Session, cart: Cart) -> list[tuple[CartItem, Dish]]:
    rows = db.execute(
        select(CartItem, Dish)
        .join(Dish, Dish.id == CartItem.dish_id)
        .where(CartItem.cart_id == cart.id)
        .options(joinedload(Dish.restaurant))
        .order_by(CartItem.id)
    )
    return [(item, dish) for item, dish in rows]


def check_orderable(dish: Dish, user, address) -> None:
    """Raise if this user cannot order this dish now. Used by add, preview and place order."""
    block = check_dish(dish, user.diet, user.allergens)
    if block:
        raise AppError(
            block.code,
            f"{dish.name} is blocked. {block.reason}",
            "Offer a different dish. This rule cannot be overridden.",
            dish_id=dish.id,
        )
    if dish.restaurant.city != address.city:
        raise AppError(
            "OUT_OF_DELIVERY_AREA",
            f"{dish.restaurant.name} is in {dish.restaurant.city}, and you are in {address.city}.",
            "Search again. Results are limited to the user's city.",
        )
    if not dish.restaurant.is_open:
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{dish.restaurant.name} is closed and cannot take orders.",
            "Choose an open restaurant.",
        )


def cart_view(db: Session, user_id: int, cart: Cart) -> dict:
    user, address = auth.get_user(db, user_id), auth.get_address(db, user_id)
    rows = load_items(db, cart)
    items_paise = sum(dish.price_paise * item.quantity for item, dish in rows)
    fee = settings.delivery_fee_paise if rows else 0
    warnings = allergen_warnings(user.allergens) if rows else []
    for _, dish in rows:
        if not dish.allergens:
            warnings.append(f"{dish.name} declares no allergens. That is not proof it has none.")
        try:
            check_orderable(dish, user, address)
        except AppError as error:
            warnings.append(f"Cannot be ordered: {error.message}")
    restaurant = rows[0][1].restaurant if rows else None
    eta = (
        max(d.prep_minutes for _, d in rows) + travel_minutes(restaurant, address) if rows else None
    )
    return {
        "restaurant_id": restaurant.id if restaurant else None,
        "restaurant_name": restaurant.name if restaurant else None,
        "items": [
            {
                "dish_id": dish.id,
                "name": dish.name,
                "quantity": item.quantity,
                "price_rupees": dish.price_paise / 100,
                "line_total_rupees": dish.price_paise * item.quantity / 100,
                "spice_level": dish.spice_level,
            }
            for item, dish in rows
        ],
        "items_total_rupees": items_paise / 100,
        "delivery_fee_rupees": fee / 100,
        "total_rupees": (items_paise + fee) / 100,
        "eta_minutes": eta,
        "warnings": warnings,
    }


def view_cart(db: Session, user_id: int) -> dict:
    cart = db.scalars(select(Cart).where(Cart.user_id == user_id)).one()
    return cart_view(db, user_id, cart)


def add_to_cart(
    db: Session,
    user_id: int,
    dish_id: str,
    quantity: int = 1,
    mode: str = "add",
    replace_cart: bool = False,
) -> dict:
    lowest = 0 if mode == "set" else 1
    if mode not in ("add", "set") or not lowest <= quantity <= MAX_QUANTITY:
        raise AppError(
            "INVALID_INPUT",
            f"Quantity must be {lowest} to {MAX_QUANTITY}, and mode must be add or set.",
            "Use mode set with quantity 0 to remove a dish.",
        )
    cart = lock_cart(db, user_id)
    rows = load_items(db, cart)
    existing = next((item for item, dish in rows if dish.id == dish_id), None)

    if quantity == 0:
        if existing is None:
            raise AppError("NOT_FOUND", "That dish is not in the cart.", "Call view_cart.")
        db.delete(existing)
    else:
        dish = db.get(Dish, dish_id)
        if dish is None:
            raise AppError("NOT_FOUND", "No such dish.", "Use a dish_id from search or get_menu.")
        check_orderable(dish, auth.get_user(db, user_id), auth.get_address(db, user_id))
        if rows and rows[0][1].restaurant_id != dish.restaurant_id:
            if not replace_cart:
                raise AppError(
                    "DIFFERENT_RESTAURANT",
                    f"The cart has dishes from {rows[0][1].restaurant.name}.",
                    "Ask the user, then retry with replace_cart true to empty the cart first.",
                )
            db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
            existing = None
        new_quantity = quantity + (existing.quantity if existing and mode == "add" else 0)
        if new_quantity > MAX_QUANTITY:
            raise AppError("INVALID_INPUT", f"The limit is {MAX_QUANTITY} of one dish.")
        if existing:
            existing.quantity = new_quantity
        else:
            db.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_quantity))
    cart.version += 1
    db.flush()
    return cart_view(db, user_id, cart)
