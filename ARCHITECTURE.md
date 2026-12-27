# Architecture

The goal: an order can never break the user's allergy, diet or spending rules, **even when the model
is wrong**. So the model only suggests, and ordinary code decides.

```mermaid
flowchart LR
  subgraph Clients
    C1[Claude, Cursor,<br>MCP Inspector]
    C2[Genie page<br>HTML and JS]
  end
  subgraph Service["One FastAPI service, on Render"]
    MCP["/mcp<br>8 tools"]
    REST["/api<br>REST routes"]
    CHAT["/api/chat<br>Genie agent"]
    SVC["services/<br>rules, search, cart,<br>orders, eta, auth"]
  end
  LLM[Gemini<br>OpenAI-compatible API]
  DB[(Postgres<br>on Neon)]

  C1 -- bearer token --> MCP
  C2 -- httpOnly cookie --> REST
  C2 --> CHAT
  CHAT -- "loopback, 10-minute token" --> MCP
  CHAT <--> LLM
  MCP --> SVC
  REST --> SVC
  SVC --> DB
```

REST routes and MCP tools are thin: they read input, call a service in one transaction, and return
the result. Genie is a client of our own MCP server, so it has no more power than Claude Desktop has.

## Where each rule lives

| Rule | Decided in | Runs at |
|---|---|---|
| Allergens and diet | `services/rules.py`, the only place | search, menu, add to cart, preview, place order |
| Closed restaurant, other city | `services/cart.py`, `check_orderable` | add to cart, preview, place order |
| Above ₹2,000 or above budget | `services/rules.py`, `required_acknowledgements` | preview, place order |
| Nothing is ordered without a preview | `services/orders.py`, `place_order` | place order |
| A person said yes | `agent/genie.py`, `run_turn` | Genie only, see limits |

`rules.py` is pure: no database and no clock, so it is easy to test. Two principles shape it:

- **Unknown means blocked.** If a dish's allergen data is missing or unreadable, nobody can order it.
- **Text can only add a block.** Dish names are used to infer extra allergens, such as gluten for a
  thali. No text can make a dish allowed.

## The order transaction

Why does the confirmation ID live in code? A prompt that says "always confirm first" is a request, and
a model can ignore it. `place_order` cannot succeed without an ID that only `preview_order` creates.

The ID is random and stored only as a hash. It belongs to one user, cart version, address, item list
and total. It expires after 5 minutes and works once. `place_order` runs as one transaction:

1. Lock the user's cart row, then the confirmation row. If the ID was already used, return the
   existing order's ID.
2. Check expiry, cart version, address and acknowledgements.
3. Read the dishes and restaurant again, locked against changes. Recheck rules, prices and `is_open`.
4. Create the order with a copy of each price, mark the ID used, empty the cart and raise its version.

Any failure rolls everything back, so there is never half an order. Every path that changes a cart
locks it first, so two such requests cannot deadlock. A test sends 20 parallel calls with one ID and
gets exactly one order. With the lock removed, that test fails.

## Genie: when to ask and when to act

Genie is a plain loop with no agent framework: call the model, run the tools it asks for, repeat, with
at most 10 tool calls per turn.

- **Ask or act** is the model's decision, guided by the prompt. It acts when the request and the
  profile are enough, and asks one question when the answer would change the order. This part can be
  wrong, and the evals measure how often.
- **Refusing well** needs real data. When a search finds nothing, the server returns the closest dishes
  this user may order, and which filters each one misses. Before that, the evals caught Genie offering
  dishes that did not exist.
- **Ordering** is not the model's decision. It is never offered `place_order`, and a call to it anyway
  is refused. The code places the order when the previous turn showed a preview and the user's whole
  message is a clear yes. "Yes, but add a coke" is not a yes.
- A preview counts only for the very next message. A test chat with a real model showed why: Genie had
  suggested a different dish while an older preview was waiting, so "yes" would have ordered the wrong
  one.
