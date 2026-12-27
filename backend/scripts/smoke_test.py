"""Get a token, connect over MCP and complete an order.

Usage, from backend/: uv run python scripts/smoke_test.py https://your-app.example
"""

import asyncio
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.agent.mcp_client import connect

EXPECTED_TOOLS = {
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
}  # fmt: skip
started = time.monotonic()


def step(passed: bool, text: str) -> None:
    print(
        f"[{'PASS' if passed else 'FAIL'}] {time.monotonic() - started:5.1f}s  {text}", flush=True
    )
    if not passed:
        sys.exit(1)


async def main(base: str) -> None:
    # The first call can be slow if the host was asleep.
    async with httpx.AsyncClient(base_url=base, timeout=120) as http:
        step((await http.get("/health")).status_code == 200, f"{base}/health")
        step((await http.get("/ready")).status_code == 200, f"{base}/ready, database reachable")
        profile = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
        response = await http.post("/api/eval/token", json=profile)
        step(response.status_code == 200, f"POST /api/eval/token -> {response.status_code}")
        token = response.json()["token"]
        step((await http.post("/mcp", json={})).status_code == 401, "/mcp without a token -> 401")

    async with connect(f"{base}/mcp", token) as mcp:
        names = {tool.name for tool in await mcp.tools()}
        step(names == EXPECTED_TOOLS, f"connected over MCP, {len(names)} tools listed")

        ok, found = await mcp.call("search_restaurants", {"max_price": 300})
        step(ok and bool(found["restaurants"]), f"search: {found.get('total_matches')} restaurants")
        dish = found["restaurants"][0]["dishes"][0]

        ok, error = await mcp.call("place_order", {"confirmation_id": "made-up"})
        step(not ok and error["code"] == "CONFIRMATION_INVALID", "made-up confirmation refused")

        ok, cart = await mcp.call("add_to_cart", {"dish_id": dish["dish_id"]})
        step(ok, f"add {dish['name']}: total Rs {cart.get('total_rupees')}")
        ok, preview = await mcp.call("preview_order")
        step(ok, f"preview: Rs {preview.get('total_rupees')}, ETA {preview.get('eta_minutes')} min")

        arguments = {
            "confirmation_id": preview["confirmation_id"],
            "acknowledgements": preview["required_acknowledgements"],
        }
        ok, order = await mcp.call("place_order", arguments)
        step(ok, f"order {order.get('order_id')}: {order.get('status')}")
        ok, error = await mcp.call("place_order", arguments)
        step(not ok and error["code"] == "CONFIRMATION_USED", "same confirmation refused")
        ok, tracked = await mcp.call("track_order")
        step(ok and tracked["order_id"] == order["order_id"], f"track: {tracked.get('status')}")
        ok, done = await mcp.call("cancel_order", {"order_id": order["order_id"]})
        step(ok and done["status"] == "CANCELLED", f"cancel: {done.get('status')}")
    print("Smoke test passed.")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1].rstrip("/")))
