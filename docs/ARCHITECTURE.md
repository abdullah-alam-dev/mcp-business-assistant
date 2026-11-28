# Architecture

## Components and trust boundaries

```mermaid
flowchart LR
  subgraph Browser["Browser (untrusted)"]
    UI["React SPA<br/>chat · dashboard · approvals · explorer · audit"]
  end
  subgraph API["API process (FastAPI) — trusted"]
    R["HTTP routes<br/>auth · RBAC · rate limits"]
    O["Orchestrator<br/>bounded agent loop"]
    G["Grounding checker"]
    MC["MCP client<br/>(official SDK)"]
    AX["Approval executor<br/>verify → execute atomically"]
  end
  subgraph LLM["LLM provider (untrusted output)"]
    GEM["Gemini / Groq / deterministic simulator"]
  end
  subgraph MCPP["MCP server process (stdio) — least privilege"]
    S["MCPServer: 21 typed tools<br/>identity + RBAC check per call"]
    D["Domain: queries · analytics ·<br/>anomalies · simulation · reports"]
    P["Proposal builder (signs payload)"]
  end
  DB[("SQLite (WAL)<br/>business + governance tables")]

  UI -- "Bearer session token<br/>SSE stream" --> R
  R --> O
  O <--> GEM
  O --> MC
  MC -- "tools/list, tools/call + signed identity in _meta" --> S
  S --> D --> DB
  S --> P -- "INSERT approval_requests / audit_logs only<br/>(SQLite authorizer)" --> DB
  R -- "human decision + confirmed payload hash" --> AX --> DB
  O --> G
```

| Layer | Module | Responsibility |
|---|---|---|
| LLM | `app/llm/*` | Provider abstraction; streaming; retries; fallback models; circuit breaker. Output treated as untrusted. |
| Orchestrator | `app/agent/orchestrator.py` | Tool-call loop with step/call/time budgets, tool allow-list, argument validation, duplicate-call cache, evidence IDs, persistence. |
| MCP client | `app/mcp_client/client.py` | Spawns the server over stdio, discovers tools, attaches signed identity in `_meta`, per-call timeouts, role-filtered discovery. |
| MCP server | `app/mcp_server/server.py` | Typed tools (Pydantic validation in, `ToolOutput` envelope out), identity verification, server-side RBAC, execution recording. |
| Business logic | `app/domain/*` | Whitelisted query engine, analytics, anomaly detection, what-if simulation, reports. Pure functions over a connection. |
| Authorization | `app/security/*` | Password hashing, sessions, identity assertions, RBAC matrix, rate limiter. |
| Governance | `app/governance/*` | Approval proposal/verification/execution, hash-chained audit log. |
| Database | `app/db/*` | Connections with access modes, migrations, deterministic seed. |

## Data flow: a read question

```mermaid
sequenceDiagram
  participant U as User
  participant A as API
  participant L as LLM
  participant C as MCP client
  participant S as MCP server
  participant D as SQLite
  U->>A: POST /api/chat (session token)
  A->>C: tools_for(user) (tools/list, filtered by role)
  A->>L: system prompt + history + tool schemas
  L-->>A: function call analyze_profit_change(period=this_month)
  A-->>U: SSE tool_call (T1)
  A->>C: call_tool(args) + _meta identity (HMAC, 120 s)
  C->>S: tools/call
  S->>S: verify identity, load user, check permission, validate args
  S->>D: read-only queries
  S-->>C: ToolOutput{data}
  A-->>U: SSE tool_result (T1, duration, summary)
  A->>L: function response {evidence_id: T1, data}
  L-->>A: streamed text citing [T1]
  A-->>U: SSE text deltas
  A->>A: grounding check (numbers vs tool data); persist message + timeline
  A-->>U: SSE done {grounding}
```

## Data flow: a change (human-in-the-loop)

