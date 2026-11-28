-- 0002: Governance — approvals, tamper-evident audit trail, conversations,
-- tool execution history.

CREATE TABLE approval_requests (
    id                  TEXT PRIMARY KEY,               -- random UUID4
    requested_by        INTEGER NOT NULL REFERENCES users(id),
    conversation_id     TEXT,
    operation           TEXT NOT NULL CHECK (operation IN ('create', 'update', 'delete', 'bulk_update')),
    entity              TEXT NOT NULL,
    summary             TEXT NOT NULL,
    reason              TEXT,
    payload_json        TEXT NOT NULL,                  -- canonical operation payload
    preview_json        TEXT NOT NULL,                  -- before/after diff + impact
    payload_hash        TEXT NOT NULL,                  -- sha256(canonical payload)
    signature           TEXT NOT NULL,                  -- HMAC binding payload+user+expiry
    status              TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'approved', 'executed', 'rejected', 'expired', 'failed')),
    created_at          TEXT NOT NULL,
    expires_at          TEXT NOT NULL,
    decided_by          INTEGER REFERENCES users(id),
    decided_at          TEXT,
    decision_note       TEXT,
    executed_at         TEXT,
    result_json         TEXT,
    error               TEXT
);

CREATE TABLE audit_logs (
    id              INTEGER PRIMARY KEY,
    ts              TEXT NOT NULL,
    actor_user_id   INTEGER REFERENCES users(id),
    actor_type      TEXT NOT NULL CHECK (actor_type IN ('human', 'ai', 'system')),
    action          TEXT NOT NULL,
    entity          TEXT,
    entity_id       TEXT,
    approval_id     TEXT,
    details_json    TEXT NOT NULL DEFAULT '{}',
    prev_hash       TEXT NOT NULL,
    entry_hash      TEXT NOT NULL UNIQUE
);

CREATE TABLE conversations (
    id              TEXT PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title           TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE messages (
    id              INTEGER PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content         TEXT NOT NULL,
    metadata_json   TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL
);

CREATE TABLE tool_executions (
    id              INTEGER PRIMARY KEY,
    conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
    user_id         INTEGER NOT NULL REFERENCES users(id),
    tool_name       TEXT NOT NULL,
    arguments_json  TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('success', 'error', 'denied')),
    duration_ms     INTEGER NOT NULL,
    result_summary  TEXT,
    error           TEXT,
    created_at      TEXT NOT NULL
);

-- Integrity triggers: audit log is append-only.
CREATE TRIGGER audit_logs_no_update BEFORE UPDATE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
CREATE TRIGGER audit_logs_no_delete BEFORE DELETE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;

-- Executed / rejected approvals are terminal.
CREATE TRIGGER approval_terminal_guard BEFORE UPDATE OF status ON approval_requests
WHEN OLD.status IN ('executed', 'rejected', 'expired', 'failed')
BEGIN SELECT RAISE(ABORT, 'approval request is in a terminal state'); END;
