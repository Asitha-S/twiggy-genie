# AI usage

- **Step 1A:** Claude Code wrote the inspection scripts, the allergen keyword matcher, its tests and
  the data notes. I made the decisions in section 7 of the notes and approved the keyword list.
- **Tonight's build, Parts 1 to 3:** Claude Code wrote the backend, including `rules.py` and
  `place_order`, the MCP server, Genie, the page and the tests. I set the rules, limits, error codes
  and scope in `docs/PLAN.md` and `docs/TONIGHT.md`.
- **Tonight's build, Part 4:** Claude Code wrote the eval runner and grader, the CI workflow, the README
  and ARCHITECTURE.md. The expected grades for requests that cannot be met were written before the
  first eval run, in `docs/DATA_NOTES.md`.
- **After the first final check:** Claude Code added voice, live tracking, streaming and "my usual", each
  with its own tests or browser check, commit and deployment. It then tried the MCP server the way an
  outside client would, which led to sorting in search, better handling of misspellings and a fix for
  two sign-ups with the same email at the same moment.
- **What AI got wrong along the way:** the eval grader first marked a correct answer as a failure,
  because it counted a restaurant name the user had typed as invented. Reading the traces showed it. An
  early version of Genie could have ordered an older cart when the user said "yes" to a newer
  suggestion. A test chat showed that, and a test now covers it. The first fix for a failed eval broke
  another one, and the rerun caught it.
- **Models:** Claude Code (Claude Opus) for building. Gemini 3.5 Flash-Lite runs inside Genie, with
  3.1 Flash-Lite as its backup.
