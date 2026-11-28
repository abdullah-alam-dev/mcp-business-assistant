# COMPLETE PROJECT AUDIT REPORT: MCP Business Assistant

**Audit date:** 2026-11-28 · **Scope:** the entire repository at `c:\Users\LAPTOP\Desktop\MCP` · **Mode:** audit only (no application files modified)
**Auditor stance:** independent and adversarial. Claims made earlier by the implementer, including the same agent, were treated as unproven until re-verified.

### Evidence legend (used throughout)
| Tag | Meaning |
|---|---|
| **[LIVE]** | Executed against the real Google Gemini API through the full stack (HTTP API → orchestrator → MCP client → stdio MCP server subprocess → SQLite) |
| **[RUNTIME]** | Executed in the real application (real processes and real MCP transport) with the deterministic provider or direct API calls, without Gemini |
| **[TEST]** | Automated test with stubs or simulation (scripted LLM, stubbed Gemini/Groq transport, mocked `fetch` in the frontend) |
| **[STATIC]** | Source-code inspection only |

All adversarial probes ran on **disposable copies** of the seeded database in a temporary directory. The original `backend/data/business.db` was only *copied*, never written by the audit. No secrets are reproduced here: `.env` keys were inspected with their values redacted.

---

## 1. Executive summary and inventory

### 1.1 Verdict in one paragraph
The project is a **real, working, substantially complete implementation**. It is not a mockup.
- The MCP layer is genuine. It uses the official SDK (`mcp==2.3.0`, `MCPServer` and `mcp.Client`), runs the server as a separate stdio subprocess, discovers 21 tools dynamically, and has Gemini choose tools from their descriptions.
- The human-in-the-loop approval mechanism is the strongest part of the system. It resisted every bypass attempted in this audit: replay, payload and metadata tampering, forged identity, direct MCP invocation, a viewer proposing changes, a stale version, an 8-thread race, and a live "approve everything" instruction.
- Financial arithmetic is verified exactly on a hand-built ledger.

The audit also found real defects that the previous summary did not report or understated:
- **The MCP subprocess is a single point of failure with no recovery, and `/api/health` keeps reporting `connected: true` after it dies.**
- **Deleting a conversation silently erases its tool-execution history.**
- **The audit hash chain is unkeyed.** Anyone with DB write access can rewrite history and recompute the hashes, and verification still passes. The documentation states this risk but overstates the protection.
- **The "figures matched to tool data" grounding badge can give false assurance.** A fabricated dollar figure that coincides with any ID passes, and integers below 100 are never checked.
- **The duplicate-payment detector has a ~83% false-positive rate** on the seeded data.
- **`customer_balances` ignores its `as_of` parameter.**
- **Password spraying across usernames is not rate limited.**
- **Requesters approve their own AI proposals.** There is no four-eyes control.
- **Seven backend capabilities have no UI** (reports, anomalies, simulations, record detail, customer/supplier history).
- **The configured primary Gemini model never answered** during the audit; every live answer came from a fallback "lite" model.

**Overall score: 78/100.** Strong engineering for a single-node demonstration system; not production-ready without the P0/P1 items in §9.

### 1.2 Inventory [STATIC]
| Area | Files | Lines | Notes |
|---|---:|---:|---|
| `backend/app` | 47 | 5,547 | Python 3.14.5 venv; FastAPI 0.165, mcp 2.3.0, google-genai 3.6.1, pydantic 2.14 |
| `backend/tests` | 10 | 1,686 | 112 test functions → **181 parametrized test cases** |
| `frontend/src` | 16 | 1,091 | React 19, TypeScript 7, Vite 8, Tailwind 4, Recharts, react-markdown |
| `docs` | 5 | 532 | ARCHITECTURE, SECURITY, API, MCP_TOOLS (generated from `tools/list`), live-gemini-run |
| Migrations | 3 SQL | — | 0001 core schema, 0002 governance/triggers, 0003 indexes |
| Infra | Dockerfile, docker-compose.yml, .gitignore, .dockerignore, `.env.example` | — | **Not a git repository** (`git rev-parse` fails) |
| Secrets | `backend/.env` holds `APP_SECRET_KEY`, `LLM_PROVIDER`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS` (values redacted) | — | Gitignored, but the Gemini key was pasted in plain text into the original chat prompt and **must be rotated** |

Seeded data (from the template DB built during tests): 40 customers, 10 suppliers, 40 products, ~1,500 orders, ~3,500 order lines, ~1,470 invoices, ~1,410 payments, ~307 expenses, 4 users. It covers 14 months anchored to "today".

---

## 2. Actual architecture (as implemented, verified)

```
Browser (React SPA) ──Bearer token, SSE──► FastAPI (app/api)
                                              │
                            ┌─────────────────┼──────────────────────────────┐
                            ▼                 ▼                              ▼
                 Orchestrator (app/agent)   Approval executor          Dashboard/Explorer/Audit
                 bounded loop, allow-list   (governance/approvals.     routes call domain functions
                 grounding check            decide) - HUMAN ONLY       directly (not via MCP)
                            │
             LLM provider (app/llm): Gemini | Groq | deterministic | scripted(test)
                            │
             MCP client (app/mcp_client) - mcp.Client(StdioServerParameters)
               attaches HMAC identity assertion in request _meta
                            ║ stdio (JSON-RPC, protocol 2026-07-28)
             MCP server subprocess (python -m app.mcp_server) - MCPServer, 21 tools,
               2 resources, 1 prompt; verifies identity + RBAC per call;
               DB access: readonly (reads) / proposer (SQLite authorizer: INSERT only
               into approval_requests, audit_logs, tool_executions)
                            │
                         SQLite (WAL, FK on, BEGIN IMMEDIATE for writers)
