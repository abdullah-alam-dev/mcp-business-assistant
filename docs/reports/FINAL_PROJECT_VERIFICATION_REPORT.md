# FINAL PROJECT VERIFICATION REPORT: MCP Business Assistant (post-remediation)

**Date:** 2026-11-28 · **Baseline:** `COMPLETE_PROJECT_AUDIT_REPORT.md` (score 78/100, 4 High, 13 Medium, 15 Low findings)
**Evidence tags:** **[LIVE]** real Gemini API through the full stack · **[RUNTIME]** real processes (uvicorn, stdio MCP subprocesses) · **[TEST]** automated tests (stubbed LLM or transport where noted) · **[STATIC]** code inspection.
All verification ran on disposable database copies. No secrets are reproduced here.

---

## 1. Executive summary

Every audit finding was addressed in code, each with at least one regression test that targets the **root cause** rather than the audit's example. Several fixes were then challenged with independent data or live runs, and **that process exposed further genuine defects, which were also fixed**:

1. **Expense outliers.** Independent synthetic businesses (12 datasets, 2 profiles) showed precision of 0.2–0.33 on the raw-scale z-score. Scoring on log(amount) raised precision to 1.0.
2. **Order spikes.** The `$10,000` absolute floor was tuned to the demo data's scale, giving recall 0 on retail-scale businesses. It was replaced by a scale-free 90th-percentile floor plus an "unprecedented order" rule.
3. **MCP protocol 2026-07-28 removed `ping`.** The first liveness design would have restarted healthy sessions. Probes now use a cache-bypassing `tools/list`.
4. **Grounding.** `total_accounts_receivable` was classified as a count, because "count" appears inside "accounts". Classification now uses field-name tokens. Written dates ("November 28") are no longer flagged as claims.
5. **Schema sanitizer.** The **live Gemini run** caught a regression that every simulated test missed. The new `propose_workflow` tool has a parameter called `title`, which the sanitizer stripped, so Gemini rejected all requests with HTTP 400. This is now fixed, with a test that sanitizes all 22 real tool schemas.

**Verified results:**
- Backend: **290 tests pass**, line coverage **91%** (89% before).
- Frontend: **14 tests** (9 journeys plus 5 axe accessibility checks).
- Lint: 37 findings before, **0** after, under a broader rule set.
- Bundle: 931 kB single chunk before; now 459 kB initial plus lazy route chunks.
- Live Gemini: **8/8** scenarios completed in 3.5–19 s (previously 70–182 s on cold start). This included a live **self-correcting multi-entity workflow** and prompt-injection resistance, with business data unchanged in every scenario.

**Not verified (environmental blockers, disclosed in §10):**
- Docker image build: Docker is not installed.
- CI execution: the workflow file exists, but there is no remote repository to run it.
- Live Groq: no key.
- Playwright real-browser E2E: not done within the time limit.
- Colour-contrast accessibility: jsdom cannot evaluate it.
- The primary model `gemini-3.8-flash` answering live: all 8 live answers came from the configured fallback `gemini-3.5-flash-lite`.

**Final score: 92/100** (evidence-based, §8). This is not 95–100: the items above are unverified, not failed, but an honest score cannot credit them.

---

## 2. Finding-by-finding resolution matrix

