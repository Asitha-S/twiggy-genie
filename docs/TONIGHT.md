# Tonight's scope: 27 Dec 2026

A minimal version of M1 to M6, submitted by **11:15 PM IST**. The 98-hour plan in `docs/PLAN.md`
continues afterward. Tonight this file overrides the plan's step order and gates. The safety rules in
`CLAUDE.md` still apply.

- Keyword list approved, including `thali` and soy. Whole words only.
- Claude Code writes `rules.py` and `place_order`, with tests. This replaces the "written by hand" note
  in the plan for tonight.
- Work straight through, but stop at A, B and C.
- One FastAPI service for REST, `/mcp` and a plain HTML/JS Genie page. One Postgres database, one
  initial migration. No Next.js, streaming or bonuses.
- Commit after each working part. Never commit `data/raw` or `.env`.

| Part | Target | Contents |
|---|---|---|
| 1 | 7:15 PM | Schema, seed, auth, profile, eval token, search, menu, cart, ETA, rules, preview, place, track, cancel, simulator, with tests |
| 2 | 8:30 PM | 8 MCP tools, Dockerfile, deployment, hosted seed, `smoke_test.py`. **Stop A:** smoke test output on the live URL |
| 3 | 10:00 PM | Genie page and agent, through MCP only, with confirmation enforced in code. **Stop B:** phone test |
| 4 | 10:40 PM | Evals on at least 25 intents, README, ARCHITECTURE, secret scan. **Stop C:** final check |

If we fall behind, cut Genie's polish first, then the number of evals. Never cut rules tests or the
live deployment. Report as soon as a part runs 20 minutes late.

`spike/` was never added to the repo, so the MCP server is written from the installed `mcp==2.4.1`
source.

After Stop C there was time left, so streaming, live tracking, "my usual" and voice were added, one commit
each. The safety rules, `place_order` and Genie's instructions for new users did not change.
