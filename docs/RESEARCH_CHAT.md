# Research chat (evidence-only tool gateway)

First slice of blueprint step 4, the read-only AI research tool gateway. Module:
`sportsodds/research_chat.py`. Tests: `tests/test_research_chat.py` (offline, no models, no network).

## What it does

A question goes through a bounded loop: a responder plans tool calls, the gateway reads stored
evidence, and fixed formatters render the result. The optional model never supplies the displayed
claims. Every answer carries:

- `mode: stored_evidence` and `live_verified: false`;
- `citations`: the schedule day, report index, or report (game ID, saved cutoff, opaque line and
  statistic fetch IDs plus the exact saved news-review fetch ID when present) that the answer used;
- `grounded`: true only when the displayed answer renders a successful stored result;
- `refused`: a reason code when the chat declined (for example `invalid_question`, `tool_limit`,
  `no_answer`, `no_stored_evidence`, `out_of_scope`, or `responder_unavailable`).

## Tools

The tool contract is fixed and read-only. A responder can choose a tool and its arguments, but
never a database, catalog, archive or timezone; those are pinned by the server in `ChatSources`.

| Tool | Reads | Arguments |
|---|---|---|
| `stored_schedule` | `mobile_schedule.read_schedule` | `day`: yesterday, today, tomorrow or `YYYY-MM-DD` within 31 days; `sport`: NBA, NFL or MLB |
| `stored_report_index` | `mobile_research.list_registered_research` | none |
| `stored_report` | `mobile_research.read_research` | `game_id` |
| `stored_hit_rates` | `hit_rates.stored_hit_rates` on a read-only snapshot, as of the chat clock | `game_id`, `player_id`, `metric` (lower-case key), `direction`: over or under |

Unknown tools, unexpected or non-string arguments and out-of-window dates are refused before any
read. Unavailable data is returned as a result, not raised. A result over 64 KB is refused rather
than truncated. `stored_hit_rates` is pre-game only: a game that has started is refused, and its
answer is descriptive counts, never the research rule or a forecast. The model-free responder
answers `hit rates for P1 pts over in G1` and asks for those four parts when a hit-rate question
leaves them out. There is no tool that writes, fetches a provider, or touches wagers or money.

## Responders

**Deterministic (default).** Needs no model and no provider. It recognises schedule questions,
saved-report list questions and "report for GAME_ID" (including IDs without digits), and phrases
the tool result. A response never quotes private review notes, discovery links, or future evidence. It refuses
wagering requests without reading anything, and answers anything else with a scope reminder. An
empty stored day is reported as "nothing stored", never as "no games". A schedule question
naming all three supported leagues uses the ordinary bounded, unfiltered stored slate. A question
naming exactly two asks for one league or all leagues without reading the store; it never silently
drops one of the requested leagues. When more than one distinct date selector appears, including
an explicit date plus a relative day, it asks for one day without doing a lookup.
Named weekdays, slash dates and common week, weekend or month ranges are not converted
to today; the assistant asks for a supported day instead of returning a partial slate.

**Model adapter (optional).** Trusted server code can pass any object with
`turn(messages, tools) -> ModelTurn`. It only runs with a `ModelProfile` that:

- names an AI provider in `providers.CATALOG`;
- is explicitly `enabled` (default off);
- for a non-local provider, also has `cloud_allowed=True` (default off).

The loop allows at most 4 rounds and 4 tool calls, cleans control characters, caps answers at
4,000 characters and never returns partial output when the adapter fails. The adapter can choose
which tools to call, but its final text only signals completion. The app renders and cites only
the last successful result if it was also the final lookup. A failed final lookup, missing
evidence, or different game ID from an explicitly requested report yields a refusal, even if an
earlier lookup succeeded. A recognized wagering request is refused before any model or tool call.
The system prompt marks tool results as untrusted data. Local adapters are described below.

## Trying it

```sh
python -m sportsodds.research_chat --db /path/stats.sqlite --catalog /path/selectors.json \
  --archive /path/coverage.sqlite --zone America/New_York "What NBA games are on today?"
```

