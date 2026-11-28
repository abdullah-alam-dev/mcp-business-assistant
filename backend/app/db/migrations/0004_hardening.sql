-- 0004: Security & integrity hardening (audit findings F-H2, F-H3, F-M1, F-M2, F-M6, F-L15, workflows).

-- Soft-deleted conversations: history rows are never cascaded away (F-H2).
ALTER TABLE conversations ADD COLUMN deleted_at TEXT;

-- Account lockout (F-M2).
ALTER TABLE users ADD COLUMN failed_login_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN locked_until TEXT;

-- Idle timeout + CSRF binding for cookie sessions (F-L15, F-M8).
ALTER TABLE sessions ADD COLUMN last_seen_at TEXT;
ALTER TABLE sessions ADD COLUMN csrf_hash TEXT;

-- Keyed audit entries: which key family produced the entry HMAC (F-H3).
ALTER TABLE audit_logs ADD COLUMN key_id TEXT NOT NULL DEFAULT 'legacy';

-- Single-use identity assertion nonces shared by all MCP server processes (F-M6).
CREATE TABLE identity_nonces (
    jti         TEXT PRIMARY KEY,
    expires_at  TEXT NOT NULL
);

-- Rebuild approval_requests: 'workflow' operation, idempotency, sealing, separation-of-duties flag.
CREATE TABLE approval_requests_new (
    id                  TEXT PRIMARY KEY,
    requested_by        INTEGER NOT NULL REFERENCES users(id),
    conversation_id     TEXT,
    operation           TEXT NOT NULL CHECK (operation IN ('create', 'update', 'delete', 'bulk_update', 'workflow')),
    entity              TEXT NOT NULL,
    summary             TEXT NOT NULL,
    reason              TEXT,
    payload_json        TEXT NOT NULL,
    preview_json        TEXT NOT NULL,
    payload_hash        TEXT NOT NULL,
    signature           TEXT NOT NULL,          -- '' until sealed by the API with the approval key
    status              TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'approved', 'executed', 'rejected', 'expired', 'failed')),
    created_at          TEXT NOT NULL,
    expires_at          TEXT NOT NULL,
    decided_by          INTEGER REFERENCES users(id),
    decided_at          TEXT,
    decision_note       TEXT,
    executed_at         TEXT,
    result_json         TEXT,
    error               TEXT,
    idempotency_key     TEXT UNIQUE,
    sealed_at           TEXT,
    requires_second_approver INTEGER NOT NULL DEFAULT 0 CHECK (requires_second_approver IN (0, 1))
);
INSERT INTO approval_requests_new (id, requested_by, conversation_id, operation, entity, summary, reason, payload_json,
    preview_json, payload_hash, signature, status, created_at, expires_at, decided_by, decided_at, decision_note,
    executed_at, result_json, error)
SELECT id, requested_by, conversation_id, operation, entity, summary, reason, payload_json, preview_json, payload_hash,
       signature, status, created_at, expires_at, decided_by, decided_at, decision_note, executed_at, result_json, error
FROM approval_requests;
DROP TABLE approval_requests;
ALTER TABLE approval_requests_new RENAME TO approval_requests;
CREATE INDEX idx_approvals_status ON approval_requests(status, created_at);
CREATE INDEX idx_approvals_requester ON approval_requests(requested_by, status);
CREATE TRIGGER approval_terminal_guard BEFORE UPDATE OF status ON approval_requests
WHEN OLD.status IN ('executed', 'rejected', 'expired', 'failed')
BEGIN SELECT RAISE(ABORT, 'approval request is in a terminal state'); END;
-- A sealed request's signed content can never change.
CREATE TRIGGER approval_sealed_immutable BEFORE UPDATE OF payload_json, payload_hash, requested_by, operation, entity,
    expires_at, requires_second_approver ON approval_requests
WHEN OLD.signature != ''
BEGIN SELECT RAISE(ABORT, 'sealed approval content is immutable'); END;

-- Rebuild tool_executions: no cascade from conversations, append-only (F-H2).
CREATE TABLE tool_executions_new (
    id              INTEGER PRIMARY KEY,
    conversation_id TEXT REFERENCES conversations(id) ON DELETE RESTRICT,
    user_id         INTEGER NOT NULL REFERENCES users(id),
    tool_name       TEXT NOT NULL,
    arguments_json  TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('success', 'error', 'denied')),
    duration_ms     INTEGER NOT NULL,
    result_summary  TEXT,
    error           TEXT,
    created_at      TEXT NOT NULL
);
INSERT INTO tool_executions_new SELECT * FROM tool_executions;
DROP TABLE tool_executions;
ALTER TABLE tool_executions_new RENAME TO tool_executions;
CREATE INDEX idx_tool_exec_conv ON tool_executions(conversation_id, id);
CREATE INDEX idx_tool_exec_user ON tool_executions(user_id, id);
CREATE TRIGGER tool_executions_no_update BEFORE UPDATE ON tool_executions
BEGIN SELECT RAISE(ABORT, 'tool_executions is append-only'); END;
CREATE TRIGGER tool_executions_no_delete BEFORE DELETE ON tool_executions
BEGIN SELECT RAISE(ABORT, 'tool_executions is append-only'); END;

-- Conversations are soft-deleted only.
CREATE TRIGGER conversations_no_hard_delete BEFORE DELETE ON conversations
BEGIN SELECT RAISE(ABORT, 'conversations are soft-deleted only'); END;
