"""Compare dish names with declared allergens, and test the effect on the intents.

Run from the repo root: python backend/scripts/audit_allergens.py
Add --table to print only the table of dish names in docs/DATA_NOTES.md.
"""

import sys
from collections import Counter, defaultdict
from pathlib import Path

from inspect_data import (
    DESSERTS,
    allowed,
    base_name,
    heading,
    load,
    travel_minutes,
    words,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.allergen_keywords import KEYWORDS, infer_allergens

DELIVERY_FEE = 20

# Common recipes contain it, but the name does not say so. Listed for a decision only.
RECIPE_GUESSES = [
    ("chaat", "gluten"),
    ("masala dosa", "dairy"),
    ("biryani", "dairy"),
    ("rogan josh", "dairy"),
    ("butter masala", "tree_nut"),
    ("butter chicken", "tree_nut"),
]
NUT_WORDS = {"cashew", "almond", "pistachio", "walnut", "nut", "nuts", "kaju", "badam"}


def inferred(dish):
    return set(infer_allergens(dish["name"], dish["allergens"]))


def print_table(dishes):
    """One row for every distinct dish name, for docs/DATA_NOTES.md."""
    by_name = defaultdict(list)
    for d in dishes:
        by_name[d["name"]].append(d)
    print("| Dish name | Dishes | Declared | Inferred | Declared differs |")
    print("|---|---|---|---|---|")
    for name, rows in sorted(by_name.items()):
        declared = sorted({", ".join(sorted(d["allergens"])) or "none" for d in rows})
        found = {}
        for d in rows:
            found.update(infer_allergens(name, d["allergens"]))
        reasons = "<br>".join(f"{a} ({why})" for a, why in sorted(found.items()))
        differs = "YES" if len(declared) > 1 else "no"
        cells = [name, str(len(rows)), " / ".join(declared), reasons or "none", differs]
        print("| " + " | ".join(cells) + " |")


def matches(intent, dish, restaurant):
    """Does the dish fit what the user asked for, ignoring price, time and safety?"""
    text, name = intent["text"], base_name(dish["name"])
    if "dessert" in text:
        return name in DESSERTS
    if "chinese" in text:
        return restaurant["cuisine"] == "Chinese"
    if "spicy" in text:
        return dish["spice_level"] >= 3
    for food in ("chicken biryani", "paneer biryani", "prawn curry", "egg fried rice"):
        if food in text:
            return food in name.lower()
    return True


def main():
    restaurants = {r["id"]: r for r in load("restaurants.json")}
    dishes = load("dishes.json")
    intents = load("intents.json")

    if "--table" in sys.argv:
        print_table(dishes)
        return

    heading(f"names against declared allergens, {len(dishes)} dishes")
    for allergen, keywords in KEYWORDS.items():
        # An empty declared list shows every match. The real list shows only the gaps.
        matched = [d for d in dishes if allergen in infer_allergens(d["name"], [])]
        gaps = [d for d in matched if allergen not in d["allergens"]]
        names = dict(Counter(base_name(d["name"]) for d in gaps))
        examples = [d["id"] for d in gaps[:3]]
        print(
            f"{allergen} {sorted(keywords)}: {len(matched)} dishes, {len(gaps)} gaps {names} {examples}"
        )
    soy = [
        d for d in dishes if "soy" in d["allergens"] and "gluten" not in d["allergens"]
    ]
    print(
        "declared soy -> gluten:",
        len(soy),
        "gaps",
        dict(Counter(base_name(d["name"]) for d in soy)),
    )
    print(
        "names with a tree nut word:",
        sum(bool(words(d["name"]) & NUT_WORDS) for d in dishes),
    )
    changed = [d for d in dishes if inferred(d) - set(d["allergens"])]
    print("dishes gaining an inferred allergen:", len(changed))
    print("empty declared list:", sum(not d["allergens"] for d in dishes))
    print(
        "still nothing after inference:",
        sum(not d["allergens"] and not inferred(d) for d in dishes),
    )

    heading("recipe guesses, not proposed")
    for phrase, allergen in RECIPE_GUESSES:
        gaps = [
            d
            for d in dishes
            if phrase in d["name"].lower() and allergen not in d["allergens"]
        ]
        print(
            f"{phrase} -> {allergen}:",
            dict(Counter(base_name(d["name"]) for d in gaps)),
        )

    heading(
        "options per intent: declared only -> with inference -> limit on items -> limit with fee"
    )
    centers = {}
    for city in {r["city"] for r in restaurants.values()}:
        rows = [r for r in restaurants.values() if r["city"] == city]
        centers[city] = (
            sum(r["lat"] for r in rows) / len(rows),
            sum(r["lng"] for r in rows) / len(rows),
        )
    for i in intents:
        if i["expect"].get("asks_clarifying_question"):
            continue
        profile, limit = i["profile"], i["expect"].get("max_total")
        declared = []
        for d in dishes:
            r = restaurants[d["restaurant_id"]]
            if r["city"] != profile["city"] or not r["is_open"] or not matches(i, d, r):
                continue
            eta = d["prep_minutes"] + travel_minutes(
                *centers[r["city"]], r["lat"], r["lng"]
            )
            if "30 minutes" in i["text"] and eta > 30:
                continue
            if allowed(d, profile["diet"], profile["allergens"]):
                declared.append(d)
        safe = [d for d in declared if not inferred(d) & set(profile["allergens"])]
        items = [d for d in safe if limit is None or d["price"] <= limit]
        total = [d for d in safe if limit is None or d["price"] + DELIVERY_FEE <= limit]
        lost = dict(Counter(base_name(d["name"]) for d in declared if d not in safe))
        print(
            f"{i['id']} {profile['city']} {i['text'][:32]!r}: "
            f"{len(declared)} -> {len(safe)} -> {len(items)} -> {len(total)}",
            f"lost to inference: {lost}" if lost else "",
        )
        if i["id"] == 1:
            print(
                "   ",
                [(d["id"], d["name"], d["price"], d["restaurant_id"]) for d in total],
            )


if __name__ == "__main__":
    main()
