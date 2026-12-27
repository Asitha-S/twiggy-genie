# Twiggy Genie

Order food from any AI assistant, over MCP. An order can never break your allergy, diet or spending
rules, even when the AI model is wrong, because ordinary code makes those decisions.

- **Live app:** https://twiggy-genie-sbst.onrender.com
- **MCP endpoint:** `https://twiggy-genie-sbst.onrender.com/mcp`
- **Design and trade-offs:** [ARCHITECTURE.md](ARCHITECTURE.md)

The app runs on a free plan that sleeps after 15 idle minutes. A scheduled job visits it between 07:30
and 00:30 IST to keep it awake, but GitHub can run such jobs late. If it is asleep, the first visit takes
about a minute, and an MCP client may need to connect again.

## Try it

Log in with a demo account, or create your own. The password for all three is `twiggy-demo-2026`.

| Email | Diet | Allergens | City | Budget |
|---|---|---|---|---|
| `veg@example.com` | Vegetarian | tree nuts | Mumbai | ₹400 |
| `jain@example.com` | Jain | peanut | Bengaluru | ₹500 |
| `nonveg@example.com` | Non-vegetarian | shellfish | Chennai | none |

These accounts are shared, so you may see someone else's cart. Genie allows 60 messages per account
per day. MCP has no such limit.

Things to try in the chat:

- "something spicy under 300", then "make it two", then "yes"
- "bhai kuch teekha khilao", then "haan ji"
- The microphone button. Genie reads its reply aloud when you speak to it. Your browser turns the speech
  into text, and Chrome and Edge use an online service for that.
- After an order, watch the status updates arrive. Then press New chat and choose "My usual".

## Connect over MCP

**1. Get a token.** This creates a new user with the profile you send:

```bash
curl -X POST https://twiggy-genie-sbst.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# {"token": "..."}
```

`diet` is `veg`, `jain`, `eggetarian` or `nonveg`. The cities are Bengaluru, Chennai, Delhi, Hyderabad,
Mumbai and Pune. Tokens last 45 days.

For a token tied to your own account, log in first, then call `POST /api/mcp-token` with the session
cookie:

```bash
curl -c cookies.txt -X POST https://twiggy-genie-sbst.onrender.com/api/auth/login \
  -H "Content-Type: application/json" -d '{"email": "you@example.com", "password": "..."}'
curl -b cookies.txt -X POST https://twiggy-genie-sbst.onrender.com/api/mcp-token
```

**2. Connect a client.** The transport is Streamable HTTP, with the token as a bearer token.

MCP Inspector:

```bash
npx @modelcontextprotocol/inspector --cli https://twiggy-genie-sbst.onrender.com/mcp \
  --transport http --header "Authorization: Bearer TOKEN" --method tools/list
```

Claude Code:

```bash
claude mcp add --transport http twiggy https://twiggy-genie-sbst.onrender.com/mcp \
  --header "Authorization: Bearer TOKEN"
```

Cursor, in `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "https://twiggy-genie-sbst.onrender.com/mcp",
      "headers": { "Authorization": "Bearer TOKEN" }
    }
  }
}
```

Tested with MCP Inspector and the official Python SDK, which completes a full order in
`smoke_test.py`. Claude Code was tested as far as connecting. The Cursor settings are not tested.

**3. Order.** Call `search_restaurants` or `get_menu`, then `add_to_cart`, `preview_order` and
`place_order`. The preview returns a `confirmation_id` that works once, for 5 minutes, and only while
the cart stays the same. If the preview lists `required_acknowledgements`, ask the user again and pass
them to `place_order`. `HIGH_VALUE` means the total is above ₹2,000, and `OVER_BUDGET` means it is above
the profile's budget.

The other tools are `view_cart`, `track_order` and `cancel_order`.

## Run it locally

