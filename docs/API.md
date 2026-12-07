# HTTP API reference (v2)

Base path `/api`. OpenAPI UI: `http://localhost:8000/api/docs`. Errors: `{"error": {"code", "message"}}`.

**Authentication.** Browsers use an HttpOnly, SameSite=Strict `ba_session` cookie set by `/auth/login`, and must
send `X-CSRF-Token: <ba_csrf cookie value>` on every POST/DELETE. Programmatic clients may send
`{"token_mode": true}` to `/auth/login` and use `Authorization: Bearer <token>` (not CSRF-prone).

| Method & path | Permission | Description |
|---|---|---|
| `POST /auth/login` `{username,password,token_mode?}` | public; per-IP, per-IP+user and per-account lockout limits | Sets cookies; returns `{user, csrf_token, expires_at, demo_mode, token?}` |
| `POST /auth/logout` | session (+CSRF for cookie auth) | Revokes the session, clears cookies |
| `GET /auth/me` | session | Current user, permissions, demo flag |
| `GET /config/public` | public | `{demo_mode, demo_accounts?}`. Demo accounts only in demo mode |
| `GET /health` | public | Truthful liveness (active MCP probe): `{"status","mcp":{"connected"}}`, **503** when degraded. No provider details |
| `GET /health/details` | session | MCP pool status (healthy connections, restarts, last error), provider/model |
| `GET /mcp/tools` | session | Discovered tools with input **and output** schemas, and per-user availability |
| `POST /chat` `{message, conversation_id?}` | `assistant:use` | **SSE**: `start`, `tool_call`, `tool_result` (attempts, duration), `approval_created` (sealed; `requires_second_approver`), `text`, `text_reset{content}` (provider retried a step that failed mid-answer: replace the streamed text with `content`), `status{message}` (e.g. the AI service is busy and the step is being retried), `error` (a user-safe message; upstream details are only logged), `done{grounding, stop_reason, model_used, duration_ms}`. A client disconnect persists the partial answer (`stop_reason: cancelled`) |
| `GET /conversations` · `GET /conversations/{id}` | owner | Persistent conversations with timeline, approvals and verification metadata |
| `DELETE /conversations/{id}` | owner | **Soft delete**: messages and tool history are retained and the deletion is audited |
| `GET /dashboard?period&start_date&end_date&compare_to&trend_months` | `finance:read` | Live KPIs for any period, comparison (previous period or same period last year), trend, mix, aging, inventory. Pending count scoped to the viewer |
| `GET /analytics/anomalies?lookback_days&sensitivity&max_results` | `finance:read` | Findings with method and evidence |
| `GET /reports/{financial_performance\|receivables\|inventory\|executive_summary}?period` | `finance:read` | Structured, figure-backed report |
| `POST /simulations/price` `{percent, product_ids?, category?, price_elasticity, lookback_days}` | `finance:read` | What-if (read-only) |
| `POST /simulations/restock` `{product_ids?, quantities?}` | `finance:read` | What-if (read-only) |
| `GET /records` · `GET /records/{entity}?q&filters&sort_by&sort_dir&limit&offset` · `GET /records/{entity}/{id}` | `business:read` | Whitelisted explorer |
| `GET /customers/{id}/history` · `GET /suppliers/{id}/history` | `business:read` | Histories |
| `GET /approvals?status` | visible requests | Own requests; plus requests needing a second approver (managers); all (admins) |
| `GET /approvals/{id}` | visible | Detail + `live_check {integrity_ok, stale_records, rebasable_records}`, `sealed`, `can_approve`, `can_reject`, `is_requester` |
| `POST /approvals/{id}/decision` `{decision, payload_hash, note?}` | see roles | Verifies (sealed, hash, signature, expiry, versions, separation of duties) and executes atomically. **409** on replay, stale or integrity failure; **403** on self-approval when a second approver is required |
| `GET /audit?action&entity&limit&offset` | `audit:view` | Keyed, hash-chained audit log |
| `GET /audit/verify` | `audit:view` | Recomputes the keyed chain and checks external anchors → `{valid, entries_checked, anchors_checked, anchor_mismatches, reason}` |
| `GET /tool-executions?conversation_id` | own (admin: all) | Append-only operation history + per-tool statistics |

## Roles

| Permission | viewer | manager | admin |
|---|:-:|:-:|:-:|
| read business & finance, use assistant | ✓ | ✓ | ✓ |
| propose changes (create/update/bulk/workflow) | | ✓ | ✓ |
| approve own single-record changes | | ✓ | ✓ |
| act as **second approver** for colleagues' bulk/workflow requests | | ✓ | ✓ |
| propose/approve deletions, view all approvals | | | ✓ |
| view audit log | | ✓ | ✓ |

Requests needing a second approver can never be approved by the requester (the requester may withdraw them).
Configure the policy with `REQUIRE_SECOND_APPROVER_FOR`.

## Operations CLI
`python -m app.cli verify-audit` · `python -m app.cli anchor-audit` · `python -m app.cli mcp-env` (prints the only
three variables a standalone MCP client needs).
