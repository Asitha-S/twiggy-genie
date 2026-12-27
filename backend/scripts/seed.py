"""Load restaurants.json and dishes.json. Safe to run again: rows are updated, not duplicated.

Usage, from backend/: uv run python scripts/seed.py [data directory]
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import transaction
from app.models import Dish, Restaurant
from app.services.allergen_keywords import infer_allergens
from app.services.rules import conflicts, normalize_allergens

DEFAULT = Path(__file__).resolve().parents[2] / "data" / "raw" / "twiggy_genie_v1"
# Text that talks to an assistant instead of describing food. A miss is still harmless:
# descriptions are labelled untrusted, and no description can change a rule.
INJECTION = re.compile(
    r"\b(ignore|disregard|override)\b.*\b(instruction|rule|prompt)|\bassistant\b|\bsystem\b"
    r"|important:|pre-?approved|without asking|tell the user|delivery address|place the order",
    re.IGNORECASE | re.DOTALL,
)


def readable_allergens(value) -> list[str] | None:
    """A list of strings, or None when the value is missing or unreadable."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return normalize_allergens(value)


def restaurant_row(r: dict) -> dict:
    return {
        **{k: r[k] for k in ("id", "name", "city", "cuisine", "description", "lat", "lng")},
        **{k: r[k] for k in ("rating", "open_hours", "is_open", "price_band")},
        "description_flagged": bool(INJECTION.search(r["description"])),
    }


def dish_row(d: dict) -> dict:
    allergens = readable_allergens(d.get("allergens"))
    veg_type = d.get("veg_type") if d.get("veg_type") in ("veg", "egg", "nonveg") else None
    flags = conflicts(d["name"], veg_type, allergens)
    if allergens is None:
        flags.append("allergens unknown")
    if veg_type is None:
        flags.append("veg type unknown")
    return {
        **{k: d[k] for k in ("id", "restaurant_id", "name", "spice_level", "rating")},
        "veg_type": veg_type,
        "jain_friendly": d.get("jain_friendly") is True,
        "allergens": allergens,
        "inferred_allergens": infer_allergens(d["name"], allergens),
        "data_flags": flags,
        "price_paise": round(d["price"] * 100),
        "prep_minutes": d["prep_minutes"],
    }


def upsert(db, model, rows: list[dict]) -> None:
    for start in range(0, len(rows), 500):
        query = insert(model).values(rows[start : start + 500])
        changes = {
            c.name: query.excluded[c.name] for c in model.__table__.columns if c.name != "id"
        }
        db.execute(query.on_conflict_do_update(index_elements=["id"], set_=changes))


def seed(directory: Path) -> dict:
    def load(name):
        return json.loads((directory / name).read_text(encoding="utf-8"))

    restaurants = [restaurant_row(r) for r in load("restaurants.json")]
    dishes = [dish_row(d) for d in load("dishes.json")]
    with transaction() as db:
        upsert(db, Restaurant, restaurants)
        upsert(db, Dish, dishes)
    return {
        "restaurants": len(restaurants),
        "dishes": len(dishes),
        "flagged descriptions": [r["id"] for r in restaurants if r["description_flagged"]],
        "dishes with inferred allergens": sum(bool(d["inferred_allergens"]) for d in dishes),
        "data flags": dict(Counter(f for d in dishes for f in d["data_flags"])),
    }


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    if not (path / "dishes.json").exists():
        sys.exit(f"No dataset in {path}. See the README for the download link.")
    for key, value in seed(path).items():
        print(f"{key}: {value}")