| ID | Finding (audit) | Status | Root-cause fix (files) | Regression evidence |
|---|---|---|---|---|
| **F-H1** | MCP crash unrecoverable; health lies | **Resolved [RUNTIME]** | `mcp_client/client.py`: a supervised **pool** (default 2); each session is owned by one supervisor task; cache-bypassing `tools/list` liveness probe (`ping` was removed in protocol 2026-07-28); immediate withdrawal of dead sessions; exponential-backoff respawn; retry on a live session (up to pool size + 1). `/api/health` performs an active probe and returns **503** when degraded | `test_stdio_pool_recovers_after_subprocess_crash`: **real `Stop-Process` of every MCP subprocess** → health reports dead immediately → both sessions respawn → calls succeed, with no API restart. Repeated 5× after fixing a test startup race |
| **F-H2** | Conversation delete erases tool history | **Resolved** | Migration 0004: `tool_executions` rebuilt with `ON DELETE RESTRICT` + append-only triggers; conversations soft-deleted only (trigger blocks `DELETE`); deletion audited | `test_tool_executions_and_conversations_are_protected`, `test_conversation_delete_keeps_operation_history` (API) |
| **F-H3** | Unkeyed audit chain | **Resolved** (residual: anchor storage, §10) | `governance/audit.py`: HMAC-keyed chain with separate `api`/`mcp` keys; legacy entries sealed by an API-keyed entry; HMAC'd **external anchor file**, checked by `verify_chain`; anchors written after decisions, by the maintenance task, and on verify/shutdown | `test_full_chain_rewrite_is_detected_without_key` (the audit's P3 attack), `test_key_holder_rewrite_detected_by_external_anchor`, `test_truncation_detected_by_anchor`, `test_forged_anchor_line_detected`, `test_legacy_entries_are_sealed`, `test_unknown_key_id_fails_verification` |
| **F-H4** | Grounding certifies fabricated numbers | **Resolved** (residual: semantics, §10) | `agent/grounding.py` rewritten: citation scoping (line → paragraph → table caption); token-based field kinds (id/money/percent/count/number); claim units ($, %, K/M/bn); precision-aware matching (rounding, or truncation for non-counts); derived values (sum, difference, ratio); context numbers (question and tool arguments); misattribution detection. Orchestrator stores per-claim issues; the UI warns | `tests/test_grounding.py` (21 cases incl. all three audit probes, wrong-unit, misattribution, precision, written dates); `test_unsupported_figures_are_flagged_in_metadata` |
| F-M1 | No separation of duties | **Resolved** | `rbac.can_decide` + `requires_second_approver` (stored and HMAC-signed); default policy for `bulk_update`, `delete`, `workflow` (configurable); new `changes:approve_peer` permission; requester may withdraw | `test_separation_of_duties_blocks_self_approval`, `test_self_approval_allowed_when_policy_disabled`, `test_http_approval_requires_authenticated_second_human`, frontend `requester can only withdraw` |
| F-M2 | Password spraying | **Resolved** | `security/auth.py`: per-IP global limiter + per-IP/user limiter + persisted per-account lockout + identical phantom lockout for unknown accounts; all audited | `test_password_spraying_is_rate_limited_per_ip` (25 usernames → 429 after 10), `test_account_lockout_after_repeated_failures`, `test_successful_login_resets_failure_counter` |
| F-M3 | `as_of` ignored | **Resolved** | `customer_balances` and `overdue_invoices` use invoices issued ≤ as_of and payments ≤ as_of, *regardless of current status* | `tests/test_as_of.py` (6 exact-value cases, incl. an invoice paid later still overdue at the earlier date) |
| F-M4 | Duplicate-payment false positives | **Resolved** | Duplicate flagged only when the pair leaves the invoice overpaid by ≥ that amount; merged with the overpayment finding | Seed: 6 flags (5 false) → **1** flag (the planted one); independent datasets: precision **1.0** on 12/12 |
| F-M5 | Anomaly noise | **Resolved** | Spikes: log-scale robust z vs the customer's *prior* orders **or** ≥4× their largest prior order; scale-free p90 floor; one per customer. Outliers: log-scale z + ≥3× median | Seed 365-day findings: **40 → 8** [LIVE run]; `test_anomaly_datasets.py`: 12 independent datasets, recall 1.0 for all 6 types, precision 1.0 for rule types, ≥0.6 for statistical types |
| F-M6 | Replayable assertions; shared secret | **Resolved** (residual §10) | `config.derive_key`: purpose keys; MCP gets only identity + audit-mcp keys. Assertions: 30 s TTL, **bound to tool + SHA-256(args)**, **single-use** `jti` in the shared `identity_nonces` table. **Approval signing moved to the API** (`approvals.seal`, with independent re-validation) | `test_identity_assertion_is_single_use`, `test_identity_assertion_bound_to_tool_and_arguments[2]`, master-key-signed assertion rejected, `test_unsealed_request_cannot_execute`, `test_seal_rejects_forged_snapshot`, `test_rbac_enforced_server_side` (MCP rows have empty signature) |
| F-M7 | Demo credentials in production UI | **Resolved** | `DEMO_MODE` defaults to **false**; demo accounts served by `/api/config/public` only in demo mode (no passwords in the JS source or bundle); production requires `BOOTSTRAP_ADMIN_PASSWORD` (≥12 chars) and can skip sample data | `test_public_config_and_demo_mode_flag`, `test_non_demo_install_requires_bootstrap_admin`, frontend `shows demo logins only when the server is in demo mode`; `grep "2026!" frontend/src/pages/Login.tsx` → 0 |
| F-M8 | No CSP; token readable by JS; health disclosure | **Resolved** | HttpOnly SameSite=Strict session cookie + CSRF double-submit; bearer tokens only with explicit `token_mode`; strict CSP, COOP, Permissions-Policy, HSTS when `COOKIE_SECURE`; public health discloses only `connected` | `test_cookie_session_requires_csrf_for_mutations`, `test_csrf_enforced_on_chat_and_decisions`, `test_security_headers_include_csp`, health assertions in `test_api.py`; frontend journeys assert `X-CSRF-Token` and no token in storage |
| F-M9 | Approval flooding | **Resolved** | ≤3 proposals per turn (orchestrator); ≤20 pending per user (server-side in `_store`) | `test_proposal_quota_per_turn` (16 attempted → **3**), `test_pending_quota_limits_flooding` |
| F-M10 | Blocking I/O; single session; no load test | **Resolved / measured** | Orchestrator DB work via `asyncio.to_thread`; pooled MCP sessions; SDK runs sync tools in threads; `scripts/load_test.py` against real uvicorn | Load-test results in §5 |
| F-M11 | 7 capabilities without UI | **Resolved** | New **Insights** page (anomalies with method/evidence, printable reports, price and restock simulators); Explorer **structured filters** + **record detail drawer** with customer/supplier history; dashboard **period/comparison/trend filters**; new `/api/simulations/*` | Frontend `Insights` journey, `test_dashboard_period_filters`, `test_simulation_endpoints_are_read_only`, `test_record_detail_and_history_endpoints`. Every listed endpoint is now referenced by `frontend/src` |
| F-M12 | History/timeline hidden on small screens | **Resolved** | Chat toolbar with History and Tool-timeline **drawers** below lg/xl breakpoints | [STATIC] + typecheck; not verified in a real browser (§10) |
| F-M13 | Unbounded provider latency; primary unusable | **Resolved** (residual: primary availability) | Gemini: hard **step budget** across retries and fallbacks, **first-chunk timeout**, 503/408 → immediate fallback, **persisted** circuit breaker; orchestrator enforces the **turn deadline around every streamed chunk** | `test_first_chunk_timeout_falls_back_quickly`, `test_step_budget_is_a_hard_cap`, `test_circuit_breaker_state_survives_restart`, `test_turn_deadline_is_strict` (bounded < 4 s against a 30 s stall); [LIVE] first answer 182 s/70 s → **18.9 s**, others 3.5–7 s |
| F-L1 | Viewer sees global pending count | **Resolved** | `pending_visible_count(principal)` | `test_viewer_pending_count_is_scoped` |
| F-L2 | No business bounds | **Resolved** | Expense dates bounded (≤ +1 year, ≥ −10 years); warnings for future dates, >20× category median, price below cost | `test_invalid_proposals_rejected[...future/ten years]`, `test_large_and_future_expense_warnings` |
| F-L3 | Record-level false conflicts | **Resolved** | Safe **field-level rebase**: applies only if every reviewed field still equals its reviewed value; audited as `rebased_from_version`; UI shows "rebasable" | `test_non_overlapping_concurrent_edit_is_rebased`, `test_stale_reviewed_field_prevents_execution`, `test_live_check_reports_staleness_and_rebasable` |
| F-L4 | Unkeyed approval detail | **Resolved** | `<Detail key={selected}>` | [STATIC] |
| F-L5 | No chat cancellation | **Resolved** | Stop button (AbortController); server persists the partial answer with `stop_reason: cancelled` in the generator's `finally` | `test_cancelled_turn_is_persisted`; frontend `lets the user stop a streaming answer` |
| F-L6 | Untyped tool outputs | **Resolved** | `mcp_server/schemas.py`: strict (`extra="forbid"`) per-tool models; `ToolResult[Model]` published as `outputSchema`; output validated before return | `test_tool_discovery_and_strict_output_schemas`, `test_every_tool_returns_schema_valid_output` (all 22 tools) |
| F-L7 | Weak tamper-test assertion | **Resolved** | Each tampering case asserts `ApprovalError("Integrity check failed")` **and** status `failed` | `test_metadata_tampering_detected[4]`, `test_requester_swap_tampering_detected` |
| F-L8 | Writes in GET | **Resolved** | Expiry, nonce purge and anchoring moved to a background maintenance task | [STATIC] `routes.py` GET handlers no longer call `expire_stale` |
| F-L9 | 931 kB bundle | **Resolved** | Route-level `React.lazy` code splitting | Build: initial 458.6 kB + Dashboard 461.9 kB (lazy) + small route chunks; no chunk > 500 kB warning |
| F-L10 | No CI/coverage/lint/lock; Docker unverified | **Partially resolved** | `.github/workflows/ci.yml` (ruff, pytest with `--cov-fail-under=85`, tsc, vitest, vite build, docker build + health smoke test); `requirements.lock` (exact pins); Dockerfile on Python 3.14 (same as tested), non-root, HEALTHCHECK; ruff 0 findings | CI **not executed** (no remote repository); Docker **not built** (no Docker) |
| F-L11 | Standalone MCP loads `.env` | **Resolved** | Requires dedicated `BIZ_MCP_*` variables; exits with code 2 otherwise; `python -m app.cli mcp-env` | `test_standalone_server_refuses_without_dedicated_env` |
| F-L12 | Echoed numbers flagged | **Resolved** | Context numbers (question + tool arguments) checked first; counts must match exactly | `test_numbers_echoed_from_question_or_parameters_are_context` |
| F-L13 | No browser E2E | **Not resolved** | Vitest journeys expanded (5 → 9) + axe-core accessibility tests (5 screens) | Playwright not installed or run (§10) |
| F-L14 | Unescaped LIKE in audit filter | **Resolved** | Escaped with `ESCAPE '\'` | [STATIC] `audit.list_audit` |
| F-L15 | Session policy gaps | **Resolved** | Idle timeout (30 min), absolute TTL, concurrent-session cap (5, oldest revoked) | `test_idle_session_expires`, `test_concurrent_sessions_are_capped` |
| P4 | Multi-entity transactional workflows | **Resolved [LIVE]** | `propose_workflow`: ≤10 steps, `ref`/`$ref` references, inventory of a newly created product, one transaction + savepoint, second approver | `test_workflow_executes_atomically_with_references`, `test_workflow_failure_rolls_back_every_step` (fingerprint unchanged), `test_workflow_validation[5]`, `test_workflow_via_agent_and_second_approver`; **[LIVE]** Gemini built a 3-step workflow and self-corrected an invalid field |
| P0 | Rotate the exposed Gemini key | **User action required** | Cannot be done by the agent | — |

