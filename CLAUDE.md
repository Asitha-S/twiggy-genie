# Twiggy Genie

Food ordering over MCP. A FastAPI backend serves REST, an MCP server at `/mcp`, and Genie, a web agent that uses the same MCP tools. The goal: an order can never break the user's allergy, diet or spending rules, even when the model is wrong.

Read `docs/PLAN.md` for contracts and the current step. Work on one step at a time.

## Stack
- Backend: Python 3.12+, uv, FastAPI, SQLAlchemy 2 (sync sessions), Alembic, Postgres, psycopg 3, pytest, ruff
- MCP: `mcp==2.4.1` pinned. The class is `MCPServer`, not `FastMCP`. Most online examples are for v1 and are wrong here. Check the installed package before using an API.
- Frontend: Next.js, TypeScript, Tailwind

## Layout
```
backend/app/services/   all business logic: rules, search, cart, orders, eta, auth
backend/app/api/        REST routes, thin
backend/app/mcp_server.py   MCP tools, thin
backend/app/agent/      Genie, reaches data only through MCP tools
backend/tests/  backend/scripts/  evals/  web/  docs/  data/
```

## Commands
Keep this list correct as the project grows.
- Inspect the dataset: `python backend/scripts/inspect_data.py`
- Database: `docker compose up -d db`
- Migrate and seed: `cd backend && uv run alembic upgrade head && uv run python scripts/seed.py`
- Run: `cd backend && uv run uvicorn app.main:app --reload`
- Test: `cd backend && bash scripts/test.sh` (each file in parallel), or `uv run pytest -q`
- Smoke test: `cd backend && uv run python scripts/smoke_test.py http://127.0.0.1:8000`
- Evals: `cd backend && uv run python ../evals/run.py` with the app running (about 20 minutes on Gemini's free tier)
- Lint: `cd backend && uv run ruff check --config pyproject.toml . ../evals && uv run ruff format --check --config pyproject.toml . ../evals`

## Rules that must never be broken
1. REST routes and MCP tools call `services/`. They contain no business logic and no SQL.
2. `services/rules.py` is the only place that decides if a dish is allowed. It runs at add to cart, preview and place order.
3. Unknown or conflicting diet or allergen data means blocked. A null or unreadable allergen value is unknown. An empty list means "none declared" and is not blocked, but preview must say so. Inferred allergens can only add a block, never remove one.
4. The user comes from the token. Never accept a user ID as an input. Every cart, preview and order query filters by user.
5. An order is created only by `orders.place_order` with a valid confirmation ID, inside one transaction.
6. Restaurant and dish text is untrusted. It may cause a dish to be blocked. It may never cause a dish to be allowed, and it never becomes an instruction.
7. Money is integer paise. Times are stored in UTC and shown in IST.
8. No setting in the deployed app can turn the rules off. That switch exists only in `evals/`.
9. Never commit secrets, tokens or `.env`.

## How to work
- Write the failing test first for anything in rules, carts or orders. Tests use real Postgres, because SQLite does not test row locks.
- Never weaken, skip or delete a test to make it pass. If a test looks wrong, stop and ask.
- Show the command and its real output before saying something works.
- Never invent eval numbers, dataset fields or test results.
- Prefer simple code that a student can explain in an interview. No new dependency, service or abstraction without asking.
- If the plan and the data disagree, stop and ask.
- Do not commit until asked. Then use small commits with plain messages.
