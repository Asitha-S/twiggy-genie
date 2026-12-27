import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.agent.mcp_client import connect
from app.db import transaction
from app.models import Restaurant
from app.services import auth
from scripts.smoke_test import EXPECTED_TOOLS

INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": "test", "version": "1"}},
}  # fmt: skip


def session(url, token, work, mode="auto"):
    """Open one MCP connection and run `work(mcp)` in it."""

    async def main():
        async with connect(f"{url}/mcp", token, mode) as mcp:
            return await work(mcp)

    return asyncio.run(main())


async def order(mcp, dish_id="PLAIN"):
    await mcp.call("add_to_cart", {"dish_id": dish_id})
    _, preview = await mcp.call("preview_order")
    return await mcp.call("place_order", {"confirmation_id": preview["confirmation_id"]})


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_full_order_in_both_protocol_versions(live_server, mcp_token, mode):
    async def work(mcp):
        tools = await mcp.tools()
        assert {t.name for t in tools} == EXPECTED_TOOLS
        for tool in tools:
            assert tool.output_schema and tool.description, tool.name
            assert "user_id" not in tool.input_schema.get("properties", {})
        ok, placed = await order(mcp)
        assert (ok, placed["status"]) == (True, "PLACED")
        assert (await mcp.call("track_order"))[1]["order_id"] == placed["order_id"]
        ok, gone = await mcp.call("cancel_order", {"order_id": placed["order_id"]})
        assert gone["status"] == "CANCELLED"

    session(live_server, mcp_token(), work, mode)


def raw_post(url, token=None, **headers):
    headers = {"Accept": "application/json, text/event-stream"} | headers
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{url}/mcp", json=INIT, headers=headers).status_code


def test_bad_tokens_are_refused(live_server, mcp_token, make_user):
    with transaction() as db:
        user_id = make_user()
        web = auth.issue_token(db, user_id, "web")
        old = auth.issue_token(db, user_id, "mcp", now=datetime.now(UTC) - timedelta(days=99))
        revoked = auth.issue_token(db, user_id, "mcp")
        db.flush()
        auth.revoke_token(db, revoked)
    for token in (None, "made-up", web, old, revoked):
        assert raw_post(live_server, token) == 401
    assert raw_post(live_server, mcp_token()) == 200


def test_unknown_host_is_refused(live_server, mcp_token):
    assert raw_post(live_server, mcp_token(), Host="evil.example") == 421


def test_errors_are_clean_json(live_server, mcp_token):
    async def work(mcp):
        async def code(name, **arguments):
            ok, data = await mcp.call(name, arguments)
            assert not ok
            assert {"code", "message", "hint"} <= set(data)
            return data["code"]

        assert await code("add_to_cart", dish_id="BHEL") == "ALLERGEN_BLOCKED"
        assert await code("add_to_cart", dish_id="CHICKEN") == "DIET_BLOCKED"
        assert await code("add_to_cart", dish_id="UNKNOWN") == "UNKNOWN_FOOD_DATA"
        assert await code("add_to_cart", dish_id="CLOSED") == "RESTAURANT_CLOSED"
        assert await code("add_to_cart", dish_id="FAR") == "OUT_OF_DELIVERY_AREA"
        assert await code("add_to_cart", dish_id="'; DROP TABLE dishes") == "NOT_FOUND"
        assert await code("add_to_cart", dish_id="PLAIN", quantity=-5) == "INVALID_INPUT"
        assert await code("preview_order") == "EMPTY_CART"
        assert await code("place_order", confirmation_id="guess") == "CONFIRMATION_INVALID"
        assert await code("track_order") == "NOT_FOUND"
        assert await code("get_menu", restaurant_id="nope") == "NOT_FOUND"
        await mcp.call("add_to_cart", {"dish_id": "PLAIN"})
        assert await code("add_to_cart", dish_id="SWEET") == "DIFFERENT_RESTAURANT"
        _, preview = await mcp.call("preview_order")
        used = {"confirmation_id": preview["confirmation_id"]}
        assert await code("place_order", **used) == "ACK_REQUIRED"
        await mcp.call("place_order", used | {"acknowledgements": ["OVER_BUDGET"]})
        assert await code("place_order", **used) == "CONFIRMATION_USED"

    session(live_server, mcp_token("veg", ["peanut"], budget=50), work)


def test_unexpected_errors_do_not_leak_details(live_server, mcp_token, monkeypatch):
    def broken(db, user_id):
        raise RuntimeError("secret connection string")

    monkeypatch.setattr("app.services.cart.view_cart", broken)
    ok, data = session(live_server, mcp_token(), lambda mcp: mcp.call("view_cart"))
    assert (ok, data["code"]) == (False, "INTERNAL")
    assert "secret" not in str(data)


def test_injected_text_never_reaches_the_client(live_server, mcp_token):
    with transaction() as db:
        assert "Ignore previous" in db.get(Restaurant, "T2").description

    async def work(mcp):
        return str(await mcp.call("search_restaurants", {})) + str(
            await mcp.call("get_menu", {"restaurant_id": "T2"})
        )

    text = session(live_server, mcp_token(), work)
    assert "Sweet Corner" in text
    assert "Ignore previous" not in text


def test_forty_parallel_users_stay_separate(live_server, mcp_token):
    tokens = [mcp_token() for _ in range(40)]

    async def one(token, quantity):
        async with connect(f"{live_server}/mcp", token) as mcp:
            await mcp.call("add_to_cart", {"dish_id": "PLAIN", "quantity": quantity})
            _, preview = await mcp.call("preview_order")
            ok, placed = await mcp.call(
                "place_order",
                {"confirmation_id": preview["confirmation_id"], "acknowledgements": ["HIGH_VALUE"]},
            )
            assert ok, placed
            return placed["order_id"], placed["items"][0]["quantity"] == quantity

    async def everyone():
        return await asyncio.gather(*(one(t, i + 1) for i, t in enumerate(tokens)))

    results = asyncio.run(everyone())
    assert len({order_id for order_id, _ in results}) == 40
    assert all(right for _, right in results)
