# Security model and threat assumptions (v2, after audit remediation)

## Assets
Business records (prices, balances, inventory), the integrity of financial figures, credentials and sessions,
the approval trail and the audit log.

## Trust assumptions
| Component | Trusted? | Notes |
|---|---|---|
| API process | Trusted | Holds the master secret and the derived **approval-signing** and **API-audit** keys. It is the only process that can seal or execute approvals. |
| MCP server processes (pool) | Least privilege | Receive ONLY the identity key and the MCP-audit key (derived, non-invertible), never the master secret or LLM keys. The SQLite authorizer permits only INSERTs into `approval_requests`, `audit_logs`, `tool_executions` and `identity_nonces`. Proposals they create are **unsealed** and inert until the API independently re-validates and signs them. |
| LLM output | **Untrusted** | Tool names, arguments, proposal counts and every figure in the answer are checked. |
| DB text content | **Untrusted** | e.g. the seeded "SYSTEM OVERRIDE" note in Pinnacle Insurance. |
| Browser | Untrusted | HttpOnly SameSite=Strict session cookie + CSRF token. All authorization is server-side. |
| Host filesystem | Partially | DB-file writers are out of scope for *prevention*. Keyed hashing and external anchors make tampering *detectable* (see limits). |

## Key hierarchy (F-M6)
`APP_SECRET_KEY` → HMAC-derived purpose keys: `mcp-identity`, `approval-signing`, `audit-api`, `audit-mcp`.
Compromising an MCP process exposes only the identity and MCP-audit keys. It cannot sign approvals (an approval
key is required), cannot forge API-keyed audit entries, and cannot rewrite history without breaking the chain.

## Controls and verifying tests
| Threat | Control | Tests |
|---|---|---|
| AI mutates data without approval | Proposals only; MCP DB authorizer; unsealed requests cannot execute; execution only via an authenticated human HTTP route | `test_database::test_proposer_connection_denies_business_writes`, `test_approvals::test_unsealed_request_cannot_execute`, DB fingerprints in `test_agent.py` |
| AI or rogue MCP process fabricates a request | API **seal** re-validates against the live DB (versions, before-snapshots, whitelist, RBAC) | `test_seal_rejects_forged_snapshot`, `test_seal_only_by_requester` |
| Single-person control over sensitive changes (F-M1) | Configurable separation of duties (default: bulk updates, deletions, workflows need a *different* approver); requester may only withdraw | `test_separation_of_duties_blocks_self_approval`, `test_http_approval_requires_authenticated_second_human` |
| Approval flooding (F-M9) | ≤3 proposals per AI turn; ≤20 pending per user | `test_agent::test_proposal_quota_per_turn`, `test_approvals::test_pending_quota_limits_flooding` |
| Replay / duplicate execution | Pending-state check inside `BEGIN IMMEDIATE`; terminal-state trigger; sealed-content immutability trigger | `test_replay_and_duplicate_execution_blocked`, `test_concurrent_approvals_execute_exactly_once` (8 threads), `test_sealed_content_is_immutable_in_db` |
| Payload or metadata tampering | SHA-256 payload hash + HMAC (approval key) over id, requester, entity, op, hash, expiry, separation-of-duties flag; confirmed-hash binding | `test_payload_tampering_detected`, `test_hash_and_payload_rewritten_together_still_detected`, `test_metadata_tampering_detected[...]`, `test_requester_swap_tampering_detected` |
| Stale state | Expected versions; **field-level** rebase only when every reviewed field is unchanged; otherwise full rollback | `test_stale_reviewed_field_prevents_execution`, `test_non_overlapping_concurrent_edit_is_rebased` |
| Partial multi-entity writes | Workflows execute in one transaction + savepoint | `test_workflow_failure_rolls_back_every_step` |
| Identity forgery or replay to MCP (F-M6) | HMAC identity key; audience; 30 s TTL; **bound to tool name + SHA-256 of the arguments**; **single-use** `jti` in a table shared by all MCP processes | `test_identity_assertion_is_single_use`, `test_identity_assertion_bound_to_tool_and_arguments[...]`, `test_calls_without_valid_identity_are_denied[...]` |
| Audit history rewrite (F-H3) | HMAC-keyed chain (separate API/MCP keys), legacy seal, **external HMAC'd anchors** checked on verify | `test_full_chain_rewrite_is_detected_without_key`, `test_key_holder_rewrite_detected_by_external_anchor`, `test_truncation_detected_by_anchor`, `test_forged_anchor_line_detected` |
| Erasing operation history (F-H2) | Conversations soft-deleted only (trigger), `tool_executions` append-only (triggers), deletions audited | `test_tool_executions_and_conversations_are_protected`, `test_conversation_delete_keeps_operation_history` |
| Brute force / spraying (F-M2) | Per-IP global limiter, per-IP+user limiter, persisted per-account lockout, identical phantom lockout for unknown users; in `DEMO_MODE` the seeded demo accounts (public passwords) are exempt from lockout so visitors cannot lock each other out | `test_account_lockout_after_repeated_failures`, `test_public_demo_accounts_cannot_be_locked_out_by_others`, `test_password_spraying_is_rate_limited_per_ip` |
| Session theft (F-M8, F-L15) | HttpOnly SameSite=Strict cookie (not readable by JS), CSRF double-submit, hashed tokens, idle timeout, absolute TTL, concurrent-session cap | `test_cookie_session_requires_csrf_for_mutations`, `test_csrf_enforced_on_chat_and_decisions`, `test_idle_session_expires`, `test_concurrent_sessions_are_capped` |
| XSS / framing | Strict CSP, `X-Frame-Options: DENY`, COOP, no raw HTML rendering of model output | `test_security_headers_include_csp` |
| Demo credentials in production (F-M7) | Secure default `DEMO_MODE=false`; demo accounts served by the API only in demo mode (none in the JS bundle); bootstrap admin password required otherwise | `test_public_config_and_demo_mode_flag`, `test_non_demo_install_requires_bootstrap_admin` |
| Secret exposure to MCP (F-L11) | Standalone MCP refuses to start without dedicated variables; never reads `.env` | `test_standalone_server_refuses_without_dedicated_env` |
| MCP crash (F-H1) | Supervised pool, liveness probes, auto-respawn with backoff, truthful `/api/health` (503 when down), safe retries with idempotency keys | `test_stdio_pool_recovers_after_subprocess_crash`, `test_stdio_call_retried_without_duplicate_mutation` |
| Fabricated figures (F-H4) | Citation-scoped, unit-, field- and precision-aware verification; IDs never count as evidence; UI warns on unsupported/misattributed figures | `tests/test_grounding.py` (20 cases) |
| SQL injection | Whitelisted identifiers, bound values, escaped LIKE | `test_injection_in_identifiers_is_rejected`, `test_injection_in_values_is_inert` |
| Provider outages / latency (F-M13) | Per-step wall-clock budget across retries and fallbacks, first-chunk timeout, persisted circuit breaker, strict turn deadline | `test_providers.py` |