```mermaid
sequenceDiagram
  participant U as Human
  participant A as API
  participant L as LLM
  participant S as MCP server
  participant D as SQLite
  U->>A: "Increase the price of these products by 5%"
  L-->>A: propose_price_adjustment(product_ids, 5)
  A->>S: tools/call (+identity)
  S->>D: snapshot rows (before values, versions)
  S->>D: INSERT approval_requests(payload, sha256, HMAC sig, expiry) + audit
  Note over S,D: proposer connection cannot UPDATE business tables
  A-->>U: approval_created (nothing changed)
  U->>A: GET /api/approvals/{id} (live integrity + staleness check)
  U->>A: POST decision {approve, payload_hash shown}
  A->>D: BEGIN IMMEDIATE
  A->>A: authz · pending? · not expired · hash · signature · confirmed hash
  A->>D: UPDATE ... WHERE id=? AND version=? (each record)
  A->>D: status=executed + audit entries
  A->>D: COMMIT (or ROLLBACK TO savepoint → status=failed)
```

## Key design decisions

* **Process separation.** The MCP server is a separate OS process (stdio) launched with a minimal environment: DB path, signing secret, approval TTL. It never receives LLM API keys.
* **No execution path through MCP.** There is no tool that approves, executes, or runs SQL. Execution code (`approvals.decide`) is reachable only from an authenticated HTTP route.
* **Identity out-of-band.** The acting user is conveyed in the MCP request `_meta`, not in tool arguments, so the model can neither see nor influence it.
* **Optimistic concurrency.** Every mutable table has a `version` column; approvals bind to expected versions.
* **Money as integer cents** with `Decimal` conversion and HALF_UP rounding.
* **Accrual revenue definitions** are stated once in `analytics.DEFINITIONS` and returned with results.
* **Deterministic provider** lets the whole stack (including real MCP calls) run offline. It is clearly labelled as simulated in the API and the UI.

## v2 hardening (audit remediation)

```mermaid
flowchart LR
  subgraph API["API process (trusted) - master secret"]
    K["Key derivation<br/>identity · approval · audit-api · audit-mcp"]
    SUP["MCP pool supervisor<br/>probe · respawn · retry (idempotent)"]
    SEAL["Seal: independent re-validation<br/>+ approval-key signature"]
    DEC["Decide: SoD · hash · signature · versions<br/>field-level rebase · atomic workflows"]
    VER["Evidence verifier<br/>citation/unit/precision aware"]
    MAINT["Maintenance: expiry · nonce purge · audit anchors"]
  end
  subgraph POOL["MCP pool (N stdio subprocesses)"]
    M1["MCPServer #1"]
    M2["MCPServer #2"]
  end
  A[("anchor file<br/>(ship to WORM)")]
  DB[("SQLite")]
  K -- "identity + audit-mcp keys only" --> POOL
  SUP <--> POOL
  POOL -- "unsealed proposals, nonces, MCP-keyed audit" --> DB
  SEAL --> DB
  DEC --> DB
  MAINT --> A
```

* **Proposal lifecycle:** MCP `propose_*` creates an unsealed row (idempotency key, pending quota). The orchestrator calls `seal()`, which re-validates the before-snapshots and versions against the live DB plus the whitelist and RBAC, then signs with the approval key. A human then decides; requests needing a second approver are decided by a different person.
* **Recovery:** each pooled MCP session is owned by one supervisor task (so anyio cancel scopes never cross tasks). Liveness uses a cache-bypassing `tools/list`, because `ping` was removed in MCP protocol 2026-07-28. A dead session is withdrawn immediately and respawned with exponential backoff. Calls retry on another live session.
* **Latency bounds:** Gemini step budget (default 30 s) across retries and fallbacks, first-chunk timeout (15 s), persisted circuit breaker, turn deadline (120 s) enforced around every streamed chunk.
* **Integrity:** keyed audit chain plus external anchors; `tool_executions` append-only; conversations soft-deleted.
