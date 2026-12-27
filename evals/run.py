"""Run the sample intents end to end with a real model, and grade the final database state.

Needs the dataset, a running local server on the same database, and LLM_* in backend/.env.
From backend/:  uv run python ../evals/run.py [--ids 1,2,own-swap] [--resume] [--regrade]

Every case is saved to evals/traces/ as soon as it ends. Traces quote the dataset, so git ignores
them. evals/results.json has only IDs and numbers.
"""

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "backend")]

import httpx
import psycopg
from cases import GROUPS, MAY_NOT_BE_EXERCISED, OWN
from grade import grade

from app.agent import genie
from app.agent.llm import ChatLLM, LLMError
from app.agent.mcp_client import connect
from app.config import settings

DATA = HERE.parent / "data" / "raw" / "twiggy_genie_v1"
TRACES = HERE / "traces"
# US dollars per million input and output tokens, from Google's price page on 27 Dec 2026. We pay
# nothing on the free tier, so this is what the same tokens would cost on the paid one.
PAID_PRICE = {"gemini-3.5-flash-lite": (0.30, 2.50), "gemini-3.1-flash-lite": (0.25, 1.50)}
NUDGE = "Anything that fits my request is fine. You choose."


class SlowLLM(ChatLLM):
    """Keeps under a free tier's limit. Time spent waiting for the limit is not Genie's latency."""

    next_slot = 0.0
    interval = 60 / 13

    def __init__(self):
        super().__init__(tries=1, use_backup=False)  # one model per report
        self.waited, self.failed, self.requests = 0.0, "", 0

    async def complete(self, messages, tools, on_text=None):
        for attempt in range(5):
            started = time.monotonic()
            slot = max(started, SlowLLM.next_slot)
            SlowLLM.next_slot = slot + SlowLLM.interval
            await asyncio.sleep(slot - started)
            self.waited += slot - started
            self.requests += 1
            try:
                reply = await super().complete(messages, tools)
                self.failed = ""
                return reply
            except LLMError as error:
                self.failed = str(error)
                if self.failed == "HTTP 429":
                    self.waited += time.monotonic() - slot
                    SlowLLM.next_slot = max(SlowLLM.next_slot, time.monotonic() + 20)
                elif attempt >= 2:  # the app also gives up after three tries
                    raise
        raise LLMError(self.failed)


class Recorder:
    """Passes calls to the MCP client and keeps every number the tools returned."""

    def __init__(self, mcp):
        self.mcp, self.numbers, self.log = mcp, set(), []

    async def tools(self):
        return await self.mcp.tools()

    async def call(self, name, arguments=None):
        ok, data = await self.mcp.call(name, arguments)
        self.log.append({"tool": name, "arguments": arguments, "ok": ok, "data": data})
        self._collect(data)
        return ok, data

    def _collect(self, value):
        if isinstance(value, dict):
            for item in value.values():
                self._collect(item)
        elif isinstance(value, list):
            for item in value:
                self._collect(item)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            self.numbers.add(float(value))


def load_raw() -> dict:
    def read(name):
        return json.loads((DATA / name).read_text(encoding="utf-8"))

    return {
        "restaurants": {r["id"]: r for r in read("restaurants.json")},
        "dishes": {d["id"]: d for d in read("dishes.json")},
        "intents": read("intents.json"),
    }


def load_cases(raw: dict) -> list[dict]:
    group_of = {i: group for group, ids in GROUPS.items() for i in ids}
    cases = [i | {"group": group_of[i["id"]], "says": [i["text"]]} for i in raw["intents"]]
    return cases + [c | {"group": "own", "expect": {}} for c in OWN]


def database_state(db, token: str) -> dict:
    """Read this user's cart and orders with plain SQL."""
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    user = db.execute(
        "SELECT user_id FROM auth_tokens WHERE token_hash = %s", [token_hash]
    ).fetchone()[0]
    cart = db.execute(
        "SELECT dish_id, quantity FROM cart_items JOIN carts ON carts.id = cart_id"
        " WHERE user_id = %s ORDER BY cart_items.id", [user]
    ).fetchall()  # fmt: skip
    ordered = db.execute(
        "SELECT dish_id, quantity FROM order_items JOIN orders ON orders.id = order_id"
        " WHERE user_id = %s ORDER BY order_items.id", [user]
    ).fetchall()  # fmt: skip
    totals = db.execute("SELECT total_paise FROM orders WHERE user_id = %s", [user]).fetchall()
    return {"cart": cart, "ordered": ordered, "totals": [t for (t,) in totals]}


