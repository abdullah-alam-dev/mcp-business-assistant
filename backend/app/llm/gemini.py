"""Google Gemini provider (google-genai SDK) with streaming + native function calling.

* Tool schemas come from MCP discovery (``parameters_json_schema``).
* Model ``thought`` parts are never surfaced (private reasoning stays private) but the
  original parts - including thought signatures - are kept in the session history so
  multi-step function calling remains valid.
* Bounded latency (F-M13): each ``step`` has a hard wall-clock budget across all retries
  and fallback models; each attempt must deliver its first streamed chunk within
  ``first_chunk_timeout`` and subsequent chunks within ``chunk_timeout``.
* Circuit breaker: a model that fails with 429/5xx/timeout is skipped for a cooldown. The
  state is persisted to a small JSON file so a restarted process does not re-discover an
  outage the slow way.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.llm.base import (
    ChatSession, HistoryMessage, LLMError, LLMProvider, Notice, ProviderInfo, TextDelta, TextReset, ToolCall,
    ToolCalls, ToolDef,
    inline_schema,
)

log = logging.getLogger("biz.llm.gemini")
RETRYABLE = {408, 429, 500, 502, 503, 504}


class GeminiProvider(LLMProvider):
    def __init__(self, api_key: str, model: str, *, fallback_models: list[str] | None = None,
                 timeout_seconds: float = 60.0, max_retries: int = 3, step_budget_seconds: float = 30.0,
                 first_chunk_timeout_seconds: float = 15.0, state_path: Path | None = None,
                 cooldown_seconds: float = 180.0, busy_retry_delay_seconds: float = 8.0):
        if not api_key:
            raise ValueError("GEMINI_API_KEY is not configured")
        self._client = genai.Client(api_key=api_key,
                                    http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)))
        self.models = [model, *[m for m in (fallback_models or []) if m != model]]
        self.max_retries = max_retries
        self.step_budget = step_budget_seconds
        self.first_chunk_timeout = first_chunk_timeout_seconds
        self.chunk_timeout = timeout_seconds
        self.cooldown_seconds = cooldown_seconds
        self.busy_retry_delay = busy_retry_delay_seconds
        self.state_path = state_path
        self._cooldown: dict[str, float] = self._load_state()  # model -> wall-clock time until skipped
        self.info = ProviderInfo(name="gemini", model=model, simulated=False, label=f"Google Gemini ({model})")

    # ------------------------------------------------------- circuit breaker
    def _load_state(self) -> dict[str, float]:
        try:
            if self.state_path and self.state_path.exists():
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                return {k: float(v) for k, v in data.get("cooldown_until", {}).items() if float(v) > time.time()}
        except (OSError, ValueError):
            log.warning("could not read provider state; starting fresh")
        return {}

    def _save_state(self) -> None:
        if not self.state_path:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"cooldown_until": self._cooldown}), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            log.warning("could not persist provider state")

    def candidate_models(self) -> list[str]:
        now = time.time()
        healthy = [m for m in self.models if self._cooldown.get(m, 0) <= now]
        return healthy or list(self.models)

    def trip(self, model: str) -> None:
        self._cooldown[model] = time.time() + self.cooldown_seconds
        self._save_state()

    def reset(self, model: str) -> None:
        if self._cooldown.pop(model, None) is not None:
            self._save_state()

    def start_session(self, system_prompt: str, history: list[HistoryMessage], user_message: str,
                      tools: list[ToolDef]) -> ChatSession:
        return GeminiSession(self, system_prompt, history, user_message, tools)


class GeminiSession(ChatSession):
    def __init__(self, provider: GeminiProvider, system_prompt: str, history: list[HistoryMessage],
                 user_message: str, tools: list[ToolDef]):
        self.p = provider
        self.system_prompt = system_prompt
        self.contents: list[types.Content] = [
            types.Content(role="user" if m.role == "user" else "model", parts=[types.Part(text=m.content)])
            for m in history]
        self.contents.append(types.Content(role="user", parts=[types.Part(text=user_message)]))
        self.declarations = [types.FunctionDeclaration(name=t.name, description=t.description,
                                                       parameters_json_schema=inline_schema(t.parameters))
                             for t in tools]
        self.model_used: str | None = None

    def _config(self, allow_tools: bool) -> types.GenerateContentConfig:
        cfg: dict[str, Any] = {"system_instruction": self.system_prompt, "temperature": 0.2,
                               "max_output_tokens": 4096}
        if self.declarations:
            cfg["tools"] = [types.Tool(function_declarations=self.declarations)]
            cfg["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)
            cfg["tool_config"] = types.ToolConfig(function_calling_config=types.FunctionCallingConfig(
                mode=types.FunctionCallingConfigMode.AUTO if allow_tools else types.FunctionCallingConfigMode.NONE))
        return types.GenerateContentConfig(**cfg)

    async def step(self, allow_tools: bool = True) -> AsyncIterator[TextDelta | TextReset | Notice | ToolCalls]:
        deadline = time.monotonic() + self.p.step_budget
        last_error: LLMError | None = None
        for busy_pass in range(2):
            for model in self.p.candidate_models() if busy_pass == 0 else list(self.p.models):
                for attempt in range(max(1, self.p.max_retries)):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.5:
                        raise LLMError(f"AI provider did not respond within the {self.p.step_budget:.0f}s step budget"
                                       + (f" (last error: {last_error.message})" if last_error else ""), retryable=False)
                    emitted = False
                    parts: list[types.Part] = []
                    calls: list[ToolCall] = []
                    try:
                        stream = await asyncio.wait_for(
                            self.p._client.aio.models.generate_content_stream(
                                model=model, contents=self.contents, config=self._config(allow_tools)),
                            timeout=min(self.p.first_chunk_timeout, remaining))
                        iterator = stream.__aiter__()
                        first = True
                        while True:
                            remaining = deadline - time.monotonic()
                            limit = self.p.first_chunk_timeout if first else self.p.chunk_timeout
                            try:
                                chunk = await asyncio.wait_for(iterator.__anext__(), timeout=max(0.1, min(limit, remaining)))
                            except StopAsyncIteration:
                                break
                            first = False
                            for cand in chunk.candidates or []:
                                for part in (cand.content.parts if cand.content and cand.content.parts else []):
                                    parts.append(part)
                                    if part.function_call is not None:
                                        fc = part.function_call
                                        calls.append(ToolCall(id=fc.id or f"call_{uuid.uuid4().hex[:10]}",
                                                              name=fc.name or "", arguments=dict(fc.args or {})))
                                    elif part.text and not part.thought:
                                        emitted = True
                                        yield TextDelta(part.text)
                        self.model_used = model
                        self.p.reset(model)
                        self.contents.append(types.Content(role="model", parts=parts or [types.Part(text="")]))
                        if calls:
                            yield ToolCalls(calls)
                        return
                    except genai_errors.APIError as exc:
                        code = getattr(exc, "code", None)
                        msg = f"Gemini API error {code} on {model}: {str(getattr(exc, 'message', '') or exc)[:200]}"
                        last_error = LLMError(msg, retryable=code in RETRYABLE, status=code)
                    except TimeoutError:
                        last_error = LLMError(f"Gemini timed out on {model}", retryable=True, status=408)
                    except OSError as exc:
                        last_error = LLMError(f"Gemini request failed on {model}: {type(exc).__name__}", retryable=True)
                    except Exception as exc:  # httpx timeouts etc.
                        name = type(exc).__name__
                        last_error = LLMError(f"Gemini request failed on {model}: {name}",
                                              retryable="Timeout" in name or "Connect" in name)
                    if emitted:
                        if not last_error.retryable:
                            raise last_error
                        # Overloaded mid-answer (Gemini sends 503 inside a 200 stream): the caller discards the
                        # partial text and the step is retried / falls back like any other transient failure.
                        yield TextReset()
                    if not last_error.retryable:
                        raise last_error
                    if last_error.status in (408, 429, 503) or attempt >= 1:
                        break  # overloaded / quota / slow / repeated failure: move to the fallback model now
                    delay = min(4.0, 1.0 * 2 ** attempt) * (0.5 + random.random())
                    delay = min(delay, max(0.0, deadline - time.monotonic() - 1))
                    log.warning("%s; retrying in %.1fs", last_error.message, delay)
                    await asyncio.sleep(delay)
                self.p.trip(model)
                log.warning("model %s unavailable (cooling down %.0fs), trying fallback", model, self.p.cooldown_seconds)
            # Every model is overloaded / rate limited / slow: wait once and give the chain one more pass
            # (Gemini 503 spikes are usually short) before giving up, if the step budget still allows it.
            wait = min(self.p.busy_retry_delay, deadline - time.monotonic() - 5)
            if busy_pass or last_error is None or last_error.status not in (408, 429, 503) or wait <= 0:
                break
            log.warning("all Gemini models busy (%s); retrying the chain in %.0fs", last_error.message, wait)
            yield Notice("The AI service is busy, retrying…")
            await asyncio.sleep(wait)
        raise last_error or LLMError("Gemini request failed")

    def add_tool_results(self, results: list[tuple[ToolCall, dict[str, Any]]]) -> None:
        parts = [types.Part(function_response=types.FunctionResponse(
            id=call.id if not call.id.startswith("call_") else None, name=call.name, response=result))
            for call, result in results]
        self.contents.append(types.Content(role="user", parts=parts))
