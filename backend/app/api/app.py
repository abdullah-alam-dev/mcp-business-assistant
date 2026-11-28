"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agent.orchestrator import Orchestrator
from app.config import BACKEND_DIR, Settings, get_settings
from app.core.errors import DomainError
from app.db.connection import open_db
from app.db.seed import init_database
from app.governance import approvals
from app.governance.audit import AuditSigner, anchor_head
from app.llm.base import LLMProvider
from app.llm.factory import build_provider
from app.mcp_client.client import BusinessMCPClient
from app.security.auth import AuthService
from app.security.ratelimit import RateLimiter
from app.security.tokens import purge_nonces

from .routes import router

log = logging.getLogger("biz.api")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors 'none'")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {"ts": self.formatTime(record), "level": record.levelname, "logger": record.name,
                                   "msg": record.getMessage()}
        for key in ("request_id", "path", "status", "duration_ms", "method"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)[-2000:]
        return json.dumps(payload)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def maintenance_once(s: Settings, signer: AuditSigner) -> dict[str, int]:
    """Expire approvals, purge used identity nonces, anchor the audit head (F-L8, F-H3, F-M6)."""
    with open_db(s.database_path) as conn:
        expired = approvals.expire_stale(conn, signer)
        purged = purge_nonces(conn)
        anchor_head(conn, s.anchor_signing_key, s.anchor_path, s.audit_anchor_mirror_path)
    return {"expired": expired, "nonces_purged": purged}


def create_app(settings: Settings | None = None, *, provider: LLMProvider | None = None,
               mcp_transport: str = "stdio", serve_frontend: bool = True,
               maintenance_interval_seconds: float = 30.0) -> FastAPI:
    s = settings or get_settings()
    signer = AuditSigner("api", s.audit_key_api)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_database(s.database_path, settings=s)
        common = dict(identity_key=s.identity_key, identity_ttl_seconds=s.identity_assertion_ttl_seconds,
                      tool_timeout_seconds=s.tool_timeout_seconds,
                      health_interval_seconds=s.mcp_health_interval_seconds)
        if mcp_transport == "inprocess":
            from app.mcp_server.server import build_server
            client = BusinessMCPClient(**common, inprocess_server=build_server(
                s.database_path, s.identity_public_key, s.audit_key_mcp, approval_ttl_minutes=s.approval_ttl_minutes,
                second_approver_ops=s.require_second_approver_for, max_pending=s.max_pending_approvals_per_user))
        else:
            client = BusinessMCPClient(**common, db_path=s.database_path, audit_key_mcp=s.audit_key_mcp,
                                       approval_ttl_minutes=s.approval_ttl_minutes,
                                       second_approver_ops=s.require_second_approver_for,
                                       max_pending=s.max_pending_approvals_per_user, pool_size=s.mcp_pool_size)
        async with client:
            tools = await client.list_tools()
            log.info("MCP connected via %s (pool %d): %d tools discovered", mcp_transport,
                     len(client._conns), len(tools))
            app.state.mcp = client
            app.state.provider = provider or build_provider(s)
            app.state.orchestrator = Orchestrator(app.state.provider, client, s.database_path, s)
            log.info("LLM provider: %s", app.state.provider.info.label)

            async def maintenance() -> None:
                while True:
                    await asyncio.sleep(maintenance_interval_seconds)
                    try:
                        await asyncio.to_thread(maintenance_once, s, signer)
                    except Exception:  # noqa: BLE001
                        log.exception("maintenance failed")

            task = asyncio.create_task(maintenance(), name="maintenance")
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                await asyncio.to_thread(maintenance_once, s, signer)

    app = FastAPI(title="Business Assistant API", version="2.0.0", lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.state.settings = s
    app.state.signer = signer
    app.state.decision_ctx = approvals.DecisionContext(approval_key=s.approval_key, signer=signer,
                                                       second_approver_ops=frozenset(s.require_second_approver_for))
    app.state.auth = AuthService(s, signer)
    app.state.chat_limiter = RateLimiter(s.chat_rate_limit_per_minute)

    app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_credentials=True,
                       allow_methods=["GET", "POST", "DELETE"],
                       allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"])

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = uuid.uuid4().hex[:12]
        request.state.request_id = rid
        started = time.perf_counter()
        response = await call_next(request)
        ms = int((time.perf_counter() - started) * 1000)
        path = request.url.path
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if not path.startswith("/api/docs"):  # Swagger UI loads its assets from a CDN
            response.headers["Content-Security-Policy"] = CSP
        if s.cookie_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if path.startswith("/api") and not path.startswith("/api/docs"):
            response.headers["Cache-Control"] = "no-store"
        log.info("request", extra={"request_id": rid, "method": request.method, "path": path,
                                   "status": response.status_code, "duration_ms": ms})
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": [str(x) for x in e.get("loc", [])][-3:], "msg": e.get("msg")} for e in exc.errors()[:10]]
        return JSONResponse(status_code=422, content={"error": {"code": "invalid_request",
                                                                "message": "Request validation failed",
                                                                "details": details}})

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        rid = getattr(request.state, "request_id", "?")
        log.exception("unhandled error", extra={"request_id": rid})
        return JSONResponse(status_code=500, content={"error": {"code": "internal_error",
                                                                "message": f"Internal server error (request {rid})"}})

    app.include_router(router)

    dist = BACKEND_DIR.parent / "frontend" / "dist"
    if serve_frontend and dist.is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            if path.startswith("api/"):
                return JSONResponse(status_code=404, content={"error": {"code": "not_found", "message": "Not found"}})
            target = (dist / path).resolve()
            if path and target.is_file() and dist.resolve() in target.parents:
                return FileResponse(target)
            return FileResponse(dist / "index.html")

    return app


def main() -> None:
    import os

    import uvicorn
    s = get_settings()
    configure_logging(s.log_level)
    uvicorn.run(create_app(s), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")),
                log_config=None)


if __name__ == "__main__":
    main()
