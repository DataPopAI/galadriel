"""xAI chat client (OpenAI-compatible ``/v1/chat/completions``), the spend meter and the call log.

Every call: JSON-object output, a hard timeout, its tokens and cost metered against the daily and monthly
budget BEFORE it is sent (an estimate) and AFTER (the real usage), and one line in ``llm_calls.jsonl``.
Over budget or with no ``XAI_API_KEY`` the gate returns ``None`` — the code guards keep running regardless,
and an agent that cannot be asked simply means no new entries.

The API key is read from the environment only (``/etc/galadriel/env``) and is never logged or returned.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

from agents.settings import PRICES_USD_PER_M

__all__ = [
    "CallResult",
    "ChatClient",
    "CostMeter",
    "FakeClient",
    "LlmError",
    "LlmGate",
    "XaiClient",
    "client_from_env",
    "cost_usd",
]

log = logging.getLogger("galadriel.agents.llm")


class LlmError(RuntimeError):
    pass


@dataclass(frozen=True)
class CallResult:
    obj: dict[str, Any]
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    latency_ms: int
    model: str


class ChatClient(Protocol):
    def chat(self, model: str, system: str, user: str, *, reasoning: str | None, max_tokens: int) -> CallResult: ...


def cost_usd(model: str, prompt: int, cached: int, completion: int) -> float:
    pin, pcache, pout = PRICES_USD_PER_M.get(model, max(PRICES_USD_PER_M.values()))
    fresh = max(0, prompt - cached)
    return (fresh * pin + cached * pcache + completion * pout) / 1e6


def _parse_json(text: str) -> dict[str, Any]:
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{") :] if "{" in t else t
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b < a:
        raise LlmError("reply is not a JSON object")
    obj = json.loads(t[a : b + 1])
    if not isinstance(obj, dict):
        raise LlmError("reply is not a JSON object")
    return obj


class XaiClient:
    def __init__(
        self, api_key: str, base_url: str, timeout: float, transport: httpx.BaseTransport | None = None,
        retries: int = 1,
    ):  # fmt: skip
        self.retries = retries
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout, connect=10.0),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            transport=transport,
        )

    def chat(self, model: str, system: str, user: str, *, reasoning: str | None, max_tokens: int) -> CallResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "max_tokens": max_tokens,
            "temperature": 0.2,
        }
        if reasoning and reasoning != "default":
            body["reasoning_effort"] = reasoning
        t0 = time.monotonic()
        r = None
        for attempt in range(self.retries + 1):
            try:
                r = self._http.post("/chat/completions", json=body)
                break
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                if attempt >= self.retries:
                    raise LlmError(f"xAI unreachable: {type(exc).__name__} after {attempt + 1} tries") from exc
                log.warning("xAI %s on %s, retrying", type(exc).__name__, model)
            except httpx.HTTPError as exc:
                raise LlmError(f"xAI unreachable: {type(exc).__name__}") from exc
        assert r is not None
        if r.status_code != 200:
            raise LlmError(f"xAI HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        usage = data.get("usage") or {}
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return CallResult(
            obj=_parse_json(text),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            cached_tokens=int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=int((time.monotonic() - t0) * 1000),
            model=str(data.get("model") or model),
        )


class FakeClient:
    """Tests: replies come from ``responder(model, system, user)``; usage is a fixed small count."""

    def __init__(self, responder: Callable[[str, str, str], Mapping[str, Any]]):
        self.responder = responder
        self.calls: list[tuple[str, str, str]] = []

    def chat(self, model: str, system: str, user: str, *, reasoning: str | None, max_tokens: int) -> CallResult:
        self.calls.append((model, system, user))
        return CallResult(dict(self.responder(model, system, user)), len(user) // 4, 0, 100, 5, model)


class CostMeter:
    """Spend in USD by IST day and month, persisted so a restart keeps counting."""

    def __init__(self, path: Path, daily: float, monthly: float):
        self.path, self.daily, self.monthly = path, daily, monthly
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {"day": "", "month": "", "spent_day": 0.0, "spent_month": 0.0, "calls_day": 0}
        with contextlib.suppress(OSError, ValueError):
            self.state.update(json.loads(path.read_text()))

    def _roll(self, now: dt.datetime) -> None:
        d, m = now.date().isoformat(), now.strftime("%Y-%m")
        if self.state["month"] != m:
            self.state.update(month=m, spent_month=0.0)
        if self.state["day"] != d:
            self.state.update(day=d, spent_day=0.0, calls_day=0)

    def allow(self, now: dt.datetime, estimate: float) -> str | None:
        with self.lock:
            self._roll(now)
            if float(self.state["spent_day"]) + estimate > self.daily:
                return "DAILY_AI_BUDGET"
            if float(self.state["spent_month"]) + estimate > self.monthly:
                return "MONTHLY_AI_BUDGET"
            return None

    def add(self, now: dt.datetime, usd: float) -> None:
        with self.lock:
            self._roll(now)
            self.state["spent_day"] = float(self.state["spent_day"]) + usd
            self.state["spent_month"] = float(self.state["spent_month"]) + usd
            self.state["calls_day"] = int(self.state["calls_day"]) + 1
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state))
            os.replace(tmp, self.path)

    def view(self) -> dict[str, Any]:
        with self.lock:
            return {**self.state, "daily_budget": self.daily, "monthly_budget": self.monthly}


class LlmGate:
    """The only way an agent talks to a model: budget check, call, meter, log."""

    def __init__(self, client: ChatClient | None, meter: CostMeter, log_path: Path):
        self.client, self.meter, self.log_path = client, meter, log_path
        self.lock = threading.Lock()
        self.last_error: str | None = None

    @property
    def configured(self) -> bool:
        return self.client is not None

    def call(
        self,
        role: str,
        model: str,
        system: str,
        user: str,
        *,
        reasoning: str | None,
        max_tokens: int,
        now: dt.datetime,
    ) -> CallResult | None:
        if self.client is None:
            self.last_error = "XAI_API_KEY_MISSING"
            return None
        est = cost_usd(model, (len(system) + len(user)) // 3, 0, max_tokens)
        refused = self.meter.allow(now, est)
        if refused:
            self.last_error = refused
            self._log({"ts": now.isoformat(timespec="seconds"), "role": role, "model": model, "refused": refused})
            return None
        res = None
        for attempt in range(2):  # one retry, with twice the token room, on a cut or unparseable reply
            try:
                res = self.client.chat(model, system, user, reasoning=reasoning, max_tokens=max_tokens)
                break
            except (LlmError, ValueError) as exc:
                self.last_error = str(exc)[:200]
                self._log({"ts": now.isoformat(timespec="seconds"), "role": role, "model": model,
                           "error": self.last_error, "attempt": attempt + 1})  # fmt: skip
                bad_reply = isinstance(exc, ValueError) or "max_tokens" in str(exc) or "not a JSON" in str(exc)
                if attempt or not bad_reply:
                    return None
                max_tokens = min(2 * max_tokens, 8000)
        if res is None:
            return None
        usd = cost_usd(model, res.prompt_tokens, res.cached_tokens, res.completion_tokens)
        self.meter.add(now, usd)
        self.last_error = None
        self._log({"ts": now.isoformat(timespec="seconds"), "role": role, "model": res.model,
                   "in": res.prompt_tokens, "cached": res.cached_tokens, "out": res.completion_tokens,
                   "ms": res.latency_ms, "usd": round(usd, 6), "reply": res.obj})  # fmt: skip
        return res

    def _log(self, row: Mapping[str, Any]) -> None:
        with self.lock, self.log_path.open("a") as f:
            f.write(json.dumps(row, default=str) + "\n")


class AnthropicClient:
    """Claude Messages API (``POST https://api.anthropic.com/v1/messages``). Claude 5.5 models think
    adaptively (always on for Opus); ``reasoning`` is sent as ``output_config.effort`` (low … max). No
    sampling parameters (temperature / top_p are to be omitted on these models). The answer is the text
    blocks joined (thinking blocks come first and are skipped); the system prompt is marked for caching."""

    URL = "https://api.anthropic.com/v1"

    def __init__(
        self, api_key: str, timeout: float, transport: httpx.BaseTransport | None = None, retries: int = 1,
        workspace_id: str | None = None,
    ):  # fmt: skip
        self.retries = retries
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        if workspace_id:  # keys not scoped to a workspace must name one (HTTP 400 otherwise)
            headers["anthropic-workspace-id"] = workspace_id
        self._http = httpx.Client(
            base_url=self.URL, timeout=httpx.Timeout(timeout, connect=10.0), headers=headers, transport=transport
        )

    def chat(self, model: str, system: str, user: str, *, reasoning: str | None, max_tokens: int) -> CallResult:
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
        }
        if reasoning and reasoning not in {"default", "none"}:
            body["output_config"] = {"effort": reasoning}
        t0 = time.monotonic()
        r = None
        for attempt in range(self.retries + 1):
            try:
                r = self._http.post("/messages", json=body)
                break
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                if attempt >= self.retries:
                    raise LlmError(f"Claude unreachable: {type(exc).__name__} after {attempt + 1} tries") from exc
                log.warning("Claude %s on %s, retrying", type(exc).__name__, model)
            except httpx.HTTPError as exc:
                raise LlmError(f"Claude unreachable: {type(exc).__name__}") from exc
        assert r is not None
        if r.status_code != 200:
            raise LlmError(f"Claude HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        text = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")
        if data.get("stop_reason") == "max_tokens":  # a cut reply is never parsed (2026-12-12: invalid JSON)
            raise LlmError("Claude reply cut at max_tokens")
        u = data.get("usage") or {}
        cached = int(u.get("cache_read_input_tokens") or 0)
        prompt = int(u.get("input_tokens") or 0) + cached + int(u.get("cache_creation_input_tokens") or 0)
        return CallResult(
            obj=_parse_json(text),
            prompt_tokens=prompt,
            cached_tokens=cached,
            completion_tokens=int(u.get("output_tokens") or 0),
            latency_ms=int((time.monotonic() - t0) * 1000),
            model=str(data.get("model") or model),
        )


class RouterClient:
    """One client for every agent: ``claude-*`` models go to Anthropic, ``grok-*`` to xAI. When a Claude call
    fails (key, workspace, outage) and xAI is configured, the same request goes to ``fallback`` (grok-4.7,
    reasoning low) so the agents never go dark; the fallback is logged and visible in the call log."""

    def __init__(self, xai: XaiClient | None, anthropic: AnthropicClient | None, fallback: str | None = "grok-4.7"):
        self.xai, self.anthropic, self.fallback = xai, anthropic, fallback

    def chat(self, model: str, system: str, user: str, *, reasoning: str | None, max_tokens: int) -> CallResult:
        try:
            return self._route(model, system, user, reasoning=reasoning, max_tokens=max_tokens)
        except LlmError as exc:
            if not (model.startswith("claude-") and self.xai is not None and self.fallback):
                raise
            log.warning("Claude failed (%s): falling back to %s", str(exc)[:120], self.fallback)
            return self.xai.chat(self.fallback, system, user, reasoning="low", max_tokens=min(max_tokens, 700))

    def _route(self, model: str, system: str, user: str, *, reasoning: str | None, max_tokens: int) -> CallResult:
        c: ChatClient | None = self.anthropic if model.startswith("claude-") else self.xai
        if c is None:
            raise LlmError(
                f"no API key for {model} ({'ANTHROPIC_API_KEY' if model.startswith('claude-') else 'XAI_API_KEY'})"
            )
        return c.chat(model, system, user, reasoning=reasoning, max_tokens=max_tokens)


def client_from_env(base_url: str, timeout: float, retries: int = 1) -> RouterClient | None:
    """Keys from /etc/galadriel/env only (never logged): XAI_API_KEY and/or ANTHROPIC_API_KEY."""
    xk = os.environ.get("XAI_API_KEY", "").strip()
    ak = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not xk and not ak:
        return None
    return RouterClient(
        XaiClient(xk, base_url, timeout, retries=retries) if xk else None,
        AnthropicClient(ak, timeout, retries=retries, workspace_id=os.environ.get("ANTHROPIC_WORKSPACE_ID", "").strip())
        if ak
        else None,
    )
