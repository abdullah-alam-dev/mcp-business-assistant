"""Conversation persistence. Every access is scoped to the owning user."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from app.core.errors import NotFound
from app.core.util import iso, utcnow
from app.governance.audit import AuditSigner, append_audit
from app.llm.base import HistoryMessage
from app.security.rbac import Principal


def create(conn: sqlite3.Connection, principal: Principal, title: str) -> str:
    cid = str(uuid.uuid4())
    now = iso(utcnow())
    conn.execute("INSERT INTO conversations(id, user_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
                 (cid, principal.user_id, (title.strip() or "New conversation")[:120], now, now))
    return cid


def require_owned(conn: sqlite3.Connection, principal: Principal, conversation_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM conversations WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                       (str(conversation_id)[:64], principal.user_id)).fetchone()
    if row is None:
        raise NotFound("Conversation not found")
    return row


def list_for(conn: sqlite3.Connection, principal: Principal, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS message_count
           FROM conversations c WHERE c.user_id = ? AND c.deleted_at IS NULL ORDER BY c.updated_at DESC LIMIT ?""",
        (principal.user_id, limit)).fetchall()
    return [dict(r) for r in rows]


def add_message(conn: sqlite3.Connection, conversation_id: str, role: str, content: str,
                metadata: dict[str, Any] | None = None) -> int:
    now = iso(utcnow())
    cur = conn.execute("INSERT INTO messages(conversation_id, role, content, metadata_json, created_at) VALUES (?,?,?,?,?)",
                       (conversation_id, role, content, json.dumps(metadata or {}, default=str), now))
    conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
    return int(cur.lastrowid)


def messages(conn: sqlite3.Connection, principal: Principal, conversation_id: str) -> list[dict[str, Any]]:
    require_owned(conn, principal, conversation_id)
    rows = conn.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)).fetchall()
    return [{"id": r["id"], "role": r["role"], "content": r["content"], "created_at": r["created_at"],
             "metadata": json.loads(r["metadata_json"])} for r in rows]


def history_for_llm(conn: sqlite3.Connection, conversation_id: str, limit: int = 12) -> list[HistoryMessage]:
    rows = conn.execute("SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
                        (conversation_id, limit)).fetchall()
    return [HistoryMessage(r["role"], r["content"][:6000]) for r in reversed(rows) if r["content"]]


def delete(conn: sqlite3.Connection, principal: Principal, conversation_id: str, signer: AuditSigner) -> None:
    """Soft delete (F-H2): hidden from the owner, but messages and tool-execution history are
    retained for the operation history / audit trail, and the deletion itself is audited."""
    row = require_owned(conn, principal, conversation_id)
    conn.execute("UPDATE conversations SET deleted_at = ? WHERE id = ? AND user_id = ?",
                 (iso(utcnow()), conversation_id, principal.user_id))
    tools = conn.execute("SELECT COUNT(*) FROM tool_executions WHERE conversation_id = ?", (conversation_id,)).fetchone()[0]
    append_audit(conn, signer=signer, actor_user_id=principal.user_id, actor_type="human",
                 action="conversation.deleted", entity="conversations", entity_id=conversation_id,
                 details={"title": row["title"], "tool_executions_retained": tools})
