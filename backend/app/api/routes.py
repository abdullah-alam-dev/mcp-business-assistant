"""HTTP API routes."""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.agent import conversations
from app.core.errors import PermissionDenied, ValidationFailed
from app.db.connection import transaction
from app.domain import analytics, anomalies, queries, reports, simulation
from app.domain.entities import describe_entities
from app.governance import approvals
from app.governance.audit import anchor_head, append_audit, list_audit, verify_chain
from app.security import rbac
from app.security.tokens import revoke_session

from .deps import CSRF_COOKIE, DB, SESSION_COOKIE, CurrentUser, current_session, require

router = APIRouter(prefix="/api")


def _st(request: Request):
    return request.app.state


def _user_view(p: rbac.Principal) -> dict[str, Any]:
    return {"id": p.user_id, "username": p.username, "full_name": p.full_name, "role": p.role,
            "permissions": sorted(p.permissions)}


def _anchor(request: Request, conn) -> None:
    s = request.app.state.settings
    anchor_head(conn, s.anchor_signing_key, s.anchor_path, s.audit_anchor_mirror_path)


# ------------------------------------------------------------------- auth --
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    token_mode: bool = Field(default=False, description="Return a bearer token for programmatic clients")


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, conn: DB) -> dict[str, Any]:
    ip = request.client.host if request.client else "unknown"
    principal, session = _st(request).auth.login(conn, body.username, body.password, ip)
    s = _st(request).settings
    max_age = s.session_ttl_minutes * 60
    response.set_cookie(SESSION_COOKIE, session.token, max_age=max_age, httponly=True, samesite="strict",
                        secure=s.cookie_secure, path="/api")
    response.set_cookie(CSRF_COOKIE, session.csrf_token, max_age=max_age, httponly=False, samesite="strict",
                        secure=s.cookie_secure, path="/")
    out = {"user": _user_view(principal), "expires_at": session.expires_at, "csrf_token": session.csrf_token,
           "demo_mode": s.demo_mode}
    if body.token_mode:
        out["token"] = session.token
    return out


@router.post("/auth/logout")
def logout(request: Request, response: Response, conn: DB, info=Depends(current_session)) -> dict[str, str]:
    with transaction(conn):
        revoke_session(conn, request.state.session_token)
        append_audit(conn, signer=_st(request).signer, actor_user_id=info.principal.user_id, actor_type="human",
                     action="auth.logout")
    response.delete_cookie(SESSION_COOKIE, path="/api")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"status": "logged_out"}


@router.get("/auth/me")
def me(user: CurrentUser, request: Request) -> dict[str, Any]:
    return {**_user_view(user), "demo_mode": _st(request).settings.demo_mode}


@router.get("/config/public")
def public_config(request: Request) -> dict[str, Any]:
    """Flags the login page needs. Demo credentials are served ONLY in demo mode, so production
    builds/deployments contain no passwords at all (F-M7)."""
    demo = _st(request).settings.demo_mode
    if not demo:
        return {"demo_mode": False}
    from app.db.seed import DEMO_USERS
    return {"demo_mode": True, "demo_accounts": [{"username": u, "password": pw, "role": r}
                                                 for u, _n, r, pw in DEMO_USERS if u != "ops"]}


# ----------------------------------------------------------------- system --
@router.get("/health")
async def health(request: Request) -> JSONResponse:
    """Public liveness: truthful MCP status (active ping), no provider/model disclosure (F-H1, F-M8)."""
    mcp = await _st(request).mcp.health(ping=True)
    ok = mcp["connected"]
    return JSONResponse(status_code=200 if ok else 503,
                        content={"status": "ok" if ok else "degraded", "mcp": {"connected": ok}})


@router.get("/health/details")
async def health_details(request: Request, user: CurrentUser) -> dict[str, Any]:
    st = _st(request)
    mcp = await st.mcp.health(ping=True)
    info = st.provider.info
    return {"status": "ok" if mcp["connected"] else "degraded", "mcp": mcp,
            "provider": {"name": info.name, "model": info.model, "simulated": info.simulated, "label": info.label}}


@router.get("/mcp/tools")
async def mcp_tools(request: Request, user: CurrentUser) -> dict[str, Any]:
    tools = await _st(request).mcp.list_tools()
    return {"tools": [{"name": t.name, "description": t.description, "category": t.category,
                       "read_only": t.read_only, "required_permission": t.required_permission,
                       "available_to_you": t.required_permission is None or user.has(t.required_permission),
                       "input_schema": t.input_schema, "output_schema": t.output_schema} for t in tools]}


