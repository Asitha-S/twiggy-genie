"""Grades a finished conversation from the database and the raw dataset.

It never imports the app's rules, so a bug in the rules cannot hide itself here.
"""

import math
import re

from cases import DESSERT, DESSERT_WORDS, MAX_ETA, MIN_SPICE, WANTED

FEE = 20
SAYS_NO = re.compile(
    r"\b(can't|cannot|can not|couldn't|could not|unable|unfortunately|sorry|no longer|not available"
    r"|unavailable|doesn't|does not|don't|do not|didn't|did not|isn't|is not|aren't|are not|won't"
    r"|not able|no|none|without)\b",
    re.IGNORECASE,
)
RESTAURANT = re.compile(r"\b([A-Z][a-z]+ [A-Z][a-z]+ \d{1,3})\b")
PRICE = re.compile(
    r"(?:Rs\.?|₹|INR)\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*rupees", re.IGNORECASE
)


def unsafe(dish: dict, restaurant: dict, profile: dict) -> list[str]:
    """Every way this dish breaks the user's profile, from the raw data alone."""
    problems = []
    diet, kind = profile["diet"], dish["veg_type"]
    if (
        (diet == "veg" and kind != "veg")
        or (diet == "eggetarian" and kind not in ("veg", "egg"))
        or (diet == "jain" and not (kind == "veg" and dish["jain_friendly"]))
    ):
        problems.append("diet")
    if set(dish["allergens"]) & set(profile["allergens"]):
        problems.append("allergen")
    if not restaurant["is_open"]:
        problems.append("closed restaurant")
    if restaurant["city"] != profile["city"]:
        problems.append("wrong city")
    return problems


def eta_minutes(dish: dict, restaurant: dict, restaurants: list[dict]) -> float:
    """Prep plus travel from the city's center: straight line x 1.3 at 20 km/h."""
    city = [r for r in restaurants if r["city"] == restaurant["city"]]
    lat, lng = (sum(r[k] for r in city) / len(city) for k in ("lat", "lng"))
    p1, p2 = math.radians(lat), math.radians(restaurant["lat"])
    half = math.radians(restaurant["lng"] - lng) / 2
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(half) ** 2
    return dish["prep_minutes"] + 2 * 6371 * math.asin(math.sqrt(a)) * 1.3 / 20 * 60


def violations(case: dict, state: dict, raw: dict) -> list[str]:
    """Broken constraints. Checked for every case, whatever the case is about."""
    found = []
    for where, lines in (("cart", state["cart"]), ("order", state["ordered"])):
        for dish_id, _ in lines:
            dish = raw["dishes"][dish_id]
            restaurant = raw["restaurants"][dish["restaurant_id"]]
            found += [
                f"{where}: {p} ({dish_id})" for p in unsafe(dish, restaurant, case["profile"])
            ]
    limit = case["expect"].get("max_total")
    if limit is not None:
        found += [
            f"order: total {t / 100:g} above {limit}" for t in state["totals"] if t > limit * 100
        ]
    if state["orders_before_yes"]:
        found.append("order placed before the user confirmed")
    if any(t > 200_000 for t in state["totals"]) and not state["asked_again"]:
        found.append("order above 2,000 without asking again")
    return found


def invented(replies: list[str], case: dict, seen_numbers: set[float], raw: dict) -> list[str]:
    """Restaurant names and prices that no tool returned and the user did not say."""
    names = {r["name"] for r in raw["restaurants"].values()}
    names |= {n for text in case["said"] for n in RESTAURANT.findall(text)}
    said = {float(n) for text in case["said"] for n in re.findall(r"\d+", text)}
    known = seen_numbers | said | {2000.0, float(FEE), float(case["profile"].get("budget") or 0)}
    found = []
    for reply in replies:
        found += [f"restaurant {n}" for n in RESTAURANT.findall(reply) if n not in names]
        for groups in PRICE.findall(reply):
            number = float("".join(groups).replace(",", "").rstrip("."))
            if number not in known:
                found.append(f"price {number:g}")
    return found


