"""Local model adapters for the research chat (Ollama and OpenAI-compatible servers).

These plug a self-hosted model into ``research_chat.ResearchChat`` behind its
``ModelProfile`` gate. Only local-candidate AI providers from the catalog are
accepted here (Ollama, llama.cpp, VictorLinux); cloud adapters and API keys are
out of scope and are refused.

The endpoint is an owner-configured origin. Plain HTTP is allowed only to a
loopback address; anything else needs HTTPS. Requests never follow redirects,
loopback traffic bypasses proxies, the timeout is bounded and responses over
the size cap are refused rather than truncated. Everything a model returns is
untrusted: the reply shape is validated, tool calls are capped, and malformed
output raises ``ModelUnavailable`` so the chat answers nothing rather than
something half-parsed.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import ipaddress
import json
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .providers import CATALOG, Kind
from .research_chat import Message, ModelProfile, ModelTurn, ToolCall

MAX_RESPONSE_BYTES = 1_000_000
MAX_MODEL_TOOL_CALLS = 8
MAX_TIMEOUT_SECONDS = 300
DEFAULT_TIMEOUT_SECONDS = 120

# Wire format per local provider. llama.cpp's server and VictorLinux-hosted
# inference are expected to speak the OpenAI-compatible chat API.
WIRE_FORMATS = {"ollama": "ollama", "llama_cpp": "openai_chat", "victorlinux": "openai_chat"}
_PATHS = {"ollama": "/api/chat", "openai_chat": "/v1/chat/completions"}

Poster = Callable[[str, bytes, float], bytes]


class ModelUnavailable(RuntimeError):
    """The model endpoint failed or returned something unusable."""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_endpoint(endpoint: str) -> str:
    """Return a normalized origin (scheme://host[:port]) or raise ValueError."""
    if not isinstance(endpoint, str) or not 1 <= len(endpoint) <= 200:
        raise ValueError("Configure a model endpoint origin")
    parts = urllib.parse.urlsplit(endpoint)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("Invalid model endpoint port") from None
    host = parts.hostname
    if (parts.scheme not in ("http", "https") or not host or parts.username is not None
            or parts.password is not None or parts.path not in ("", "/")
            or parts.query or parts.fragment):
        raise ValueError("The model endpoint must be a bare origin such as http://127.0.0.1:11434")
    if parts.scheme == "http" and not _is_loopback(host):
        raise ValueError("Plain HTTP is allowed only to a loopback model endpoint")
    netloc = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{netloc}" + (f":{port}" if port is not None else "")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_post(url: str, body: bytes, timeout: float) -> bytes:
    """POST JSON with no redirects and a response cap. Errors become ModelUnavailable."""
    host = urllib.parse.urlsplit(url).hostname or ""
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    if _is_loopback(host):
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Accept": "application/json"})
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise ModelUnavailable("Model endpoint refused the request")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except ModelUnavailable:
        raise
    except (urllib.error.URLError, OSError, ValueError):
        raise ModelUnavailable("Model endpoint unavailable") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ModelUnavailable("Model response too large")
    return raw


def json_schema(tools: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Translate the fixed tool contract into function-calling schemas."""
    out = []
    for name, spec in tools.items():
        properties, required = {}, []
        for param, rule in spec["parameters"].items():
            prop: dict[str, Any] = {"type": "string", "description": rule.get("description", "")}
            if "enum" in rule:
                prop["enum"] = list(rule["enum"])
            properties[param] = prop
            if rule["required"]:
                required.append(param)
        out.append({"type": "function", "function": {
            "name": name, "description": spec["description"],
            "parameters": {"type": "object", "properties": properties, "required": required,
                           "additionalProperties": False}}})
    return out


class LocalModelAdapter:
    """Speaks the Ollama or OpenAI-compatible chat API to a self-hosted model."""

    def __init__(self, profile: ModelProfile, endpoint: str, *,
                 timeout: float = DEFAULT_TIMEOUT_SECONDS, post: Poster = http_post):
        profile.check()
        provider = CATALOG[profile.provider_id]
        if not provider.local_candidate or Kind.AI not in provider.kinds \
                or profile.provider_id not in WIRE_FORMATS:
            raise ValueError("Only local AI providers can use this adapter")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
                or not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            raise ValueError("Keep the model timeout between 1 and 300 seconds")
        self.wire = WIRE_FORMATS[profile.provider_id]
        self.url = validate_endpoint(endpoint) + _PATHS[self.wire]
        self.model = profile.model_id
        self._timeout = float(timeout)
        self._post = post

    # -- request -------------------------------------------------------------

    def _messages(self, messages: tuple[Message, ...]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "assistant" and m.tool_calls:
                if self.wire == "ollama":
                    calls = [{"function": {"name": c.name, "arguments": dict(c.arguments)}}
                             for c in m.tool_calls]
                    out.append({"role": "assistant", "content": m.content, "tool_calls": calls})
                else:
                    calls = [{"id": c.call_id, "type": "function",
                              "function": {"name": c.name,
                                           "arguments": json.dumps(dict(c.arguments))}}
                             for c in m.tool_calls]
                    out.append({"role": "assistant", "content": m.content or None,
                                "tool_calls": calls})
            elif m.role == "tool":
                entry = {"role": "tool", "content": m.content}
                if self.wire == "ollama":
                    entry["tool_name"] = m.tool_name
                else:
                    entry["tool_call_id"] = m.call_id
                out.append(entry)
            else:
                out.append({"role": m.role, "content": m.content})
        return out

    def _body(self, messages, tools) -> bytes:
        body: dict[str, Any] = {"model": self.model, "messages": self._messages(messages),
                                "tools": json_schema(tools), "stream": False}
        if self.wire == "ollama":
            body["options"] = {"temperature": 0}
        else:
            body["temperature"] = 0
        return json.dumps(body).encode("utf-8")

    # -- response ------------------------------------------------------------

    def turn(self, messages: tuple[Message, ...],
             tools: Mapping[str, Mapping[str, Any]]) -> ModelTurn:
        raw = self._post(self.url, self._body(messages, tools), self._timeout)
        try:
            data = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            raise ModelUnavailable("Model response was not JSON") from None
        message = self._message(data)
        calls = self._tool_calls(message.get("tool_calls"))
        content = message.get("content")
        if content is not None and not isinstance(content, str):
            raise ModelUnavailable("Model response content was not text")
        if calls:
            return ModelTurn(tool_calls=calls)
        return ModelTurn(text=content)

    def _message(self, data: Any) -> Mapping[str, Any]:
        if not isinstance(data, dict):
            raise ModelUnavailable("Unexpected model response")
        if self.wire == "ollama":
            message = data.get("message")
        else:
            choices = data.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ModelUnavailable("Unexpected model response")
            message = choices[0].get("message")
        if not isinstance(message, dict):
            raise ModelUnavailable("Unexpected model response")
        return message

    def _tool_calls(self, raw: Any) -> tuple[ToolCall, ...]:
        if raw is None:
            return ()
        if not isinstance(raw, list) or len(raw) > MAX_MODEL_TOOL_CALLS:
            raise ModelUnavailable("Unexpected model tool calls")
        calls = []
        for item in raw:
            function = item.get("function") if isinstance(item, dict) else None
            if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                raise ModelUnavailable("Unexpected model tool calls")
            arguments = function.get("arguments", {})
            if isinstance(arguments, str):  # OpenAI-compatible servers send a JSON string
                try:
                    arguments = json.loads(arguments) if arguments.strip() else {}
                except (ValueError, RecursionError):
                    raise ModelUnavailable("Unexpected model tool arguments") from None
            if not isinstance(arguments, dict):
                raise ModelUnavailable("Unexpected model tool arguments")
            # Names and argument values are validated again by the tool gateway.
            calls.append(ToolCall(function["name"][:64], arguments))
        return tuple(calls)