- The cart panel and the preview card show what the server returned, not what the model said.
- **Streaming** sends each tool call and piece of text to the page as it happens. The turn runs in its own
  task, so closing the tab cannot stop it halfway.
- **"My usual"** is the dish the user has ordered most. Dishes the rules would block today are left out,
  and the order still needs a preview and a yes. Genie gets this only for users who have ordered before.
- **Voice** uses the browser's own speech features. A spoken message takes the same path as a typed one,
  so a spoken "yes" gets the same check.

## Data model

```mermaid
erDiagram
  users ||--|| addresses : has
  users ||--o{ auth_tokens : has
  users ||--|| carts : has
  carts ||--o{ cart_items : holds
  restaurants ||--o{ dishes : serves
  dishes ||--o{ cart_items : in
  users ||--o{ confirmations : gets
  confirmations |o--o| orders : creates
  users ||--o{ orders : places
  restaurants ||--o{ orders : receives
  orders ||--|{ order_items : contains
  users ||--o{ conversations : has
  conversations ||--o{ messages : contains
  conversations ||--o{ agent_runs : logs
```

- Money is integer paise. Times are stored in UTC and shown in IST.
- `dishes.allergens` is null when unknown and empty when none are declared. `inferred_allergens` is a
  separate column with a reason for each entry.
- `confirmations.order_id` is unique, so even a bug could not attach two orders to one confirmation.
- `order_items` copies names and prices, so later menu changes do not alter old orders.
- Order status is not stored. It is calculated from `placed_at` and the clock, so it stays correct when
  the free server sleeps. The page gets each change as a server-sent event. Because the times are known,
  the server only reads the database when a status is due to change.

## Security

- Passwords use Argon2. Tokens are random, stored only as SHA-256 hashes, and expire.
- Web and MCP tokens are separate: a browser session does not work on `/mcp`.
- The user always comes from the token. No route or tool accepts a user ID.
- Another user's order or confirmation looks the same as one that does not exist.
- Descriptions that look like prompt injections are flagged when the data is loaded and never sent out.
  The rest are returned in a field named `untrusted_restaurant_text`.
- The page inserts all text as text, never as HTML, and has a strict content security policy.

## Trade-offs

| Choice | Why | Cost |
|---|---|---|
| One service for REST, MCP and the page | One thing to deploy and explain | They scale together |
| Search filters in Python, after one query per city | Uses the same rules code as the cart, and a city has only 500 dishes | Would need SQL filters for a much larger menu |
| Stateless MCP | Survives restarts and sleep | No server-to-client messages |
| Rate limits in memory | No extra service | Correct for one process only |
| Free hosting | Costs nothing | About a minute to wake up after 15 idle minutes. A scheduled GitHub job visits `/health` in the daytime to avoid that |
| Free Gemini tier, with a second model as backup | Costs nothing. Limits are per model, so Genie moves to the second one when the first is used up or hangs | 15 requests a minute and 500 a day for the main model, and the backup asks questions less reliably |
| Voice through the browser | No cost and no new service | Not every browser supports it, and quality depends on the browser |

## Known limits

- **We cannot prove a human said yes in someone else's client.** The server proves that a preview
  happened. A third-party assistant could still call `preview_order` and `place_order` without asking.
- **An empty allergen list means "none declared", not "safe".** 782 of the 3,000 dishes have neither a
  declared nor an inferred allergen. The preview says so for each one.
- Allergens outside the dataset's seven, such as fish or sesame, are checked by dish name only. The
  user gets a warning.
- The server enforces the ₹2,000 and profile budget checks. A one-off limit said in chat, such
  as "under 300", is handled by the model, not by the server.
- Delivery addresses are not geocoded. Delivery time is measured from the center of the chosen city.
- Cross-city orders are blocked, even for the organizers' tests. See `docs/DATA_NOTES.md`.
