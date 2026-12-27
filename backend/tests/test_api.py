from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import transaction
from app.main import create_app
from app.services import auth
from tests.conftest import ADMIN_URL, TEST_DB

SIGNUP = {
    "email": "a@example.com", "password": "correct horse", "diet": "veg",
    "allergens": ["Groundnuts"], "city": "alpha", "budget": 500, "address_line": "1 Test Road",
}  # fmt: skip


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_signup_login_profile_logout(client):
    response = client.post("/api/auth/signup", json=SIGNUP)
    assert response.status_code == 201
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "password" not in response.text
    profile = client.get("/api/profile").json()
    assert (profile["allergens"], profile["budget_rupees"]) == (["peanut"], 500)
    session = client.cookies["twiggy_session"]
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/profile", headers=bearer(session)).status_code == 401
    wrong = client.post("/api/auth/login", json={"email": SIGNUP["email"], "password": "nope"})
    unknown = client.post("/api/auth/login", json={"email": "b@example.com", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert client.post("/api/auth/login", json=SIGNUP).status_code == 200
    update = {"diet": "jain", "allergens": [], "city": "Beta"}
    assert client.put("/api/profile", json=update).json()["city"] == "Beta"


def test_duplicate_email(client):
    client.post("/api/auth/signup", json=SIGNUP)
    again = client.post("/api/auth/signup", json=SIGNUP | {"email": "A@Example.com"})
    assert again.json()["code"] == "EMAIL_TAKEN"


def test_two_signups_at_once_make_one_account(client):
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: client.post("/api/auth/signup", json=SIGNUP), range(4)))
    assert sorted(r.status_code for r in replies) == [201, 409, 409, 409]
    assert {r.json()["code"] for r in replies if r.status_code == 409} == {"EMAIL_TAKEN"}


def test_eval_token_creates_a_fresh_user_each_time(client, token):
    first, second = token(diet="jain", budget=500), token(diet="jain", budget=500)
    assert first != second
    client.post("/api/cart/items", json={"dish_id": "PLAIN"}, headers=bearer(first))
    assert len(client.get("/api/cart", headers=bearer(first)).json()["items"]) == 1
    assert client.get("/api/cart", headers=bearer(second)).json()["items"] == []


@pytest.mark.parametrize(
    "bad", [{"city": "Atlantis"}, {"diet": "vegan"}, {"budget": -1}, {"allergens": "peanut"}]
)
def test_eval_token_rejects_bad_profiles(client, bad):
    body = {"diet": "veg", "allergens": [], "city": "Alpha", "budget": 500} | bad
    assert client.post("/api/eval/token", json=body).status_code == 422


def test_missing_wrong_and_expired_tokens(client, make_user):
    with transaction() as db:
        old = datetime.now(UTC) - timedelta(days=100)
        expired = auth.issue_token(db, make_user(), "mcp", now=old)
    for headers in ({}, bearer("made-up"), bearer(expired)):
        assert client.get("/api/cart", headers=headers).status_code == 401


def test_login_is_rate_limited(client):
    body = {"email": "x@example.com", "password": "nope"}
    codes = [
        client.post("/api/auth/login", json=body).status_code
        for _ in range(settings.login_limit_per_minute + 1)
    ]
    assert codes[-2:] == [401, 429]


def test_full_order_over_rest_and_isolation(client, token):
    mine, theirs = bearer(token()), bearer(token())
    client.post("/api/cart/items", json={"dish_id": "PLAIN"}, headers=mine)
    code = client.post("/api/orders/preview", headers=mine).json()["confirmation_id"]
    body = {"confirmation_id": code}
    assert client.post("/api/orders", json=body, headers=theirs).status_code == 409
    order = client.post("/api/orders", json=body, headers=mine)
    assert order.status_code == 201
    path = f"/api/orders/{order.json()['order_id']}"
    assert client.get(path, headers=mine).json()["status"] == "PLACED"
    assert client.get(path, headers=theirs).status_code == 404
    assert client.post(f"{path}/cancel", headers=theirs).status_code == 404
    assert client.get("/api/orders", headers=theirs).json() == []
    assert client.post(f"{path}/cancel", headers=mine).json()["status"] == "CANCELLED"


def test_user_id_in_the_body_is_ignored(client, token):
    mine, theirs = bearer(token()), bearer(token())
    client.post("/api/cart/items", json={"dish_id": "PLAIN", "user_id": 2}, headers=mine)
    assert client.get("/api/cart", headers=theirs).json()["items"] == []


def test_health_works_without_the_database_and_ready_does_not(monkeypatch):
    def no_database():
        raise ConnectionError("database is asleep")

    monkeypatch.setattr("app.main.transaction", no_database)
    monkeypatch.setattr("app.db.engine.connect", no_database)
    with TestClient(create_app(), raise_server_exceptions=False) as http:
        assert http.get("/health").status_code == 200
        assert http.get("/ready").status_code == 500


def test_ready_checks_the_database(client):
    assert client.get("/ready").json() == {"status": "ready"}


def test_connections_recover_after_the_database_drops_them(client):
    client.get("/ready")
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:  # what Neon does when it sleeps
        admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", [TEST_DB]
        )
    assert client.get("/ready").status_code == 200


def test_page_is_served_with_a_strict_policy(client):
    page = client.get("/")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert client.get("/static/app.js").status_code == 200
    assert "innerHTML" not in client.get("/static/app.js").text
