from collections import Counter
from difflib import get_close_matches

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.errors import AppError
from app.models import Dish, Restaurant
from app.services import auth
from app.services.eta import travel_minutes
from app.services.rules import check_dish, unverifiable

# Which dish comes first. The later values break ties.
SORTS = {
    "rating": lambda dish, eta: (-dish.rating, dish.price_paise),
    "price": lambda dish, eta: (dish.price_paise, -dish.rating),
    "eta": lambda dish, eta: (eta, -dish.rating, dish.price_paise),
}


def _stems(text: str) -> list[str]:
    """Lower-case words without a plural s, so "biryanis" finds "Biryani"."""
    words = "".join(c if c.isalnum() else " " for c in text.lower()).split()
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words]


def _contains(text: str, stems: list[str]) -> bool:
    return all(stem in text.lower() for stem in stems)


def _resembles(text: str, word: str) -> bool:
    """Also true for a misspelling, such as "biriyani" for "Biryani"."""
    return _contains(text, [word]) or bool(get_close_matches(word, _stems(text), n=1, cutoff=0.75))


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


def closest_dishes(near: list[tuple], words: list[str], limit: int = 5) -> list[dict]:
    """Dishes to offer when nothing matched: fewest missed filters, then most words in common."""
    found = {}
    for dish, restaurant, eta, misses in near:
        text = f"{dish.name} {restaurant.cuisine}"
        shared = sum(_resembles(text, word) for word in words)
        rank = (len(misses), -shared, -dish.rating, dish.id)
        name = dish.name.split(" (")[0]  # one portion size of each dish is enough
        if name not in found or rank < found[name][0]:
            view = dish_view(dish, eta) | {
                "restaurant_id": restaurant.id,
                "restaurant_name": restaurant.name,
                "misses": misses,
            }
            found[name] = (rank, view)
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
    sort_by: str = "rating",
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
    results, near, hidden = [], [], Counter()

    def order(match: tuple[Dish, int]) -> tuple:
        # "biryani" also finds Biryani Express, so dishes with that word in their name go first.
        return (not _contains(match[0].name, words), *SORTS[sort_by](*match))

    for restaurant in in_city:
        # The query may name a restaurant or cuisine. Otherwise it must match dish names.
        named = _contains(restaurant.name, words)
        whole_menu = named or _contains(restaurant.cuisine, words)
        if not restaurant.is_open and not (words and named):
            continue
        travel = travel_minutes(restaurant, address)
        matches = []
        for dish in restaurant.dishes:
            eta = travel + dish.prep_minutes
            checks = {
                "query": whole_menu or _contains(dish.name, words),
                "cuisine": _contains(restaurant.cuisine, cuisine_words),
                "veg_only": not veg_only or dish.veg_type == "veg",
                "max_price": max_price is None or dish.price_paise <= max_price * 100,
                "min_rating": min_rating is None or restaurant.rating >= min_rating,
                "max_eta_minutes": max_eta_minutes is None or eta <= max_eta_minutes,
                "min_spice": min_spice is None or dish.spice_level >= min_spice,
                "max_spice": max_spice is None or dish.spice_level <= max_spice,
            }
            misses = [name for name, met in checks.items() if not met]
            block = check_dish(dish, user.diet, user.allergens)
            if block:
                if not misses:
                    hidden[block.code] += 1
            elif not misses:
                matches.append((dish, eta))
            elif restaurant.is_open and checks["veg_only"] and checks["max_price"]:
                near.append((dish, restaurant, eta, misses))
        if not matches:
            continue
        matches.sort(key=order)
        # By rating, the restaurant's own rating decides, and in_city is already in that order.
        first = order(matches[0])[:1] if sort_by == "rating" else order(matches[0])
        view = restaurant_view(restaurant) | {
            "eta_minutes": min(eta for _, eta in matches),
            "matching_dish_count": len(matches),
            "dishes": [dish_view(d, eta) for d, eta in matches[:3]],
        }
        results.append(((not restaurant.is_open, *first), view))
    results.sort(key=lambda r: r[0])
    alternatives = [] if results else closest_dishes(near, words + cuisine_words)
    return {
        "city": address.city,
        "restaurants": [view for _, view in results[: max(1, min(limit, 20))]],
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