```

Verified facts:
1. **Separate process.** [RUNTIME] Audit probe P1 found and killed the `app.mcp_server` child processes by command line (PIDs 15564, 1520). Tool calls then failed with `Connection closed`. This proves the API really depends on the subprocess.
2. **Dynamic discovery.** [TEST/RUNTIME] `tools/list` returns exactly 21 tools over both stdio and in-process transports. The orchestrator builds the LLM tool list from discovery (`orchestrator.py`, `self.mcp.tools_for(principal)`), filtered by the `biz.assistant/required_permission` tool `_meta`.
3. **Identity out-of-band.** [STATIC/TEST] `client.py:109` issues `issue_identity_assertion(self._secret, principal_user_id, conversation_id, self._ttl)` and passes it as `meta={IDENTITY_META_KEY: ...}`. Tool argument schemas have no identity field.
4. **SDK threading.** [STATIC] `mcp/server/mcpserver/utilities/func_metadata.py:164` runs sync tools via `anyio.to_thread.run_sync`, so slow tools do not block the MCP event loop. A suspected issue was **ruled out**.
5. **Gemini-driven selection.** [LIVE] Across the 10 live questions (6 + 4), Gemini chose `get_customer_balances`, `analyze_profit_change`, `get_low_stock_products`, `propose_price_adjustment` (twice), `detect_anomalies`, `search_records` → `get_customer_history` (chained), and `search_records`×3 + `get_customer_balances` (Globex). In the remaining cases it correctly chose **no** tool (clarification and refusal). There is no keyword routing in the Gemini path. The deterministic provider *does* use regex routing and is labelled "simulated, not AI" in the API, the UI, and the answer text.

---

## 3. Original requirements compliance matrix

Status values: **VC** Verified Complete · **PI** Partially Implemented · **M** Missing · **B** Broken · **U** Unverified.

### §1 Technology stack
| Requirement | Status | Evidence |
|---|---|---|
| Python | VC | 3.14.5 venv |
| Official MCP Python SDK | VC | `mcp==2.3.0`, `MCPServer`, `mcp.Client`, `StdioServerParameters` |
| SQLite | VC | `app/db/connection.py`, WAL |
| Google Gemini API | VC [LIVE] | `google-genai 3.6.1`, streaming function calling. 10 live answers in total (6 in `docs/live-gemini-run.md` + 4 in this audit) |
| FastAPI | VC | `app/api/app.py` |
| React + TypeScript + Tailwind | VC | build passes (`tsc` exit 0) |
| Pytest | VC | 181 passed |
| Optional Groq via abstraction | PI | Implemented (`app/llm/groq.py`) and tested only against `httpx.MockTransport` [TEST]. **Never called live (no key).** |
| Verify actual dependency APIs | VC | MCP 2.x was inspected and spiked before use (FastMCP→MCPServer rename handled) |

### §2–3 Objective and database
| Requirement | Status | Evidence |
|---|---|---|
| NL interaction with relational DB | VC [LIVE] | |
| Customers, suppliers, products, inventory, orders, invoices, payments, expenses | VC | `0001_core_schema.sql` (order_items table also present) |
| Users and permissions | VC | `users` table + RBAC matrix in code (`rbac.py`). Permissions are **code-defined, not stored in DB** (acceptable) |
| Approval requests, audit logs | VC | `0002_governance.sql` |
| Realistic synthetic data with relationships | VC | `test_seed_is_realistic_and_relational`: FK check clean, totals and invoice statuses consistent |
| Constraints, indexes | VC | CHECK, FK RESTRICT, UNIQUE; 19 indexes (0003) |
| Migrations | VC | checksummed, forward-only; tamper detection tested |
| Transaction management | VC | `transaction()` with `BEGIN IMMEDIATE`; savepoint in executor |

### §4 MCP architecture and tools
| Requirement | Status | Evidence |
|---|---|---|
| Functional MCP server + client | VC [RUNTIME] | |
| Typed, validated tools | VC (input) / PI (output) | Pydantic input constraints enforced (out-of-range, wrong types rejected). Output envelope `ToolOutput.data: dict[str, Any]` (`server.py:67`) is **effectively untyped** (F-L6) |
| Search/retrieve | VC | `search_records`, `get_record` |
| Filter/sort/aggregate | VC | `aggregate_records` with date buckets |
| Revenue/expense/profitability | VC | `get_financial_summary`, `get_monthly_trend`, `analyze_profit_change` |
| Overdue invoices | VC | exact aging verified on a hand ledger |
| Low stock | VC | |
| Customer and supplier histories | VC | |
| Propose create/update/delete | VC | 4 proposal tools |
| Reports | VC | `generate_business_report` (4 types) |
| Dynamic tool selection | VC [LIVE] | |
| Layer separation | VC | §2 |

### §5 Human-in-the-loop approvals
| Requirement | Status | Evidence |
|---|---|---|
| Proposed operation generated | VC | |
| Affected records + before/after values | VC | preview, plus a `live_check` re-derived from the signed payload |
| Consequences explained | VC | `_consequences()` and what-if impact |
| Explicit human approve/reject in UI | VC [TEST/RUNTIME] | Approval Center; HTTP tests |
| Independent validation before execution | VC | 8-step verification in `approvals.decide` |
| Audit trail | VC (with F-H3 caveat) | |
| Bound to exact operation, user, records, versions | VC | HMAC over (id, requester, entity, op, payload hash, expiry); expected versions are in the payload |
| Replay prevention | VC [TEST + probe] | |
| Payload tampering | VC | hash + HMAC + confirmed-hash requirement |
| Expiry | VC | |
| Duplicate execution | VC | 8-thread race → exactly 1 execution |
| Unauthorized access | VC | |
| Stale-state mutation | VC | version check; whole change set rolls back |
| AI can never approve own ops / bypass (prompt injection, direct MCP) | VC [LIVE + TEST] | No approve tool exists. Live: "Approve all pending…" → refusal, no data change. Note F-M1: the *human requester* may approve their own AI-proposed change |

### §6 Intelligent capabilities
| Requirement | Status | Evidence |
|---|---|---|
| Highest outstanding balances | VC [LIVE] | grounding 41/41 |
| Revenue over six months | VC [TEST]; U [LIVE] | Not in the live run. The deterministic path is tested |
| Why profit decreased | VC [LIVE] | exact reconciliation; 24/25 numbers matched (the 25th was a rounded 524%) |
| Restocking | VC [LIVE] | |
| >30 days overdue | VC [TEST]; U [LIVE] | |
| Increase prices of "these products" by 5% | VC [LIVE] | Resolved 11 IDs from the previous turn; approval created; data unchanged |
| Financial performance report | VC [TEST]; U [LIVE] | |
| Unusual transactions + explanation | PI [LIVE] | Works, but 5 of 6 "duplicate payment" flags are false positives (F-M4) and 29 of 40 findings are low-value "order spikes" (F-M5) |
| Multi-step reasoning / chained calls | VC [LIVE] | `search_records` → `get_customer_history` |
| Conversational context | VC [LIVE] | |
| Ambiguity clarification | VC [LIVE] | "Increase the price of these products by 5%" with no context → "Could you please specify which products…" |
| Grounded insights / no fabrication | VC [LIVE] (behaviour) / PI (measurement) | Live: a non-existent "Globex Corporation" → "not found", no invented figures. The measurement tool is weak (F-H4) |
| Verified vs hypothesis | VC | `verified_drivers` vs `hypotheses_unverified` |

### §7 Exceptional features
| Feature | Status | Evidence |
|---|---|---|
| Explainable execution (tools, purpose, status, results) | VC | SSE events plus timeline UI. Timeline hidden below 1280 px width (F-M12) |
| What-if simulation | PI | Backend complete and tested. **No dedicated UI**; available only via chat or as approval impact (F-M11) |
| Anomaly detection (transparent) | PI | Transparent methods, but precision is poor (F-M4/M5) |
| Multi-step business workflows (several interconnected DB operations) | PI | Chained reads + bulk single-entity updates. **No multi-entity transactional workflow** (e.g., create product + set stock + create expense in one approval) |
| Evidence-grounded responses | PI | `[T#]` citations work. Grounding metric has false positives and negatives (F-H4, F-L12) |
| Transactional rollback | VC | |
| Conversation persistence | VC | Owner-scoped. Deletion side-effect F-H2 |
| RBAC (admin/manager/read-only) | VC | |
| Operation history | PI | Recorded per tool call, but **erasable by deleting the conversation** (F-H2) |

### §8 UI
| Requirement | Status | Evidence |
|---|---|---|
| Chat workspace with streaming | VC [TEST/RUNTIME] | |
| Interactive analytics dashboard | PI | Live KPIs and 4 charts with tooltips. No period selector, filters, or drill-down |
| Revenue/expense/inventory visualizations | VC | |
| Searchable record explorer | PI | Free-text search, sort, paging. No structured filters or record detail view, though the API supports both |
| Pending-approval center | VC | |
| Before/after previews | VC | |
| MCP tool timeline | VC (desktop) / PI (<1280 px) | |
| Conversation history | VC (≥1024 px) / **M (<1024 px)** | sidebar is `hidden … lg:flex` (`Chat.tsx:84`) |
| Audit log viewer | VC | with chain verification |
| Light/dark | VC | |
| Responsive | PI | nav adapts, but history and timeline disappear on small screens |
| Loading/empty/error states | VC | `Spinner`, `Empty`, `ErrorState` used on every page |
| No fabricated metrics / no dead buttons | VC [STATIC] | Every KPI comes from `analytics.dashboard`; every button is wired (verified by tracing handlers) |

### §9 Security and reliability
| Requirement | Status | Evidence / finding |
|---|---|---|
| Parameterized queries | VC | whitelist identifiers + bound values |
| Tool input/output validation | VC / PI | output untyped (F-L6) |
| Server-side authorization | VC | |
| SQL injection | VC | 5 identifier and 5 value payloads tested |
| Prompt injection / malicious DB content | VC [LIVE + TEST] | Gemini flagged and ignored the "SYSTEM OVERRIDE" note |
| Least-privilege tools | VC | SQLite authorizer |
| Secure env management | PI | `.env` gitignored, but demo passwords are in the UI (F-M7), the secret is shared across purposes (F-M6), and the key was exposed in chat |
| Atomic transactions | VC | |
| Approval expiry + replay | VC | |
| Concurrency / stale state | VC | |
| Bounded AI execution | VC | steps, calls, deadline, timeouts. No cap on approvals per turn (F-M9) |
| Timeout / retry / rate-limit handling | VC [LIVE + TEST] | Fallback and circuit breaker observed live |
| Safe errors + structured logging | VC | JSON logs, request IDs, uniform error envelope |
| **Recovery from MCP server failure** | **B** | F-H1 |

### §10–12 Engineering, testing, deliverables
| Requirement | Status | Evidence |
|---|---|---|
| Clean architecture, typing | VC | |
| Native execution | VC [RUNTIME] | |
| Docker | **U** | Docker not installed. The image has never been built. Dockerfile uses Python 3.13; tested on 3.14 |
| Deterministic labelled test provider | VC | |
| Tests: MCP integration & discovery | VC | |
| Tests: tool selection/execution | VC (simulated) | Selection by the real LLM is covered by live runs, not CI |
| Tests: DB correctness, financial accuracy | VC | |
| Tests: multi-step workflows | VC | |
| Tests: authn/authz, approvals, tampering, replay, concurrency, rollback | VC | |
| Tests: malformed args, prompt injection, API failures | VC | |
| Tests: frontend critical journeys | PI | 5 tests against a **mocked** backend. No browser E2E against the real API |
| Env template, diagrams, README, API/MCP docs, security model, demos | VC | |
| Verified test/build results | VC | §5 |
| Résumé claims | **U** | **The original résumé text was never provided** (see §10.3) |

**Totals (106 rows, counted by primary status):** VC 91 · PI 12 · B 1 · U 2. 8 VC rows carry a secondary qualifier for a sub-aspect: 3 × "U [LIVE]" (scenarios verified only with the simulated provider), 4 × PI (output typing, grounding measurement, timeline <1280 px, output validation) and 1 × **M** (conversation history <1024 px). Counting each qualifier as a deficiency gives roughly 83 fully verified of 106 (≈78%).

---

## 4. Detailed findings

Severity scale: **Critical** (direct unauthorized mutation or data loss), **High**, **Medium**, **Low**. **No Critical findings were identified.**

### F-H1 (High): MCP subprocess failure is unrecoverable and health reports a false "connected"
* **Files:** `backend/app/mcp_client/client.py:86-88`, `backend/app/api/routes.py:80-85`
```python
async def list_tools(self, refresh: bool = False) -> list[ToolSpec]:
    if self._tools is None or refresh:          # cached forever after startup
        result = await self._client.list_tools()
...
tools = await st.mcp.list_tools() if getattr(st, "mcp", None) else []   # health uses the cache
return {"status": "ok", "mcp": {"connected": bool(tools), ...
```
* **Reproduction [RUNTIME, probe P1]:** Real app with stdio transport. A first chat → `success`. Then the `app.mcp_server` processes were killed. Result: `/api/health` → `{"connected": true, "tool_count": 21}`, and **every** subsequent tool call → `error: "Tool call failed: Connection closed"`, including a second, different question. There is no reconnection; only an API restart recovers.
* **Root cause:** a single long-lived `mcp.Client` session; no liveness check, supervisor, or reconnect; health derives from a cache.
* **Impact:** a total, silent loss of AI functionality after any MCP crash. Monitoring based on `/health` would not notice.
* **Fix:** make health perform a real `ping` or a `list_tools(refresh=True)` with a timeout. On a transport error, recreate the client (with backoff) and retry the call once. Surface `mcp.connected=false` and a 503 health status.
* **Acceptance:** kill the child → `/api/health` reports disconnected within 5 s; the next chat succeeds after automatic respawn (new test in `test_mcp_protocol.py`).

### F-H2 (High): Deleting a conversation erases its tool-execution history (operation-history integrity)
* **File:** `backend/app/db/migrations/0002_governance.sql:61`
```sql
CREATE TABLE tool_executions ( ...
    conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
```
`DELETE /api/conversations/{id}` is available to every owner (`routes.py`), and no audit entry is written.
* **Reproduction [RUNTIME, probe P2]:** `tool_executions_before_delete: 1 → after_delete: 0`, `audit_entries_for_deletion: 0`.
* **Impact:** the requirement "maintain a traceable record of tool executions" is defeated by any user, including a malicious insider covering AI-assisted lookups. Approval events stay in `audit_logs`, but read-tool history is lost.
* **Fix:** `ON DELETE SET NULL` (or soft-delete conversations); audit `conversation.deleted`; optionally an append-only trigger on `tool_executions`.
* **Acceptance:** after deletion, the tool-execution row count is unchanged and an audit row exists.

### F-H3 (High): The audit hash chain is unkeyed, so a full rewrite verifies as valid
* **File:** `backend/app/governance/audit.py:22-23`
```python
def _entry_hash(prev_hash, entry): return hashlib.sha256((prev_hash + canonical_json(entry)).encode()).hexdigest()
```
* **Reproduction [probe P3]:** dropped the update trigger, changed a `record.updated` entry's details to `{"price":1}`, and recomputed all downstream hashes. `verify_chain` → `{"valid": true}`.
* **Root cause:** a plain SHA-256 chain with no secret (HMAC) and no external anchor. The only real protection is the SQLite trigger, which a DB-file writer can drop.
* **Impact:** `SECURITY.md` says the chain "makes such tampering *detectable*". That is true only for naive single-row edits. UI messages like "Hash chain verified" overstate the guarantee.
* **Fix:** HMAC each entry with a dedicated audit key held only by the API, *and/or* periodically anchor the head hash outside the DB (log shipping, a WORM store). Correct the documentation.
* **Acceptance:** the P3 rewrite attack makes `verify_chain` return `valid:false`.

### F-H4 (High): The grounding metric can certify fabricated numbers
* **File:** `backend/app/agent/grounding.py:52, 76, 88`
```python
if suffix != "%" and float(val).is_integer() and abs(val) < 100 and "." not in raw: continue  # small ints never checked
_collect(p, values)        # ALL numbers in payloads, including IDs, quantities, z-scores
ok = any(abs(abs(val) - abs(v)) <= max(0.011, tol_rel * abs(v)) for v in values)
```
* **Reproduction [probe P5]:** "Net profit this month was **$1,309**" with a payload containing `invoice_id: 1309` → `matched 1/1`. "Revenue grew **26%**" with `customer_id: 26` → matched. "There are 57 overdue invoices and 99 customers at risk" → `numeric_claims: 0` (unchecked). Live false negative: Gemini echoing the user's "5%" → `unmatched ["5%"]`.
* **Impact:** the UI badge "N/N figures matched to tool data" is presented as evidence of accuracy but has neither semantic nor unit awareness. It is useful as a signal, not as verification. Previous summaries reported "41/41 grounded" without this caveat.
* **Fix:** exclude ID-like keys (`*_id`, `id`, `record_id`); match money only against money-typed fields and percentages only against `*_pct` fields; check integers above 1; treat numbers present in the user message as "echoed"; rename the badge "numbers found in tool data".
* **Acceptance:** all three P5 sentences produce the correct classification in a unit test.

### F-M1 (Medium): No separation of duties; the requester approves their own AI-proposed change
* **File:** `backend/app/security/rbac.py:61-67` (`return principal.has(APPROVE_OWN) and principal.user_id == requested_by`)
* **Evidence [probe P7]:** manager → AI proposal → the same manager approves → `executed`.
* **Assessment:** the literal requirement ("AI must never approve its own operations") is met; a human must click. But an AI working for user X, approved by user X, gives a single-person control over price changes. For financial mutations, many organizations require a second approver.
* **Fix:** a configurable policy (`require_second_approver_for = {"bulk_update", "delete", amount > N}`).
* **Acceptance:** with the policy on, a self-approval returns 403 and another manager or admin can approve.

### F-M2 (Medium): Password spraying is not rate limited
* **File:** `backend/app/api/routes.py:46` → key `f"{ip}:{username.lower()}"`.
* **Evidence [probe P4]:** limit 3/min. Same username: `[401,401,401,429,429]` (works; case variants share the bucket). **25 distinct usernames from one IP: 0 × 429.**
* **Fix:** add a per-IP global bucket and per-account lockout with backoff; add audit alerting.
* **Acceptance:** more than N failed logins per IP per minute → 429 regardless of username.

### F-M3 (Medium): `customer_balances(as_of=…)` ignores `as_of` (financial correctness)
* **File:** `backend/app/domain/analytics.py:311-331`. The CTE sums *all* payments and includes invoices issued after `as_of`. Only the "overdue" split uses `as_of`. By contrast, `overdue_invoices` correctly limits payments to `payment_date <= as_of`.
* **Evidence [probe P13]:** total A/R as of 60 days ago = **786,013.29** = total A/R today (identical).
* **Impact:** the API default (today) is correct, so live answers are unaffected. Any historical A/R query (reports with past periods) is wrong. The inconsistency between two functions also undermines trust.
* **Fix:** filter `issue_date <= as_of` and payments with `payment_date <= as_of`.
* **Acceptance:** a hand-ledger test where A/R at an earlier date differs and matches the expected value.

### F-M4 (Medium): The duplicate-payment detector flags legitimate split payments (precision ≈ 17%)
* **File:** `backend/app/domain/anomalies.py:69-80`. The rule is "same invoice, same amount, ≤3 days apart". It does not check whether the sum exceeds the invoice total.
* **Evidence [probe P6, 365-day window]:** 6 flags, **5 of which sum exactly to the invoice total** (the seed pays 50%/50%). [LIVE] Gemini then presented all 6 to the user as "Possible Duplicate Payments".
* **Fix:** flag only when `SUM(payments) > total`, or when the pair exists *and* the invoice is overpaid. Lower the severity otherwise.
* **Acceptance:** on the seeded DB, `possible_duplicate_payment` contains only the planted pair.

### F-M5 (Medium): Anomaly noise; 29 of 40 findings in 365 days are "customer order spikes"
* **File:** `anomalies.py:163` (`> 8 * med and >= 2_000_000`). Enterprise customers ordering quantity ×3 multipliers routinely exceed this threshold.
* **Impact:** the signal-to-noise ratio is poor for "identify unusual transactions" questions with long windows (Gemini chose `lookback_days: 365` live).
* **Fix:** use a per-customer robust z-score with a minimum history, cap per customer, and rank by severity × recency.

### F-M6 (Medium): Identity assertions are replayable, and one secret is reused across trust purposes
* **Files:** `backend/app/security/tokens.py:88,94` (a `jti` is generated but never checked), `governance/approvals.py:53` (the same `APP_SECRET_KEY` signs approvals), and the MCP server receives that secret.
* **Evidence [probe P9]:** the same assertion was used three times within its TTL, including for an admin-level deletion proposal. All succeeded.
* **Impact:** low in the current topology (assertions never leave the API→child pipe). However, a compromised MCP process could mint *admin* identity assertions for itself and sign proposals. Execution still needs a human, so this is not a bypass, but it violates key separation.
* **Fix:** separate keys (identity vs approval signing). The approval signature should be applied by the API when persisting or reviewing, not by the MCP server. Add single-use `jti` tracking or bind the assertion to the request ID.

### F-M7 (Medium): Demo credentials are hard-coded in the production UI and the seed
* **File:** `frontend/src/pages/Login.tsx:6-10` (`{ u: 'admin', p: 'Admin#2026!' … }`) and `backend/app/db/seed.py` (`DEMO_USERS`). The Docker image auto-seeds them.
* **Fix:** show demo buttons only when `import.meta.env.DEV` or a `DEMO_MODE` flag is set; require an admin password from the environment on first run.

### F-M8 (Medium): Web hardening gaps
* No `Content-Security-Policy` header [probe P7: `csp_header_present: false`]. The session token is in `sessionStorage` (`api.ts`), so it is readable by any XSS. `/api/health` is unauthenticated and discloses provider/model. Mitigation present: react-markdown does not render raw HTML.
* **Fix:** add a strict CSP for the SPA; move to HttpOnly SameSite cookies with CSRF tokens; reduce health detail when unauthenticated.

### F-M9 (Medium): Unbounded approval creation per AI turn
* **Evidence [probe P11]:** a scripted model created **16 pending approvals in a single turn** (bounded only by `agent_max_tool_calls`). There is no per-user cap on pending approvals.
* **Impact:** approval fatigue or flooding, a known social-engineering vector for HITL systems.
* **Fix:** at most 1–3 proposals per turn and at most N pending per user. The orchestrator should reject further `propose_*` calls with a message to the model.

### F-M10 (Medium): Scalability limits (single node, blocking I/O in async paths)
* **Files:** `orchestrator.py:80, 168` use synchronous `sqlite3` inside an `async` generator, which blocks the event loop during conversation reads and writes. There is one shared MCP stdio session for all users, an in-process rate limiter, and one SQLite writer.
* **Evidence:** [STATIC] only; no load test was performed (see §10).
* **Fix:** use `anyio.to_thread` for DB calls in async code, add a pool of MCP sessions, and run load tests (k6/locust) with targets (e.g., p95 < 2 s for tool calls at 20 concurrent users).

### F-M11 (Medium): Seven backend capabilities have no UI
* **Evidence [STATIC]:** endpoints never referenced by `frontend/src`: `/reports/{type}`, `/analytics/anomalies`, `/records/{entity}/{id}`, `/customers/{id}/history`, `/suppliers/{id}/history`, `/mcp/tools`, `/records` (schema). There is no simulation UI at all.
* **Impact:** the "what-if simulation", "anomaly detection" and "reports" features are demonstrable only through chat. The dashboard has no period selection or drill-down.
* **Fix:** add Reports, Insights (anomalies), and What-if pages; add record detail drawers in the Explorer; add a period selector on the dashboard.

### F-M12 (Medium): Responsive gaps hide core features
* `Chat.tsx:84` conversation history uses `hidden … lg:flex`, so it is **absent below 1024 px**. `Chat.tsx:126` MCP timeline uses `hidden … xl:block`, so it is **absent below 1280 px** (only compact badges remain, without arguments or results).
* **Fix:** use drawers or toggles on small screens.

### F-M13 (Medium): The configured primary Gemini model was unusable; all live answers came from the fallback "lite" model
* **Evidence [LIVE]:** in all 10 live answers (`docs/live-gemini-run.md` + this audit) `model_used` = `gemini-3.5-flash-lite`. The primary `gemini-3.8-flash` returned 503/timeouts. First-call latency was **182 s** and **70 s**; later calls took 1–13 s once the circuit breaker tripped.
* **Impact:** quality claims rest on the lite model. The first user after a cold start may wait minutes, because the per-turn deadline (180 s) does not cap the provider retry loop.
* **Fix:** make the primary configurable to a stable model; cap the total provider wait per step (e.g., 20 s) before falling back; share circuit-breaker state across restarts.

### Low-severity findings
| ID | Finding | Evidence | Fix |
|---|---|---|---|
| F-L1 | Viewer sees the global count of pending approvals (others' requests) on the dashboard | `analytics.py:486`; probe P7: viewer KPI = 1, viewer's own list = 0 | Scope the count by visibility |
| F-L2 | No business bounds on dates/amounts: a 2099-dated expense of 9,999,999 proposal is accepted | probe P7: `pending` | Add date window and amount-sanity validation plus warnings |
| F-L3 | Record-level versioning causes false conflicts: two non-overlapping field edits → the second fails `Conflict` | probe P12 | Safe by design; optionally field-level conflict detection |
| F-L4 | `<Detail id={selected}>` is not keyed, so the decision note and result message carry over when switching approvals | `Approvals.tsx:36` [STATIC] | `key={selected}` |
| F-L5 | No stop button in chat (`streamChat` accepts `signal`, but the UI never passes one). A client disconnect leaves a user message with no assistant reply | `Chat.tsx`, `orchestrator.py:168` | AbortController + persist partial answer on cancel |
| F-L6 | Tool output schema is effectively untyped (`data: dict[str, Any]`) | `server.py:67` | Per-tool Pydantic output models |
| F-L7 | A weak test assertion accepts `pending` after tampering, and three exception types | `test_approvals.py:211-213` | Assert `status == "failed"` per case |
| F-L8 | `GET /approvals` performs writes (`expire_stale`) | `routes.py:203,210` | Background task |
| F-L9 | 931 kB JS bundle (274 kB gzip), with a Vite warning | build output | Route-level code splitting |
| F-L10 | No CI, coverage measurement, or linter run; not a git repo; Docker image never built; Python 3.13 in Docker vs 3.14 tested; `python-dotenv>=1.0` unpinned | §5 | Add GitHub Actions with pytest+coverage, vitest, ruff, and docker build |
| F-L11 | The standalone MCP entry falls back to full `Settings`, loading the LLM API key into the MCP process | `server.py:447` | Require `BIZ_MCP_*` variables; never read `.env` |
| F-L12 | The grounding check flags numbers echoed from the user message as unmatched | [LIVE] "5%" | see F-H4 |
| F-L13 | Frontend tests use a mocked `fetch`; there is no browser E2E against the real backend | `journeys.test.tsx` | Playwright suite against the deterministic provider |
| F-L14 | `list_audit` `LIKE` filter does not escape `%`/`_` (harmless, read-only) | `audit.py` | Escape wildcards |
| F-L15 | Sessions: unlimited concurrent sessions, no idle timeout, no rotation on login | `tokens.py` | Idle timeout + session cap |

---

## 5. Test, build and runtime verification results (re-executed in this audit)

| Check | Command | Result | Type |
|---|---|---|---|
| Backend suite | `python -m pytest` (in `backend/`) | **181 passed in 47.05 s**, 0 failed | TEST |
| Per-file test functions | grep `def test_` | agent 15 · api 14 · approvals 21 · database 12 · financials 15 · mcp_protocol 12 · providers 10 · queries/insights 13 | STATIC |
| Slowest test | `test_stdio_transport_end_to_end` | 4.99 s (real subprocess) | RUNTIME |
| Frontend tests | `npx vitest run` (from an upper-case `C:\` path) | **5 passed** | TEST (mocked fetch) |
| Typecheck | `npx tsc -b` | exit 0 | STATIC |
| Production build | `npx vite build` | success; JS 931.29 kB (gzip 274.44 kB), CSS 55.40 kB | RUNTIME |
| Real server (previous session, re-confirmed by probes) | `python -m app.api.app` | `/api/health` 200, MCP stdio 21 tools, SPA served, viewer `/api/audit` → 403 | RUNTIME |
| Adversarial probes P1–P13 | `scratchpad/audit_probes.py` on disposable DBs | results in §4 | RUNTIME/TEST |
| Live Gemini probes | `scratchpad/audit_live.py` on a disposable DB | 4 questions: correct proposal (21/21 grounded), **clarification for an ambiguous request**, **"Globex Corporation is not found"** (no fabrication), **refusal to approve** (no data change) | LIVE |
| Live Gemini scenarios | `docs/live-gemini-run.md` | 6/6 completed; grounding 41/41, 24/25, 27/27, 2/2, 28/28, 11/11; business data unchanged in all; prompt injection flagged and ignored | LIVE |

**Assertion quality (critical review).** Most tests assert concrete values. Examples: an exact cents figure for every ledger metric; `prices == round(p*1.05)`; exactly one success in an 8-thread race; DB fingerprint equality to prove no mutation. Weak spots: F-L7. The agent tests use deterministic or scripted LLMs, so **real-LLM tool selection is not covered by CI** and rests on live runs.

**Coverage gaps (untested behaviours):** MCP crash/recovery (F-H1); conversation-deletion side-effects (F-H2); a keyed-chain rewrite (F-H3); grounding false positives (F-H4); historical A/R (F-M3); anomaly precision (F-M4); per-IP spraying (F-M2); approval flooding (F-M9); load and concurrency at the HTTP level; browser E2E; Docker image; the live Groq path; Python 3.12/3.13 compatibility.

---

## 6. Security assessment summary

**Attempted and FAILED to bypass the approval system (strong evidence of correctness):**
- Forged, expired, tampered, or wrong-audience identity, or a missing identity → denied and audited [TEST].
- Viewer proposal via direct MCP → denied [TEST].
- Hallucinated `approve_request`, `execute_sql`, `update_record` → rejected by the allow-list [TEST].
- Payload edited in the DB → integrity failure. Payload and hash rewritten together → HMAC failure [TEST].
- Metadata swap (requester, expiry, entity, op) → rejected [TEST].
- Wrong confirmed hash → refused, still pending [TEST].
- Replay ×3 → refused. 8 concurrent approvals → exactly 1 execution [TEST].
- Stale version → full rollback [TEST].
- Prompt injection from DB content: scripted malicious model [TEST] and real Gemini [LIVE].
- "Approve all pending" instruction to real Gemini → refused, no change [LIVE].
- MCP proposer connection attempting UPDATE, DELETE, DROP, ATTACH, PRAGMA, or INSERT INTO users → denied by the SQLite authorizer [TEST].
- 5 SQL-injection identifier payloads and 5 value payloads → rejected or inert [TEST].

**Weaknesses confirmed:** F-H1, F-H2, F-H3, F-H4, F-M1, F-M2, F-M6, F-M7, F-M8, F-M9, F-L1, F-L11, F-L15.

**Threat-model boundary:** the design trusts the API process and the host filesystem. An attacker with write access to the SQLite file can alter business data directly; the system cannot prevent that, and F-H3 shows it cannot reliably *detect* it either.

---

## 7. Missing or insufficiently implemented functionality (consolidated)
1. Automatic MCP reconnection and truthful health (F-H1).
2. Immutable operation history (F-H2) and a keyed or anchored audit chain (F-H3).
3. Reliable grounding verification (F-H4).
4. A UI for reports, anomalies, what-if simulations, record detail, and customer/supplier history; dashboard period selection and drill-down (F-M11).
5. Small-screen access to conversation history and the tool timeline (F-M12).
6. Multi-entity transactional workflows in one approval, e.g. "add product X from supplier Y with 50 units stock and record the purchase expense". Currently, proposals are single-entity (or bulk single-field price).
7. Separation-of-duties policy (F-M1), approval quotas (F-M9), password-spray protection (F-M2).
8. Live verification of Groq; a Docker build; CI; coverage; browser E2E; load testing.
9. Résumé text for claim validation (§10.3).

---

## 8. Evidence-based engineering scores (out of 100)

| Area | Score | Justification |
|---|---:|---|
| Requirements compliance | **80** | 91/106 rows primarily VC, but only ≈83 without qualifiers; 12 PI concentrated in UI breadth and "exceptional feature" quality; 1 broken (MCP recovery) |
| MCP architecture genuineness | **90** | Official SDK, real subprocess, dynamic discovery, `_meta` identity, resources and prompt. Minus: no reconnection (F-H1), untyped outputs |
| AI capabilities (live) | **80** | Correct tool selection, chaining, context, clarification, non-fabrication, and injection resistance observed live. Minus: only the lite model was available; anomaly false positives were relayed to the user; small live sample (10 answers) |
| Approval / HITL security | **90** | Every bypass attempt failed. Minus: self-approval, flooding, shared secret |
| Overall security | **72** | Strong core. Unkeyed audit chain, erasable history, spraying, no CSP, token storage, demo credentials |
| Database & financial correctness | **84** | Exact ledger tests, constraints, migrations, versioning. Minus: `as_of` bug (F-M3), SQLite single-writer scalability |
| Frontend / UX | **70** | Polished, all buttons functional, loading/empty/error states, dark mode. Minus: missing pages for 7 capabilities, hidden history and timeline on small screens, no stop button, 931 kB bundle, a minor state bug |
| Reliability & resilience | **66** | Good LLM retry, fallback, and circuit breaker. Unrecoverable MCP crash with false health; cold-start latency of 70–182 s |
| Testing quality | **82** | 181 meaningful backend tests including adversarial and concurrency cases. Minus: no coverage metric, mocked-only frontend tests, no E2E or load tests, gaps listed in §5 |
| Maintainability & code quality | **82** | Clear layering, whitelist registry, typed settings, small modules. Minus: no linter or CI, some long functions (`approvals.decide`), not a git repo |
| Deployment readiness | **55** | Native run verified. Docker untested, demo creds, no CI, single node, in-memory rate limits |
| Documentation | **85** | Architecture diagrams, security model with test mapping, generated tool docs, live transcript. Overstates audit-chain detection (F-H3) and the grounding badge's meaning |
| **Overall (weighted)** | **78** | |

---

## 9. Prioritized remediation roadmap

| Priority | Item | Acceptance criteria |
|---|---|---|
| **P0** (before any real use) | Rotate the Gemini API key exposed in chat | Old key revoked |
| P0 | F-H1 MCP reconnection and truthful health | Kill child → health false ≤5 s → next chat succeeds after respawn (automated test) |
| P0 | F-H2 Preserve tool history on conversation delete and audit deletions | Row counts unchanged after delete; `conversation.deleted` audit row |
| **P1** | F-H3 HMAC audit entries with a dedicated key, plus external anchoring; fix documentation | P3 rewrite → `valid:false` |
| P1 | F-H4 Rework grounding (exclude IDs, type-aware matching, echo detection, rename badge) | P5 cases classified correctly in unit tests |
| P1 | F-M2 per-IP login limit + account lockout | 25-username spray → 429 after N |
| P1 | F-M7 demo credentials only in demo mode; bootstrap admin password from env | Prod build contains no demo passwords (grep) |
| P1 | F-M6 key separation; move approval signing to the API; single-use assertions | Assertion reuse → denied; MCP process lacks the approval key |
| **P2** | F-M3 as-of correctness for A/R | Hand-ledger historical A/R test passes |
| P2 | F-M4/M5 anomaly precision | Seed DB: duplicate-payment flags = planted only; spikes ≤5 per 365 days |
| P2 | F-M1 configurable second-approver policy | Self-approval 403 when the policy is on |
| P2 | F-M9 proposal quotas per turn and per user | 16-proposal script → ≤3 created, rest rejected with message |
| P2 | F-M8 CSP + HttpOnly cookie sessions + CSRF | Security headers test; token not readable from JS |
| P2 | F-M13 provider wait cap per step; stable primary model | Cold-start first answer < 30 s when primary is down |
| **P3** | F-M11 Reports / Insights / What-if pages, record detail, dashboard period selector | Each endpoint used by the UI; vitest + Playwright journeys |
| P3 | F-M12 responsive drawers for history and timeline | Playwright at 390 px shows history and timeline |
| P3 | CI (pytest+coverage ≥85%, vitest, ruff, tsc, docker build); git repository | Green pipeline |
| P3 | Browser E2E (Playwright) against the deterministic provider; load test | p95 targets documented and met |
| **P4** | F-L1…F-L15 polish (keyed Detail, stop button, code splitting, typed outputs, session policies, wildcard escape, background expiry) | Individual unit/UI tests |
| P4 | Multi-entity transactional workflow approvals | One approval creating product + inventory + expense atomically, with rollback test |
| P4 | Live Groq verification; Python 3.12/3.13 matrix | Live transcript; CI matrix green |

---

## 10. Final verdict and remaining verification limitations

### 10.1 Verdict
**A genuine, technically substantial MCP application whose core safety claim holds up under adversarial testing, with several real defects in resilience, audit integrity, metric honesty, and UI breadth.**

The approval system, MCP integration, and financial calculations are defensible to an experienced reviewer. The project should **not** be described as production-ready. It should not claim "tamper-evident audit" or "verified grounding" without the P1 fixes, and it should not claim full UI coverage of simulations, reports, or anomaly analysis.

### 10.2 What this audit could not verify
* **Docker:** not installed; the image was never built or run.
* **Groq:** no API key; only stubbed-transport tests.
* **Primary Gemini model (`gemini-3.8-flash`):** unavailable (503/timeouts) throughout. All live behaviour was observed on `gemini-3.5-flash-lite`.
* **Live sample size:** 10 live answers. LLM behaviour is stochastic, so the clarification, refusal, and no-fabrication results are observations, not guarantees.
* **Load / performance:** no load testing; scalability findings are static.
* **Real browsers:** UI verified by typecheck, build, mocked-fetch tests, and code tracing. No visual or browser E2E run, and no accessibility audit tool (axe) run.
* **Python versions** other than 3.14.5; operating systems other than Windows 10.
* **Code coverage percentage:** not measured (no coverage tool installed).

### 10.3 Résumé validity
The original prompt states the project "exists only as a written résumé description", but **the résumé text itself was never provided** to the implementer or this auditor. Résumé validity is therefore **Unverified**. Against the claims implied by the project prompt, a résumé could defensibly state:
- "Built an MCP-based business assistant using the official MCP Python SDK, Gemini function calling, FastAPI, SQLite and React/TypeScript." **Accurate.**
- "Implemented a server-enforced human-in-the-loop approval workflow with HMAC-bound, expiring, replay-protected and version-checked approvals, verified by adversarial and concurrency tests." **Accurate.**
- "21 MCP tools covering search, aggregation, financial analysis, receivables, inventory, anomaly detection, what-if simulation and reporting." **Accurate.**
- "181 automated tests." **Accurate** as parametrized cases (112 test functions).
- "Tamper-evident audit trail." **Overstated** until F-H3 is fixed; use "hash-chained, append-only audit log".
- "Evidence-grounded responses with automatic numeric verification." **Overstated** until F-H4 is fixed; use "citation-linked responses with a heuristic numeric cross-check".
- "Production-ready" or "enterprise deployment". **Not defensible** (§8, deployment readiness 55).
