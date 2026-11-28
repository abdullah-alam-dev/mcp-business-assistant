"""Request dependencies: DB connection, authentication (cookie or bearer), CSRF, RBAC.

Browser clients authenticate with an HttpOnly, SameSite=Strict session cookie (not readable
by JavaScript, F-M8) and must echo the CSRF token (double-submit: readable ``ba_csrf``
cookie -> ``X-CSRF-Token`` header, verified against the hash stored with the session) on
every state-changing request. Programmatic clients may use ``Authorization: Bearer`` (not
CSRF-prone because browsers never attach it automatically).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request

from app.core.errors import AuthenticationFailed, PermissionDenied
from app.db.connection import open_db
from app.security.rbac import Principal
from app.security.tokens import SessionInfo, check_csrf, resolve_session

SESSION_COOKIE = "ba_session"
CSRF_COOKIE = "ba_csrf"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    with open_db(request.app.state.settings.database_path, "full") as conn:
        yield conn


def presented_token(request: Request) -> tuple[str, str]:
    auth = request.headers.get("authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip(), "bearer"
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        return cookie, "cookie"
    raise AuthenticationFailed("Authentication required")


def current_session(request: Request, conn: Annotated[sqlite3.Connection, Depends(get_db)]) -> SessionInfo:
    token, via = presented_token(request)
    info = resolve_session(conn, token, request.app.state.settings.session_idle_minutes)
    if via == "cookie" and request.method not in SAFE_METHODS and not check_csrf(info, request.headers.get(CSRF_HEADER)):
        raise PermissionDenied("Missing or invalid CSRF token")
    request.state.session = info
    request.state.session_token = token
    return info


def current_principal(info: Annotated[SessionInfo, Depends(current_session)]) -> Principal:
    return info.principal


def require(permission: str):
    def checker(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if not principal.has(permission):
            raise PermissionDenied(f"Your role ({principal.role}) does not have permission '{permission}'")
        return principal
    return checker


DB = Annotated[sqlite3.Connection, Depends(get_db)]
CurrentUser = Annotated[Principal, Depends(current_principal)]
