import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.agent.llm import ChatLLM, LLMError
from app.agent.mcp_client import connect
from app.config import Settings, settings
from app.db import transaction
from app.errors import AppError
from app.models import AgentRun, AuthToken
from app.services import chats
from tests.fake_llm import FakeLLM, call

PREVIEW = [call("add_to_cart", dish_id="PANEER"), call("preview_order")]

# The HTTP routes


@pytest.fixture
def web(live_server, monkeypatch):
    """A logged-in browser session, and a way to script the model."""
    for name in ("llm_base_url", "llm_api_key", "llm_model"):
        monkeypatch.setattr(settings, name, "http://fake")
    signup = {"email": "g@example.com", "password": "long enough", "diet": "veg", "city": "Alpha"}
    with httpx.Client(base_url=live_server, timeout=30) as http:
        assert http.post("/api/auth/signup", json=signup).status_code == 201

        def say(text, *steps):
            monkeypatch.setattr("app.api.chat.ChatLLM", lambda: FakeLLM(*steps))
            return http.post("/api/chat", json={"message": text})

        yield http, say


def test_page_flow_over_http(web):
    http, say = web
    turn = say("paneer biryani", PREVIEW, "Shall I order it?").json()
    assert turn["preview"]["total_rupees"] == 320
    assert "confirmation_id" not in turn["preview"]
    state = http.get("/api/chat").json()
    assert (len(state["messages"]), state["order"]) == (2, None)
    assert say("yes").json()["order"]["status"] == "PLACED"
    assert http.get("/api/chat").json()["order"]["status"] == "PLACED"
    with transaction() as db:
        run = db.scalars(select(AgentRun)).one()  # the yes used no model
        assert run.model == "fake"
        assert (run.tool_calls, run.input_tokens) == (2, 20)
        live = select(func.count()).select_from(AuthToken)
        live = live.where(AuthToken.purpose == "mcp", AuthToken.revoked_at.is_(None))
        assert db.scalar(live) == 0  # Genie's short tokens are all revoked


def test_chat_needs_a_login(live_server):
    assert httpx.post(f"{live_server}/api/chat", json={"message": "hi"}).status_code == 401
    assert httpx.get(f"{live_server}/api/chat").status_code == 401


def test_user_limit_has_a_clear_message_and_never_blocks_a_yes(web, monkeypatch):
    _, say = web
    monkeypatch.setattr(settings, "genie_turns_per_user", 1)
    say("paneer biryani", PREVIEW, "Shall I order it?")
    refused = say("hello")
    assert (refused.status_code, refused.json()["code"]) == (429, "DAILY_LIMIT")
    assert "1 Genie messages for today" in refused.json()["message"]
    assert say("yes").json()["order"]["status"] == "PLACED"


def test_total_limit_covers_all_users_and_resets_at_midnight_ist(make_user, monkeypatch):
    monkeypatch.setattr(settings, "genie_turns_total", 2)
    users = [make_user() for _ in range(3)]
    before = datetime(2026, 12, 27, 18, 29, tzinfo=UTC)  # 11:59 PM IST

    def reserve(user_id, now):
        with transaction() as db:
            chats.reserve_run(db, user_id, chats.current(db, user_id).id, now)

    reserve(users[0], before)
    reserve(users[1], before)
    with pytest.raises(AppError, match="all users together"):
        reserve(users[2], before)
    reserve(users[2], before + timedelta(minutes=2))


def test_genie_limits_never_apply_to_mcp(live_server, mcp_token, monkeypatch):
    monkeypatch.setattr(settings, "genie_turns_per_user", 0)
    monkeypatch.setattr(settings, "genie_turns_total", 0)

    async def main():
        async with connect(f"{live_server}/mcp", mcp_token()) as mcp:
            return [await mcp.call("view_cart") for _ in range(5)]

    assert all(ok for ok, _ in asyncio.run(main()))


def test_genie_without_a_model_says_so(web, monkeypatch):
    http, _ = web
    monkeypatch.setattr(settings, "llm_api_key", "")
    response = http.post("/api/chat", json={"message": "hi"})
    assert (response.status_code, response.json()["code"]) == (503, "LLM_NOT_CONFIGURED")


