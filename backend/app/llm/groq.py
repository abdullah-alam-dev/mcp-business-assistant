"""Optional Groq provider via its OpenAI-compatible Chat Completions API (httpx, streaming)."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.llm.base import (
    ChatSession, HistoryMessage, LLMError, LLMProvider, ProviderInfo, TextDelta, ToolCall, ToolCalls, ToolDef,
    inline_schema,
)

log = logging.getLogger("biz.llm.groq")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
RETRYABLE = {408, 429, 500, 502, 503, 504}


class GroqProvider(LLMProvider):
    def __init__(self, api_key: str, model: str, *, timeout_seconds: float = 60.0, max_retries: int = 3,
                 transport: httpx.AsyncBaseTransport | None = None):
        if not api_key:
            raise ValueError("GROQ_API_KEY is not configured")
        self.api_key, self.model, self.max_retries = api_key, model, max_retries
        self.timeout = timeout_seconds
        self.transport = transport
        self.info = ProviderInfo(name="groq", model=model, simulated=False, label=f"Groq ({model})")

    def start_session(self, system_prompt: str, history: list[HistoryMessage], user_message: str,
                      tools: list[ToolDef]) -> ChatSession:
        return GroqSession(self, system_prompt, history, user_message, tools)


class GroqSession(ChatSession):
    def __init__(self, p: GroqProvider, system_prompt: str, history: list[HistoryMessage], user_message: str,
                 tools: list[ToolDef]):
        self.p = p
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        self.messages += [{"role": m.role, "content": m.content} for m in history]
        self.messages.append({"role": "user", "content": user_message})
        self.tools = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                        "parameters": inline_schema(t.parameters)}} for t in tools]

    async def step(self, allow_tools: bool = True) -> AsyncIterator[TextDelta | ToolCalls]:
        import asyncio
        import random

        body: dict[str, Any] = {"model": self.p.model, "messages": self.messages, "temperature": 0.2,
                                "stream": True, "max_tokens": 4096}
        if self.tools:
            body["tools"] = self.tools
            body["tool_choice"] = "auto" if allow_tools else "none"
        headers = {"Authorization": f"Bearer {self.p.api_key}", "Content-Type": "application/json"}
        last: LLMError | None = None
        for attempt in range(max(1, self.p.max_retries)):
            text, calls_acc, emitted = "", {}, False
            try:
                async with httpx.AsyncClient(timeout=self.p.timeout, transport=self.p.transport) as client:
                    async with client.stream("POST", GROQ_URL, json=body, headers=headers) as resp:
                        if resp.status_code != 200:
                            detail = (await resp.aread()).decode(errors="replace")[:200]
                            raise LLMError(f"Groq API error {resp.status_code}: {detail}",
                                           retryable=resp.status_code in RETRYABLE, status=resp.status_code)
                        async for line in resp.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            delta = json.loads(data)["choices"][0].get("delta", {})
                            if delta.get("content"):
                                emitted = True
                                text += delta["content"]
                                yield TextDelta(delta["content"])
                            for tc in delta.get("tool_calls") or []:
                                acc = calls_acc.setdefault(tc["index"], {"id": "", "name": "", "args": ""})
                                acc["id"] = tc.get("id") or acc["id"]
                                fn = tc.get("function") or {}
                                acc["name"] += fn.get("name") or ""
                                acc["args"] += fn.get("arguments") or ""
                msg: dict[str, Any] = {"role": "assistant", "content": text or None}
                calls = []
                if calls_acc:
                    msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
                                         for c in calls_acc.values()]
                    for c in calls_acc.values():
                        try:
                            args: Any = json.loads(c["args"] or "{}")
                        except json.JSONDecodeError:
                            args = {"__malformed_json__": c["args"][:500]}
                        calls.append(ToolCall(id=c["id"], name=c["name"], arguments=args))
                self.messages.append(msg)
                if calls:
                    yield ToolCalls(calls)
                return
            except LLMError as exc:
                last = exc
            except httpx.HTTPError as exc:
                last = LLMError(f"Groq request failed: {type(exc).__name__}", retryable=True)
            if emitted or not last.retryable or attempt == self.p.max_retries - 1:
                raise last
            await asyncio.sleep(min(10.0, 1.5 * 2 ** attempt) * (0.5 + random.random()))
        raise last or LLMError("Groq request failed")

    def add_tool_results(self, results: list[tuple[ToolCall, dict[str, Any]]]) -> None:
        for call, result in results:
            self.messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result, default=str)})
