"""Bounded OpenAI-compatible LOCAL transport and conversation state.

Token counts below are conservative estimates, not a claim about the server's
tokenizer. Server context errors remain authoritative and trigger bounded split
handling in the application. No cloud-provider code imports this module.
"""
from __future__ import annotations

from dataclasses import dataclass
import copy
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request


class LocalRuntimeError(RuntimeError):
    def __init__(self, kind: str, message: str, *, retryable: bool = False):
        self.kind = kind
        self.retryable = retryable
        super().__init__(message)


class ContextBudgetError(LocalRuntimeError):
    def __init__(self, message: str):
        super().__init__("context", message, retryable=True)


@dataclass(frozen=True)
class RuntimeConfig:
    context_tokens: int = 16384
    output_tokens: int = 2048
    margin_tokens: int = 1024
    tools_enabled: bool = True
    tool_calls_per_product: int = 2
    max_tool_calls: int = 12
    max_tool_chars: int = 4000
    max_tool_records: int = 5
    max_history_exchanges: int = 2
    reasoning_effort: str | None = None
    timeout_seconds: int = 120

    def __post_init__(self):
        for name in (
            "context_tokens", "output_tokens", "margin_tokens", "tool_calls_per_product",
            "max_tool_calls", "max_tool_chars", "max_tool_records", "max_history_exchanges", "timeout_seconds",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"Local {name} must be a positive integer")
        if not isinstance(self.tools_enabled, bool):
            raise ValueError("Local tools_enabled must be boolean")
        if self.output_tokens + self.margin_tokens >= self.context_tokens:
            raise ValueError("Local context must exceed the configured output plus safety margin")
        if self.max_tool_chars < 256:
            raise ValueError("Local max_tool_chars must be at least 256")
        if self.reasoning_effort not in (None, "none", "low", "medium", "high"):
            raise ValueError("Local reasoning_effort must be unset or a supported explicit effort")

    @classmethod
    def from_sources(cls, settings: dict | None = None, env: dict | None = None):
        settings = settings or {}
        env = os.environ if env is None else env
        defaults = cls()
        values = {}
        for name in cls.__dataclass_fields__:
            key = "local_" + name
            value = env.get("WISHLIST_" + key.upper(), settings.get(key, getattr(defaults, name)))
            if name == "tools_enabled":
                if isinstance(value, str) and value.lower() in {"true", "1", "yes", "on", "false", "0", "no", "off"}:
                    value = value.lower() in {"true", "1", "yes", "on"}
            elif name == "reasoning_effort":
                value = str(value).strip().lower() if value is not None else None
                value = value or None
            elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
                value = int(value)
            values[name] = value
        return cls(**values)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def open_request(request, timeout=120):
    """Never silently follow a configured local endpoint to another service."""
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)


def validate_base_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Local base URL has an invalid port") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Local base URL must be an HTTP(S) server URL without credentials, query, or fragment")
    return value


def request_options(config: RuntimeConfig, *, output_cap: int | None = None) -> dict:
    result = {"temperature": 0.6, "top_p": 0.95, "max_tokens": min(config.output_tokens, output_cap or config.output_tokens)}
    if config.reasoning_effort is not None:
        result["reasoning_effort"] = config.reasoning_effort
    return result


def estimate_request_tokens(payload: dict) -> int:
    """UTF-8 bytes/2 plus template/message allowance; intentionally an estimate."""
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return math.ceil(len(serialized) / 2) + 256 + 64 * len(payload.get("messages", []))


def ensure_budget(payload: dict, config: RuntimeConfig) -> int:
    estimate = estimate_request_tokens(payload)
    requested = payload.get("max_tokens", config.output_tokens)
    if estimate + requested + config.margin_tokens > config.context_tokens:
        raise ContextBudgetError(
            f"Estimated local input {estimate} + output {requested} + safety margin "
            f"{config.margin_tokens} exceeds configured context {config.context_tokens}. "
            "This is an estimate; verify the runtime's actual context setting."
        )
    return estimate


def final_text(message: dict) -> str:
    """Read final content only; separate reasoning fields are never output."""
    content = message.get("content")
    if not isinstance(content, str):
        raise LocalRuntimeError("protocol", "Local server returned no final text")
    content = content.strip()
    # Only a recognized block at the beginning may be removed. Inline text is data.
    opening = re.match(r"^<(think|thinking)>\s*", content, re.IGNORECASE)
    if opening:
        closing = re.search(r"</" + opening.group(1) + r">", content[opening.end():], re.IGNORECASE)
        if not closing:
            raise LocalRuntimeError("truncated", "Local reasoning block did not finish", retryable=True)
        content = content[opening.end() + closing.end():].lstrip()
    if not content:
        raise LocalRuntimeError("protocol", "Local server returned reasoning without final Markdown")
    return content



