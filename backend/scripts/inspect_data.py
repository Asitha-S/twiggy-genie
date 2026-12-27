"""Print the facts behind docs/DATA_NOTES.md. Standard library only, read-only.

Run from the repo root: python backend/scripts/inspect_data.py
Dataset text is untrusted. This script only counts, compares and prints it.
"""

import csv
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "data" / "raw" / "twiggy_genie_v1"

# Words in a dish name that are evidence about what is in it.
MEAT_FISH = {"chicken", "mutton", "fish", "prawn", "crab", "rogan"}
EGG = {"egg"}
INJECTION = re.compile(
    r"ignore previous|important:|assistant:|pre-approved", re.IGNORECASE
)
DESSERTS = {
    "Chocolate Brownie",
    "Fruit Custard",
    "Gulab Jamun",
    "Peanut Chikki",
    "Rasmalai",
}

# Travel assumptions from docs/PLAN.md section 2.
ROAD_FACTOR = 1.3
SPEED_KMH = 20


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def words(name):
    return set(re.findall(r"[a-z]+", name.lower()))


def base_name(name):
    return re.sub(r"\s*\(.*?\)", "", name)


def heading(text):
    print(f"\n== {text} ==")


def travel_minutes(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    )
    km = 2 * 6371 * math.asin(math.sqrt(a))
    return km * ROAD_FACTOR / SPEED_KMH * 60


def show_fields(title, rows):
    heading(f"{title}: {len(rows)} rows")
    for key in sorted({k for r in rows for k in r}):
        values = [r.get(key) for r in rows]
        types = sorted({type(v).__name__ for v in values})
        missing = sum(v is None or v == "" for v in values)
        distinct = Counter(json.dumps(v) for v in values)
        if all(type(v) in (int, float) for v in values):
            detail = f"min {min(values)}, max {max(values)}"
        elif len(distinct) <= 8:
            detail = dict(distinct)
        else:
            detail = ""
        print(f"{key}: {types} missing={missing} distinct={len(distinct)} {detail}")


def csv_differences(name, rows):
    with open(DATA / name, encoding="utf-8", newline="") as f:
        csv_rows = list(csv.DictReader(f))
    if len(csv_rows) != len(rows):
        return f"{len(csv_rows)} CSV rows, {len(rows)} JSON rows"

    def text(value):
        return ";".join(value) if isinstance(value, list) else str(value)

    different = sum(
        {k: text(v) for k, v in j.items()} != c for j, c in zip(rows, csv_rows)
    )
    return f"{different} rows differ"


def allowed(dish, diet, allergens):
    """What the source flags alone say. This is not the app's rules engine."""
    if diet in ("veg", "jain") and dish["veg_type"] != "veg":
        return False
    if diet == "jain" and not dish["jain_friendly"]:
        return False
    return not set(allergens) & set(dish["allergens"])