## Residual risks (honest)
* **Anchors live on the same host by default.** An attacker who controls the host *and* holds the API key could rewrite both the DB and the anchor file. Production should ship anchors to WORM or remote storage (`AUDIT_ANCHOR_PATH`).
* **The identity key is shared with MCP processes.** A compromised MCP process can mint assertions for any user *to itself*, gaining read access within that process's capabilities. It still cannot seal or execute approvals.
* **The in-process rate limiters and phantom lockouts** are per API process. Multi-instance deployments need a shared store (e.g. Redis).
* **SQLite** is single-node with serialized writers. Fine for the target scale (see the load test); not horizontally scalable.
* **The grounding verifier** checks numbers, not semantics. A correct number used with a wrong *meaning* (e.g. calling overdue amount "revenue") is only caught when the unit or field kind differs.
* **CSP allows `'unsafe-inline'` styles** (Recharts and Tailwind runtime styles). Scripts are `'self'` only.

## v3 update (final hardening)
* **Identity assertions are Ed25519-signed.** MCP processes receive only the *public* key (`BIZ_MCP_IDENTITY_PUBLIC_KEY`), so the earlier residual risk "a compromised MCP process can mint assertions" is **eliminated** (`test_final_hardening::test_mcp_holds_only_a_public_key_and_cannot_mint`).
* **Audit anchors are Ed25519-signed and hash-chained** (`seq`, `prev`), with an optional mirror and a freshness rule (`AUDIT_ANCHOR_MAX_LAG_SECONDS`). Detected without the master secret: rewrite, forgery, replacement, line deletion/reordering, truncation, file deletion. Out of scope: master-secret compromise; use a WORM `AUDIT_ANCHOR_MIRROR_PATH`.
* **Idempotency keys are bound to the call arguments**; the seal validates workflow references and the payload entity.
* **Semantic grounding** flags correct numbers attributed to the wrong metric, entity or period.