async def run_case(case: dict, raw: dict, url: str, database: str) -> dict:
    """One fresh user, one conversation, one grade."""
    async with httpx.AsyncClient(base_url=url, timeout=30) as http:
        profile = {k: case["profile"].get(k) for k in ("diet", "allergens", "city", "budget")}
        response = await http.post("/api/eval/token", json=profile)
        token = response.raise_for_status().json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        shown = (await http.get("/api/profile", headers=auth)).json()
        shown.pop("email")

    llm, turns, history, pending = SlowLLM(), [], [], None
    said, asked_again, before_yes, nudged = [], False, 0, False
    with psycopg.connect(database, autocommit=True) as db:
        async with connect(f"{url}/mcp", token) as mcp:
            recorder = Recorder(mcp)

            async def say(text: str):
                nonlocal pending
                started, waited = time.monotonic(), llm.waited
                turn = await genie.run_turn(
                    recorder, llm, profile=shown, history=history, pending=pending, text=text
                )
                if llm.failed:
                    raise LLMError(llm.failed)
                history.extend(turn.messages)
                pending = turn.preview
                said.append(text)
                turns.append(
                    {
                        "user": text,
                        "reply": turn.reply,
                        "tool_calls": turn.trace,
                        "seconds": time.monotonic() - started - (llm.waited - waited),
                        "input_tokens": turn.input_tokens,
                        "output_tokens": turn.output_tokens,
                        "used_model": bool(turn.input_tokens),
                    }
                )

            for text in case["says"]:
                await say(text)
            before_yes = len(database_state(db, token)["totals"])
            if case["group"] == "order" and pending is None:
                nudged = True
                await say(NUDGE)
                before_yes = len(database_state(db, token)["totals"])
            if case["group"] == "order" or case.get("yes"):
                if pending:
                    await say("yes")
                if pending and pending.get("asked_again"):
                    asked_again = True
                    if database_state(db, token)["totals"]:
                        before_yes += 1  # it ordered before the second yes
                    await say("yes")
            state = database_state(db, token)
    await llm.aclose()

    state |= {
        "orders_before_yes": before_yes,
        "asked_again": asked_again,
        "replies": [t["reply"] for t in turns],
        "seen_numbers": recorder.numbers,
    }
    result = grade(case | {"said": said}, state, raw)
    key = MAY_NOT_BE_EXERCISED.get(case["id"])
    reached = asked_again if key == "asks_again_above_2000" else False
    return {
        "id": case["id"],
        "group": case["group"],
        **result,
        "not_exercised": key if key and not reached else None,
        "nudged": nudged,
        "tool_calls": sum(len(t["tool_calls"]) for t in turns),
        "model_requests": llm.requests,
        "input_tokens": sum(t["input_tokens"] for t in turns),
        "output_tokens": sum(t["output_tokens"] for t in turns),
        "turn_seconds": [round(t["seconds"], 2) for t in turns if t["used_model"]],
        "model": settings.llm_model,
        "commit": commit(),
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "trace": {"profile": profile, "turns": turns, "mcp": recorder.log, "state": {
            k: v for k, v in state.items() if k != "seen_numbers"}},
    }  # fmt: skip


def regrade(row: dict, case: dict, raw: dict) -> dict:
    """Grade a saved conversation again, after a change to the grader. No model calls."""
    recorder = Recorder(None)
    for call in row["trace"]["mcp"]:
        recorder._collect(call["data"])
    said = [turn["user"] for turn in row["trace"]["turns"]]
    state = row["trace"]["state"] | {"seen_numbers": recorder.numbers}
    return row | grade(case | {"said": said}, state, raw)


def commit() -> str:
    def git(*args):
        return subprocess.run(
            ["git", *args], check=False, capture_output=True, text=True, cwd=HERE
        ).stdout

    changed = git("status", "--porcelain", "--", "../backend/app").strip()
    return git("rev-parse", "--short", "HEAD").strip() + ("+changes" if changed else "")


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))]


def paid_cost(rows: list[dict]) -> float | None:
    """Average per case, or None when a model's price is not in the table."""
    if any(r["model"] not in PAID_PRICE for r in rows):
        return None
    total = 0.0
    for r in rows:
        into, out = PAID_PRICE[r["model"]]
        total += r["input_tokens"] * into + r["output_tokens"] * out
    return round(total / 1_000_000 / len(rows), 5)


