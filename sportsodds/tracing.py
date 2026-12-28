"""Opt-in, local-only tracing of research chat questions, model turns and tool calls.

Inspired by Future AGI's traceAI (Apache-2.0), which records LLM and tool spans
with OpenTelemetry. traceAI is not a dependency here: its Python core
(``fi-instrumentation-otel`` 1.5.2) requires ``opentelemetry-api<1.46`` while this
repo pins ``opentelemetry-api==1.46.1``, its default exporter sends to
``https://api.futureagi.com``, and it records prompt and response content unless
hidden. This module uses plain OpenTelemetry instead and keeps the same span
shape (``gen_ai.span.kind`` of AGENT, LLM or TOOL, ``input.value`` and
``output.value``), so a local trace viewer that reads those attributes can show it.

Privacy rules:

* Off unless ``SPORTSODDS_TRACING=1``. While off, nothing is imported from
  OpenTelemetry, no file is opened and no span is created.
* Spans are written only to a local JSON Lines file
  (``SPORTSODDS_TRACE_FILE``, default ``sportsodds-traces.jsonl`` in the working
  directory). No network exporter is ever configured, and the standard
  ``OTEL_*`` exporter environment variables are not read.
* Question text, tool arguments, tool results and model text are replaced with
  ``__REDACTED__`` unless ``SPORTSODDS_TRACE_CONTENT=1``.
* Tracing never changes an answer: if OpenTelemetry is missing or the trace
  file cannot be written, tracing switches itself off.

The OpenTelemetry SDK is optional (``requirements-tracing.txt``). When it is
installed, spans come from a private OpenTelemetry ``TracerProvider``. When it is
not installed, a small standard-library recorder writes the same JSON Lines
records, so tracing works with the standard library alone.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
import json
import secrets
import time
import os
from pathlib import Path
import sys
import threading
from typing import Any

ENABLE_ENV = "SPORTSODDS_TRACING"
FILE_ENV = "SPORTSODDS_TRACE_FILE"
CONTENT_ENV = "SPORTSODDS_TRACE_CONTENT"
DEFAULT_TRACE_FILE = "sportsodds-traces.jsonl"
REDACTED = "__REDACTED__"
MAX_CONTENT_CHARS = 4000
TRACER_NAME = "sportsodds.research_chat"

# Attribute names follow traceAI's fi_instrumentation.fi_types.SpanAttributes.
SPAN_KIND = "gen_ai.span.kind"
INPUT_VALUE = "input.value"
OUTPUT_VALUE = "output.value"
TOOL_NAME = "tool.name"

_KNOWN_TOOLS = frozenset(("stored_schedule", "stored_report_index", "stored_report",
                          "stored_hit_rates"))


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(ENABLE_ENV) == "1"


def content_recorded(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(CONTENT_ENV) == "1"


def trace_file(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return env.get(FILE_ENV) or DEFAULT_TRACE_FILE


def content(value: Any) -> str:
    """Return content for a span attribute, redacted unless content tracing is on."""
    if not content_recorded():
        return REDACTED
    if not isinstance(value, str):
        try:
            value = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
        except (TypeError, ValueError, RecursionError):
            return "[unserializable]"
    return value[:MAX_CONTENT_CHARS]


class _LocalFileExporter:
    """Appends finished spans as JSON Lines to one local file. Never uses the network."""

    def __init__(self, path: str):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._failed = False

    def write(self, records: list[dict[str, Any]]) -> bool:
        lines = "".join(json.dumps(r, sort_keys=True, default=str) + "\n" for r in records)
        try:
            with self._lock:
                fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as handle:
                    handle.write(lines)
        except OSError:
            if not self._failed:
                self._failed = True
                print("sportsodds tracing: could not write the local trace file; "
                      "spans are dropped", file=sys.stderr)
            return False
        return True

    def export(self, spans):
        from opentelemetry.sdk.trace.export import SpanExportResult
        records = []
        for span in spans:
            ctx = span.context
            parent = span.parent
            records.append({
                "name": span.name,
                "trace_id": format(ctx.trace_id, "032x"),
                "span_id": format(ctx.span_id, "016x"),
                "parent_span_id": format(parent.span_id, "016x") if parent else None,
                "start_time_unix_nano": span.start_time,
                "end_time_unix_nano": span.end_time,
                "status": span.status.status_code.name,
                "attributes": dict(span.attributes or {}),
            })
        if not self.write(records):
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


class _StdlibSpan:
    """Minimal span used when the OpenTelemetry SDK is not installed."""

    def __init__(self, name: str, trace_id: int, span_id: int, parent_id: int | None):
        self.name = name
        self.trace_id = trace_id
        self.span_id = span_id
        self.parent_id = parent_id
        self.start = time.time_ns()
        self.end: int | None = None
        self.attributes: dict[str, Any] = {}
        self.status = "UNSET"

    def record(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "trace_id": format(self.trace_id, "032x"),
            "span_id": format(self.span_id, "016x"),
            "parent_span_id": format(self.parent_id, "016x") if self.parent_id else None,
            "start_time_unix_nano": self.start,
            "end_time_unix_nano": self.end,
            "status": self.status,
            "attributes": dict(self.attributes),
        }


_current: ContextVar[_StdlibSpan | None] = ContextVar("sportsodds_trace_span", default=None)


class _StdlibTracer:
    backend = "stdlib"

    def __init__(self, exporter: _LocalFileExporter):
        self.exporter = exporter

    @contextmanager
    def start(self, name: str) -> Iterator[_StdlibSpan]:
        parent = _current.get()
        if parent is None:
            span = _StdlibSpan(name, secrets.randbits(128) or 1, secrets.randbits(64) or 1, None)
        else:
            span = _StdlibSpan(name, parent.trace_id, secrets.randbits(64) or 1, parent.span_id)
        token = _current.set(span)
        try:
            yield span
        except BaseException:
            span.status = "ERROR"
            raise
        finally:
            _current.reset(token)
            span.end = time.time_ns()
            self.exporter.write([span.record()])


class _OtelTracer:
    backend = "opentelemetry-sdk"

    def __init__(self, tracer: Any):
        self.tracer = tracer

    @contextmanager
    def start(self, name: str) -> Iterator[Any]:
        manager = self.tracer.start_as_current_span(name, record_exception=False,
                                                    set_status_on_exception=False)
        span = manager.__enter__()
        try:
            yield span
        except BaseException:
            try:
                from opentelemetry.trace import StatusCode
                span.set_status(StatusCode.ERROR)
            except Exception:
                pass
            raise
        finally:
            manager.__exit__(None, None, None)


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.tracer: Any = None
        self.provider: Any = None
        self.exporter: Any = None
        self.checked = False


_state = _State()


def _tracer() -> Any:
    """Build the private tracer once, only when tracing is enabled."""
    if not enabled():
        return None
    with _state.lock:
        if _state.checked:
            return _state.tracer
        _state.checked = True
        exporter = _LocalFileExporter(trace_file())
        try:
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        except ImportError:
            _state.exporter = exporter
            _state.tracer = _StdlibTracer(exporter)
            return _state.tracer
        # A private provider: the global OpenTelemetry provider and any OTEL_* exporter
        # configuration in the environment are left alone.
        provider = TracerProvider(shutdown_on_exit=True)
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        _state.provider = provider
        _state.exporter = exporter
        _state.tracer = _OtelTracer(provider.get_tracer(TRACER_NAME))
        return _state.tracer


def reset() -> None:
    """Forget the cached tracer so changed environment settings are read again (tests)."""
    with _state.lock:
        provider = _state.provider
        _state.tracer = _state.provider = _state.exporter = None
        _state.checked = False
    if provider is not None:
        try:
            provider.shutdown()
        except Exception:
            pass


def backend() -> str | None:
    """Which recorder tracing uses now: ``opentelemetry-sdk``, ``stdlib`` or None when off."""
    tracer = _tracer()
    return None if tracer is None else tracer.backend


def configured_exporters() -> tuple[str, ...]:
    """Class names of the exporters this module configured (empty while tracing is off)."""
    exporter = _state.exporter
    return () if exporter is None else (type(exporter).__name__,)


class _Span:
    def __init__(self, span: Any = None, *, stdlib: bool = False):
        self._span = span
        self._stdlib = stdlib

    def set(self, key: str, value: Any) -> None:
        if self._span is None or value is None:
            return
        try:
            if self._stdlib:
                if isinstance(value, (str, bool, int, float)):
                    self._span.attributes[key] = value
            else:
                self._span.set_attribute(key, value)
        except Exception:
            pass

    def error(self) -> None:
        if self._span is None:
            return
        if self._stdlib:
            self._span.status = "ERROR"
            return
        try:
            from opentelemetry.trace import StatusCode
            self._span.set_status(StatusCode.ERROR)
        except Exception:
            pass


@contextmanager
def _span(name: str, kind: str, attributes: Mapping[str, Any]) -> Iterator[_Span]:
    tracer = _tracer()
    if tracer is None:
        yield _Span()
        return
    try:
        manager = tracer.start(name)
        raw = manager.__enter__()
    except Exception:
        yield _Span()
        return
    span = _Span(raw, stdlib=isinstance(raw, _StdlibSpan))
    span.set(SPAN_KIND, kind)
    for key, value in attributes.items():
        span.set(key, value)
    try:
        yield span
    except BaseException:
        span.error()
        raise
    finally:
        try:
            manager.__exit__(None, None, None)
        except Exception:
            pass

@contextmanager

def chat_span(responder: str) -> Iterator[_Span]:
    """One research chat question (AGENT span)."""
    with _span("research_chat.ask", "AGENT", {"sportsodds.responder": responder}) as span:
        yield span


@contextmanager
def model_span(responder: str, message_count: int) -> Iterator[_Span]:
    """One responder turn, model or model-free (LLM span)."""
    with _span("research_chat.responder_turn", "LLM",
               {"sportsodds.responder": responder,
                "sportsodds.message_count": message_count}) as span:
        yield span


@contextmanager
def tool_span(name: Any, arguments: Any) -> Iterator[_Span]:
    """One stored-evidence tool call (TOOL span)."""
    safe_name = name if isinstance(name, str) and name in _KNOWN_TOOLS else "unknown"
    with _span(f"research_chat.tool {safe_name}", "TOOL",
               {TOOL_NAME: safe_name, INPUT_VALUE: content(arguments)}) as span:
        yield span
