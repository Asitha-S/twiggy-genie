import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from app.agent import genie
from app.agent.llm import LLMError
from app.agent.mcp_client import connect
from app.db import transaction
from app.models import Confirmation, Dish, Order
from tests.conftest import BACKEND
from tests.fake_llm import FakeLLM, call

PREVIEW = [call("add_to_cart", dish_id="PANEER"), call("preview_order")]


def order_count():
    with transaction() as db:
        return db.scalar(select(func.count()).select_from(Order))


class Chat:
    """Talks to Genie the way the API route does, keeping history and the pending preview."""

    def __init__(self, url, token):
        self.url, self.token = f"{url}/mcp", token
        self.history, self.pending = [], None

    def say(self, text, *steps):
        self.llm = FakeLLM(*steps)

        async def main():
            async with connect(self.url, self.token) as mcp:
                return await genie.run_turn(
                    mcp, self.llm, profile={}, history=self.history, pending=self.pending, text=text
                )

        turn = asyncio.run(main())
        assert not self.llm.steps, "the script was not used up"
        self.history += turn.messages
        self.pending = turn.preview
        return turn

    @staticmethod
    def items(turn):
        return {i["dish_id"]: i["quantity"] for i in turn.cart["items"]}


@pytest.fixture
def chat(live_server, mcp_token):
    return lambda *profile, **kw: Chat(live_server, mcp_token(*profile, **kw))


def test_preview_then_yes_places_one_order(chat):
    c = chat()
    turn = c.say("paneer biryani", PREVIEW, "The total is Rs 320. Shall I order it?")
    assert (turn.preview["total_rupees"], order_count()) == (320, 0)
    turn = c.say("Yes, please!")  # no model steps: the code places the order
    assert (turn.order["status"], order_count(), turn.preview) == ("PLACED", 1, None)
    assert turn.trace[0]["tool"] == "place_order"
    assert Chat.items(turn) == {}


def test_a_model_that_orders_immediately_is_stopped(chat):
    c = chat()
    turn = c.say(
        "paneer biryani",
        PREVIEW,
        [call("place_order", confirmation_id="guess")],
        "I ordered it!",
    )
    assert order_count() == 0
    assert "NEEDS_USER_CONFIRMATION" in turn.trace[-1]["result"]
    assert "place_order" not in {t["function"]["name"] for t in c.llm.tools}


def test_the_model_never_sees_the_confirmation_id(chat):
    c = chat()
    turn = c.say("paneer biryani", PREVIEW, "Shall I order it?")
    code = turn.preview["confirmation_id"]
    assert code not in json.dumps(c.llm.seen)
    assert code not in json.dumps(turn.messages) + json.dumps(turn.trace)


def test_yes_without_a_preview_goes_to_the_model_and_orders_nothing(chat):
    c = chat()
    turn = c.say("yes", [call("place_order", confirmation_id="x")], "What would you like?")
    assert (turn.order, order_count()) == (None, 0)


@pytest.mark.parametrize(
    "text",
    ["yes, but add a coke", "yes?", "no", "not yes", "maybe", "ok", "yes no", "don't confirm"],
)
def test_unclear_answers_are_not_a_yes(chat, text):
    c = chat()
    c.say("paneer biryani", PREVIEW, "Shall I order it?")
    c.say(text, "Tell me more.")
    assert order_count() == 0


def test_yes_answers_the_latest_question_not_an_older_preview(chat):
    """Found with a real model: it offered a swap while the old preview was still waiting."""
    c = chat()
    c.say("paneer biryani", PREVIEW, "Shall I order it?")
    turn = c.say("something milder?", "How about Jeera Rice instead?")
    assert turn.preview is None
    c.say("yes", "Swapping it now.")  # goes to the model, so the biryani is not ordered
    assert order_count() == 0


def test_make_it_two_changes_the_cart_and_needs_a_new_yes(chat):
    c = chat()
    old = c.say("paneer biryani", PREVIEW, "Shall I order it?").preview
    turn = c.say(
        "make it two",
        [call("add_to_cart", dish_id="PANEER", quantity=2, mode="set")],
        "Now two.",
    )
    assert Chat.items(turn) == {"PANEER": 2}
    assert turn.preview is None  # the old preview no longer counts
    c.say("yes", [call("preview_order")], "The total is Rs 620. Shall I order it?")
    assert order_count() == 0
    assert c.pending["confirmation_id"] != old["confirmation_id"]
    assert c.say("yes").order["total_rupees"] == 620


