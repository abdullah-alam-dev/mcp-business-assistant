"""LLM provider resilience: retries, rate limits, fallbacks, circuit breaker, streaming
tool-call parsing - using the real SDK types with a stubbed transport (no API credits)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from google.genai import errors as genai_errors
from google.genai import types

from app.llm.base import LLMError, Notice, TextDelta, TextReset, ToolCalls, ToolDef, inline_schema, with_retries
from app.llm.gemini import GeminiProvider
from app.llm.groq import GroqProvider


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nosleep(_: float) -> None:
        return None
    monkeypatch.setattr(asyncio, "sleep", nosleep)


async def collect(session, allow_tools: bool = True) -> tuple[str, list]:
    text, calls = "", []
    async for ev in session.step(allow_tools):
        if isinstance(ev, TextDelta):
            text += ev.text
        elif isinstance(ev, TextReset):
            text = ""
        elif isinstance(ev, ToolCalls):
            calls += ev.calls
    return text, calls


def chunk(*parts: types.Part) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))])


def api_error(code: int) -> genai_errors.APIError:
    cls = genai_errors.ServerError if code >= 500 else genai_errors.ClientError
    return cls(code, {"error": {"code": code, "message": "simulated", "status": "X"}})


class FakeGemini:
    """Stands in for client.aio.models.generate_content_stream."""

    def __init__(self, plan: dict[str, list[Any]]):
        self.plan, self.calls = plan, []

    async def __call__(self, *, model: str, contents: Any, config: Any):
        self.calls.append(model)
        outcome = self.plan[model].pop(0) if self.plan.get(model) else api_error(503)
        if isinstance(outcome, Exception):
            raise outcome

        async def gen():
            for c in outcome:
                if isinstance(c, Exception):  # failure in the middle of a 200 stream
                    raise c
                yield c
        return gen()


def gemini(plan: dict[str, list[Any]], fallbacks: list[str] | None = None) -> tuple[GeminiProvider, FakeGemini]:
    p = GeminiProvider("fake-key", "primary", fallback_models=fallbacks or [], max_retries=3)
    fake = FakeGemini(plan)
    p._client.aio.models.generate_content_stream = fake  # type: ignore[method-assign]
    return p, fake


TOOLS = [ToolDef("get_low_stock_products", "Low stock", {"type": "object", "properties": {}})]


async def test_gemini_streams_text_and_hides_thoughts() -> None:
    p, _ = gemini({"primary": [[chunk(types.Part(text="secret reasoning", thought=True)),
                                chunk(types.Part(text="Hello ")), chunk(types.Part(text="world"))]]})
    s = p.start_session("sys", [], "hi", TOOLS)
    text, calls = await collect(s)
    assert text == "Hello world" and calls == []
    assert s.model_used == "primary"
    assert p.info.name == "gemini" and p.info.simulated is False  # provider metadata (regression)


async def test_gemini_function_call_roundtrip_preserves_parts() -> None:
    fc = types.Part(function_call=types.FunctionCall(id="abc", name="get_low_stock_products", args={"category": "X"}),
                    thought_signature=b"sig")
    p, _ = gemini({"primary": [[chunk(fc)], [chunk(types.Part(text="done"))]]})
    s = p.start_session("sys", [], "hi", TOOLS)
    _, calls = await collect(s)
    assert calls[0].name == "get_low_stock_products" and calls[0].arguments == {"category": "X"}
    s.add_tool_results([(calls[0], {"status": "ok", "data": {}})])
    model_turn = s.contents[-2]
    assert model_turn.parts[0].thought_signature == b"sig"  # signature kept for the next request
    assert s.contents[-1].parts[0].function_response.id == "abc"
    text, _ = await collect(s)
    assert text == "done"


async def test_gemini_retries_transient_errors_then_succeeds() -> None:
    p, fake = gemini({"primary": [api_error(500), [chunk(types.Part(text="ok"))]]})
    text, _ = await collect(p.start_session("sys", [], "hi", TOOLS))
    assert text == "ok" and fake.calls == ["primary", "primary"]


async def test_gemini_overload_falls_back_and_trips_circuit_breaker() -> None:
    p, fake = gemini({"primary": [api_error(503)], "backup": [[chunk(types.Part(text="from backup"))],
                                                             [chunk(types.Part(text="again"))]]},
                     fallbacks=["backup"])
    s = p.start_session("sys", [], "hi", TOOLS)
    text, _ = await collect(s)
    assert text == "from backup" and s.model_used == "backup"
    # Next request skips the overloaded primary entirely (circuit open).
    text2, _ = await collect(p.start_session("sys", [], "hi", TOOLS))
    assert text2 == "again" and fake.calls == ["primary", "backup", "backup"]



async def test_gemini_overload_mid_answer_resets_and_falls_back() -> None:
    """Live regression: Gemini sends 503 inside a 200 stream after some text; the answer used to end there."""
    p, fake = gemini({"primary": [[chunk(types.Part(text="half an ans")), api_error(503)]],
                      "backup": [[chunk(types.Part(text="complete answer"))]]}, fallbacks=["backup"])
    s = p.start_session("sys", [], "hi", TOOLS)
    events = [ev async for ev in s.step(True)]
    assert any(isinstance(ev, TextReset) for ev in events)
    text = ""
    for ev in events:
        text = "" if isinstance(ev, TextReset) else text + (ev.text if isinstance(ev, TextDelta) else "")
    assert text == "complete answer" and s.model_used == "backup" and fake.calls == ["primary", "backup"]


async def test_gemini_non_retryable_error_mid_answer_still_fails() -> None:
    p, _ = gemini({"primary": [[chunk(types.Part(text="half")), api_error(400)]]}, fallbacks=["backup"])
    with pytest.raises(LLMError) as exc:
        await collect(p.start_session("sys", [], "hi", TOOLS))
    assert exc.value.status == 400


async def test_gemini_busy_chain_gets_one_more_pass_after_a_pause() -> None:
    """Live QA: about half the chats failed when every model returned 503 at once; spikes are short."""
    p, fake = gemini({"primary": [api_error(503)], "backup": [api_error(503), [chunk(types.Part(text="ok"))]]},
                     fallbacks=["backup"])
    s = p.start_session("sys", [], "hi", TOOLS)
    events = [ev async for ev in s.step(True)]
    assert [type(ev) for ev in events] == [Notice, TextDelta] and events[1].text == "ok"
    assert fake.calls == ["primary", "backup", "primary", "backup"] and s.model_used == "backup"


async def test_gemini_no_busy_pass_for_configuration_errors() -> None:
    p, fake = gemini({"primary": [api_error(403)]}, fallbacks=["backup"])
    events: list = []
    with pytest.raises(LLMError):
        async for ev in p.start_session("sys", [], "hi", TOOLS).step(True):
            events.append(ev)
    assert events == [] and fake.calls == ["primary"]

async def test_gemini_rate_limit_exhausts_all_models() -> None:
    p, _ = gemini({"primary": [api_error(429)] * 5, "backup": [api_error(429)] * 5}, fallbacks=["backup"])
    with pytest.raises(LLMError) as exc:
        await collect(p.start_session("sys", [], "hi", TOOLS))
    assert exc.value.status == 429


async def test_gemini_non_retryable_error_fails_fast() -> None:
    p, fake = gemini({"primary": [api_error(400)]}, fallbacks=["backup"])
    with pytest.raises(LLMError) as exc:
        await collect(p.start_session("sys", [], "hi", TOOLS))
    assert exc.value.status == 400 and fake.calls == ["primary"]


def groq_transport(responses: list[httpx.Response]) -> tuple[httpx.MockTransport, list[dict]]:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return responses.pop(0)
    return httpx.MockTransport(handler), seen


def sse(*events: dict) -> bytes:
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode() + b"data: [DONE]\n\n"


async def test_groq_retries_429_and_assembles_streamed_tool_calls() -> None:
    body = sse(
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "get_low_",
                                                                                    "arguments": '{"cat'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "stock_products",
                                                                         "arguments": 'egory": "X"}'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "c2", "function": {"name": "bad",
                                                                                    "arguments": "{oops"}}]}}]},
    )
    transport, seen = groq_transport([httpx.Response(429, text="slow down"), httpx.Response(200, content=body)])
    p = GroqProvider("k", "m", transport=transport, max_retries=3)
    s = p.start_session("sys", [], "hi", TOOLS)
    _, calls = await collect(s)
    assert len(seen) == 2  # retried after 429
    assert calls[0].name == "get_low_stock_products" and calls[0].arguments == {"category": "X"}
    assert "__malformed_json__" in calls[1].arguments  # flagged, never executed
    assert seen[1]["tool_choice"] == "auto" and seen[1]["tools"][0]["function"]["name"] == "get_low_stock_products"


async def test_groq_streams_text_and_fails_on_auth_error() -> None:
    transport, _ = groq_transport([httpx.Response(200, content=sse({"choices": [{"delta": {"content": "Hi"}}]}))])
    text, _ = await collect(GroqProvider("k", "m", transport=transport).start_session("s", [], "q", TOOLS))
    assert text == "Hi"
    transport, seen = groq_transport([httpx.Response(401, text="bad key")])
    with pytest.raises(LLMError) as exc:
        await collect(GroqProvider("k", "m", transport=transport).start_session("s", [], "q", TOOLS))
    assert exc.value.status == 401 and len(seen) == 1


async def test_with_retries_backoff() -> None:
    attempts = {"n": 0}

    async def flaky() -> str:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise LLMError("busy", retryable=True)
        return "ok"
    assert await with_retries(flaky, attempts=3) == "ok"
    attempts["n"] = -10
    with pytest.raises(LLMError):
        await with_retries(flaky, attempts=2)


def test_inline_schema_resolves_refs() -> None:
    schema = {"type": "object", "$defs": {"F": {"title": "F", "type": "object", "properties": {"x": {"type": "string",
                                                                                                    "title": "X"}}}},
              "properties": {"filters": {"type": "array", "items": {"$ref": "#/$defs/F"}, "title": "Filters"}}}
    out = inline_schema(schema)
    assert "$defs" not in json.dumps(out) and "$ref" not in json.dumps(out) and "title" not in json.dumps(out)
    assert out["properties"]["filters"]["items"]["properties"]["x"]["type"] == "string"


# ---------------------------------------------------- latency bounds (F-M13)
class HangingGemini:
    """First model hangs before its first chunk; the fallback answers."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, *, model: str, contents: Any, config: Any):
        self.calls.append(model)
        if model == "primary":
            await REAL_SLEEP(30)

        async def gen():
            yield chunk(types.Part(text=f"from {model}"))
        return gen()