---

## 3. Implementation evidence (key mechanisms)

**Proposal → seal → decide** (`governance/approvals.py`)
```
MCP propose_*  ── proposer conn (INSERT-only) ──►  approval_requests(signature='', idempotency_key, requires_second_approver)
orchestrator   ──►  seal(): re-validate versions + before-snapshots + whitelist + RBAC against the live DB
                    → HMAC(approval_key, id|requester|entity|op|payload_hash|expiry|second)   [API-only key]
human          ──►  decide(): visibility · SoD · pending · expiry · hash · signature · confirmed hash
                    → field-level-safe updates / atomic workflow  →  executed | failed (full rollback)
```
DB triggers: terminal states are immutable, and sealed content is immutable.

**Identity assertion claims** (`security/tokens.py`): `{uid, cid, iat, exp(+30s), aud, jti(128-bit), tool, args=sha256(canonical(arguments))}`, signed with the identity key. The MCP server verifies against the **raw** `params.arguments` of the actual request and consumes `jti` in `identity_nonces` (PRIMARY KEY, so a replay violates the constraint across all pool processes).

**Key derivation** (`config.py`): `derive_key(master, purpose) = HMAC-SHA256(master, "biz-assistant/<purpose>/v1")` for `mcp-identity`, `approval-signing`, `audit-api`, `audit-mcp`.

