"""Routes for the Genie page. Food data reaches the page and the agent only through /mcp."""

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated

from anyio.to_thread import run_sync
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agent import genie
from app.agent.llm import ChatLLM
from app.agent.mcp_client import connect
from app.api.routes import UserId
from app.config import settings
from app.db import transaction
from app.errors import AppError
from app.services import auth, chats

router = APIRouter(prefix="/api/chat")
logger = logging.getLogger(__name__)
NO_BUFFER = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
running = set()  # keeps streamed turns alive until they are saved


class ChatMessage(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


async def get_llm():
    if not (settings.llm_base_url and settings.llm_api_key and settings.llm_model):
        raise AppError("LLM_NOT_CONFIGURED", "Genie has no language model configured yet.")
    llm = ChatLLM()
    try:
        yield llm
    finally:
        await llm.aclose()


@asynccontextmanager
async def mcp_for(user_id: int):
    """Connect to our own /mcp as this user, with a token that lasts minutes, not weeks."""

    def issue() -> str:
        with transaction() as db:
            return auth.issue_token(db, user_id, "mcp", life=timedelta(minutes=10))

    def revoke() -> None:
        with transaction() as db:
            auth.revoke_token(db, token)

    token = await run_sync(issue)
    try:
        async with connect(f"http://127.0.0.1:{settings.port}/mcp", token) as mcp:
            yield mcp
    finally:
        await run_sync(revoke)


def public_preview(preview: dict | None) -> dict | None:
    """The page confirms by saying yes, so it never needs the confirmation ID."""
    return preview and {k: v for k, v in preview.items() if k != "confirmation_id"}


@router.get("")
async def state(user_id: UserId) -> dict:
    def load():
        with transaction() as db:
            conversation = chats.current(db, user_id)
            return chats.history(db, conversation.id), conversation.pending_preview

    history, pending = await run_sync(load)
    async with mcp_for(user_id) as mcp:
        cart_ok, cart = await mcp.call("view_cart")
        order_ok, order = await mcp.call("track_order")
    return {
        "messages": [
            {"role": m["role"], "text": m["content"]}
            for m in history
            if m["role"] in ("user", "assistant") and m["content"]
        ],
        "cart": cart if cart_ok else None,
        "preview": public_preview(pending),
        "order": order if order_ok else None,
    }


@router.post("")
async def send(
    body: ChatMessage, user_id: UserId, llm: Annotated[object, Depends(get_llm)]
) -> dict:
    return await take_turn(user_id, llm, body.message)


@router.post("/stream")
async def send_stream(body: ChatMessage, user_id: UserId) -> StreamingResponse:
    """The same turn, as events: each tool call, the reply as it is written, then the whole turn."""
    events = asyncio.Queue()

    async def work() -> None:
        try:
            async with asynccontextmanager(get_llm)() as llm:
                turn = await take_turn(user_id, llm, body.message, events.put_nowait)
            events.put_nowait({"type": "done", "turn": turn})
        except AppError as error:
            events.put_nowait({"type": "error", "error": error.as_dict()})
        except Exception:
            logger.exception("A streamed turn failed")
            sorry = {"code": "INTERNAL", "message": "Something went wrong. Please try again."}
            events.put_nowait({"type": "error", "error": sorry})
        events.put_nowait(None)

    # Its own task, so a closed browser tab cannot stop a turn halfway.
    task = asyncio.create_task(work())
    running.add(task)
    task.add_done_callback(running.discard)

    async def lines():
        while event := await events.get():
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(lines(), 200, NO_BUFFER, "text/event-stream")


async def take_turn(user_id: int, llm, text: str, on_event=None) -> dict:
    started = time.monotonic()

    def load():
        with transaction() as db:
            conversation = chats.current(db, user_id)
            pending = conversation.pending_preview
            # Confirming a preview uses no model, so the limit never blocks a waiting order.
            uses_model = not (pending and genie.is_yes(text))
            run_id = chats.reserve_run(db, user_id, conversation.id) if uses_model else None
            history = chats.history(db, conversation.id)
            return conversation.id, pending, run_id, history, auth.profile(db, user_id)

    conversation_id, pending, run_id, history, profile = await run_sync(load)
    profile.pop("email")  # the model does not need it
    async with mcp_for(user_id) as mcp:
        turn = await genie.run_turn(
            mcp,
            llm,
            profile=profile,
            history=history,
            pending=pending,
            text=text,
            on_event=on_event,
        )

    def save():
        with transaction() as db:
            chats.save_turn(
                db,
                conversation_id,
                turn.messages,
                turn.preview,
                run_id,
                model=llm.model,
                tool_calls=len(turn.trace),
                input_tokens=turn.input_tokens,
                output_tokens=turn.output_tokens,
                latency_ms=round((time.monotonic() - started) * 1000),
            )

    await run_sync(save)
    return {
        "reply": turn.reply,
        "trace": turn.trace,
        "cart": turn.cart,
        "preview": public_preview(turn.preview),
        "order": turn.order,
    }


@router.post("/reset", status_code=204)
def reset(user_id: UserId) -> None:
    """Start a new conversation. The cart stays."""
    with transaction() as db:
        chats.start(db, user_id)


@router.get("/order")
async def latest_order(user_id: UserId) -> dict | None:
    async with mcp_for(user_id) as mcp:
        ok, order = await mcp.call("track_order")
    return order if ok else None


@router.get("/order/events")
async def order_events(user_id: UserId) -> StreamingResponse:
    """Push the latest order each time its status changes, until it is delivered or cancelled."""
    order = await latest_order(user_id)
    if order is None:
        raise AppError("NOT_FOUND", "No order to follow yet.")
    return StreamingResponse(updates(user_id, order), 200, NO_BUFFER, "text/event-stream")


async def updates(user_id: int, order: dict | None):
    while order:
        yield f"data: {json.dumps(order)}\n\n"
        ahead = [datetime.fromisoformat(s["at"]) for s in order["timeline"] if not s["reached"]]
        if not ahead:
            return
        # The times are known, so the database can rest until the next one.
        while (left := (min(ahead) - datetime.now(UTC)).total_seconds()) > 0:
            await asyncio.sleep(min(left, 15))
            yield ": still here\n\n"  # keeps proxies from closing a quiet connection
        order = await latest_order(user_id)
