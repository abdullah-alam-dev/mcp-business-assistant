# ULTIMATE PROJECT ACCEPTANCE REPORT: MCP Business Assistant

**Date:** 2026-11-28 · **Scope:** final targeted hardening after `FINAL_PROJECT_VERIFICATION_REPORT.md` (92/100).
Evidence tags: **[LIVE]** real Gemini · **[BROWSER]** real Chromium via Playwright · **[RUNTIME]** real processes · **[TEST]** automated tests.
All verification ran on throw-away database copies. No secrets are included, and nothing was published.

## 1. Implemented fixes

| Area | Fix | Key files |
|---|---|---|
| **Semantic grounding** | Every evidence value now carries its **metric family** (from field and ancestor names), the **entity labels** of its record, and its **period** (current/prior, or a trend month). Every claim takes cues from its own clause, or from the **table column header and row**, including "from X to Y" ordering. A correct number attached to the wrong metric, entity or period is **misattributed** (with a reason such as "entity: text says 'zephyr travel', value belongs to 'nimbus cloud labs'"). Numbers whose meaning cannot be checked are reported explicitly as **numeric_only**. | `app/agent/grounding.py` |
| **MCP identity isolation** | Identity assertions now use **Ed25519**: the API holds the private key, and MCP processes receive **only the public key** (`BIZ_MCP_IDENTITY_PUBLIC_KEY`). A fully compromised MCP process can no longer mint assertions. Call binding and single-use nonces are retained. | `security/ed25519.py`, `security/tokens.py`, `mcp_client/client.py`, `mcp_server/server.py` |
| **Audit anchoring** | Anchors are **Ed25519-signed** (key derived from the master secret, never given to MCP), **hash-chained** (`seq`, `prev`), with an optional **mirror** that must agree line for line and a **freshness rule**: audit entries older than `AUDIT_ANCHOR_MAX_LAG_SECONDS` (180) must be covered. Threat model (in code and here): an attacker with DB + anchor-file write access and even the HMAC audit keys, but **not the master secret**, is detected on rewrite, forgery, replacement, line deletion/reordering, truncation or file deletion. Out of scope: master-secret compromise (mitigate with a WORM mirror). | `governance/audit.py`, `config.py` |
| **Approval loopholes** | (1) **Idempotency keys bound to the exact arguments**: reusing a key with different arguments previously returned the *old* request. (2) **Seal-time workflow validation**: references must point backwards to fitting create steps, no duplicate records or refs, minimum step count. (3) The seal checks payload **entity** as well as operation. Rebase behaviour re-verified: a reviewed field changed by someone else always fails. | `mcp_server/server.py`, `governance/approvals.py` |
| **Anomaly performance** | Order-spike detection is now **one ordered set-based scan** instead of one history query per order. Findings are **identical** on the seed DB. The validation suite's real bottleneck (per-insert commits in the test generator) was also removed: **~5.5 min → 2.5 s** for 12 independent datasets, all still at 100% recall. | `domain/anomalies.py`, `tests/test_anomaly_datasets.py` |
| **Real-browser UX fixes** | Playwright plus axe found **3 genuine defects**, all fixed: an amber/emerald provider label failing WCAG AA in light mode; **dark-mode secondary text failing contrast in 32 places**; accent-coloured KPI deltas failing contrast in dark mode. | `frontend/src/index.css`, `src/App.tsx` |
| **Gemini reliability** | Re-verified the existing bounded step budget, first-chunk timeout and persisted circuit breaker live; the fallback chain was exercised across two models (§2). | (unchanged design) |

## 2. Actual verification results

| Check | Result | Type |
|---|---|---|
| Backend regression (complete) | **317 passed, 0 failed** in 87 s (previous run: 290 in ~470 s) | TEST |
| Backend coverage | **91%** (4,748 statements) | TEST |
| Ruff lint | **0 findings** (E, F, W, B, UP, I) | STATIC |
| Frontend typecheck / unit + a11y (jsdom) | tsc exit 0 · **14/14** | TEST |
| Production build | success (initial 459 kB JS, lazy route chunks) | RUNTIME |
| **Real-browser E2E (Chromium)** | **4/4 passed** against real uvicorn + 2 stdio MCP subprocesses: chat → proposal → separation of duties (requester can only withdraw) → second approver executes; dashboard filters, Insights, What-if, Explorer drawer, audit verification; **390 px mobile** drawers with no horizontal overflow; **axe WCAG 2 A/AA including colour contrast** on 5 screens in light and dark mode | BROWSER |
| Visual check | Screenshots reviewed (`frontend/e2e/screens/`): dark dashboard legible, mobile drawer with scrim | BROWSER |
| New regression tests | `test_final_hardening.py` **22 tests**: 8 semantic misattribution cases (entity, metric, period, month, swapped from/to), 6 correct attributions, a table row/column case, numeric-only, Ed25519 non-mintability (public key and audit key cannot sign), server rejects public-key forgeries, anchor replacement, deletion, truncation/lag, mirror, idempotency-argument binding, dangling workflow ref at seal, rebase safety | TEST |
| **Live Gemini (8 scenarios)** | **8/8 completed in 3.0–20.1 s**; answers from `gemini-3.5-flash-lite`, then `gemini-3.1-flash-lite` (graceful fallback); live multi-entity workflow created after self-correction; **semantic verifier on real answers: 170 figures → 168 verified, 2 derived, 0 misattributed, 0 unsupported** (no false positives); business data unchanged in **all 8** | LIVE |

## 3. Remaining limitations (honest)
1. **Docker:** not installed on this machine; the image was not built or run. **CI** is defined but not executed (the directory is not a git repository; nothing was published).
2. **Primary model** `gemini-3.8-flash` did not answer during verification (circuit open after earlier overload); live answers came from the configured fallbacks. The live sample (8 scenarios) is small, and LLM behaviour is stochastic.
3. **Semantic grounding** uses lexical cues (metric phrases, entity names, period words, table headers). A clause with no such cues is reported as `numeric_only` rather than verified-in-meaning, and unusual phrasing can evade the metric check.
4. **Master-secret compromise** defeats anchor signing by design; only an external WORM mirror (`AUDIT_ANCHOR_MIRROR_PATH`) protects against it.
5. **Scale:** single-node SQLite; per-process rate limiters.
6. Real-browser testing covered Chromium only (no Firefox/WebKit).

## 4. Final readiness
**Accepted for deployment as a single-node business assistant**, provided the user completes three actions: rotate the previously exposed Gemini key, set `DEMO_MODE=false` with a `BOOTSTRAP_ADMIN_PASSWORD`, and configure an off-host anchor mirror.

Every essential deficiency in scope was implemented and verified with real tests, a real browser and live Gemini runs. Docker/CI execution remains the only **unverified** deployment artefact.

**Score: 95/100.** The deductions are for unexecuted Docker/CI (−3) and the unavailable primary model plus small live sample (−2).
