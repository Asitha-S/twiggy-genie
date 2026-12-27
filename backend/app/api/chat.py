"""Routes for the Genie page. Food data reaches the page and the agent only through /mcp."""

import time
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Annotated

from anyio.to_thread import run_sync
from fastapi import APIRouter, Depends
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
    started = time.monotonic()

    def load():
        with transaction() as db:
            conversation = chats.current(db, user_id)
            pending = conversation.pending_preview
            # Confirming a preview uses no model, so the limit never blocks a waiting order.
            uses_model = not (pending and genie.is_yes(body.message))
            run_id = chats.reserve_run(db, user_id, conversation.id) if uses_model else None
            history = chats.history(db, conversation.id)
            return conversation.id, pending, run_id, history, auth.profile(db, user_id)

    conversation_id, pending, run_id, history, profile = await run_sync(load)
    profile.pop("email")  # the model does not need it
    async with mcp_for(user_id) as mcp:
        turn = await genie.run_turn(
            mcp, llm, profile=profile, history=history, pending=pending, text=body.message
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