# The adapter


def adapter(monkeypatch, *responses):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    monkeypatch.setattr(settings, "llm_base_url", "https://llm.example/v1")
    left = list(responses)

    def answer(request):
        assert request.url == "https://llm.example/v1/chat/completions"
        status, body = left.pop(0)
        return httpx.Response(status, json=body)

    return ChatLLM(httpx.MockTransport(answer)), left


async def _no_sleep(_):
    pass


GOOD = {
    "choices": [{"message": {"role": "assistant", "content": "hi"}}],
    "usage": {"prompt_tokens": 7, "completion_tokens": 2, "cost": 0.001},
}


def test_adapter_retries_then_reads_usage(monkeypatch):
    llm, left = adapter(monkeypatch, (429, {}), (500, {}), (200, GOOD))
    reply = asyncio.run(llm.complete([], []))
    assert (reply.message["content"], reply.input_tokens, reply.cost_usd) == ("hi", 7, 0.001)
    assert left == []


@pytest.mark.parametrize("trouble", [429, 503, "hangs"])
def test_adapter_moves_to_the_backup_model(monkeypatch, trouble):
    asked = []

    def answer(request):
        asked.append(json.loads(request.content)["model"])
        if asked[-1] == "backup":
            return httpx.Response(200, json=GOOD)
        if trouble == "hangs":
            raise httpx.ReadTimeout("too slow")
        return httpx.Response(trouble)

    monkeypatch.setattr(settings, "llm_model", "main")
    monkeypatch.setattr(settings, "llm_backup_model", "backup")
    llm = ChatLLM(httpx.MockTransport(answer))
    for _ in range(2):  # it stays on the backup for the rest of the turn
        assert asyncio.run(llm.complete([], [])).message["content"] == "hi"
    assert asked == ["main", "backup", "backup"]


def test_adapter_does_not_retry_a_bad_key(monkeypatch):
    llm, left = adapter(monkeypatch, (401, {}), (200, GOOD))
    with pytest.raises(LLMError, match="401"):
        asyncio.run(llm.complete([], []))
    assert len(left) == 1


@pytest.mark.parametrize("pasted", ["key-123\n", "  key-123 ", '"key-123"\r\n'])
def test_stray_characters_around_a_pasted_key_are_removed(monkeypatch, pasted):
    monkeypatch.setenv("LLM_API_KEY", pasted)
    assert Settings().llm_api_key == "key-123"


def test_a_failed_model_call_logs_the_reason_but_never_the_key(monkeypatch, caplog):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)

    def refuse(request):  # what httpx raises for a key with a line break in it
        raise httpx.LocalProtocolError("Illegal header value b'Bearer secret-key\\n'")

    llm = ChatLLM(httpx.MockTransport(refuse))
    with pytest.raises(LLMError, match="LocalProtocolError"):
        asyncio.run(llm.complete([], []))
    assert "LocalProtocolError" in caplog.text
    assert "secret-key" not in caplog.text


# Live order tracking


def test_order_updates_are_pushed_until_delivery(web, monkeypatch):
    http, say = web
    say("paneer biryani", PREVIEW, "Shall I order it?")
    order_id = say("yes").json()["order"]["order_id"]
    monkeypatch.setattr(settings, "sim_speed", 600)  # one simulated minute is 0.1 seconds
    with http.stream("GET", "/api/chat/order/events") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = [line for line in response.iter_lines() if line.startswith("data: ")]
    events = [json.loads(line.removeprefix("data: ")) for line in lines]
    statuses = [event["status"] for event in events]
    every = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert statuses == every[every.index(statuses[0]) :]  # in order, no repeats, then it ends
    assert len(statuses) >= 3
    assert {event["order_id"] for event in events} == {order_id}


def test_order_updates_need_a_login_and_an_order(web, live_server):
    http, _ = web
    assert httpx.get(f"{live_server}/api/chat/order/events").status_code == 401
    assert http.get("/api/chat/order/events").status_code == 404
