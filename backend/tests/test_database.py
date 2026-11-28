"""Schema, migrations, constraints, integrity triggers and least-privilege DB access."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import migrate as migrate_mod
from app.db.connection import connect, transaction
from app.governance import audit
from app.governance.audit import anchor_head, append_audit, verify_chain
from tests.conftest import AUDIT_KEYS, KEYS, SIGNER_API, SIGNER_MCP


def test_migrations_applied_once_and_idempotent(conn: sqlite3.Connection) -> None:
    versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4]
    assert migrate_mod.migrate(conn) == []  # nothing pending


def test_modified_migration_is_detected(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE schema_migrations SET checksum='tampered' WHERE version=1")
    with pytest.raises(migrate_mod.MigrationError, match="modified"):
        migrate_mod.migrate(conn)


def test_fresh_database_migrates(tmp_path: Path) -> None:
    c = connect(tmp_path / "fresh.db")
    assert migrate_mod.migrate(c) == [1, 2, 3, 4]
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"customers", "suppliers", "products", "inventory", "orders", "order_items", "invoices", "payments",
            "expenses", "users", "approval_requests", "audit_logs", "conversations", "messages",
            "tool_executions", "identity_nonces"} <= tables
    c.close()


def test_seed_is_realistic_and_relational(conn: sqlite3.Connection) -> None:
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("customers", "suppliers", "products", "orders", "invoices", "payments", "expenses")}
    assert counts["customers"] >= 40 and counts["orders"] > 1000 and counts["payments"] > 1000
    # referential integrity holds
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    # order totals are consistent with their lines
    bad = conn.execute("""SELECT COUNT(*) FROM orders o WHERE o.subtotal_cents !=
                          (SELECT SUM(line_total_cents) FROM order_items i WHERE i.order_id=o.id)""").fetchone()[0]
    assert bad == 0
    bad = conn.execute("SELECT COUNT(*) FROM orders WHERE total_cents != subtotal_cents - discount_cents").fetchone()[0]
    assert bad == 0
    # invoice status agrees with payments
    rows = conn.execute("""SELECT i.status, i.total_cents, COALESCE((SELECT SUM(amount_cents) FROM payments p
                           WHERE p.invoice_id=i.id),0) AS paid FROM invoices i""").fetchall()
    for r in rows:
        if r["status"] == "paid":
            assert r["paid"] >= r["total_cents"]
        elif r["status"] == "open":
            assert r["paid"] == 0
        elif r["status"] == "partially_paid":
            assert 0 < r["paid"] < r["total_cents"]


@pytest.mark.parametrize("sql", [
    "INSERT INTO customers(name, segment, credit_limit_cents, created_at, updated_at) VALUES ('X','Galactic',0,'t','t')",
    "UPDATE products SET unit_price_cents = -1 WHERE id = 1",
    "UPDATE inventory SET quantity_on_hand = -5 WHERE product_id = 1",
    "INSERT INTO order_items(order_id, product_id, quantity, unit_price_cents, unit_cost_cents, line_total_cents) "
    "VALUES (999999, 1, 1, 1, 1, 1)",
    "DELETE FROM customers WHERE id = 1",  # has orders -> RESTRICT
])
def test_constraints_reject_invalid_data(conn: sqlite3.Connection, sql: str) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql)


def test_audit_log_is_append_only(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE audit_logs SET action='x'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM audit_logs")


def test_audit_chain_detects_naive_tampering(conn: sqlite3.Connection) -> None:
    with transaction(conn):
        append_audit(conn, signer=SIGNER_API, actor_user_id=1, actor_type="human", action="test.one")
        append_audit(conn, signer=SIGNER_MCP, actor_user_id=1, actor_type="ai", action="test.two")
    assert verify_chain(conn, AUDIT_KEYS)["valid"]
    conn.execute("DROP TRIGGER audit_logs_no_update")
    conn.execute("""UPDATE audit_logs SET details_json='{"forged":true}' WHERE action='test.one'""")
    result = verify_chain(conn, AUDIT_KEYS)
    assert not result["valid"] and result["first_invalid_id"] is not None


def _rewrite(conn: sqlite3.Connection, forged_action: str, keys: dict[str, str] | None) -> None:
    """Rewrite history and recompute every hash. ``keys=None`` models an attacker WITHOUT the
    audit keys (they can only guess); otherwise an attacker who stole the keys."""
    conn.execute("DROP TRIGGER IF EXISTS audit_logs_no_update")
    prev = audit.GENESIS
    for r in conn.execute("SELECT * FROM audit_logs ORDER BY id").fetchall():
        details = '{"price":1}' if r["action"] == forged_action else r["details_json"]
        entry = {**audit._row_entry(r), "details_json": details}
        if r["key_id"] == "legacy":
            h = audit._legacy_hash(prev, entry)
        else:
            h = audit._keyed_hash(keys[r["key_id"]] if keys else "attacker-guess", prev, entry)
        conn.execute("UPDATE audit_logs SET details_json=?, prev_hash=?, entry_hash=? WHERE id=?",
                     (details, prev, h, r["id"]))
        prev = h


def test_full_chain_rewrite_is_detected_without_key(conn: sqlite3.Connection) -> None:
    """F-H3 regression: recomputing all hashes no longer yields a valid chain."""
    with transaction(conn):
        append_audit(conn, signer=SIGNER_API, actor_user_id=2, actor_type="human", action="record.updated",
                     details={"price": 100})
    _rewrite(conn, "record.updated", None)
    res = verify_chain(conn, AUDIT_KEYS)
    assert not res["valid"] and "hash mismatch" in res["reason"]


def test_key_holder_rewrite_detected_by_external_anchor(conn: sqlite3.Connection, tmp_path) -> None:
    """Even an attacker holding the audit keys is caught by the external anchor file."""
    anchors = tmp_path / "anchors.jsonl"
    with transaction(conn):
        append_audit(conn, signer=SIGNER_API, actor_user_id=2, actor_type="human", action="record.updated",
                     details={"price": 100})
    anchor_head(conn, KEYS.anchor_signing_key, anchors)
    assert verify_chain(conn, AUDIT_KEYS, anchors, anchor_public_key=KEYS.anchor_public_key)["valid"]
    _rewrite(conn, "record.updated", AUDIT_KEYS)
    assert verify_chain(conn, AUDIT_KEYS)["valid"]          # internally consistent again...
    res = verify_chain(conn, AUDIT_KEYS, anchors, anchor_public_key=KEYS.anchor_public_key)            # ...but the anchor disagrees
    assert not res["valid"] and res["anchor_mismatches"] >= 1 and "anchor" in res["reason"]


def test_truncation_detected_by_anchor(conn: sqlite3.Connection, tmp_path) -> None:
    anchors = tmp_path / "anchors.jsonl"
    with transaction(conn):
        append_audit(conn, signer=SIGNER_API, actor_user_id=2, actor_type="human", action="approval.executed")
    anchor_head(conn, KEYS.anchor_signing_key, anchors)
    conn.execute("DROP TRIGGER audit_logs_no_delete")
    conn.execute("DELETE FROM audit_logs WHERE id = (SELECT MAX(id) FROM audit_logs)")
    assert not verify_chain(conn, AUDIT_KEYS, anchors, anchor_public_key=KEYS.anchor_public_key)["valid"]


def test_forged_anchor_line_detected(conn: sqlite3.Connection, tmp_path) -> None:
    anchors = tmp_path / "anchors.jsonl"
    anchor_head(conn, KEYS.anchor_signing_key, anchors)
    anchors.write_text(anchors.read_text() + '{"seq": 2, "id": 1, "entry_hash": "x", "ts": "t", "prev": "p", "sig": "00"}\n')
    r = verify_chain(conn, AUDIT_KEYS, anchors, anchor_public_key=KEYS.anchor_public_key)
    assert r["anchor_mismatches"] == 1 and not r["valid"]


def test_legacy_entries_are_sealed(tmp_path) -> None:
    c = connect(tmp_path / "legacy.db")
    migrate_mod.migrate(c)
    c.execute("BEGIN IMMEDIATE")
    entry = {"ts": "t", "actor_user_id": None, "actor_type": "system", "action": "old", "entity": None,
             "entity_id": None, "approval_id": None, "details_json": "{}"}
    h = audit._legacy_hash(audit.GENESIS, entry)
    c.execute("INSERT INTO audit_logs(ts, actor_type, action, details_json, prev_hash, entry_hash) VALUES "
              "('t','system','old','{}',?,?)", (audit.GENESIS, h))
    assert audit.seal_legacy(c, SIGNER_API)
    assert not audit.seal_legacy(c, SIGNER_API)  # idempotent
    c.execute("COMMIT")
    assert verify_chain(c, AUDIT_KEYS)["valid"]
    c.close()


def test_unknown_key_id_fails_verification(conn: sqlite3.Connection) -> None:
    with transaction(conn):
        append_audit(conn, signer=SIGNER_MCP, actor_user_id=1, actor_type="ai", action="x")
    assert not verify_chain(conn, {"api": KEYS.audit_key_api})["valid"]


def test_tool_executions_and_conversations_are_protected(conn: sqlite3.Connection) -> None:
    """F-H2 regression: history cannot be erased, conversations cannot be hard-deleted."""
    conn.execute("INSERT INTO conversations(id, user_id, title, created_at, updated_at) VALUES ('c1', 2, 't', 't', 't')")
    conn.execute("INSERT INTO tool_executions(conversation_id, user_id, tool_name, arguments_json, status, duration_ms,"
                 " created_at) VALUES ('c1', 2, 'x', '{}', 'success', 1, 't')")
    with pytest.raises(sqlite3.IntegrityError, match="soft-deleted"):
        conn.execute("DELETE FROM conversations WHERE id='c1'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM tool_executions")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE tool_executions SET status='error'")


def test_readonly_connection_cannot_write(db_path: Path) -> None:
    c = connect(db_path, "readonly")
    with pytest.raises(sqlite3.OperationalError):
        c.execute("UPDATE products SET unit_price_cents = 1")
    c.close()


@pytest.mark.parametrize("sql", [
    "UPDATE products SET unit_price_cents = 1",
    "DELETE FROM expenses",
    "INSERT INTO customers(name, created_at, updated_at) VALUES ('evil','t','t')",
    "UPDATE approval_requests SET status = 'executed'",
    "DROP TABLE customers",
    "CREATE TABLE evil(x)",
    "ATTACH DATABASE ':memory:' AS evil",
    "PRAGMA foreign_keys = OFF",
    "INSERT INTO users(username, full_name, role, password_hash) VALUES ('x','x','admin','x')",
    "UPDATE identity_nonces SET expires_at = 'x'",
    "DELETE FROM identity_nonces",
    "DELETE FROM tool_executions",
])
def test_proposer_connection_denies_business_writes(db_path: Path, sql: str) -> None:
    """The MCP server's write connection can only INSERT into governance tables."""
    c = connect(db_path, "proposer")
    with pytest.raises(sqlite3.DatabaseError):
        c.execute(sql)
    c.close()


