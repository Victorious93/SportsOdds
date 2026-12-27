# Local research chat tracing (opt-in)

Module: `sportsodds/tracing.py`. Tests: `tests/test_tracing.py` (offline, no models, no network).

This adds optional tracing of the research chat: each question, each responder turn (the
model-free `DeterministicResponder` or a local model adapter) and each stored-evidence tool
call. It follows the approach of Future AGI's
[traceAI](https://github.com/future-agi/traceAI) (Apache-2.0), which records LLM and tool
spans with OpenTelemetry, but it does not install or import traceAI. See
[Why not traceAI itself](#why-not-traceai-itself).

## Enable

Tracing is off unless `SPORTSODDS_TRACING=1` is set. While it is off, no trace file is
created and OpenTelemetry is not imported.

```bash
SPORTSODDS_TRACING=1 python -m sportsodds.research_chat --db sportsodds.sqlite "What NBA games are on today?"
```

| Variable | Default | Meaning |
|---|---|---|
| `SPORTSODDS_TRACING` | unset (off) | `1` turns tracing on. Any other value leaves it off. |
| `SPORTSODDS_TRACE_FILE` | `sportsodds-traces.jsonl` in the working directory | Local file that finished spans are appended to, one JSON object per line. Created with mode 600. The default name is in `.gitignore`. |
| `SPORTSODDS_TRACE_CONTENT` | unset (hidden) | `1` records question text, responder messages, tool arguments, tool results and answer text. Any other value keeps them hidden. |

The owner-only mobile chat route (`POST /v1/research-chat`) uses the same `ResearchChat`,
so the same variables apply to it.

The OpenTelemetry SDK is optional. Install it with
`python -m pip install --require-hashes -r requirements-tracing.txt` to record spans through
a private OpenTelemetry `TracerProvider`. Without it, a small standard-library recorder
writes the same JSON Lines records. `opentelemetry-api` alone, which
`requirements-mobile-api.txt` already installs, is not enough to use the SDK path.

## What is recorded

Each line has `name`, `trace_id`, `span_id`, `parent_span_id`, `start_time_unix_nano`,
`end_time_unix_nano`, `status` and `attributes`.

| Span | `gen_ai.span.kind` | Other attributes |
|---|---|---|
| `research_chat.ask` (one question) | `AGENT` | `sportsodds.responder`, `sportsodds.tool_calls`, `sportsodds.grounded`, `sportsodds.refused`, `input.value` (question), `output.value` (answer) |
| `research_chat.responder_turn` | `LLM` | `sportsodds.responder`, `sportsodds.message_count`, `sportsodds.requested_tool_calls`, `input.value` (messages), `output.value` (responder text) |
| `research_chat.tool <name>` | `TOOL` | `tool.name`, `sportsodds.tool_ok`, `input.value` (arguments), `output.value` (result) |

Responder and tool spans are children of the question span. A tool call made directly on
`ToolGateway` outside the chat is its own root span. `status` is `ERROR` for a failed tool
result or a responder exception, otherwise `UNSET`. Tool names outside the fixed tool list
are recorded as `unknown`. The attribute names follow traceAI's span attributes
(`gen_ai.span.kind`, `input.value`, `output.value`, `tool.name`).

## Privacy

- Spans go only to the local trace file. No network exporter is configured, and the
  standard `OTEL_*` exporter variables and Future AGI's `FI_*` variables are not read.
- `input.value` and `output.value` are `__REDACTED__` unless `SPORTSODDS_TRACE_CONTENT=1`.
  Recorded content is cut at 4,000 characters. Metadata such as the responder name, tool
  name, counts and refusal code is always recorded.
- Tracing never changes an answer. If the trace file cannot be written, spans are dropped
  and one warning goes to standard error.

## Why not traceAI itself

Checked against traceAI commit `9ecb078` (2026-11-28) and `fi-instrumentation-otel` 1.5.2 on
PyPI:

- Version conflict: `fi-instrumentation-otel` 1.5.2 requires `opentelemetry-api`,
  `opentelemetry-sdk` and its OTLP exporter at `<1.46`. This repo pins
  `opentelemetry-api==1.46.1` in `requirements-mobile-api.txt`.
- Remote default: traceAI's default HTTP exporter sends to `https://api.futureagi.com`
  (`FI_BASE_URL` / `FI_TRACES_URL` override it), and a `TracerProvider` built directly adds
  that exporter. A local exporter can be passed explicitly, but the default is remote.
- Content by default: traceAI records inputs and outputs unless `FI_HIDE_INPUTS` and
  `FI_HIDE_OUTPUTS` are set.
- Fit: SportsOdds calls local models with `urllib`, not a client library traceAI instruments,
  so spans would be manual either way.

## Limits

- No trace viewer ships here; the file is plain JSON Lines.
- Export to a local OpenTelemetry collector is not included.
- Not tested with a real model or on the mobile API server process.
