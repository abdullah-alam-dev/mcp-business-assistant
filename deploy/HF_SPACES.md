# Deploying MCP Business Assistant to Hugging Face Spaces (Docker)

Status: **deployed** at https://abdullah-code-mcp-business-assistant.hf.space (demo mode,
real Google Gemini via `LLM_PROVIDER=gemini` and a `GEMINI_API_KEY` Space secret). The live Space currently runs from the `hf-space` branch via a small
Gradio-SDK launcher (`app.py`) that installs `backend/requirements.lock` and serves the same
`app.api.app.create_app` FastAPI app; the Docker-SDK route below is the simpler alternative.
Free Spaces sleep when idle, so the first request after a pause can take ~45 s.

## Existing Dockerfile

- Multi-stage: Node 24 builds the React/TS frontend (`npm ci`, `vite build`); Python
  slim runtime installs from the pinned `backend/requirements.lock`.
- Non-root user (`appuser`, uid 10001), `VOLUME ["/data"]` for the SQLite database,
  built-in `HEALTHCHECK` against `/api/health`.
- It sets `PORT=8000`, so the HF Space must declare `app_port: 8000` (below).
- CI builds this image and smoke-tests `/api/health` on every push.

## Expected result

- `GET /api/health` → `200 {"status":"ok","mcp":{"connected":true}}` (the supervised
  MCP subprocess pool connects at runtime).
- `GET /` → `200` (the image serves the production frontend build).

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
   - Live AI (as on the public demo): variable `LLM_PROVIDER=gemini` + secret `GEMINI_API_KEY`.
     The fallback chain (`GEMINI_FALLBACK_MODELS`) has a sensible default. Without a key the app
     falls back to the deterministic provider, which needs no key and is clearly labelled in the UI.
   - Recommended behind HTTPS: `COOKIE_SECURE=true`.
5. Data persistence: the app writes its SQLite DB to `/data`. HF free Spaces have
   ephemeral storage — the DB reseeds on restart, which is acceptable for a demo.
   For durable data use HF persistent storage (paid) or another host (Fly.io/Render
   with a volume) via the same Dockerfile / `docker-compose.yml`.
6. Verify after build: `<space-url>/api/health` returns
   `{"status":"ok","mcp":{"connected":true}}`.