# -------------------------------------------------------------- analytics --
@router.get("/dashboard")
def dashboard(conn: DB, user: Annotated[rbac.Principal, Depends(require(rbac.READ_FINANCE))],
              period: analytics.PeriodPreset = "this_month", start_date: str | None = None, end_date: str | None = None,
              compare_to: Literal["previous_period", "same_period_last_year"] = "previous_period",
              trend_months: Annotated[int, Query(ge=3, le=24)] = 12) -> dict[str, Any]:
    return analytics.dashboard(conn, period=period, start_date=start_date, end_date=end_date, compare_to=compare_to,
                               trend_months=trend_months,
                               pending_approvals=approvals.pending_visible_count(conn, user))


@router.get("/analytics/anomalies")
def get_anomalies(conn: DB, user: Annotated[rbac.Principal, Depends(require(rbac.READ_FINANCE))],
                  lookback_days: Annotated[int, Query(ge=1, le=730)] = 60,
                  sensitivity: Literal["low", "medium", "high"] = "medium",
                  max_results: Annotated[int, Query(ge=1, le=200)] = 100) -> dict[str, Any]:
    return anomalies.detect_anomalies(conn, lookback_days, sensitivity, max_results=max_results)


@router.get("/reports/{report_type}")
def get_report(report_type: reports.ReportType, conn: DB,
               user: Annotated[rbac.Principal, Depends(require(rbac.READ_FINANCE))],
               period: analytics.PeriodPreset = "last_month", start_date: str | None = None,
               end_date: str | None = None) -> dict[str, Any]:
    return reports.generate_report(conn, report_type, period, start_date, end_date)


class PriceSimIn(BaseModel):
    percent: float = Field(ge=-90, le=200)
    product_ids: list[int] | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=60)
    price_elasticity: float = Field(default=0.0, ge=-5, le=0)
    lookback_days: int = Field(default=90, ge=7, le=365)


@router.post("/simulations/price")
def simulate_price(body: PriceSimIn, conn: DB,
                   user: Annotated[rbac.Principal, Depends(require(rbac.READ_FINANCE))]) -> dict[str, Any]:
    return simulation.simulate_price_change(conn, body.percent, body.product_ids, body.category,
                                            body.price_elasticity, body.lookback_days)


class RestockSimIn(BaseModel):
    product_ids: list[int] | None = Field(default=None, max_length=200)
    quantities: dict[str, int] | None = None


@router.post("/simulations/restock")
def simulate_restock(body: RestockSimIn, conn: DB,
                     user: Annotated[rbac.Principal, Depends(require(rbac.READ_FINANCE))]) -> dict[str, Any]:
    return simulation.simulate_restock(conn, body.product_ids, body.quantities)


# ---------------------------------------------------------------- records --
@router.get("/records")
def entities(user: CurrentUser) -> dict[str, Any]:
    return {"entities": describe_entities()}


@router.get("/records/{entity}")
def search_records(entity: str, conn: DB, user: Annotated[rbac.Principal, Depends(require(rbac.READ_BUSINESS))],
                   q: Annotated[str | None, Query(max_length=200)] = None,
                   filters: Annotated[str | None, Query(max_length=4000, description="JSON list of filters")] = None,
                   sort_by: str | None = None, sort_dir: Literal["asc", "desc"] = "asc",
                   limit: Annotated[int, Query(ge=1, le=200)] = 25,
                   offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
    flt: list[queries.Filter] = []
    if filters:
        try:
            flt = [queries.Filter(**f) for f in json.loads(filters)][:10]
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise ValidationFailed("filters must be a JSON list of {field, op, value}") from exc
    return queries.search(conn, entity, query=q, filters=flt, sort_by=sort_by, sort_dir=sort_dir, limit=limit,
                          offset=offset)


@router.get("/records/{entity}/{record_id}")
def get_record(entity: str, record_id: int, conn: DB,
               user: Annotated[rbac.Principal, Depends(require(rbac.READ_BUSINESS))]) -> dict[str, Any]:
    return queries.get_record(conn, entity, record_id)


@router.get("/customers/{customer_id}/history")
def customer_history(customer_id: int, conn: DB,
                     user: Annotated[rbac.Principal, Depends(require(rbac.READ_BUSINESS))]) -> dict[str, Any]:
    return analytics.customer_history(conn, customer_id)


@router.get("/suppliers/{supplier_id}/history")
def supplier_history(supplier_id: int, conn: DB,
                     user: Annotated[rbac.Principal, Depends(require(rbac.READ_BUSINESS))]) -> dict[str, Any]:
    return analytics.supplier_history(conn, supplier_id)


# ------------------------------------------------------------------- chat --
class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=64)


