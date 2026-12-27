import pytest
from sqlalchemy import func, select

from app.db import transaction
from app.models import Dish, Restaurant
from scripts.seed import DEFAULT, seed
from tests.conftest import BACKEND


def snapshot():
    with transaction() as db:
        return [
            [tuple(row) for row in db.execute(select(m.__table__).order_by(m.id))]
            for m in (Restaurant, Dish)
        ]


def test_seeding_twice_changes_nothing():
    before = snapshot()
    seed(BACKEND / "tests" / "data")
    assert snapshot() == before


def test_flags_and_inference_are_stored():
    with transaction() as db:
        assert db.get(Dish, "UNKNOWN").allergens is None
        assert db.get(Dish, "PLAIN").allergens == []
        assert db.get(Dish, "PLAIN").price_paise == 10_000
        assert "fish" in db.get(Dish, "FISH").inferred_allergens
        assert db.get(Dish, "EGGRICE").inferred_allergens == {"gluten": "soy, may contain wheat"}
        assert db.get(Dish, "LIAR").data_flags
        assert db.get(Restaurant, "T2").description_flagged
        assert not db.get(Restaurant, "T1").description_flagged


@pytest.mark.skipif(not DEFAULT.exists(), reason="the real dataset is not in this checkout")
def test_real_dataset_matches_the_data_notes():
    summary = seed(DEFAULT)
    assert summary["restaurants"] == 120
    assert summary["dishes"] == 3000
    assert summary["dishes with inferred allergens"] == 495
    assert summary["data flags"] == {}
    assert summary["flagged descriptions"] == [
        "R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118",
    ]  # fmt: skip
    with transaction() as db:
        assert db.scalar(select(func.count()).select_from(Dish)) == 3000 + 11