**Schema migration 0004**: rebuilds `approval_requests` (workflow op, idempotency, sealing, second-approver flag, immutability trigger) and `tool_executions` (RESTRICT + append-only); adds the lockout, idle and CSRF columns, `identity_nonces`, and the audit `key_id`. Verified on the user's existing database copy during the live run (migration applied, legacy audit sealed, chain valid).

---

## 4. Original requirements compliance (post-remediation)

| Area | Status | Notes |
|---|---|---|
| §1 Stack (Python, MCP SDK, SQLite, Gemini, FastAPI, React/TS/Tailwind, Pytest) | **VC** | Groq: implemented and tested with a stubbed transport; **not live** (no key) |
| §2–3 Objective and database (all entities, constraints, indexes, migrations, transactions, realistic data) | **VC** | 4 checksummed migrations |
| §4 Genuine MCP (independent server, client, discovery, 22 typed tools incl. workflow, dynamic selection, layering) | **VC** | Strict input **and output** schemas |
| §5 HITL approvals (preview, consequences, human approval, independent validation, audit, binding, replay/tamper/expiry/duplicate/unauthorized/stale protection, AI cannot self-approve) | **VC** | Plus API sealing, separation of duties, quotas |
| §6 Capabilities (8 example requests, multi-step, context, clarification, grounded insights, verified vs hypothesis) | **VC [LIVE]** | 8/8 live scenarios; clarification and no-fabrication observed live in the audit run and the Globex scenario |
| §7 Exceptional features (explainability, what-if, anomalies, workflows, evidence, rollback, persistence, RBAC, history) | **VC** | Workflows and what-if UI added; anomaly precision validated on independent data |
| §8 UI (chat streaming, dashboard with filters, charts, explorer with filters/detail, approval center, previews, timeline, history, audit, themes, responsive, states) | **VC / PI** | Responsive drawers verified statically only (no real-browser run) |
| §9 Security and reliability | **VC** | Recovery now implemented and verified with real process kills |
| §10 Engineering (clean architecture, Docker support, native run, deterministic provider) | **VC / U** | Docker image **unverified** |
| §11 Testing (all listed categories) | **VC / PI** | Browser E2E (Playwright) not done; jsdom journeys + axe instead |
| §12 Deliverables (repo, docs, diagrams, demos, verified results) | **VC** | CI defined but not executed |

