"""Supervised MCP client pool used by the AI orchestrator (F-H1, F-M10).

* Spawns ``pool_size`` MCP server subprocesses over **stdio** (or connects in-process for
  tests) using the official SDK ``mcp.Client``. Each connection is owned by a dedicated
  supervisor task that pings it periodically and respawns it with bounded exponential
  backoff when the transport dies. The SDK client's task group is entered and exited inside
  that one task, so recovery never crosses task/cancel-scope boundaries.
* Health is truthful: ``health()`` reports per-connection liveness and actively pings.
* Discovery: ``tools/list`` once a connection is up; never hardcoded.
* Every ``tools/call`` gets a FRESH single-use identity assertion bound to the tool name and
  arguments (signed with the identity key - not the master secret).
* Safe retries: after a transport failure a call is retried once on a healthy connection.
  Read-only tools are naturally idempotent; proposal tools carry an idempotency key so a
  retried proposal returns the original approval request instead of creating a duplicate.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer

from app.config import BACKEND_DIR
from app.mcp_server.server import IDEMPOTENCY_META_KEY
from app.security.ed25519 import public_hex
from app.security.rbac import Principal
from app.security.tokens import IDENTITY_META_KEY, issue_identity_assertion

log = logging.getLogger("biz.mcp_client")
PERMISSION_META_KEY = "biz.assistant/required_permission"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    required_permission: str | None
    category: str
    read_only: bool


@dataclass
class ToolCallOutcome:
    ok: bool
    data: dict[str, Any] | None
    error: str | None
    duration_ms: int
    raw_text: str = ""
    attempts: int = 1
    transport_error: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


class _Connection:
    """One supervised MCP session."""

    def __init__(self, index: int, factory: Callable[[], Client], interval: float):
        self.index, self.factory, self.interval = index, factory, interval
        self.client: Client | None = None
        self.ready = asyncio.Event()
        self.restart = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.closing = False
        self.restarts = 0
        self.consecutive_failures = 0
        self.last_error: str | None = None
        self.connected_since: float | None = None
        self.tools: list[Any] | None = None

    @property
    def healthy(self) -> bool:
        return self.client is not None and self.ready.is_set()

    async def supervise(self) -> None:
        backoff = 0.25
        while not self.closing:
            try:
                async with self.factory() as client:
                    self.tools = (await asyncio.wait_for(client.list_tools(), 30)).tools
                    self.client = client
                    self.connected_since = time.monotonic()
                    self.consecutive_failures = 0
                    self.ready.set()
                    backoff = 0.25
                    while not self.closing:
                        try:
                            await asyncio.wait_for(self.restart.wait(), timeout=self.interval)
                            break  # restart requested by a failed call
                        except TimeoutError:
                            try:
                                await asyncio.wait_for(_probe(client), timeout=5)
                            except Exception as exc:  # noqa: BLE001 - any failure means the session is dead
                                self.last_error = f"liveness probe failed: {type(exc).__name__}"
                                break
            except BaseException as exc:  # noqa: BLE001 - transport death surfaces in many shapes
                if self.closing and isinstance(exc, asyncio.CancelledError):
                    raise
                self.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                if isinstance(exc, asyncio.CancelledError) and not self.closing:
                    # Cancellation caused by the SDK's task group after transport death: absorb and recover.
                    current = asyncio.current_task()
                    if current is not None:
                        current.uncancel()
            finally:
                self.client = None
                self.ready.clear()
                self.restart.clear()
            if self.closing:
                break
            self.restarts += 1
            self.consecutive_failures += 1
            log.warning("MCP connection %d down (%s); respawning in %.2fs", self.index, self.last_error, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 15.0)


class BusinessMCPClient:
    def __init__(self, *, identity_key: str, identity_ttl_seconds: int = 30, tool_timeout_seconds: float = 30.0,
                 db_path: Path | None = None, audit_key_mcp: str | None = None, approval_ttl_minutes: int = 30,
                 second_approver_ops: list[str] | None = None, max_pending: int = 20,
                 inprocess_server: MCPServer | None = None, pool_size: int = 1,
                 health_interval_seconds: float = 10.0, recovery_timeout_seconds: float = 20.0):
        self._identity_key = identity_key
        self._ttl = identity_ttl_seconds
        self._timeout = tool_timeout_seconds
        self._recovery_timeout = recovery_timeout_seconds
        self.transport = "inprocess" if inprocess_server is not None else "stdio"
        if inprocess_server is not None:
            def factory() -> Client:
                return Client(inprocess_server, read_timeout_seconds=tool_timeout_seconds + 5, client_info=_client_info())
            pool_size = 1
        else:
            if audit_key_mcp is None or db_path is None:
                raise ValueError("stdio transport requires db_path and audit_key_mcp")
            params = StdioServerParameters(
                command=sys.executable, args=["-m", "app.mcp_server"], cwd=str(BACKEND_DIR),
                env={"BIZ_MCP_DB_PATH": str(db_path), "BIZ_MCP_IDENTITY_PUBLIC_KEY": public_hex(identity_key),
                     "BIZ_MCP_AUDIT_KEY": audit_key_mcp, "BIZ_MCP_APPROVAL_TTL_MINUTES": str(approval_ttl_minutes),
                     "BIZ_MCP_SECOND_APPROVER_OPS": json.dumps(second_approver_ops or ["bulk_update", "delete", "workflow"]),
                     "BIZ_MCP_MAX_PENDING": str(max_pending), "PYTHONUNBUFFERED": "1"})

            def factory() -> Client:
                return Client(params, read_timeout_seconds=tool_timeout_seconds + 5, client_info=_client_info())
        self._conns = [_Connection(i, factory, health_interval_seconds) for i in range(max(1, pool_size))]
        self._rr = itertools.count()
        self._tools: list[ToolSpec] | None = None

    # ------------------------------------------------------------ lifecycle
    async def __aenter__(self) -> BusinessMCPClient:
        for c in self._conns:
            c.task = asyncio.create_task(c.supervise(), name=f"mcp-supervisor-{c.index}")
        await self._wait_any_ready(60)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        for c in self._conns:
            c.closing = True
            c.restart.set()
        tasks = [c.task for c in self._conns if c.task]
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=10)
            for t in pending:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _wait_any_ready(self, timeout: float) -> _Connection:
        deadline = time.monotonic() + timeout
        while True:
            healthy = [c for c in self._conns if c.healthy]
            if healthy:
                return healthy[next(self._rr) % len(healthy)]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("No healthy MCP connection available")
            waiters = [asyncio.create_task(c.ready.wait()) for c in self._conns]
            done, pending = await asyncio.wait(waiters, timeout=min(remaining, 1.0), return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()

    # ------------------------------------------------------------ discovery
    async def list_tools(self, refresh: bool = False) -> list[ToolSpec]:
        if self._tools is None or refresh:
            conn = await self._wait_any_ready(self._recovery_timeout)
            raw = conn.tools if (conn.tools and not refresh) else (await conn.client.list_tools()).tools  # type: ignore[union-attr]
            specs = []
            for t in raw:
                meta = t.meta or {}
                ann = t.annotations
                specs.append(ToolSpec(
                    name=t.name, description=t.description or "", input_schema=t.input_schema,
                    output_schema=t.output_schema, required_permission=meta.get(PERMISSION_META_KEY),
                    category=meta.get("biz.assistant/category", "read"),
                    read_only=bool(ann.read_only_hint) if ann and ann.read_only_hint is not None else False))
            self._tools = specs
        return self._tools

    async def tools_for(self, principal: Principal) -> list[ToolSpec]:
        """Least-privilege discovery: only advertise tools the user may actually invoke."""
        return [t for t in await self.list_tools()
                if t.required_permission is None or principal.has(t.required_permission)]

    # ------------------------------------------------------------ health
    async def health(self, ping: bool = True) -> dict[str, Any]:
        conns = []
        for c in self._conns:
            alive = c.healthy
            if alive and ping and c.client is not None:
                try:
                    await asyncio.wait_for(_probe(c.client), timeout=3)
                except Exception as exc:  # noqa: BLE001
                    alive = False
                    c.last_error = f"liveness probe failed: {type(exc).__name__}"
                    c.ready.clear()
                    c.restart.set()
            conns.append({"index": c.index, "healthy": alive, "restarts": c.restarts, "last_error": c.last_error})
        healthy = sum(1 for c in conns if c["healthy"])
        return {"connected": healthy > 0, "healthy_connections": healthy, "pool_size": len(conns),
                "transport": self.transport, "tool_count": len(self._tools or []), "connections": conns}

    # ------------------------------------------------------------ calls
    async def call_tool(self, name: str, arguments: dict[str, Any], *, principal_user_id: int,
                        conversation_id: str | None, idempotency_key: str | None = None) -> ToolCallOutcome:
        started = time.perf_counter()
        spec = next((t for t in (self._tools or []) if t.name == name), None)
        read_only = bool(spec and spec.read_only)
        if not read_only and idempotency_key is None:
            idempotency_key = uuid.uuid4().hex  # makes a transport-level retry safe
        last_error = "unknown error"
        max_attempts = len(self._conns) + 1  # every pooled session may be dead; then wait for a respawn
        for attempt in range(1, max_attempts + 1):
            try:
                conn = await self._wait_any_ready(self._recovery_timeout)
            except TimeoutError:
                last_error = "MCP server unavailable (recovery in progress)"
                break
            meta: dict[str, Any] = {IDENTITY_META_KEY: issue_identity_assertion(
                self._identity_key, principal_user_id, conversation_id, self._ttl, tool=name, arguments=arguments)}
            if idempotency_key:
                meta[IDEMPOTENCY_META_KEY] = idempotency_key
            client = conn.client
            if client is None:
                continue
            try:
                result = await asyncio.wait_for(
                    client.call_tool(name, arguments, read_timeout_seconds=self._timeout, meta=meta),
                    timeout=self._timeout + 2)
            except TimeoutError:
                last_error = f"Tool '{name}' timed out after {self._timeout:.0f}s"
                if attempt == 1 and (read_only or idempotency_key):
                    continue  # a timed-out call is retried at most once
                break
            except Exception as exc:  # noqa: BLE001 - transport / protocol failure
                last_error = f"Tool call failed: {str(exc)[:200]}"
                log.warning("MCP call %s failed on connection %d (attempt %d): %s", name, conn.index, attempt, exc)
                conn.ready.clear()   # never hand this session out again; the supervisor respawns it
                conn.restart.set()
                if attempt < max_attempts and (read_only or idempotency_key):
                    continue
                break
            ms = int((time.perf_counter() - started) * 1000)
            text = "\n".join(getattr(c, "text", "") for c in result.content if getattr(c, "type", "") == "text")
            if result.is_error:
                return ToolCallOutcome(False, None, _clean_error(text), ms, raw_text=text, attempts=attempt)
            data = result.structured_content
            if data is None:
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    data = {"text": text}
            if isinstance(data, dict) and "data" in data and "tool" in data:
                data = data["data"]
            return ToolCallOutcome(True, data, None, ms, raw_text=text, attempts=attempt)
        return ToolCallOutcome(False, None, last_error, int((time.perf_counter() - started) * 1000),
                               attempts=max_attempts, transport_error=True)


async def _probe(client: Client) -> None:
    """Liveness probe. ``ping`` was removed in MCP protocol 2026-07-28, so issue a real
    ``tools/list`` round-trip that bypasses the client-side response cache."""
    await client.list_tools(cache_mode="bypass")


def _clean_error(text: str) -> str:
    text = text.strip()
    for prefix in ("Error executing tool ",):
        if text.startswith(prefix):
            rest = text[len(prefix):]
            text = rest.split(": ", 1)[1] if ": " in rest else rest
    return text[:800] or "Tool returned an error"


def _client_info() -> Any:
    from mcp.types import Implementation
    return Implementation(name="business-assistant-orchestrator", version="2.0.0")