def textual_tool_response(content: str, allowed_tools: set) -> bool:
    """Recognize protocol artifacts in final text without ever executing them.

    Product notes may contain arbitrary JSON. Only a declared tool's call
    envelope, a standalone tool-call expression, or standalone XML protocol
    markup triggers correction. Ordinary product JSON/name/arguments is data.
    """
    names = {name for name in allowed_tools if isinstance(name, str) and name}

    def envelope(value, depth=0):
        if depth > 8:
            return False
        if isinstance(value, list):
            return bool(value) and any(envelope(item, depth + 1) for item in value)
        if not isinstance(value, dict):
            return False
        if isinstance(value.get("name"), str) and value["name"] in names and "arguments" in value:
            return True
        for key in ("function", "function_call"):
            nested = value.get(key)
            if isinstance(nested, dict) and isinstance(nested.get("name"), str) and nested["name"] in names and "arguments" in nested:
                return True
        calls = value.get("tool_calls")
        return isinstance(calls, list) and any(envelope(call, depth + 1) for call in calls)

    # XML wrappers/orphans are protocol, not the requested product Markdown.
    # Inline references and ordinary note text containing these words are safe.
    if (re.search(r"(?m)^[ \t]*<tool_calls?\s*>", content)
            or re.search(r"(?m)^[ \t]*</tool_calls?\s*>[ \t]*$", content)):
        return True
    decoder = json.JSONDecoder()
    # Envelopes can appear between otherwise valid product rows. Decode only
    # JSON beginning on its own line; never search inside quoted prose/URLs.
    for match in re.finditer(r"(?m)^[ \t]*(?=[{\[])", content):
        try:
            value, end = decoder.raw_decode(content[match.end():])
        except (ValueError, TypeError, RecursionError):
            continue
        tail = content[match.end() + end:]
        if (not tail or tail[0] in "\r\n \t") and envelope(value):
            return True
    if names:
        tool_name = "(?:" + "|".join(re.escape(name) for name in sorted(names)) + ")"
        if re.search(r"(?m)^[ \t]*(?:functions\.)?" + tool_name + r"\s*\(", content):
            return True
    return False

_FINAL_DRAFT_CORRECTION = (
    "Your previous final reply contained a textual tool call instead of a completed product draft. "
    "Do not execute or repeat that text. Tool use is now closed for this attempt. "
    "Return only the complete updated Markdown for every supplied product, using the verified original-page "
    "evidence and current-run facts already provided. Keep the source URLs, headings and notes. "
    "Omit unverified options. Do not output JSON tool envelopes, function calls, or tool_call tags."
)

def _bound(value, *, records: int, chars: int, depth: int = 0):
    if depth > 5:
        return "[nested data omitted]"
    if isinstance(value, str):
        return value if len(value) <= chars else value[:chars] + " [truncated]"
    if isinstance(value, list):
        result = [_bound(item, records=records, chars=chars, depth=depth + 1) for item in value[:records]]
        if len(value) > records:
            result.append({"omitted_records": len(value) - records})
        return result
    if isinstance(value, dict):
        return {str(key): _bound(item, records=records, chars=chars, depth=depth + 1) for key, item in list(value.items())[:24]}
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:chars]


EVIDENCE_FIELDS = {
    "url", "title", "page_title", "price", "price_value", "currency", "availability", "condition",
    "identifiers", "delivered_estimate", "source", "verification_state", "retrieval_method", "observed_at", "error",
    "evidence_url", "quantity", "units", "pack_count", "source_kind", "is_verified", "ewg_record", "ewg_url",
    "brand", "variants", "variant_attributes", "category", "product_type",
}