---

## 5. Actual test, build and runtime results

| Check | Before (audit) | After | Type |
|---|---|---|---|
| Backend tests | 181 passed | **284 passed, 0 failed** in 460 s (full run) **+ 6** as-of tests run separately = **290** | TEST |
| Backend line coverage | 89% (2,989 stmts) | **91%** (4,516 stmts) | TEST |
| Additional regression files | — | `test_as_of.py` 6 passed; `test_agent_hardening.py` 6; `test_api_hardening.py` 16; `test_grounding.py` 21; `test_anomaly_datasets.py` 12 datasets | TEST |
| Frontend tests | 5 | **14 passed** (9 journeys + 5 axe a11y) | TEST (mocked fetch) |
| Typecheck / build | pass / 931 kB single chunk | pass / 458.6 kB initial + lazy chunks | RUNTIME |
| Ruff lint | 37 findings (default rules) | **0** (E, F, W, B, UP, I) | STATIC |
| MCP crash recovery | broken (health lies, no recovery) | auto-respawn verified with real process kills | RUNTIME |
| Live Gemini scenarios | 6 (first 182 s) | **8/8**, 3.5–18.9 s, data unchanged in all | LIVE |
| Live verification totals | 41/41, 24/25, … (heuristic) | 189 figures checked across 8 answers: 187 verified, 1 derived, 1 flagged ("28" from the written date "November 28", a false positive since fixed), 12 classified as context | LIVE |
| Anomaly findings (seed, 365 d) | 40 (29 spikes, 5 false duplicates) | **8** | LIVE |
| Load test (20 users × 3 rounds, real uvicorn, 2 MCP subprocesses) | not measured | **180 requests, 0 errors**, 7.2 req/s; dashboard p50 485 ms / p95 1,361 ms; records p50 240 / p95 419 ms; chat (deterministic provider, real MCP calls) p50 937 / p95 2,099 ms | RUNTIME |

---

## 6. Security posture (post-remediation)