REAL_SLEEP = asyncio.sleep


async def test_first_chunk_timeout_falls_back_quickly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, "sleep", REAL_SLEEP)
    p = GeminiProvider("fake", "primary", fallback_models=["backup"], first_chunk_timeout_seconds=0.5,
                       step_budget_seconds=5)
    fake = HangingGemini()
    p._client.aio.models.generate_content_stream = fake  # type: ignore[method-assign]
    t0 = asyncio.get_event_loop().time()
    text, _ = await collect(p.start_session("sys", [], "hi", TOOLS))
    assert text == "from backup" and asyncio.get_event_loop().time() - t0 < 3


async def test_step_budget_is_a_hard_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, "sleep", REAL_SLEEP)
    p = GeminiProvider("fake", "primary", fallback_models=["primary2"], first_chunk_timeout_seconds=5,
                       step_budget_seconds=1.0)

    async def hang(*, model: str, contents: Any, config: Any):
        await REAL_SLEEP(30)
    p._client.aio.models.generate_content_stream = hang  # type: ignore[method-assign]
    t0 = asyncio.get_event_loop().time()
    with pytest.raises(LLMError):
        await collect(p.start_session("sys", [], "hi", TOOLS))
    assert asyncio.get_event_loop().time() - t0 < 2.5


async def test_circuit_breaker_state_survives_restart(tmp_path) -> None:
    state = tmp_path / "provider-state.json"
    p1, _ = gemini({"primary": [api_error(503)], "backup": [[chunk(types.Part(text="ok"))]]}, fallbacks=["backup"])
    p1.state_path = state
    await collect(p1.start_session("sys", [], "hi", TOOLS))
    p1._save_state()
    p2 = GeminiProvider("fake", "primary", fallback_models=["backup"], state_path=state)
    assert p2.candidate_models() == ["backup"]  # a fresh process skips the known-bad model immediately


