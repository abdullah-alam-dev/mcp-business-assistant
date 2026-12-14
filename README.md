<div align="center">

<img src="docs/readme/hero-constellation.svg" alt="MCP Business Assistant — 22 typed MCP tools orbiting a human-approval shield, data pulses travelling the wires" width="100%">

# 🛡️ MCP Business Assistant

### Ask your business anything. Let the AI change *nothing* — until a human cryptographically says yes.

*"Why did our profit decrease this month?"* → a grounded answer, every figure checked against its source.<br>
*"Increase the price of these products by 5%."* → a signed proposal that **cannot execute** until a second human approves the exact change set.

[![▶ Open the live demo — sign in as manager, approve as ops](https://img.shields.io/badge/%E2%96%B6_Open_the_live_demo_%E2%80%94_sign_in_as_manager,_approve_as_ops-1d6b5a?style=for-the-badge&logoColor=white)](https://abdullah-code-mcp-business-assistant.hf.space)

**▶ Live demo (real Google Gemini):** [abdullah-code-mcp-business-assistant.hf.space](https://abdullah-code-mcp-business-assistant.hf.space)<br>
Sign in as `manager / Manager#2026!` to ask & propose — then as `ops / Ops#2026!` to approve.<br>
<sub>Synthetic demo data, intentional public demo accounts. A sleeping Space can take ~45 s to wake; free-tier Gemini occasionally asks you to retry.</sub>

![Python](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)
![MCP SDK](https://img.shields.io/badge/MCP_Python_SDK-2.3-4f46e5)
![Gemini](https://img.shields.io/badge/Google_Gemini-function_calling-8E75B2?logo=googlegemini&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.165-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React_19-TypeScript-3178C6?logo=react&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
[![CI](https://github.com/abdullah-alam-dev/mcp-business-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/abdullah-alam-dev/mcp-business-assistant/actions/workflows/ci.yml)
![Backend tests](https://img.shields.io/badge/backend_tests-358_passing-brightgreen)
![Coverage](https://img.shields.io/badge/coverage-91%25-brightgreen)
![Browser E2E](https://img.shields.io/badge/Playwright_E2E-4%2F4_·_WCAG_AA-brightgreen?logo=playwright)
![License](https://img.shields.io/badge/license-MIT-blue)

<img src="docs/readme/stats-strip.svg" alt="Proof strip: 22 typed MCP tools, 358 backend tests, 91 percent coverage, 4 of 4 Playwright journeys, Ed25519 signed approvals" width="100%">

| 🔌 22 typed MCP tools | 🚫 0 SQL from the model | 🧪 358 tests · 91% coverage | 🎭 4/4 Playwright journeys | ✍️ Ed25519 approvals |
|:---:|:---:|:---:|:---:|:---:|
| genuine MCP architecture | ever | gated in CI (≥85%) | WCAG 2 A/AA | separation of duties |

[**First 60 seconds**](#-your-first-60-seconds) · [**Why it's different**](#-why-this-is-different) · [**Screenshots**](#-screenshots) · [**How it works**](#-how-it-works) · [**The 22 tools**](#-the-22-tools) · [**Security model**](#-security-model) · [**Proof**](#-proof-not-promises) · [**Quick start**](#-quick-start) · [**Architecture**](#-architecture--repo-map) · [**Limitations**](#-honest-limitations) · [**Roadmap**](#-roadmap)

</div>

---

Most "AI + database" demos hand a language model a SQL prompt and hope. This is the opposite bet: a production-grade business assistant built on a **genuine Model Context Protocol architecture**, where the model is treated as *untrusted by design*. It can read through 22 typed tools, explain what it finds with evidence-linked citations, and *propose* changes — but the physics of the system make it impossible for it to change a single row on its own. Every mutation is independently re-validated, signed, and executed only after verified human approval.

<div align="center">
<img src="docs/readme/terminal-story.svg" alt="Animated terminal: manager proposes a price increase, self-approval is blocked with 403 separation of duties, ops approves, Ed25519 seal, audit chain verified" width="100%">
</div>

## 🚀 Your first 60 seconds

1. **Open the [live demo](https://abdullah-code-mcp-business-assistant.hf.space)** and sign in as `manager / Manager#2026!`.
2. **Ask:** *"Why did our profit decrease this month?"* — watch the live MCP timeline stream each tool call, then check the `[T1]` citation chips: every figure is verified against the exact tool result it came from.
3. **Propose:** *"Identify products that require restocking"*, then *"Increase the price of these products by 5%."* You get a before/after approval card — and if you try to approve your own bulk change, the system refuses: **403, separation of duties**.
4. **Approve as the second human:** sign out, sign in as `ops / Ops#2026!`, open the Approval Center, confirm the exact SHA-256 payload hash, and approve. Only now does the change execute — atomically, exactly once.
5. **Verify the trail:** open the audit viewer and watch the HMAC hash chain + Ed25519-signed anchors verify end to end.

More prompts worth trying: *"Identify unusual transactions and explain why."* · *"Add a new product … with 12 units in stock and record a $650 freight expense, all as one change."* (an atomic multi-entity workflow — all-or-nothing).

<div align="center">
<img src="docs/readme/divider.svg" alt="Propose, seal, human approves, execute once, verify" width="100%">
</div>

## ✨ Why this is different

| | Typical LLM-SQL demo | **This project** |
|---|---|---|
| Data access | Model writes SQL | **22 typed MCP tools** over a whitelisted query engine; no SQL from the model, ever |
| Mutations | Executed directly | AI can only **propose**. The API **re-validates and signs** each proposal. A **human** approves the exact SHA-256 change set; bulk, delete and workflow changes need a **second, different approver** |
| Identity | Trusts the prompt | **Ed25519** single-use assertions bound to the exact tool + arguments. MCP processes hold only the public key and **cannot mint identities** |
| Least privilege | One DB user | The MCP process's SQLite **authorizer physically denies** writes to business tables |
| Hallucinated numbers | Unchecked | **Semantic evidence verification**: each figure is checked against its *cited* source by metric, entity, period, unit and precision |
| Audit | Log table | **HMAC hash chain** plus **Ed25519-signed, chained external anchors**; rewrite, truncation and replacement are detectable |
| Failure handling | Crash | **Supervised MCP subprocess pool** with automatic respawn, truthful health (503) and idempotent retries |

> The **CI** badge above is live (lint, 358 tests with a coverage gate, typecheck, Vitest, build, Docker image + health smoke test). Other badges show measured results; see the [verification reports](docs/reports/).

## 📸 Screenshots

> Captured from the running application with synthetic data. The chat screenshots use the clearly labelled **deterministic test provider**; real Gemini transcripts are in [`docs/live-gemini-run.md`](docs/live-gemini-run.md).

| AI workspace with live MCP timeline and evidence chips | Approval center (second approver, signed change set) |
|---|---|
| <img src="docs/assets/chat-timeline.png" alt="Chat with MCP execution timeline"> | <img src="docs/assets/approval-center.png" alt="Approval center with before/after diff"> |
| **Live analytics dashboard (dark mode)** | **Transparent anomaly detection** |
| <img src="docs/assets/dashboard-dark.png" alt="Dashboard in dark mode"> | <img src="docs/assets/insights-anomalies.png" alt="Anomaly findings with method and evidence"> |
| **Record explorer with customer history** | **Tamper-evident audit log** |
| <img src="docs/assets/explorer-drawer.png" alt="Record detail drawer"> | <img src="docs/assets/audit.png" alt="Audit log with verified hash chain"> |

<details><summary>More: light dashboard, mobile layout, AI-proposed change, login</summary>

<img src="docs/assets/dashboard.png" width="49%"> <img src="docs/assets/chat-approval.png" width="49%">
<img src="docs/assets/mobile.png" width="24%"> <img src="docs/assets/login.png" width="49%">
</details>

<div align="center">
<img src="docs/readme/approval-seal.svg" alt="Animated approval flow: manager proposes, 403 separation of duties blocks self-approval, ops approves, Ed25519 seal stamps" width="100%">
</div>

## 🔌 How it works

Gemini never touches the database. It discovers tools dynamically (`tools/list`) from separate MCP server subprocesses — official Python SDK, stdio transport, typed input **and closed output schemas**, plus resources and prompts — and chooses among them by description; there is no keyword routing. Each call carries a single-use Ed25519 identity assertion bound to that exact tool and argument hash, which the MCP process can verify but never mint. Reads flow back as evidence; writes stop at *unsealed, inert* proposals until the trusted API re-validates, signs, and a human approves.

```mermaid
flowchart LR
  U["Browser<br/>React · TS · Tailwind"] -- "HttpOnly cookie + CSRF · SSE" --> API
  subgraph API["FastAPI (trusted: master secret)"]
    O["Orchestrator<br/>bounded agent loop"] --> V["Semantic evidence<br/>verifier"]
    S["Seal: independent<br/>re-validation + sign"]
    D["Decide: SoD · hash · signature<br/>versions · atomic workflows"]
    SUP["MCP pool supervisor<br/>probe · respawn · retry"]
  end
  O <--> G["Gemini<br/>(fallback chain · circuit breaker)"]
  O --> SUP
  SUP == "stdio · Ed25519 identity in _meta" ==> P1["MCP server #1"] & P2["MCP server #2"]
  P1 & P2 -- "read-only / INSERT-only proposals<br/>(SQLite authorizer)" --> DB[("SQLite")]
  S --> DB
  D --> DB
  API -- "signed, chained anchors" --> A[("Anchor file<br/>+ optional WORM mirror")]
```

```mermaid
sequenceDiagram
  participant H as Manager
  participant AI as Gemini
  participant MCP as MCP server (public key only)
  participant API as API (private keys)
  participant P as Peer approver
  H->>AI: "Increase the price of these products by 5%"
  AI->>MCP: propose_price_adjustment(...) + single-use Ed25519 identity
  MCP->>API: unsealed approval request (no data changed)
  API->>API: re-validate snapshot & versions → HMAC-sign (approval key)
  H--xAPI: approve own bulk change → 403 (separation of duties)
  P->>API: approve + confirms payload SHA-256
  API->>API: signature · expiry · versions · field-level rebase → ONE transaction
```

## 🧰 The 22 tools

Every tool is typed at both ends — input schema *and* closed output schema — discovered dynamically by the model, never keyword-routed. Full reference: [All 22 MCP tools](docs/MCP_TOOLS.md).

| # | Tool | What it does |
|---:|---|---|
| 1 | `describe_business_schema` | The business schema the model may reason about |
| 2 | `search_records` | Whitelisted record search — no SQL from the model |
| 3 | `get_record` | One record, exactly |
| 4 | `aggregate_records` | Grouped aggregates over whitelisted fields |
| 5 | `get_financial_summary` | The headline numbers, sourced |
| 6 | `get_monthly_trend` | Month-by-month movement |
| 7 | `analyze_profit_change` | Profit-variance decomposition — *why* it moved |
| 8 | `get_overdue_invoices` | Who owes, how late |
| 9 | `get_customer_balances` | Receivables aging, incl. historical as-of |
| 10 | `get_low_stock_products` | What needs restocking |
| 11 | `get_customer_history` | A customer's full story |
| 12 | `get_supplier_history` | A supplier's full story |
| 13 | `detect_anomalies` | Transparent anomaly detection with method + evidence |
| 14 | `generate_business_report` | Printable business report |
| 15 | `simulate_price_change` | What-if pricing, zero writes |
| 16 | `simulate_restock` | What-if restocking, zero writes |
| 17 | `propose_record_update` | Propose an update — inert until approved |
| 18 | `propose_record_creation` | Propose a creation — inert until approved |
| 19 | `propose_record_deletion` | Propose a deletion — needs a second approver |
| 20 | `propose_price_adjustment` | Propose bulk pricing — needs a second approver |
| 21 | `propose_workflow` | Atomic multi-entity workflow, all-or-nothing |
| 22 | `get_approval_status` | Where a proposal stands |

**Standout capabilities**

- **Human-in-the-loop that cannot be bypassed.** Unsealed requests are inert; replay, tamper and expiry protection; field-level-safe rebasing; per-turn and per-user quotas; an 8-thread race test proving exactly-once execution.
- **Evidence-grounded answers.** `[T1]` citation chips link to the exact tool call. Misattributed or unsupported figures are flagged in the UI ("value belongs to Nimbus Cloud Labs, text says Zephyr Travel").
- **Transparent anomaly detection.** Log-scale robust z-scores plus explicit rules, each finding with its method and evidence — validated on **12 independently generated businesses** (100% recall; rule types 100% precision).
- **Bounded, resilient AI.** Per-step provider budget, first-chunk timeout, persisted circuit breaker, strict turn deadline, chat cancellation that persists partial answers.
- **Premium UI.** Streaming chat, MCP timeline, approval center with before/after diffs and live staleness checks, period-filtered dashboard, Insights (anomalies, printable reports, simulators), record explorer, audit viewer, light and dark mode, responsive drawers.

## 🔐 Security model

The model is **untrusted by design** — every guarantee below is enforced by architecture, not by prompting:

- **Ed25519-isolated identities.** Each tool call carries a single-use assertion bound to the exact tool + argument hash. MCP processes hold only the public key: they can verify identities, **never mint them**.
- **Separation of duties.** Bulk, delete and workflow changes require a **second, different human approver** who confirms the exact SHA-256 payload hash. Self-approval returns **403**.
- **Cryptographically verified approvals.** Proposals are independently re-validated and HMAC-signed by the trusted API; signature, expiry, versions and field-level rebase are checked before **one atomic transaction** executes — exactly once, proven by an 8-thread race test.
- **Least privilege at the database.** The MCP process's SQLite authorizer physically denies writes to business tables; proposals are INSERT-only and inert until sealed.
- **Tamper-evident audit.** HMAC hash chain plus Ed25519-signed, chained external anchors — rewrite, truncation and replacement are detectable.

Full model and threat assumptions: [Security model](docs/SECURITY.md) · [Architecture](docs/ARCHITECTURE.md) · [HTTP API](docs/API.md)

<div align="center">
<img src="docs/readme/audit-chain.svg" alt="Animated audit chain: HMAC-chained entries forming one by one, 358 backend tests, 91 percent coverage" width="100%">
</div>

## ✅ Proof, not promises

| Check | Result |
|---|---|
| Backend test suite | **358 passed, 0 failed** (pytest) · **91%** line coverage, gated in CI (≥85%) |
| Frontend | **16** unit/accessibility tests (Vitest + axe) · `tsc` clean · production build |
| Real browser (Playwright, Chromium) | **4/4** journeys incl. second-approver flow, 390 px mobile, **axe WCAG 2 A/AA incl. colour contrast** (light + dark) |
| Live Gemini, 8 scenarios | **8/8** completed in **3–20 s**; business data unchanged in all 8; 170 figures checked → 168 verified, 2 derived, **0 misattributed** |
| Load (20 concurrent users, real server) | 180 requests, **0 errors**, chat p95 2.1 s (deterministic provider) |
| Adversarial | Forged, replayed and rebound identities; tampered, unsealed and stale approvals; SQL and prompt injection; audit rewrite, truncation and anchor replacement: **all rejected or detected by tests** |

Full evidence: [audit](docs/reports/COMPLETE_PROJECT_AUDIT_REPORT.md) → [remediation](docs/reports/FINAL_PROJECT_VERIFICATION_REPORT.md) → [acceptance](docs/reports/ULTIMATE_PROJECT_ACCEPTANCE_REPORT.md) · [live Gemini transcript](docs/live-gemini-run.md).

## ⚡ Quick start

Prerequisites: Python 3.12+ (tested on 3.14) and Node 20+ (tested on 24).

```bash
# Backend
cd backend
python -m venv .venv && . .venv/Scripts/activate      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.lock -r requirements-dev.txt
cp .env.example .env            # set APP_SECRET_KEY; LLM_PROVIDER=gemini + GEMINI_API_KEY, or keep deterministic
python -m app.db.seed --reset   # synthetic business data (DEMO_MODE=true creates demo accounts)
python -m app.api.app           # http://127.0.0.1:8000  (spawns the supervised MCP pool)

# Frontend (second terminal)
cd frontend && npm ci && npm run dev    # http://localhost:5173
```

Demo accounts (only when `DEMO_MODE=true`): `manager / Manager#2026!` proposes; `ops / Ops#2026!` is the second approver; `admin / Admin#2026!`; `viewer / Viewer#2026!`.
**Production:** `DEMO_MODE=false`, `BOOTSTRAP_ADMIN_PASSWORD`, `COOKIE_SECURE=true`, and an off-host `AUDIT_ANCHOR_MIRROR_PATH`.

```bash
cd backend && python -m pytest                 # 358 tests (no API credits needed)
cd frontend && npx vitest run && npx playwright test
```

Docker: `docker compose up --build` (image built and health-checked in CI). CI: [`.github/workflows/ci.yml`](.github/workflows/ci.yml) (lint, tests with coverage gate, typecheck, build, image smoke test), green on GitHub Actions.

## 🏛 Architecture & repo map

```
backend/   FastAPI app · MCP server & supervised client pool · orchestrator · approvals · audit · analytics · tests (358)
frontend/  React + TS + Tailwind UI · Vitest + axe · Playwright E2E
docs/      architecture · security model · API · MCP tool reference · live Gemini transcript · reports · assets
```

| Path | What's inside |
|---|---|
| `backend/app/mcp_server/` | The 22 typed MCP tools (official SDK, stdio subprocesses) |
| `backend/app/mcp_client/` | Supervised MCP pool: probe, respawn, idempotent retry |
| `backend/app/agent/` | Bounded orchestrator loop + semantic evidence verifier |
| `backend/app/governance/` | Proposal sealing, separation of duties, exactly-once execution |
| `backend/app/security/` | Ed25519 identities, HMAC audit chain, signed anchors |
| `backend/app/domain/` | Analytics: profit variance, aging, anomaly detection |
| `frontend/src/` | React 19 + TypeScript + Tailwind: chat, approvals, insights, explorer, audit |

## 🔍 Honest limitations

- Live Gemini verification ran on the fallback models `gemini-3.5-flash-lite` / `3.1-flash-lite`; the configured primary was overloaded. LLM output is stochastic, and the live sample is 8 scenarios.
- Evidence verification is lexical-semantic (metric phrases, entity names, period cues, table headers). Claims without such cues are reported as *numeric-only* rather than verified in meaning.
- Single-node SQLite with per-process rate limiting. Real-browser tests covered Chromium only.
- **Live demo:** demo mode with the public demo accounts above, answering with real Google Gemini. Free-tier Gemini is sometimes overloaded: the app retries the fallback chain once and otherwise asks you to try again in a moment; a sleeping Space can take about 45 s to wake.

## 🧭 Roadmap

- [ ] Postgres backend option for multi-node deployments (today: single-node SQLite)
- [ ] Cross-browser Playwright coverage beyond Chromium
- [ ] Larger live-Gemini evaluation set beyond the current 8 scenarios
- [ ] Additional LLM providers behind the same governed tool boundary

## 📄 License

[MIT](LICENSE) © 2026 Abdullah

---

<div align="center">

<img src="docs/readme/divider.svg" alt="Propose, seal, human approves, execute once, verify" width="100%">

### An AI you can actually trust with the books — because trust was never required. The architecture enforces it.

**[▶ Open the live demo](https://abdullah-code-mcp-business-assistant.hf.space)** · sign in as `manager / Manager#2026!`, approve as `ops / Ops#2026!`

</div>