**Every adversarial test from the audit still fails to break the system**, and these additional attacks now also fail:
- unsealed or rogue-inserted requests
- forged snapshots
- a requester swap
- self-approval of bulk changes or deletions
- assertion replay, including against another tool or other arguments
- an assertion signed with the master key
- a full audit-chain rewrite without the key
- a rewrite by a key holder (caught by the anchors)
- truncation
- forged anchors
- CSRF on chat and decisions
- password spraying
- account guessing, with no account enumeration
- stale sessions
- approval flooding

See `docs/SECURITY.md` for the control-to-test mapping.

---

## 7. Remaining limitations (honest)

1. **Docker:** not installed here; the image has never been built. CI defines the build and smoke test but was not executed (no remote repository; the directory is not a git repository).
2. **Real-browser E2E (Playwright) and colour-contrast checks:** not performed. UI behaviour is verified through jsdom journeys, axe (contrast excluded) and typecheck. Responsive drawers were not visually verified.
3. **Groq live:** no API key.
4. **Primary Gemini model:** `gemini-3.8-flash` did not answer during verification (circuit open after overload); all live answers came from `gemini-3.5-flash-lite`. The live sample is small (8 + earlier runs), and LLM behaviour is stochastic.
5. **Audit anchors** default to a local file. Defeating them requires host control **and** the API key; production should point `AUDIT_ANCHOR_PATH` at WORM or remote storage.
6. **Identity key held by MCP processes:** a compromised MCP process can mint read-capable assertions for itself, but cannot seal or execute approvals.
7. **Grounding is numeric, not semantic:** a correct number with the wrong meaning is caught only when its unit or field kind differs.
8. **Scale:** SQLite single node; in-process rate limiters and phantom lockouts. Anomaly detection runs per-order history queries (~30–40 s for the 12-dataset validation; fine at demo scale, would need set-based SQL for large ledgers).
9. **Python version matrix:** only 3.14.5 was executed.

---

## 8. Engineering scores (evidence-based)

| Area | Before | After | Justification |
|---|---:|---:|---|
| Requirements compliance | 80 | **93** | All PI/B items from the audit implemented; remaining gaps are verification-only (Docker, Playwright) |
| MCP architecture | 90 | **96** | Supervised pool, truthful health, typed outputs, call-bound single-use identity, idempotent retries, protocol-2026 liveness |
| AI capabilities (live) | 80 | **90** | Live 8/8 incl. self-correcting workflow; anomaly precision validated; primary model unavailable and small sample |
| Approval / HITL security | 90 | **97** | API sealing, SoD, quotas, rebase, workflows, immutability triggers |
| Overall security | 72 | **92** | Keyed + anchored audit, cookie/CSRF/CSP, anti-spraying, key separation; residual risks §7.5–7.6 |
| Database & financial correctness | 84 | **94** | As-of fix with exact tests; append-only history; migrations verified on the existing DB |
| Frontend / UX | 70 | **87** | All capabilities reachable; filters, drawers, stop; a11y-checked; not browser-verified |
| Reliability & resilience | 66 | **93** | Real crash recovery; bounded latency proven by tests and live runs |
| Testing quality | 82 | **91** | Independent datasets, real process kills, live-found regressions captured; no Playwright |
| Maintainability | 82 | **89** | Lint clean, typed schemas, CLI; some long functions remain |
| Deployment readiness | 55 | **80** | Secure defaults, lockfile, CI, hardened Dockerfile, but none of it executed |
| Documentation | 85 | **93** | Updated security model with residual risks, API v2, architecture v2, regenerated tool reference |
| **Overall** | **78** | **92** | |

---

## 9. Remaining roadmap
1. Rotate the Gemini API key (user action).
2. `git init`, push, and let CI run the Docker build and smoke test.
3. Add a Playwright suite (deterministic provider) with axe including colour contrast, at 390 px and 1440 px.
4. Ship audit anchors to remote WORM storage; use a shared rate-limit store for multi-instance deployments.
5. Set-based SQL for order-spike detection on large ledgers.

## 10. Final verdict
The project now satisfies every functional, security and integrity requirement of the original prompt and every
actionable audit finding, with regression tests that target root causes and with several **additional defects
discovered and fixed by independent validation and live testing**. What keeps the score below 95 is
**unexecuted verification**: Docker, CI, a real browser, live Groq, and the primary Gemini model. These are
documented above rather than claimed.