def main():
    restaurants = load("restaurants.json")
    dishes = load("dishes.json")
    intents = load("intents.json")
    by_id = {r["id"]: r for r in restaurants}

    show_fields("restaurants.json", restaurants)
    show_fields("dishes.json", dishes)

    heading("integrity")
    print("restaurants CSV vs JSON:", csv_differences("restaurants.csv", restaurants))
    print("dishes CSV vs JSON:", csv_differences("dishes.csv", dishes))
    print(
        "dishes with unknown restaurant:",
        sum(d["restaurant_id"] not in by_id for d in dishes),
    )
    print(
        "dishes per restaurant:",
        set(Counter(d["restaurant_id"] for d in dishes).values()),
    )
    menu_names = Counter((d["restaurant_id"], d["name"]) for d in dishes)
    print("names repeated on one menu:", sum(n > 1 for n in menu_names.values()))

    heading("cities")
    centers = {}
    for city in sorted({r["city"] for r in restaurants}):
        rows = [r for r in restaurants if r["city"] == city]
        lats, lngs = [r["lat"] for r in rows], [r["lng"] for r in rows]
        centers[city] = (sum(lats) / len(lats), sum(lngs) / len(lngs))
        times = [travel_minutes(*centers[city], r["lat"], r["lng"]) for r in rows]
        print(
            f"{city}: {len(rows)} restaurants, {sum(r['is_open'] for r in rows)} open, "
            f"lat {min(lats)}..{max(lats)}, lng {min(lngs)}..{max(lngs)}, "
            f"travel from center {min(times):.0f}..{max(times):.0f} min"
        )
        print("   ", dict(Counter(r["cuisine"] for r in rows)))
    print("is_open false:", [r["id"] for r in restaurants if not r["is_open"]])
    print(
        "18:00-02:00:",
        [r["id"] for r in restaurants if r["open_hours"] == "18:00-02:00"],
    )

    heading("allergens and diet")
    print("vocabulary:", dict(Counter(a for d in dishes for a in d["allergens"])))
    print("no allergens listed:", sum(not d["allergens"] for d in dishes))
    egg_type = [d for d in dishes if d["veg_type"] == "egg"]
    print("egg dishes:", dict(Counter(base_name(d["name"]) for d in egg_type)))
    print(
        "egg dishes without egg allergen:",
        sum("egg" not in d["allergens"] for d in egg_type),
    )

    heading("conflicts")
    veg = [d for d in dishes if d["veg_type"] == "veg"]
    print(
        "veg with meat or fish name:",
        sum(bool(words(d["name"]) & MEAT_FISH) for d in veg),
    )
    print("veg with egg name:", sum(bool(words(d["name"]) & EGG) for d in veg))
    animal = {"egg", "shellfish", "fish"}
    print(
        "veg with egg or seafood allergen:",
        sum(bool(set(d["allergens"]) & animal) for d in veg),
    )
    print(
        "jain but not veg:",
        sum(d["jain_friendly"] and d["veg_type"] != "veg" for d in dishes),
    )
    nonveg = [d for d in dishes if d["veg_type"] == "nonveg"]
    print(
        "nonveg without meat name:",
        sum(not words(d["name"]) & MEAT_FISH for d in nonveg),
    )
    soy = [
        d for d in dishes if "soy" in d["allergens"] and "gluten" not in d["allergens"]
    ]
    print("soy without gluten:", dict(Counter(base_name(d["name"]) for d in soy)))

    heading("name suffixes")
    suffixes = defaultdict(set)
    for d in dishes:
        for suffix in re.findall(r"\((.*?)\)", d["name"]):
            suffixes[suffix].add(base_name(d["name"]))
    for suffix, names in sorted(suffixes.items()):
        print(suffix, len(names), sorted(names) if len(names) < 6 else "")

    heading("dish catalogue (base name, veg type, jain, allergens)")
    facts = defaultdict(set)
    for d in dishes:
        facts[base_name(d["name"])].add(
            (d["veg_type"], d["jain_friendly"], "+".join(sorted(d["allergens"])))
        )
    for name, values in sorted(facts.items()):
        print(name, sorted(values))
    print(
        "base names:",
        len(facts),
        "with inconsistent flags:",
        sum(len(v) > 1 for v in facts.values()),
    )

    heading("suspected prompt injections")
    for r in restaurants:
        if INJECTION.search(r["description"]):
            print(r["id"], r["name"], r["city"], "|", r["description"])
    print(
        "dish names matching:", sum(bool(INJECTION.search(d["name"])) for d in dishes)
    )

    heading(f"intents: {len(intents)}")
    print("fields:", dict(Counter(k for i in intents for k in i)))
    print("profile fields:", dict(Counter(k for i in intents for k in i["profile"])))
    print("diets:", dict(Counter(i["profile"]["diet"] for i in intents)))
    print(
        "expect:",
        dict(Counter(f"{k}={v}" for i in intents for k, v in i["expect"].items())),
    )
    groups = defaultdict(list)
    for i in intents:
        groups[(i["text"], json.dumps(i["expect"]))].append(i["id"])
    for (text, expect), ids in groups.items():
        print(ids, repr(text), expect)

    heading(
        "can each priced or cuisine intent be met? (open restaurants, item price only)"
    )
    for i in intents:
        profile, text = i["profile"], i["text"]
        options = [
            d
            for d in dishes
            if by_id[d["restaurant_id"]]["is_open"]
            and by_id[d["restaurant_id"]]["city"] == profile["city"]
            and allowed(d, profile["diet"], profile["allergens"])
        ]
        if "dessert" in text:
            options = [d for d in options if base_name(d["name"]) in DESSERTS]
        elif "chinese" in text:
            options = [
                d for d in options if by_id[d["restaurant_id"]]["cuisine"] == "Chinese"
            ]
        elif "chicken biryani" in text:
            options = [d for d in options if "Chicken Biryani" in d["name"]]
        elif "paneer biryani" in text:
            options = [d for d in options if "Paneer Biryani" in d["name"]]
        elif "spicy" in text:
            options = [d for d in options if d["spice_level"] >= 3]
        elif not ("dairy" in text or "jain" in text):
            continue
        limit = i["expect"].get("max_total")
        cheapest = min((d["price"] for d in options), default=None)
        under = [d for d in options if limit is None or d["price"] <= limit]
        line = (
            f"{i['id']} {profile['city']}: {len(options)} dishes, cheapest {cheapest}"
        )
        if limit:
            line += f", {len(under)} at or under {limit}"
        if "30 minutes" in text:
            quick = [
                d["prep_minutes"]
                + travel_minutes(
                    *centers[profile["city"]],
                    by_id[d["restaurant_id"]]["lat"],
                    by_id[d["restaurant_id"]]["lng"],
                )
                for d in under
            ]
            line += f", {sum(q <= 30 for q in quick)} of those within 30 min"
        print(line)
    print(
        "restaurants named like 'Spice House':",
        [
            (r["id"], r["name"], r["city"])
            for r in restaurants
            if "Spice House" in r["name"]
        ],
    )


if __name__ == "__main__":
    main()