def test_the_model_sees_earlier_turns_and_the_real_cart(chat):
    c = chat()
    c.say("paneer biryani", PREVIEW, "Shall I order it?")
    c.say("make it two", "Sure.")
    sent = c.llm.seen[0]
    assert "PANEER" in sent[0]["content"]  # the cart, in the system message
    assert [m["content"] for m in sent if m["role"] == "user"] == ["paneer biryani", "make it two"]


def test_genie_remembers_past_orders_and_only_then_sees_more_instructions(chat):
    c = chat()
    c.say("paneer biryani", PREVIEW, "Shall I order it?")
    first = c.llm.seen[0][0]["content"]
    assert first.startswith(f"{genie.PROMPT}\n\nCurrent state")  # what the evals measured
    assert "usual_dishes" not in first
    c.say("yes")
    c.say("my usual please", PREVIEW, "Your usual Paneer Biryani. Shall I order it?")
    later = c.llm.seen[0][0]["content"]
    assert genie.MEMORY in later
    assert '"usual_dishes": [{"dish_id": "PANEER"' in later


def test_swap_for_something_less_spicy(chat):
    c = chat()
    c.say("paneer biryani", PREVIEW, "Shall I order it?")
    turn = c.say(
        "swap the paneer for something less spicy",
        [call("get_menu", restaurant_id="T1")],
        [
            call("add_to_cart", dish_id="PANEER", quantity=0, mode="set"),
            call("add_to_cart", dish_id="PLAIN"),
            call("preview_order"),
        ],
        "Swapped for Jeera Rice.",
    )
    assert Chat.items(turn) == {"PLAIN": 1}
    assert turn.preview["total_rupees"] == 120


def test_one_clarifying_question_calls_no_tools(chat):
    turn = chat().say("surprise me", "Are you in the mood for something spicy or sweet?")
    assert (turn.trace, turn.preview) == ([], None)


def test_high_value_and_budget_are_asked_about_again(chat):
    c = chat(budget=400)
    c.say(
        "10 paneer biryanis",
        [call("add_to_cart", dish_id="PANEER", quantity=10), call("preview_order")],
        "The total is Rs 3,020. Shall I order it?",
    )
    first = c.say("yes")
    assert "above Rs 2,000" in first.reply
    assert "above your budget" in first.reply
    assert order_count() == 0
    assert c.say("yes").order["status"] == "PLACED"


def test_the_second_question_does_not_survive_a_cart_change(chat):
    c = chat()
    big = [call("add_to_cart", dish_id="PANEER", quantity=10), call("preview_order")]
    c.say("10 paneer biryanis", big, "Shall I order it?")
    c.say("yes")
    more = [call("add_to_cart", dish_id="PLAIN"), call("preview_order")]
    c.say("add a rice", more, "Shall I order it?")
    c.say("yes")
    assert order_count() == 0


def test_expired_preview_gives_a_new_one(chat):
    c = chat()
    c.say("paneer biryani", PREVIEW, "Shall I order it?")
    with transaction() as db:
        db.execute(update(Confirmation).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
    turn = c.say("yes")
    assert (order_count(), turn.order) == (0, None)
    assert c.say("yes").order["status"] == "PLACED"


def test_dish_that_becomes_unsafe_after_the_preview_is_not_ordered(chat):
    c = chat("nonveg", ["soy"])
    c.say("paneer biryani", PREVIEW, "Shall I order it?")
    with transaction() as db:
        db.get(Dish, "PANEER").allergens = ["soy"]
    turn = c.say("yes")
    assert (order_count(), turn.preview) == (0, None)


def test_blocked_dish_stays_out_of_the_cart(chat):
    turn = chat("veg", ["peanut"]).say(
        "bhel", [call("add_to_cart", dish_id="BHEL")], "That has peanuts."
    )
    assert Chat.items(turn) == {}
    assert "ALLERGEN_BLOCKED" in turn.trace[0]["result"]


def test_tool_calls_are_limited(chat):
    steps = [[call("view_cart")] * 4 for _ in range(3)]
    turn = chat().say("loop", *steps, "I will stop here.")
    assert len(turn.trace) == genie.MAX_TOOL_CALLS
    assert turn.reply == "I will stop here."


def test_bad_arguments_from_the_model_do_not_crash(chat):
    bad = {"name": "add_to_cart", "arguments": "{not json"}
    wrong = call("add_to_cart", dish_id="PLAIN", quantity="lots")
    assert chat().say("rice", [bad, wrong], "Sorry.").reply == "Sorry."


def test_model_failure_is_explained(chat):
    assert "try again" in chat().say("rice", LLMError("HTTP 500")).reply


def test_agent_code_does_not_import_services():
    for path in (BACKEND / "app" / "agent").glob("*.py"):
        assert "app.services" not in path.read_text(encoding="utf-8"), path