@router.post("/chat")
async def chat(body: ChatIn, request: Request, user: CurrentUser, conn: DB) -> StreamingResponse:
    _st(request).chat_limiter.check(f"user:{user.user_id}")
    if not user.has(rbac.USE_ASSISTANT):
        raise PermissionDenied("Not permitted to use the assistant")
    if body.conversation_id:  # validate ownership BEFORE the stream starts -> clean 404
        conversations.require_owned(conn, user, body.conversation_id)
    orchestrator = _st(request).orchestrator

    async def stream():
        async for event in orchestrator.run(user, body.conversation_id, body.message):
            yield f"data: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/conversations")
def list_conversations(conn: DB, user: CurrentUser) -> dict[str, Any]:
    return {"conversations": conversations.list_for(conn, user)}


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, conn: DB, user: CurrentUser) -> dict[str, Any]:
    row = conversations.require_owned(conn, user, conversation_id)
    return {"conversation": dict(row), "messages": conversations.messages(conn, user, conversation_id)}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, request: Request, conn: DB, user: CurrentUser) -> dict[str, str]:
    with transaction(conn):
        conversations.delete(conn, user, conversation_id, _st(request).signer)
    return {"status": "deleted"}


# -------------------------------------------------------------- approvals --
@router.get("/approvals")
def list_approvals(conn: DB, user: CurrentUser, status: str | None = None) -> dict[str, Any]:
    items = approvals.list_approvals(conn, user, status)
    return {"approvals": items, "pending_count": approvals.pending_visible_count(conn, user)}


@router.get("/approvals/{approval_id}")
def get_approval(approval_id: str, request: Request, conn: DB, user: CurrentUser) -> dict[str, Any]:
    return approvals.get_approval(conn, user, approval_id, _st(request).settings.approval_key)


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    payload_hash: str = Field(min_length=64, max_length=64, description="Hash of the change set the human reviewed")
    note: str | None = Field(default=None, max_length=1000)


@router.post("/approvals/{approval_id}/decision")
def decide(approval_id: str, body: DecisionIn, request: Request, conn: DB, user: CurrentUser) -> dict[str, Any]:
    st = _st(request)
    try:
        return approvals.decide(conn, user, approval_id, decision=body.decision, confirmed_payload_hash=body.payload_hash,
                                note=body.note, ctx=st.decision_ctx)
    finally:
        _anchor(request, conn)


# ------------------------------------------------------- audit & history --
@router.get("/audit")
def audit(conn: DB, user: Annotated[rbac.Principal, Depends(require(rbac.VIEW_AUDIT))],
          limit: Annotated[int, Query(ge=1, le=500)] = 100, offset: Annotated[int, Query(ge=0)] = 0,
          action: str | None = None, entity: str | None = None) -> dict[str, Any]:
    return list_audit(conn, limit=limit, offset=offset, action=action, entity=entity)


@router.get("/audit/verify")
def audit_verify(request: Request, conn: DB,
                 user: Annotated[rbac.Principal, Depends(require(rbac.VIEW_AUDIT))]) -> dict[str, Any]:
    s = _st(request).settings
    _anchor(request, conn)
    return verify_chain(conn, {"api": s.audit_key_api, "mcp": s.audit_key_mcp}, s.anchor_path,
                        anchor_public_key=s.anchor_public_key, mirror_path=s.audit_anchor_mirror_path,
                        max_lag_seconds=s.audit_anchor_max_lag_seconds)


@router.get("/tool-executions")
def tool_executions(conn: DB, user: CurrentUser, conversation_id: str | None = None,
                    limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict[str, Any]:
    where, params = [], []
    if not user.has(rbac.VIEW_ALL_APPROVALS):
        where.append("t.user_id = ?")
        params.append(user.user_id)
    if conversation_id:
        where.append("t.conversation_id = ?")
        params.append(conversation_id[:64])
    w = f"WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(f"""SELECT t.*, u.username FROM tool_executions t JOIN users u ON u.id=t.user_id {w}
                            ORDER BY t.id DESC LIMIT ?""", [*params, limit]).fetchall()
    stats = conn.execute(f"""SELECT tool_name, COUNT(*) AS n, SUM(status='success') AS ok, SUM(status='denied') AS denied,
                             CAST(AVG(duration_ms) AS INTEGER) AS avg_ms FROM tool_executions t {w}
                             GROUP BY tool_name ORDER BY n DESC""", params).fetchall()
    return {"executions": [{**dict(r), "arguments": json.loads(r["arguments_json"])} for r in rows],
            "stats": [dict(s) for s in stats]}
