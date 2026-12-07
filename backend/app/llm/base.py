"""Provider-agnostic LLM interface.

A provider creates a *session* for one assistant turn. The session keeps the
provider-native message history (needed e.g. to round-trip Gemini thought
signatures) and exposes a single streaming ``step()``:

    async for event in session.step(allow_tools=True):
        TextDelta  -> stream to the UI
        ToolCalls  -> orchestrator executes them via MCP, then session.add_tool_results(...)

All model output is treated as untrusted by the orchestrator.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import random
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

log = logging.getLogger("biz.llm")
T = TypeVar("T")


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Any  # untrusted: validated by orchestrator & MCP server


@dataclass
class TextDelta:
    text: str


@dataclass
class TextReset:
    """The text streamed so far in this step was abandoned by a mid-stream failure; a retry follows."""


@dataclass
class Notice:
    """User-facing progress note from the provider (e.g. the service is busy and the step is being retried)."""
    message: str


@dataclass
class ToolCalls:
    calls: list[ToolCall]


@dataclass
class HistoryMessage:
    role: Literal["user", "assistant"]
    content: str


@dataclass
class ToolDef:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass
class ProviderInfo:
    name: str
    model: str
    simulated: bool
    label: str
    extra: dict[str, Any] = field(default_factory=dict)


class LLMError(Exception):
    """Provider failure with a user-safe message."""

    def __init__(self, message: str, *, retryable: bool = False, status: int | None = None):
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.status = status


class ChatSession(ABC):
    model_used: str | None = None  # actual model that produced the last step (fallbacks may differ)

    @abstractmethod
    def step(self, allow_tools: bool = True) -> AsyncIterator[TextDelta | TextReset | Notice | ToolCalls]: ...

    @abstractmethod
    def add_tool_results(self, results: list[tuple[ToolCall, dict[str, Any]]]) -> None: ...


class LLMProvider(ABC):
    info: ProviderInfo

    @abstractmethod
    def start_session(self, system_prompt: str, history: list[HistoryMessage], user_message: str,
                      tools: list[ToolDef]) -> ChatSession: ...


async def with_retries(fn: Callable[[], Awaitable[T]], *, attempts: int, base_delay: float = 1.0,
                       max_delay: float = 12.0) -> T:
    """Exponential backoff with jitter for retryable provider errors (429/5xx/timeouts)."""
    last: LLMError | None = None
    for i in range(max(1, attempts)):
        try:
            return await fn()
        except LLMError as exc:
            last = exc
            if not exc.retryable or i == attempts - 1:
                raise
            delay = min(max_delay, base_delay * 2 ** i) * (0.5 + random.random())
            log.warning("LLM call failed (%s); retry %d/%d in %.1fs", exc.message, i + 1, attempts - 1, delay)
            await asyncio.sleep(delay)
    assert last is not None
    raise last


# ------------------------------------------------------- JSON schema helpers --
_DROP_KEYS = {"title", "$schema", "additionalProperties", "default", "examples"}


def inline_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Resolve local ``$ref``s into a self-contained schema and drop keys that some
    function-calling APIs reject. Keeps validation constraints (min/max/enum/pattern)."""
    defs = schema.get("$defs", {}) or schema.get("definitions", {})

    def walk(node: Any, depth: int = 0) -> Any:
        """Walk a SCHEMA node. Annotation keys (title, default, ...) are dropped only at schema level;
        the keys of a ``properties`` mapping are property NAMES and are always preserved (a tool may
        legitimately have a parameter called ``title``)."""
        if depth > 40:
            return {}
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].split("/")[-1]
                merged = {**copy.deepcopy(defs.get(name, {})), **{k: v for k, v in node.items() if k != "$ref"}}
                return walk(merged, depth + 1)
            out: dict[str, Any] = {}
            for k, v in node.items():
                if k in _DROP_KEYS or k in ("$defs", "definitions"):
                    continue
                if k in ("properties", "patternProperties") and isinstance(v, dict):
                    out[k] = {name: walk(sub, depth + 1) for name, sub in v.items()}
                else:
                    out[k] = walk(v, depth + 1)
            return out
        if isinstance(node, list):
            return [walk(x, depth + 1) for x in node]
        return node

    out = walk(schema)
    out.setdefault("type", "object")
    out.setdefault("properties", {})
    return out
