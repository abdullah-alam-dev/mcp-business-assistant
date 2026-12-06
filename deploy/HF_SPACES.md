# Deploying MCP Business Assistant to Hugging Face Spaces (Docker)

Status: prepared and locally verified 2026-12-06. Not yet deployed — deployment requires
account access (Hugging Face login + the GitHub publishing step).

## Existing Dockerfile — review

The repo's root `Dockerfile` is production-grade and needed **no fixes**:

- Multi-stage: Node 24 builds the React/TS frontend (`npm ci`, `vite build`); Python
  slim runtime installs from the pinned `backend/requirements.lock`.
- Non-root user (`appuser`, uid 10001), `VOLUME ["/data"]` for the SQLite database,
  built-in `HEALTHCHECK` against `/api/health`.
- It sets `PORT=8000`, so the HF Space must declare `app_port: 8000` (below).

> The Docker build itself has **not** been run: Docker is not available on the audit
> machine. The base image is `python:3.14-slim`; the test suite was verified locally on
> Python 3.12. Every runtime step was verified directly on the host (see below).

## What was verified locally (host, Python 3.12 venv)

- Backend suite: **316/317 tests passed** (2026-12-06). The one failure,
  `test_reports_are_figure_backed`, is calendar-dependent — see PROGRESS.md in the
  audit workspace; it passed with `as_of` in late November 2026 and fails in the
  December window. Fix before advertising "317 passing".
- Frontend: `npm ci && npm run build` (`tsc -b && vite build`) — succeeds.
- Live run (deterministic provider, demo mode, fresh DB):
  - `GET /api/health` → `200 {"status":"ok","mcp":{"connected":true}}` — the supervised
    MCP subprocess pool genuinely connects at runtime.
  - `GET /` → `200` once the frontend is built (404 before the build, by design).

## Steps

1. Create a new Space on huggingface.co → SDK: **Docker**, hardware: CPU Basic (free).
2. Push this repository to the Space, keeping the root `Dockerfile`.
3. The Space README must carry this frontmatter (Space copy only):

   ```yaml
   ---
   title: MCP Business Assistant
   emoji: 🛡️
   colorFrom: indigo
   colorTo: green
   sdk: docker
   app_port: 8000
   pinned: false
   ---
   ```

4. Space variables/secrets (Settings → Variables and secrets):
   - Secret: `APP_SECRET_KEY` — generate with
     `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
   - Variable: `DEMO_MODE=true` for a public demo (seeds documented demo accounts).
     Leave unset/false for any real deployment.
   - Optional: `LLM_PROVIDER=gemini` + secret `GEMINI_API_KEY` for live LLM answers;
     the default deterministic provider needs no key and is clearly labelled in the UI.
5. Data persistence: the app writes its SQLite DB to `/data`. HF free Spaces have
   ephemeral storage — the DB reseeds on restart, which is acceptable for a demo.
   For durable data use HF persistent storage (paid) or another host (Fly.io/Render
   with a volume) via the same Dockerfile / `docker-compose.yml`.
6. Verify after build: `<space-url>/api/health` returns
   `{"status":"ok","mcp":{"connected":true}}`.