def collect_evidence(value, target: dict, *, limit: int = 128, depth: int = 0):
    """Keep bounded product facts separately from disposable chat exchanges."""
    if depth > 8:
        return
    if isinstance(value, (dict, list)) and len(value) > 256:
        raise LocalRuntimeError("tool_limit", "Local evidence container limit reached")
    if isinstance(value, dict):
        url = value.get("url")
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            if url not in target and len(target) >= limit:
                raise LocalRuntimeError("tool_limit", "Local evidence record limit reached; product remains unresolved")
            record = {key: _bound(item, records=8, chars=512) for key, item in value.items() if key in EVIDENCE_FIELDS}
            record["url"] = url  # Preserve the exact identity, never a truncated URL.
            target[url] = {**target.get(url, {}), **record}
        for item in value.values():
            if isinstance(item, (dict, list)):
                collect_evidence(item, target, limit=limit, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            collect_evidence(item, target, limit=limit, depth=depth + 1)


def bounded_tool_result(value, config: RuntimeConfig) -> str:
    bounded = _bound(value, records=config.max_tool_records, chars=512)
    result = json.dumps(bounded, ensure_ascii=False, separators=(",", ":"))
    if len(result) > config.max_tool_chars:
        bounded = _bound(value, records=2, chars=96)
        result = json.dumps(bounded, ensure_ascii=False, separators=(",", ":"))
    if len(result) > config.max_tool_chars:
        result = json.dumps({"status": "tool_payload_compacted", "notice": "Use the separate current-run evidence summary; raw tool text was omitted."})
    return result


def _http_error(exc) -> LocalRuntimeError:
    detail = exc.read().decode("utf-8", errors="replace")[:1000]
    if exc.code in {301, 302, 303, 307, 308}:
        return LocalRuntimeError("endpoint", "Local endpoint redirected; configure the intended URL explicitly")
    if exc.code in {400, 413, 422} and re.search(r"context|too many tokens|input.{0,20}too long|token.{0,20}limit", detail, re.IGNORECASE):
        return ContextBudgetError(f"Local server rejected the context budget (HTTP {exc.code})")
    if exc.code in {401, 403}:
        return LocalRuntimeError("credentials", f"Local server rejected credentials (HTTP {exc.code}); no other endpoint was contacted")
    if exc.code in {408, 429, 500, 502, 503, 504}:
        return LocalRuntimeError("transient", f"Local server temporarily unavailable (HTTP {exc.code})", retryable=True)
    if exc.code in {400, 422}:
        return LocalRuntimeError("capability", f"Local server rejected the request (HTTP {exc.code}); check tools and optional-field configuration")
    return LocalRuntimeError("http", f"Local server request failed (HTTP {exc.code})")


def run_chat(*, endpoint: str, api_key: str, model: str, messages: list[dict], tools: list[dict],
             execute_tool, product_count: int, config: RuntimeConfig, evidence_records=(), progress=None) -> str:
    initial = copy.deepcopy(messages)
    exchanges: list[list[dict]] = []
    evidence: dict = {}
    collect_evidence(list(evidence_records), evidence)
    tool_budget = min(config.max_tool_calls, max(1, product_count) * config.tool_calls_per_product)
    calls_used = malformed = 0
    final_draft_correction = False
    allowed_tools = {tool.get("function", {}).get("name") for tool in tools}
    # Tool rounds, malformed repairs and final drafting all share this hard bound.
    for round_number in range(tool_budget + 3):
        recent = exchanges[-config.max_history_exchanges:]
        while True:
            current = copy.deepcopy(initial)
            if evidence and (exchanges or final_draft_correction):
                current.append({"role": "user", "content": "Compact current-run tool facts (source data; existing verification gates still apply):\n" + json.dumps(list(evidence.values()), ensure_ascii=False, separators=(",", ":"))})
            current.extend(message for exchange in recent for message in exchange)
            if final_draft_correction:
                current.append({"role": "user", "content": _FINAL_DRAFT_CORRECTION})
            payload = {"model": model, "messages": current, "stream": False, **request_options(config)}
            if config.tools_enabled:
                payload.update(tools=tools, tool_choice="none" if final_draft_correction or calls_used >= tool_budget else "auto")
            try:
                estimate = ensure_budget(payload, config)
                break
            except ContextBudgetError:
                if recent:
                    recent = recent[1:]  # Always remove a whole assistant + tool exchange.
                else:
                    raise
        if progress:
            progress(f"Local request {round_number + 1}: estimated input {estimate}, output {config.output_tokens}, margin {config.margin_tokens}; tools {calls_used}/{tool_budget}")
        request = urllib.request.Request(endpoint, data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), headers={
            "Authorization": f"Bearer {api_key.strip() or 'lm-studio'}", "Content-Type": "application/json", "Accept": "application/json",
        }, method="POST")
        try:
            with open_request(request, timeout=config.timeout_seconds) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise _http_error(exc) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise LocalRuntimeError("transient", "Could not reach the configured local endpoint", retryable=True) from exc
        except (ValueError, TypeError, RecursionError) as exc:
            raise LocalRuntimeError("protocol", "Local endpoint returned invalid JSON") from exc
        choices = response_payload.get("choices") if isinstance(response_payload, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LocalRuntimeError("protocol", "Local endpoint returned no response choices")
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise LocalRuntimeError("truncated", "Local output ended before completing Markdown", retryable=True)
        message = choice.get("message") or {}
        if not isinstance(message, dict):
            raise LocalRuntimeError("protocol", "Local endpoint returned an invalid message")
        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            if choice.get("finish_reason") == "content_filter" or message.get("refusal"):
                raise LocalRuntimeError("protocol", "Local endpoint did not provide an unrestricted final draft")
            content = final_text(message)
            if textual_tool_response(content, allowed_tools):
                if final_draft_correction:
                    raise LocalRuntimeError("protocol", "Local model repeated textual tool output after one Markdown correction")
                final_draft_correction = True
                if progress:
                    progress("Local reply contained a textual tool request; requesting one final Markdown correction without tools")
                continue
            return content
        if final_draft_correction:
            raise LocalRuntimeError("protocol", "Local model requested tools after the final Markdown correction closed tool use")
        if not config.tools_enabled:
            raise LocalRuntimeError("capability", "Tool-free local mode returned tool calls instead of final Markdown")
        if not isinstance(tool_calls, list) or calls_used >= tool_budget:
            raise LocalRuntimeError("tool_limit", "Local tool-call budget exhausted before final Markdown")
        if len(tool_calls) > tool_budget - calls_used:
            raise LocalRuntimeError("tool_limit", "Local model requested more parallel tools than its remaining budget")
        # Pair every assistant tool call with one response, including invalid calls.
        normalized = []
        results = []
        call_ids = set()
        for index, call in enumerate(tool_calls):
            if not isinstance(call, dict):
                raise LocalRuntimeError("protocol", "Local endpoint returned an invalid tool-call record")
            function = call.get("function") or {}
            if not isinstance(function, dict):
                raise LocalRuntimeError("protocol", "Local endpoint returned an invalid tool-function record")
            if not isinstance(function.get("name"), str) or len(function["name"]) > 128:
                raise LocalRuntimeError("protocol", "Local endpoint returned an invalid tool-function name")
            call_id = str(call.get("id") or f"local-{round_number}-{index}")
            if len(call_id) > 128:
                raise LocalRuntimeError("protocol", "Local endpoint returned an oversized tool-call ID")
            if call_id in call_ids:
                raise LocalRuntimeError("protocol", "Local endpoint returned duplicate tool-call IDs")
            call_ids.add(call_id)
            normalized.append({"id": call_id, "type": "function", "function": {"name": function["name"], "arguments": function.get("arguments", "{}")}})
        # Validate the complete call envelope before any tool has side effects.
        for call in normalized:
            call_id, function = call["id"], call["function"]
            name, arguments = function.get("name"), function.get("arguments", "{}")
            if calls_used >= tool_budget:
                result = {"error": "Tool limit reached; finish from collected evidence without inventing facts"}
            else:
                calls_used += 1
                try:
                    if not isinstance(arguments, str) or len(arguments) > config.max_tool_chars:
                        raise ValueError("Tool arguments exceed the configured local bound")
                    parsed = json.loads(arguments)
                    if not isinstance(parsed, dict) or name not in allowed_tools:
                        raise ValueError("Invalid tool name or arguments")
                except (ValueError, TypeError, RecursionError):
                    malformed += 1
                    if malformed > 1:
                        raise LocalRuntimeError("malformed_tool", "Local model repeated invalid tool arguments after one repair opportunity")
                    result = {"error": "Use a declared tool name and one valid JSON object for arguments; one repair opportunity remains"}
                else:
                    try:
                        raw = execute_tool(name, json.dumps(parsed))
                    except Exception:
                        raw = {"error": "App tool failed; no verified product evidence was returned"}
                    try:
                        result = json.loads(raw) if isinstance(raw, str) else raw
                    except (ValueError, TypeError):
                        result = {"error": "App tool returned invalid JSON; do not infer product facts"}
                    collect_evidence(result, evidence)
            results.append({"role": "tool", "tool_call_id": call_id, "content": bounded_tool_result(result, config)})
        exchanges.append([{"role": "assistant", "content": None, "tool_calls": normalized}, *results])
        # Keep only complete bounded exchanges; retained facts live separately.
        exchanges = exchanges[-config.max_history_exchanges:]
    raise LocalRuntimeError("tool_limit", "Local conversation exhausted its bounded rounds without final Markdown")