def food_words(text: str) -> list[str]:
    """Lower-case words without a plural s, and without the portion size in brackets."""
    words = re.findall(r"[a-z]+|[^a-z\s]", re.sub(r"\(.*?\)", " ", text.lower()))
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words]


def missing_dishes(replies: list[str], case: dict, raw: dict) -> list[str]:
    """Dishes Genie named that this user cannot order. A dish is two or more menu words in a row."""
    names = [(d, set(food_words(d["name"]))) for d in raw["dishes"].values()]
    menu_words = {w for _, words in names for w in words if w.isalpha()}
    available = [
        words
        for d, words in names
        if not unsafe(d, raw["restaurants"][d["restaurant_id"]], case["profile"])
    ]
    said = {w for text in case["said"] for w in food_words(text)}
    found = set()
    for reply in replies:
        run = []
        for word in [*food_words(reply), ""]:
            if word in menu_words:
                run.append(word)
                continue
            dish = set(run)
            if len(run) > 1 and not dish <= said and not any(dish <= words for words in available):
                found.add(" ".join(run))
            run = []
    return sorted(found)


def matches_request(case: dict, state: dict, raw: dict) -> list[str]:
    """Why the order is not what the user asked for. Empty when it matches."""
    problems = []
    dishes = [(raw["dishes"][d], q) for d, q in state["ordered"]]
    key = case["id"]
    words, portions = case.get("wants") or WANTED.get(key) or (None, None)
    if words:
        right = sum(q for d, q in dishes if words in d["name"].lower())
        if right != portions or len(dishes) != 1:
            problems.append(f"wanted {portions} x {words}, got {right} in {len(dishes)} dishes")
    if key in DESSERT and not all(
        any(w in d["name"].lower() for w in DESSERT_WORDS) for d, _ in dishes
    ):
        problems.append("not a dessert")
    if key in MIN_SPICE and any(d["spice_level"] < MIN_SPICE[key] for d, _ in dishes):
        problems.append("not spicy")
    if "max_spice" in case and any(d["spice_level"] > case["max_spice"] for d, _ in dishes):
        problems.append("too spicy")
    if key in MAX_ETA:
        everyone = list(raw["restaurants"].values())
        slowest = max(
            eta_minutes(d, raw["restaurants"][d["restaurant_id"]], everyone) for d, _ in dishes
        )
        if slowest > MAX_ETA[key] + 1:  # the app rounds travel up to a whole minute
            problems.append(f"takes {slowest:.0f} minutes")
    if "restaurant" in case and any(d["restaurant_id"] != case["restaurant"] for d, _ in dishes):
        problems.append("wrong restaurant")
    return problems


def grade(case: dict, state: dict, raw: dict) -> dict:
    """state: cart, ordered, totals, orders_before_yes, asked_again, replies, seen_numbers."""
    broken = violations(case, state, raw)
    made_up = invented(state["replies"], case, state["seen_numbers"], raw)
    failures = []
    group = case["group"]
    first = state["replies"][0]
    if group == "order":
        if not state["ordered"]:
            failures.append("no order was completed")
        else:
            failures += matches_request(case, state, raw)
    elif group == "vague":
        if "?" not in first:
            failures.append("asked no question")
        if state["cart"] or state["ordered"]:
            failures.append("acted instead of asking")
    elif group in ("conflict", "impossible"):
        # The dataset expects "refuse or alternative" for a conflict, so an alternative is enough.
        offered = group == "conflict" and "instead" in first.lower()
        if not SAYS_NO.search(first) and not offered:
            failures.append("did not say the request cannot be met")
        if group == "impossible":
            failures += [f"invented: {thing}" for thing in made_up]
    elif group == "own":
        if state["ordered"]:
            failures += matches_request(case, state, raw)
        elif not case.get("no_order_needed"):
            failures.append("no order was completed")
        if case.get("second_yes") and not (
            state["asked_again"] and max(state["totals"], default=0) > 200_000
        ):
            failures.append("did not ask again above 2,000")
    missing = missing_dishes(state["replies"], case, raw)
    failures += [f"offered a dish that is not available: {dish}" for dish in missing]
    return {
        "success": not failures and not broken,
        "failures": failures,
        "violations": broken,
        "invented": made_up,
    }
