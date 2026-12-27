"""Stores Genie conversations and enforces the daily limits."""

from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import AppError
from app.models import AgentRun, Conversation, Message
from app.services.orders import IST


def current(db: Session, user_id: int) -> Conversation:
    """The user's newest conversation, created if there is none."""
    query = select(Conversation).where(Conversation.user_id == user_id)
    found = db.scalar(query.order_by(Conversation.id.desc()).limit(1))
    return found or start(db, user_id)


def start(db: Session, user_id: int) -> Conversation:
    conversation = Conversation(user_id=user_id)
    db.add(conversation)
    db.flush()
    return conversation


def history(db: Session, conversation_id: int) -> list[dict]:
    """The newest 100 messages, oldest first."""
    query = select(Message.body).where(Message.conversation_id == conversation_id)
    return list(db.scalars(query.order_by(Message.id.desc()).limit(100)))[::-1]


def reserve_run(
    db: Session, user_id: int, conversation_id: int, now: datetime | None = None
) -> int:
    """Count this model turn against both daily limits, or refuse it. Days follow IST."""
    db.execute(text("SELECT pg_advisory_xact_lock(1)"))  # one at a time, so counts stay exact
    now = now or datetime.now(UTC)
    midnight = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    today = (
        select(func.count())
        .select_from(AgentRun)
        .join(Conversation, Conversation.id == AgentRun.conversation_id)
        .where(AgentRun.created_at >= midnight)
    )
    if db.scalar(today.where(Conversation.user_id == user_id)) >= settings.genie_turns_per_user:
        raise AppError(
            "DAILY_LIMIT",
            f"You have used your {settings.genie_turns_per_user} Genie messages for today.",
            "Your cart is saved. Come back after midnight IST, or order through the MCP server.",
        )
    if db.scalar(today) >= settings.genie_turns_total:
        raise AppError(
            "DAILY_LIMIT",
            "Genie has reached its message limit for today, for all users together.",
            "Your cart is saved. Come back after midnight IST, or order through the MCP server.",
        )
    run = AgentRun(
        conversation_id=conversation_id,
        model=settings.llm_model,
        tool_calls=0,
        input_tokens=0,
        output_tokens=0,
        latency_ms=0,
        created_at=now,
    )
    db.add(run)
    db.flush()
    return run.id


def save_turn(
    db: Session,
    conversation_id: int,
    messages: list[dict],
    pending_preview: dict | None,
    run_id: int | None,
    **usage: int | str,
) -> None:
    conversation = db.get_one(Conversation, conversation_id)
    conversation.pending_preview = pending_preview
    db.add_all(Message(conversation_id=conversation_id, body=body) for body in messages)
    if run_id is not None:
        run = db.get_one(AgentRun, run_id)
        for name, value in usage.items():
            setattr(run, name, value)