def test_proposer_connection_allows_governance_inserts(db_path: Path) -> None:
    c = connect(db_path, "proposer")
    c.execute("BEGIN IMMEDIATE")
    append_audit(c, signer=SIGNER_MCP, actor_user_id=None, actor_type="system", action="test.allowed")
    c.execute("INSERT INTO identity_nonces(jti, expires_at) VALUES ('j1', 't')")
    c.execute("COMMIT")
    assert c.execute("SELECT COUNT(*) FROM audit_logs WHERE action='test.allowed'").fetchone()[0] == 1
    c.close()


def test_transaction_rolls_back_on_error(conn: sqlite3.Connection) -> None:
    before = conn.execute("SELECT unit_price_cents FROM products WHERE id=1").fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError):
        with transaction(conn):
            conn.execute("UPDATE products SET unit_price_cents = unit_price_cents + 100 WHERE id = 1")
            conn.execute("UPDATE products SET unit_price_cents = -1 WHERE id = 2")  # violates CHECK
    assert conn.execute("SELECT unit_price_cents FROM products WHERE id=1").fetchone()[0] == before


def test_terminal_approval_states_are_immutable(conn: sqlite3.Connection) -> None:
    conn.execute("""INSERT INTO approval_requests(id, requested_by, operation, entity, summary, payload_json,
                    preview_json, payload_hash, signature, status, created_at, expires_at)
                    VALUES ('a1', 1, 'update', 'products', 's', '{}', '{}', 'h', '', 'executed', 't', 't')""")
    with pytest.raises(sqlite3.IntegrityError, match="terminal"):
        conn.execute("UPDATE approval_requests SET status='pending' WHERE id='a1'")