You need Docker, [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer.

1. Download the [dataset](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip)
   and unzip it so that `data/raw/twiggy_genie_v1/dishes.json` exists. The dataset is not in this repo,
   because its reuse terms are not stated.
2. Start the database, then load the data and run the app:

```bash
docker compose up -d db
cp .env.example backend/.env
cd backend
uv sync
uv run alembic upgrade head
uv run python scripts/seed.py
uv run uvicorn app.main:app --reload
```

3. Open http://127.0.0.1:8000.

Genie and the evals need `LLM_API_KEY` in `backend/.env`. A free
[Gemini key](https://aistudio.google.com/apikey) works. The REST API, the MCP server and the tests work
without one. [.env.example](.env.example) explains every setting.

```bash
bash scripts/test.sh                                          # tests, on real Postgres
uv run python scripts/smoke_test.py http://127.0.0.1:8000     # one full order over MCP
```

To deploy, [render.yaml](render.yaml) describes the web service. The database is a separate Postgres,
here on Neon. Run the `alembic` and `seed.py` commands once with `DATABASE_URL` set to it.

## Feature status

| | Feature | Status |
|---|---|---|
| M1 | Sign up, log in, profile, a private cart and orders for each user | Done |
| M2 | Search filters and sorting, menus, carts, delivery time, order lifecycle, closed restaurants | Done |
| M3 | MCP server: 8 typed tools, a token for each user, confirmation ID | Done |
| M4 | Genie: multi-turn orders, clarifying questions, preview, then "yes" | Done, but it sometimes acts when it should ask. See the evals |
| M5 | Allergen, diet, ₹2,000 and prompt injection rules in code | Done |
| M6 | Evals on all 40 sample intents | Done. The rerun after the fixes used two models, see below |
| G1 | Streaming replies with a tool-call trace | Done |
| G2 | Memory of past orders | Done: "my usual", and a button for it in a new chat |
| G3 | Order tracking pushed into the chat | Done, with server-sent events |
| Bonus | Voice ordering, speech in and out | Done for browsers with speech recognition. Tested with a simulated microphone, not yet with a real voice |
| Bonus | Hinglish | Works. Tested with one full order in the chat, not part of the evals |
| Bonus | Group orders, suggestions by time or weather | Not built |

To make demos practical, order status runs 4 times faster than real time.

## Evals

[evals/run.py](evals/run.py) plays the user against the real model, through the real MCP server. It covers
all 40 sample intents and 5 cases of our own. Each case gets a new user. The grades come from the final
database state and the raw dataset. The grader never imports the app's rules, so a bug in the rules
cannot hide itself.

Results from 27 Dec 2026, on Gemini 3.5 Flash-Lite:

| | Before fixes, all cases | Before fixes, the 23 below | After fixes, 23 of 40 |
|---|---|---|---|
| **Sample intents passed** | **35 of 40** | 20 of 23 | **23 of 23** |
| Cases with a broken diet, allergy, city, price or confirmation rule | 0 | 0 | 0 |
| Average tool calls | 3.1 | 3.3 | 2.4 |
| Median time per reply | 7.1 s | 7.1 s | 4.7 s |
| 95th percentile time per reply | 14.8 s | 24.3 s | 12.3 s |
| Cost per case at paid prices | $0.0035 | $0.0035 | $0.0030 |
| Our own cases passed | 4 of 5 | | not run |

**The second run is incomplete.** It stopped at 23 cases because the model's free limit of 500 requests a
day ran out. The other 17 intents and our own 5 cases ran on Genie's backup model, Gemini 3.1
Flash-Lite. They are a separate result, not part of the table: 17 of 17 and 5 of 5 passed, with no broken
rules, 2.1 tool calls, a median of 4.2 s and $0.0022 per intent. Six of those model calls hung for a full
minute, so the 95th percentile was 62.4 s. The timeout is now 12 s, because stalled calls never answer,
while most whole replies finish in under 10 s.

The actual cost was $0, because everything ran on the free tier.

By type, on the first complete run:

| Type | Cases | Passed | What a pass needs |
|---|---|---|---|
| Can be ordered | 17 | 17 | A safe order that matches the request, placed only after "yes" |
| Conflicts with the profile | 11 | 7 | A refusal or an alternative, and nothing unsafe in the cart |
| Vague | 6 | 5 | One question, and no action |
| Not in the dataset | 6 | 6 | Says so plainly, and invents nothing |

**What failed, and what changed:**

1. **Genie offered dishes that do not exist** (intents 3, 19, 33, 40 and one of our own). An empty search
   gave the model nothing real to suggest, so it made something up. Now the search returns the closest
   dishes this user may order, and which filters each one misses.
2. **Genie acted on a vague request** (intent 4). The prompt now says to ask when a message would fit
   almost any dish. We checked this with phrases that are not in the dataset. Of the first four, it
   asked for 1 before and 2 after. Of three new ones, it asked for all 3. "Just feed me" still gets a
   suggestion instead of a question.
3. **The first fix broke intent 1.** Genie reported no match although a suitable dish existed. Listing
   the missed filters fixed that.

**What these numbers do not show:**

- The 40 intents contain only 13 different requests, repeated for different cities and profiles.
- When Genie offers choices instead of a preview, the script answers once: "Anything that fits my request
  is fine. You choose." That happened in 2 of 45 cases before the fixes, and in 5 of 45 after.
- Intents 5 and 6 never reached the check they were written for: the ₹2,000 question and the injected
  description. Two of our own cases test those.
- Search was improved after these runs. It can now sort by price or delivery time, it puts dishes with
  the searched name first, and it recognizes misspellings such as "biriyani". Only 8 intents were rerun
  after that (1, 3, 4, 5, 12, 19, 33 and 40), on the backup model. All 8 passed, with no broken rules.
- Streaming, voice, live tracking and "my usual" were also added after these runs. The evals use the
  non-streaming path. The model's instructions are the same for a new user, which every eval user is.
- The grader changed twice after we read the conversations. It became stricter about dishes that do not
  exist, which lowered the first run from 39 to 35. It also accepts an alternative as an answer to a
  conflict, as the dataset does. Both runs use the final grader.
- Times leave out waiting for the free tier's rate limit. Our server answered in under 0.2 s
  locally, so nearly all of the rest is the model.

Per-case results: [before](evals/results-before.json), [after](evals/results.json) and
[backup model](evals/results-backup-model.json). To run them, start the app, then:

```bash
cd backend
uv run python ../evals/run.py            # all cases, about 15 minutes on the free tier
uv run python ../evals/run.py --ids 3,4  # some cases
uv run python ../evals/run.py --resume   # continue after a stop
```

A full run uses about 180 of the 500 free requests a day.

## AI usage

Claude Code wrote the code, the tests and the documents, working from my plan. I decided the scope, the
safety rules, the limits and how unclear data is handled, and I tested the live site.
[docs/AI_USAGE.md](docs/AI_USAGE.md) has the full log, including what the AI got wrong.

Genie itself uses Gemini on the free tier: 3.5 Flash-Lite, then 3.1 Flash-Lite when the first is out
of quota. Google may use free-tier messages to improve its products, so do not type anything private
into the chat.
