import os
import socket
import threading
import time
from pathlib import Path

import psycopg
import pytest
import uvicorn

ADMIN_URL = os.environ.get("TEST_ADMIN_URL", "postgresql://twiggy:twiggy@127.0.0.1:5432/twiggy")
# A different name per run lets test files run side by side.
TEST_DB = os.environ.get("TEST_DB_NAME", "twiggy_test")
# Set before the app is imported, so tests can never touch a real database.
os.environ["DATABASE_URL"] = ADMIN_URL.rsplit("/", 1)[0] + f"/{TEST_DB}"
os.environ["SIM_SPEED"] = "1"
os.environ["BASE_URL"] = "http://127.0.0.1:8000"

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import settings
from app.db import engine, transaction
from app.main import create_app
from app.services import auth, rate_limit
from scripts.seed import seed

BACKEND = Path(__file__).parents[1]


@pytest.fixture(scope="session", autouse=True)
def database():
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    config = Config(BACKEND / "alembic.ini")
    config.set_main_option("script_location", str(BACKEND / "migrations"))
    command.upgrade(config, "head")
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def fresh_data(database):
    with transaction() as db:
        db.execute(text("TRUNCATE users, orders, dishes, restaurants RESTART IDENTITY CASCADE"))
    seed(BACKEND / "tests" / "data")
    rate_limit._hits.clear()


@pytest.fixture
def make_user():
    def make(diet="nonveg", allergens=(), city="Alpha", budget=None) -> int:
        with transaction() as db:
            return auth.create_user(
                db, diet=diet, allergens=list(allergens), city=city, budget=budget
            ).id

    return make


@pytest.fixture
def client():
    with TestClient(create_app(), base_url="http://127.0.0.1:8000") as test_client:
        yield test_client


@pytest.fixture
def token(client):
    def make(**profile) -> str:
        body = {"diet": "nonveg", "allergens": [], "city": "Alpha"} | profile
        response = client.post("/api/eval/token", json=body)
        assert response.status_code == 200, response.text
        return response.json()["token"]

    return make


@pytest.fixture
def live_server(database, monkeypatch):
    """A real HTTP server, because host checks and MCP sessions need one. Returns its URL."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(settings, "port", port)  # Genie calls /mcp on this port
    server = uvicorn.Server(uvicorn.Config(create_app(), port=port, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join()


@pytest.fixture
def mcp_token(make_user):
    def make(*args, **kwargs) -> str:
        user_id = make_user(*args, **kwargs)
        with transaction() as db:
            return auth.issue_token(db, user_id, "mcp")

    return make