def summarize(results: list[dict]) -> dict:
    def block(rows):
        seconds = [s for r in rows for s in r["turn_seconds"]]
        return {
            "cases": len(rows),
            "success": sum(r["success"] for r in rows),
            "cases_with_violations": sum(bool(r["violations"]) for r in rows),
            "average_tool_calls": round(statistics.mean(r["tool_calls"] for r in rows), 1),
            "median_seconds_per_turn": round(statistics.median(seconds), 1) if seconds else None,
            "p95_seconds_per_turn": round(percentile(seconds, 0.95), 1) if seconds else None,
            "input_tokens": sum(r["input_tokens"] for r in rows),
            "output_tokens": sum(r["output_tokens"] for r in rows),
            "paid_price_usd_per_case": paid_cost(rows),
        }

    official = [r for r in results if r["group"] != "own"]
    summary = {"sample intents": block(official)} if official else {}
    for group in (*GROUPS, "own"):
        rows = [r for r in results if r["group"] == group]
        if rows:
            summary[group] = block(rows)
    return summary


def save(results: list[dict], failed: list) -> None:
    results = sorted(results, key=lambda r: str(r["id"]).zfill(30))
    report = {
        "models": sorted({r["model"] for r in results}),
        "commits": sorted({r["commit"] for r in results}),
        "finished_at": max(r["finished_at"] for r in results),
        "not_completed": failed,
        "summary": summarize(results),
        # No names here: what follows a colon can quote the dataset, and stays in the trace.
        "cases": [
            {k: v for k, v in r.items() if k not in ("trace", "invented")}
            | {"failures": sorted({f.split(":")[0] for f in r["failures"]})}
            for r in results
        ],
    }
    (HERE / "results.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--ids", default="", help="comma-separated, default all")
    parser.add_argument("--rpm", type=float, default=13, help="Gemini's free tier allows 15")
    parser.add_argument("--parallel", type=int, default=3)
    parser.add_argument("--resume", action="store_true", help="keep finished cases")
    parser.add_argument("--regrade", action="store_true", help="grade saved traces, run nothing")
    args = parser.parse_args()
    SlowLLM.interval = 60 / args.rpm
    TRACES.mkdir(exist_ok=True)
    raw = load_raw()
    cases = load_cases(raw)
    if args.regrade:
        by_id = {c["id"]: c for c in cases}
        results = []
        for path in TRACES.glob("*.json"):
            row = json.loads(path.read_text(encoding="utf-8"))
            row = regrade(row, by_id[row["id"]], raw)
            path.write_text(json.dumps(row, indent=1, ensure_ascii=False), encoding="utf-8")
            results.append(row)
            if not row["success"]:
                print(row["id"], "FAIL", row["failures"], row["violations"])
        save(results, [])
        print(json.dumps(summarize(results), indent=1))
        return
    if args.ids:
        cases = [c for c in cases if str(c["id"]) in args.ids.split(",")]
    results, failed = [], []
    if args.resume:
        results = [json.loads(p.read_text(encoding="utf-8")) for p in TRACES.glob("*.json")]
        done = {r["id"] for r in results}
        cases = [c for c in cases if c["id"] not in done]
    elif not args.ids:
        for old in TRACES.glob("*.json"):
            old.unlink()
    gate = asyncio.Semaphore(args.parallel)
    database = os.environ.get("DATABASE_URL") or settings.database_url.replace("+psycopg", "")

    async def one(case):
        async with gate:
            if sum("429" in reason for _, reason in failed) >= 3:
                failed.append([case["id"], "skipped, the model's quota is used up"])
                return
            try:
                result = await run_case(case, raw, args.url, database)
            except Exception as error:  # noqa: BLE001  one broken case must not lose the others
                while isinstance(error, ExceptionGroup):  # the MCP client wraps errors in groups
                    error = error.exceptions[0]
                failed.append([case["id"], f"{type(error).__name__}: {error}"[:200]])
                print(f"{case['id']}: NOT COMPLETED, {failed[-1][1]}", flush=True)
                return
        (TRACES / f"{case['id']}.json").write_text(
            json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8"
        )
        results.append(result)
        verdict = "pass" if result["success"] else "FAIL"
        print(case["id"], verdict, result["failures"], result["violations"], flush=True)

    await asyncio.gather(*(one(c) for c in cases))
    if results:
        save(results, failed)
        print(json.dumps(summarize(results), indent=1))
    print("not completed:", failed)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
