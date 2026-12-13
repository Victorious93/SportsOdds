# Research chat (evidence-only tool gateway)

First slice of blueprint step 4, the read-only AI research tool gateway. Module:
`sportsodds/research_chat.py`. Tests: `tests/test_research_chat.py` (offline, no models, no network).

## What it does

A question goes through a bounded loop: a responder asks for tool calls, the gateway runs them
against stored evidence, and the responder answers from the results. Every answer carries:

- `mode: stored_evidence` and `live_verified: false`;
- `citations`: the schedule day, report index, or report (game ID, saved cutoff, opaque line and
  statistic fetch IDs) that the answer used;
- `grounded`: true only when at least one tool call succeeded;
- `refused`: a reason code when the chat declined (`invalid_question`, `tool_limit`, `no_answer`,
  `responder_unavailable`).

## Tools

The tool contract is fixed and read-only. A responder can choose a tool and its arguments, but
never a database, catalog, archive or timezone; those are pinned by the server in `ChatSources`.

| Tool | Reads | Arguments |
|---|---|---|
| `stored_schedule` | `mobile_schedule.read_schedule` | `day`: yesterday, today, tomorrow or `YYYY-MM-DD` within 31 days; `sport`: NBA, NFL or MLB |
| `stored_report_index` | `mobile_research.list_registered_research` | none |
| `stored_report` | `mobile_research.read_research` | `game_id` |

Unknown tools, unexpected or non-string arguments and out-of-window dates are refused before any
read. Unavailable data is returned as a result, not raised. A result over 64 KB is refused rather
than truncated. There is no tool that writes, fetches a provider, or touches wagers or money.

## Responders

**Deterministic (default).** Needs no model and no provider. It recognises schedule questions,
saved-report list questions and "report for GAME_ID", and phrases the tool result. It refuses
wagering requests without reading anything, and answers anything else with a scope reminder. An
empty stored day is reported as "nothing stored", never as "no games".

**Model adapter (optional).** Trusted server code can pass any object with
`turn(messages, tools) -> ModelTurn`. It only runs with a `ModelProfile` that:

- names an AI provider in `providers.CATALOG`;
- is explicitly `enabled` (default off);
- for a non-local provider, also has `cloud_allowed=True` (default off).

The loop allows at most 4 rounds and 4 tool calls, cleans control characters, caps answers at
4,000 characters and never returns partial output when the adapter fails. A model answer with no
successful tool call is labelled as unverified. The system prompt marks tool results as untrusted
data. No network adapter ships in this change.

## Trying it

```sh
python -m sportsodds.research_chat --db /path/stats.sqlite --catalog /path/selectors.json \
  --archive /path/coverage.sqlite --zone America/New_York "What NBA games are on today?"
```

Prints the answer as JSON. Exit code 0 means answered, 2 means refused, 1 means misconfigured.

## Not in this change

- No HTTP route, Android chat screen, or conversation history.
- No OpenAI, Anthropic, Gemini, Ollama or other network adapter, and no credential handling.
- No multi-player comparison tool. Comparisons stay behind the operator review gate in
  [MOBILE_READINESS.md](MOBILE_READINESS.md).
- Answers were checked against synthetic fixtures and an empty catalog only, not licensed data.

Suggested next slices: a local model adapter (Ollama or OpenAI-compatible) behind the profile
gate, then an owner-only chat route on the mobile API.

---
_Victorious Framework · SportsOddsAIPlus_
