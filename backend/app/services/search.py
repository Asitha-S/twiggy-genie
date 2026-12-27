from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.errors import AppError
from app.models import Dish, Restaurant
from app.services import auth
from app.services.eta import travel_minutes
from app.services.rules import check_dish, unverifiable


def _stems(text: str) -> list[str]:
    """Lower-case words without a plural s, so "biryanis" finds "Biryani"."""
    words = "".join(c if c.isalnum() else " " for c in text.lower()).split()
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words]


def _contains(text: str, stems: list[str]) -> bool:
    return all(stem in text.lower() for stem in stems)


def dish_view(dish: Dish, eta: int) -> dict:
    return {
        "dish_id": dish.id,
        "name": dish.name,
        "price_rupees": dish.price_paise / 100,
        "veg_type": dish.veg_type,
        "jain_friendly": dish.jain_friendly,
        "spice_level": dish.spice_level,
        "declared_allergens": dish.allergens,
        "possible_allergens": dish.inferred_allergens,
        "rating": dish.rating,
        "eta_minutes": eta,
    }


def restaurant_view(restaurant: Restaurant) -> dict:
    return {
        "restaurant_id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "rating": restaurant.rating,
        "is_open": restaurant.is_open,
        "open_hours": restaurant.open_hours,
        "untrusted_restaurant_text": (
            None if restaurant.description_flagged else restaurant.description[:200]
        ),
    }


def allergen_warnings(allergens: list[str]) -> list[str]:
    return [
        f"The menu data does not track {a}. We only checked dish names, so ask the restaurant."
        for a in unverifiable(allergens)
    ]


def closest_dishes(in_city, user, address, words, veg_only, max_price, limit=5) -> list[dict]:
    """Real dishes to offer when nothing matched: most words in common first, then best rated."""
    found = {}
    for restaurant in in_city:
        if not restaurant.is_open:
            continue
        travel = travel_minutes(restaurant, address)
        for dish in restaurant.dishes:
            if (
                (veg_only and dish.veg_type != "veg")
                or (max_price is not None and dish.price_paise > max_price * 100)
                or check_dish(dish, user.diet, user.allergens)
            ):
                continue
            text = f"{dish.name} {restaurant.cuisine}"
            rank = (-sum(_contains(text, [w]) for w in words), -dish.rating, dish.id)
            view = dish_view(dish, travel + dish.prep_minutes) | {
                "restaurant_id": restaurant.id,
                "restaurant_name": restaurant.name,
            }
            name = dish.name.split(" (")[0]  # one portion size of each dish is enough
            found[name] = min(found.get(name, (rank, view)), (rank, view), key=lambda f: f[0])
    return [view for _, view in sorted(found.values(), key=lambda f: f[0])[:limit]]


def search_restaurants(
    db: Session,
    user_id: int,
    *,
    query: str = "",
    cuisine: str = "",
    veg_only: bool = False,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    limit: int = 5,
) -> dict:
    """Restaurants in the user's city with dishes that pass both the filters and the rules."""
    user, address = auth.get_user(db, user_id), auth.get_address(db, user_id)
    in_city = db.scalars(
        select(Restaurant)
        .where(Restaurant.city == address.city)
        .options(selectinload(Restaurant.dishes))
        .order_by(Restaurant.rating.desc(), Restaurant.id)
    ).all()
    words, cuisine_words = _stems(query), _stems(cuisine)
    results, hidden = [], Counter()
    for restaurant in in_city:
        if cuisine_words and not _contains(restaurant.cuisine, cuisine_words):
            continue
        if min_rating is not None and restaurant.rating < min_rating:
            continue
        # The query may name a restaurant or cuisine. Otherwise it must match dish names.
        named = _contains(restaurant.name, words)
        whole_menu = named or _contains(restaurant.cuisine, words)
        if not restaurant.is_open and not (words and named):
            continue
        travel = travel_minutes(restaurant, address)
        matches = []
        for dish in restaurant.dishes:
            eta = travel + dish.prep_minutes
            if (
                (not whole_menu and not _contains(dish.name, words))
                or (veg_only and dish.veg_type != "veg")
                or (max_price is not None and dish.price_paise > max_price * 100)
                or (max_eta_minutes is not None and eta > max_eta_minutes)
                or (min_spice is not None and dish.spice_level < min_spice)
                or (max_spice is not None and dish.spice_level > max_spice)
            ):
                continue
            block = check_dish(dish, user.diet, user.allergens)
            if block:
                hidden[block.code] += 1
            else:
                matches.append((dish, eta))
        if not matches:
            continue
        matches.sort(key=lambda m: (-m[0].rating, m[0].price_paise))
        results.append(
            restaurant_view(restaurant)
            | {
                "eta_minutes": min(eta for _, eta in matches),
                "matching_dish_count": len(matches),
                "dishes": [dish_view(d, eta) for d, eta in matches[:3]],
            }
        )
    results.sort(key=lambda r: not r["is_open"])
    alternatives = []
    if not results:
        alternatives = closest_dishes(
            in_city, user, address, words + cuisine_words, veg_only, max_price
        )
    return {
        "city": address.city,
        "restaurants": results[: max(1, min(limit, 20))],
        "total_matches": len(results),
        "alternatives": alternatives,
        "hidden_by_your_profile": dict(hidden),
        "cuisines_in_city": sorted({r.cuisine for r in in_city if r.is_open}),
        "warnings": allergen_warnings(user.allergens),
    }


def get_menu(
    db: Session, user_id: int, restaurant_id: str, query: str = "", max_price: int | None = None
) -> dict:
    user, address = auth.get_user(db, user_id), auth.get_address(db, user_id)
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise AppError("NOT_FOUND", "No such restaurant.", "Use an id from search_restaurants.")
    words = _stems(query)
    travel = travel_minutes(restaurant, address)
    allowed, blocked = [], Counter()
    for dish in restaurant.dishes:
        if not _contains(dish.name, words):
            continue
        if max_price is not None and dish.price_paise > max_price * 100:
            continue
        block = check_dish(dish, user.diet, user.allergens)
        if block:
            blocked[block.code] += 1
        else:
            allowed.append(dish_view(dish, travel + dish.prep_minutes))
    return {
        "restaurant": restaurant_view(restaurant),
        "delivers_to_you": restaurant.city == address.city,
        "dishes": allowed,
        "blocked_counts": dict(blocked),
        "warnings": allergen_warnings(user.allergens),
    }