Prints the answer as JSON. Exit code 0 means answered, 2 means refused, 1 means misconfigured.

## Local models

`sportsodds/model_adapters.py` connects a self-hosted model through `LocalModelAdapter`. Only the
local AI providers in the catalog are accepted, each with a fixed wire format:

| Provider | Wire format | Path added to the origin |
|---|---|---|
| `ollama` | Ollama chat API | `/api/chat` |
| `llama_cpp` | OpenAI-compatible chat completions | `/v1/chat/completions` |
| `victorlinux` | OpenAI-compatible chat completions | `/v1/chat/completions` |

The endpoint is a bare origin. Plain HTTP is allowed only to a loopback address (`localhost`,
`127.0.0.1`, `::1`); any other host needs HTTPS. Requests do not follow redirects, loopback
traffic bypasses proxies, the timeout is 1 to 300 seconds (default 120), and a response over 1 MB
is refused. Temperature is 0 and streaming is off. Replies are validated: a non-JSON body, a wrong
shape, more than 8 tool calls or non-object arguments make the chat answer "unavailable" rather
than use part of the output. Tool names and arguments are then checked again by the gateway.
Cloud providers and API keys are refused by this adapter.

```sh
ollama pull llama3.1:8b   # on the machine that runs Ollama
python -m sportsodds.research_chat --db /path/stats.sqlite --catalog /path/selectors.json \
  --archive /path/coverage.sqlite --zone America/New_York \
  --provider ollama --model llama3.1:8b --endpoint http://127.0.0.1:11434 \
  "Show the report for nba-2026-0308-1"
```

Naming `--provider` on the command line is the operator's opt-in for that run. Whether a given
model calls tools reliably has not been tested; the adapters were checked only against recorded
replies and a loopback test server.

## Optional private mobile preview

The operator can set `SPORTSODDS_MOBILE_CHAT=1` to add `POST /v1/research-chat` to the existing
single-owner mobile preview. The route is absent by default. Use the same owner bearer token
(and token-file revocation behavior) as the stored schedule and report routes. The route accepts
one uncompressed UTF-8 JSON body no larger than 4,096 bytes, exactly `{"question":"..."}` with at
most 500 characters. No query parameters, client settings, provider selection, arbitrary paths,
or conversation history are accepted. Keep the preview on loopback or behind the existing
restricted TLS setup; do not log request bodies.

Responses use the same answer and citation envelope as the CLI and are not cacheable. This
HTTP route uses the deterministic responder only, with UTC schedule dates and server-pinned
stored sources. It never starts a model, fetches live data, records a conversation, or approves
any research comparison. The Android source now has a session-only "Ask saved research"
section using this exact route over the configured HTTPS origin. It does not start a
request until the owner asks. An unavailable chat route and a rejected token are
distinct; rejected tokens clear the active session. The Android source has not been
compiled or tested on a device.

## Not in this change

- No persisted conversation history, open-ended model mode, or Android build.
- No cloud adapter (OpenAI, Anthropic, Gemini and others) and no credential handling.
- No multi-player comparison tool. Comparisons stay behind the operator review gate in
  [MOBILE_READINESS.md](MOBILE_READINESS.md).
- Answers were checked against synthetic fixtures and an empty catalog only, not licensed data.

After Android build approval, verify the screen with a saved schedule, a saved report,
an empty snapshot, a disabled route, malformed/missing citations, token rotation, and
clearing the session while a request is pending. Verify that valid non-ASCII text is preserved
and that a response containing malformed UTF-8 displays an error without rendering any
partial answer or citation. Live providers and cloud models remain
separate and off until authorized.

## Local tracing (opt-in)

Set `SPORTSODDS_TRACING=1` to append one local trace span per question, responder turn
and tool call to a JSON Lines file. Content is hidden unless `SPORTSODDS_TRACE_CONTENT=1`.
See [TRACING.md](TRACING.md).

---
_Victorious Framework · SportsOddsAIPlus_