def test_inline_schema_keeps_properties_named_like_annotations() -> None:
    """Regression found by the live Gemini run: a tool parameter named 'title' (propose_workflow) was
    stripped while 'required' still listed it -> Gemini rejected every request with HTTP 400."""
    schema = {"type": "object", "title": "propose_workflowArguments", "required": ["title", "default"],
              "properties": {"title": {"type": "string", "title": "Title"},
                             "default": {"type": "integer", "default": 3}}}
    out = inline_schema(schema)
    assert set(out["properties"]) == {"title", "default"} and "title" not in out["properties"]["title"]
    assert set(out["required"]) <= set(out["properties"])


async def test_every_discovered_tool_schema_is_gemini_consistent(db_path) -> None:
    """All 22 real MCP tool schemas: every 'required' name exists in 'properties' after sanitizing."""
    from mcp import Client

    from app.mcp_server.server import build_server
    from tests.conftest import KEYS
    async with Client(build_server(db_path, KEYS.identity_public_key, KEYS.audit_key_mcp)) as c:
        tools = (await c.list_tools()).tools

    def check(node):
        if isinstance(node, dict):
            if "required" in node and isinstance(node.get("properties"), dict):
                assert set(node["required"]) <= set(node["properties"]), node["required"]
            for v in node.values():
                check(v)
        elif isinstance(node, list):
            for v in node:
                check(v)
    for t in tools:
        check(inline_schema(t.input_schema))


@pytest.mark.parametrize("name", ["gemini", "groq"])
def test_missing_api_key_degrades_to_labelled_simulator(name: str, tmp_path, caplog) -> None:
    """A selected provider without its key must not crash startup; it falls back to the labelled simulator."""
    from app.llm.deterministic import DeterministicProvider
    from app.llm.factory import build_provider
    from tests.conftest import make_settings

    with caplog.at_level("WARNING", logger="biz.llm"):
        provider = build_provider(make_settings(tmp_path / "x.db", llm_provider=name,
                                                 gemini_api_key=None, groq_api_key=None))
    assert isinstance(provider, DeterministicProvider)
    assert provider.info.simulated
    assert f"{name.upper()}_API_KEY is not set" in caplog.text


def test_gemini_has_a_fallback_chain_without_an_env_file(tmp_path) -> None:
    """Env-only deployments (Docker, HF Spaces) have no .env; the primary alone was often overloaded (503)."""
    from tests.conftest import make_settings

    s = make_settings(tmp_path / "x.db", llm_provider="gemini")
    assert s.gemini_fallback_models and s.gemini_model not in s.gemini_fallback_models
