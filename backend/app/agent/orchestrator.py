"""AI orchestration loop: LLM  <->  MCP client  <->  MCP server.

Treats every model output as untrusted:
* tool names must be in the set discovered via MCP *and* permitted for the user;
* arguments must be a JSON object under a size limit (schema validation happens again in
  the MCP server);
* hard bounds on steps, total tool calls, proposals per turn (F-M9), per-tool timeout and
  a strictly enforced wall-clock deadline for the whole turn (F-M13);
* identical repeated read calls are served from the turn cache (loop protection);
* identity is attached by the MCP client from the authenticated session; the model has no
  approve/execute capability. Proposals returned by MCP are independently re-validated and
  sealed by the API before the human ever sees them;
* every figure in the final answer is verified against the cited evidence;
* if the client disconnects / cancels, the partial answer is still persisted (F-L5).
Database access runs in worker threads so the event loop never blocks (F-M10).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from app.agent import conversations
from app.agent.grounding import Evidence, verify_answer
from app.agent.prompts import build_system_prompt
from app.config import Settings
from app.core.errors import DomainError, ValidationFailed
from app.core.util import canonical_json
from app.db.connection import open_db, transaction
from app.governance import approvals
from app.governance.audit import AuditSigner
from app.llm.base import LLMError, LLMProvider, Notice, TextDelta, TextReset, ToolCall, ToolCalls, ToolDef
from app.mcp_client.client import BusinessMCPClient
from app.security.rbac import USE_ASSISTANT, Principal

log = logging.getLogger("biz.agent")
MAX_MESSAGE_CHARS = 4000
MAX_ARGS_CHARS = 20_000


def _purpose(description: str) -> str:
    first = description.split(". ")[0].strip()
    return (first[:157] + "...") if len(first) > 160 else first


def shrink(data: Any, max_chars: int) -> tuple[Any, bool]:
    """Trim long lists until the JSON fits the model budget. Returns (data, truncated)."""
    if len(json.dumps(data, default=str)) <= max_chars:
        return data, False
    limit = 50
    while limit >= 1:
        def trim(o: Any) -> Any:
            if isinstance(o, list):
                return [trim(x) for x in o[:limit]]
            if isinstance(o, dict):
                return {k: trim(v) for k, v in o.items()}
            return o
        t = trim(data)
        if len(json.dumps(t, default=str)) <= max_chars:
            return t, True
        limit //= 2
    return {"note": "result too large; narrow the query"}, True


class TurnDeadline(Exception):
    pass


class Orchestrator:
    def __init__(self, provider: LLMProvider, mcp: BusinessMCPClient, db_path: Path, settings: Settings):
        self.provider, self.mcp, self.db_path, self.s = provider, mcp, db_path, settings
        self.signer = AuditSigner("api", settings.audit_key_api)

    # ------------------------------------------------------------- DB helpers
    def _db_start(self, principal: Principal, conversation_id: str | None, message: str):
        with open_db(self.db_path) as conn:
            with transaction(conn):
                if conversation_id:
                    conversations.require_owned(conn, principal, conversation_id)
                else:
                    conversation_id = conversations.create(conn, principal, message[:80])
            history = conversations.history_for_llm(conn, conversation_id)
            with transaction(conn):
                conversations.add_message(conn, conversation_id, "user", message)
        return conversation_id, history

    def _db_save(self, conversation_id: str, content: str, metadata: dict[str, Any]) -> int:
        with open_db(self.db_path) as conn, transaction(conn):
            return conversations.add_message(conn, conversation_id, "assistant", content, metadata)

    def _db_seal(self, principal: Principal, approval_id: str) -> None:
        with open_db(self.db_path) as conn:
            approvals.seal(conn, principal, approval_id, approval_key=self.s.approval_key, signer=self.signer)

    # ------------------------------------------------------------- main loop
    async def run(self, principal: Principal, conversation_id: str | None, message: str) -> AsyncIterator[dict[str, Any]]:
        started = time.monotonic()
        deadline = started + self.s.agent_turn_deadline_seconds
        if not principal.has(USE_ASSISTANT):
            yield {"type": "error", "message": "You are not permitted to use the assistant"}
            return
        message = (message or "").strip()
        if not message:
            yield {"type": "error", "message": "Message is empty"}
            return
        if len(message) > MAX_MESSAGE_CHARS:
            yield {"type": "error", "message": f"Message exceeds {MAX_MESSAGE_CHARS} characters"}
            return
        try:
            conversation_id, history = await asyncio.to_thread(self._db_start, principal, conversation_id, message)
        except DomainError as exc:
            yield {"type": "error", "message": exc.message}
            return

        info = self.provider.info
        turn_id = uuid.uuid4().hex[:12]
        yield {"type": "start", "conversation_id": conversation_id, "turn_id": turn_id,
               "provider": {"name": info.name, "model": info.model, "simulated": info.simulated, "label": info.label}}

        text_parts: list[str] = []
        timeline: list[dict[str, Any]] = []
        approvals_made: list[dict[str, Any]] = []
        evidence: list[Evidence] = []
        cache: dict[str, dict[str, Any]] = {}
        counters = {"calls": 0, "proposals": 0}
        state: dict[str, Any] = {"steps": 0, "error": None, "stop_reason": "completed", "session": None}
        saved = False

        def metadata() -> dict[str, Any]:
            answer = "".join(text_parts).strip()
            grounding = verify_answer(answer, evidence, message) if answer else None
            session = state["session"]
            return {
                "provider": {"name": info.name, "model": info.model, "simulated": info.simulated, "label": info.label,
                             "model_used": getattr(session, "model_used", None) or info.model},
                "timeline": timeline, "approvals": approvals_made, "grounding": grounding, "steps": state["steps"],
                "tool_calls": counters["calls"], "stop_reason": state["stop_reason"], "error": state["error"],
                "duration_ms": int((time.monotonic() - started) * 1000), "turn_id": turn_id,
            }

        try:
            try:
                tool_specs = await self.mcp.tools_for(principal)
                allowed = {t.name: t for t in tool_specs}
                session = self.provider.start_session(
                    build_system_prompt(principal), history, message,
                    [ToolDef(t.name, t.description, t.input_schema) for t in tool_specs])
                state["session"] = session
                while True:
                    state["steps"] += 1
                    remaining = deadline - time.monotonic()
                    if remaining <= 1:
                        state["stop_reason"] = "deadline"
                        raise TurnDeadline
                    final_step = (state["steps"] >= self.s.agent_max_steps
                                  or counters["calls"] >= self.s.agent_max_tool_calls or remaining < 10)
                    calls: list[ToolCall] = []
                    step_text_start = len(text_parts)
                    agen = session.step(allow_tools=not final_step).__aiter__()
                    while True:
                        remaining = deadline - time.monotonic()
                        try:
                            if remaining <= 0:
                                raise TimeoutError
                            ev = await asyncio.wait_for(agen.__anext__(), timeout=remaining)
                        except StopAsyncIteration:
                            break
                        except TimeoutError:
                            state["stop_reason"] = "deadline"
                            raise TurnDeadline from None
                        if isinstance(ev, TextDelta):
                            text_parts.append(ev.text)
                            yield {"type": "text", "delta": ev.text}
                        elif isinstance(ev, Notice):  # e.g. "busy, retrying" while the provider backs off
                            yield {"type": "status", "message": ev.message}
                        elif isinstance(ev, TextReset):  # provider retries a step that failed mid-answer
                            del text_parts[step_text_start:]
                            yield {"type": "text_reset", "content": "".join(text_parts)}
                        elif isinstance(ev, ToolCalls):
                            calls.extend(ev.calls)
                    if not calls:
                        break
                    if final_step:  # model ignored the no-tools instruction
                        state["stop_reason"] = "limit"
                        break
                    results: list[tuple[ToolCall, dict[str, Any]]] = []
                    for idx, call in enumerate(calls):
                        if counters["calls"] >= self.s.agent_max_tool_calls:
                            results.append((call, {"status": "error", "error": "Tool-call budget for this turn "
                                                   "exhausted. Answer with the information gathered."}))
                            state["stop_reason"] = "limit"
                            continue
                        counters["calls"] += 1
                        evidence_id = f"T{counters['calls']}"
                        async for ev in self._execute(call, evidence_id, allowed, principal, conversation_id, cache,
                                                      timeline, approvals_made, evidence, results, counters,
                                                      f"{conversation_id}:{turn_id}:{state['steps']}:{idx}"):
                            yield ev
                    session.add_tool_results(results)
            except TurnDeadline:
                state["error"] = f"Turn exceeded the {self.s.agent_turn_deadline_seconds:.0f}s deadline"
                yield {"type": "error", "message": state["error"] + "; partial results are shown."}
            except LLMError as exc:
                # Upstream details (model names, raw API payloads) stay in the server log only.
                state["error"] = friendly_provider_error(exc)
                state["stop_reason"] = "provider_error"
                log.warning("provider error: %s", exc.message)
                yield {"type": "error", "message": state["error"]}
            except Exception as exc:  # never leak internals to the client
                state["error"] = "internal error"
                state["stop_reason"] = "internal_error"
                log.exception("orchestrator failure")
                yield {"type": "error", "message": f"The assistant failed unexpectedly ({type(exc).__name__})."}

            answer = "".join(text_parts).strip()
            if not answer and not state["error"]:
                answer = "I could not produce an answer for this request."
                text_parts.append(answer)
                yield {"type": "text", "delta": answer}
            meta = metadata()
            message_id = await asyncio.to_thread(self._db_save, conversation_id,
                                                 answer or f"(error: {state['error']})", meta)
            saved = True
            yield {"type": "done", "message_id": message_id, "model_used": meta["provider"]["model_used"],
                   "conversation_id": conversation_id, "grounding": meta["grounding"],
                   "stop_reason": state["stop_reason"], "steps": state["steps"], "tool_calls": counters["calls"],
                   "duration_ms": meta["duration_ms"]}
        finally:
            if not saved:
                # Client disconnected or cancelled mid-stream: persist what was produced (F-L5).
                state["stop_reason"] = "cancelled"
                try:
                    answer = "".join(text_parts).strip()
                    self._db_save(conversation_id, (answer + "\n\n_(response cancelled)_") if answer
                                  else "_(response cancelled before an answer was produced)_", metadata())
                except Exception:  # noqa: BLE001
                    log.exception("failed to persist cancelled turn")

    async def _execute(self, call: ToolCall, evidence_id: str, allowed: dict[str, Any], principal: Principal,
                       conversation_id: str, cache: dict[str, dict[str, Any]], timeline: list[dict[str, Any]],
                       approvals_made: list[dict[str, Any]], evidence: list[Evidence],
                       results: list[tuple[ToolCall, dict[str, Any]]], counters: dict[str, int],
                       idempotency_key: str) -> AsyncIterator[dict[str, Any]]:
        name = str(call.name)[:80]
        spec = allowed.get(name)
        entry: dict[str, Any] = {"id": evidence_id, "tool": name, "purpose": _purpose(spec.description) if spec else None,
                                 "arguments": call.arguments if isinstance(call.arguments, dict) else str(call.arguments)[:300],
                                 "kind": spec.category if spec else "unknown"}
        yield {"type": "tool_call", **entry}
        try:
            if spec is None:
                raise ValidationFailed(f"Unknown or unavailable tool '{name}'. Use only the provided tools.")
            if not isinstance(call.arguments, dict):
                raise ValidationFailed("Tool arguments must be a JSON object")
            if "__malformed_json__" in call.arguments:
                raise ValidationFailed("Tool arguments were not valid JSON")
            args_json = canonical_json(call.arguments)
            if len(args_json) > MAX_ARGS_CHARS:
                raise ValidationFailed("Tool arguments too large")
            # Only proposals that were actually created count: a rejected attempt the model then corrects
            # must not use up the quota (invalid attempts stay bounded by the tool-call budget).
            if spec.category == "proposal" and counters["proposals"] >= self.s.max_proposals_per_turn:
                raise ValidationFailed(f"At most {self.s.max_proposals_per_turn} change proposals may be created "
                                       "per request. Summarize what remains and let the user ask again.")
        except ValidationFailed as exc:
            res = {"evidence_id": evidence_id, "status": "error", "error": exc.message}
            entry.update(status="rejected", error=exc.message, duration_ms=0)
            timeline.append(entry)
            results.append((call, res))
            yield {"type": "tool_result", **entry}
            return

        key = f"{name}:{args_json}"
        if key in cache and spec.read_only:
            prior = cache[key]
            res = {**prior, "evidence_id": evidence_id, "note": f"Identical call already made as {prior['evidence_id']}"}
            entry.update(status="cached", duration_ms=0, summary=f"same as {prior['evidence_id']}")
            timeline.append(entry)
            results.append((call, res))
            if prior.get("status") == "ok":
                evidence.append(Evidence(evidence_id, name, prior.get("data"), call.arguments))
            yield {"type": "tool_result", **entry}
            return

        outcome = await self.mcp.call_tool(name, call.arguments, principal_user_id=principal.user_id,
                                           conversation_id=conversation_id,
                                           idempotency_key=None if spec.read_only else idempotency_key)
        if outcome.ok and name.startswith("propose_") and isinstance(outcome.data, dict) and outcome.data.get("approval_id"):
            try:
                await asyncio.to_thread(self._db_seal, principal, outcome.data["approval_id"])
            except DomainError as exc:
                outcome.ok, outcome.error = False, f"Proposal rejected by independent validation: {exc.message}"
        if outcome.ok:
            data, truncated = shrink(outcome.data, self.s.max_tool_result_chars)
            res = {"evidence_id": evidence_id, "status": "ok", "data": data, **({"truncated": True} if truncated else {})}
            evidence.append(Evidence(evidence_id, name, outcome.data, call.arguments))
            entry.update(status="success", duration_ms=outcome.duration_ms, summary=_result_summary(outcome.data),
                         result_preview=_preview(outcome.data), attempts=outcome.attempts)
            if name.startswith("propose_"):
                appr = {k: outcome.data.get(k) for k in ("approval_id", "summary", "status", "expires_at", "operation",
                                                        "entity", "payload_hash", "requires_second_approver")}
                approvals_made.append(appr)
                counters["proposals"] += 1
                yield {"type": "approval_created", "approval": appr}
        else:
            res = {"evidence_id": evidence_id, "status": "error", "error": outcome.error}
            entry.update(status="denied" if (outcome.error or "").startswith("Access denied") else "error",
                         duration_ms=outcome.duration_ms, error=outcome.error, attempts=outcome.attempts)
        cache[key] = res
        timeline.append(entry)
        results.append((call, res))
        yield {"type": "tool_result", **entry}


PROVIDER_BUSY = "The AI service is busy right now. Please try again in a moment."
PROVIDER_UNAVAILABLE = "The AI service is not available right now. Please try again later."


def friendly_provider_error(exc: LLMError) -> str:
    """User-facing text for a provider failure: never echoes upstream messages or payloads."""
    if exc.status in (400, 401, 403, 404):  # bad key / permission / unknown model: a configuration problem
        return PROVIDER_UNAVAILABLE
    return PROVIDER_BUSY  # overload, rate limit, timeouts, step budget, network


def _result_summary(data: Any) -> str:
    if not isinstance(data, dict):
        return "ok"
    bits = []
    for k in ("total_matches", "invoice_count", "product_count", "total_findings", "products_affected",
              "total_overdue", "total_accounts_receivable", "net_operating_profit_change", "summary", "title", "value"):
        if k in data and data[k] is not None:
            bits.append(f"{k.replace('_', ' ')}: {data[k]}")
    if "customers" in data and isinstance(data["customers"], list):
        bits.append(f"{len(data['customers'])} customers")
    if "months" in data and isinstance(data["months"], list):
        bits.append(f"{len(data['months'])} months")
    if "groups" in data and isinstance(data["groups"], list):
        bits.append(f"{len(data['groups'])} groups")
    return "; ".join(bits[:3]) or ", ".join(list(data)[:5])


def _preview(data: Any) -> Any:
    """Small structured excerpt for the execution timeline UI."""
    if not isinstance(data, dict):
        return None
    for key in ("records", "customers", "invoices", "products", "findings", "months", "groups", "highlights"):
        if isinstance(data.get(key), list):
            return {"key": key, "items": data[key][:5], "count": len(data[key])}
    if isinstance(data.get("record"), dict):
        return data["record"]
    return {k: v for k, v in data.items() if not isinstance(v, list | dict)}
