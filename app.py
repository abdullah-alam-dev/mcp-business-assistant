#!/usr/bin/env python3
"""Hugging Face (Gradio SDK, ZeroGPU) Space launcher v2 for the MCP
Business Assistant.

Why v2: (a) v1's sentinel import check passed against the HF image's
preinstalled-but-different `mcp` package, so the repo's pinned
requirements.lock was never installed and the app died with
"cannot import name 'Client' from 'mcp'"; (b) ZeroGPU kills any Space
whose startup registers no @spaces.GPU function, so the bare FastAPI app
cannot be served directly.

This launcher (1) makes sure the app files are present (local files
preferred, else it downloads the `hf-space` branch of the public GitHub
repo), (2) sets the demo environment defaults BEFORE any project code is
imported, (3) ALWAYS pip-installs the project's pinned requirements
(backend/requirements.lock, fallback backend/requirements.txt), (4) builds
the real FastAPI app through the project's own factory
(app.api.app.create_app with app.config.get_settings — the same objects
`python -m app.api.app` uses, so the lifespan still runs DB
migrations/seeding and connects the MCP subprocess pool), mounts a minimal
Gradio Blocks app carrying one @spaces.GPU no-op function onto it at
/gradio, and (5) serves the combined app with uvicorn on 0.0.0.0:7860.

Top-level imports are stdlib-only so pip can freely (re)install every
third-party package before any of them is imported in this process.
"""

import os
import secrets
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

REPO = "mcp-business-assistant"
BRANCH = "hf-space"
ZIP_URL = f"https://github.com/abdullah-alam-dev/{REPO}/archive/refs/heads/{BRANCH}.zip"
PORT = 7860
MOUNT_PATH = "/gradio"


def app_root() -> Path:
    here = Path(__file__).resolve().parent
    if (here / "backend" / "app").is_dir() and (here / "frontend" / "dist").is_dir():
        return here
    dest = Path(tempfile.mkdtemp(prefix="mcp-space-"))
    archive = dest / "repo.zip"
    print(f"[launcher] app files not found locally; downloading {ZIP_URL}", flush=True)
    urllib.request.urlretrieve(ZIP_URL, archive)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(dest)
    return dest / f"{REPO}-{BRANCH}"


def install_deps(root: Path) -> None:
    # Always install the pinned requirements — never trust the base
    # image's preinstalled package versions (see docstring).
    backend = root / "backend"
    req = backend / "requirements.lock"
    if not req.is_file():
        req = backend / "requirements.txt"
    print(f"[launcher] installing dependencies from {req}", flush=True)
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "-r", str(req)])


def build_combined(fastapi_app):
    """Mount a minimal Gradio app with one @spaces.GPU no-op onto the API."""
    import gradio as gr
    import spaces

    @spaces.GPU(duration=10)
    def _zero_gpu_noop(text: str) -> str:
        return text

    with gr.Blocks() as demo:
        gr.Markdown("ZeroGPU registration endpoint — the demo itself is the API app at `/`.")
        _in = gr.Textbox(label="Input")
        _out = gr.Textbox(label="Output")
        gr.Button("Run").click(_zero_gpu_noop, inputs=_in, outputs=_out)

    combined = gr.mount_gradio_app(fastapi_app, demo, path=MOUNT_PATH)
    # The API app registers a `/{path:path}` SPA catch-all; a Starlette
    # Mount only matches its own prefix, so moving the Gradio mount to
    # the front keeps /gradio reachable and changes nothing else.
    routes = combined.router.routes
    for i, route in enumerate(routes):
        if type(route).__name__ == "Mount" and getattr(route, "path", None) == MOUNT_PATH:
            routes.insert(0, routes.pop(i))
            break
    return combined


def main() -> None:
    root = app_root()
    backend = root / "backend"

    # Environment defaults must be set before app.config is imported.
    env = os.environ
    env["HOST"] = "0.0.0.0"
    env["PORT"] = str(PORT)
    env.setdefault("DATABASE_PATH", "/tmp/business.db")
    env.setdefault("DEMO_MODE", "true")
    env.setdefault("LLM_PROVIDER", "deterministic")
    env.setdefault("COOKIE_SECURE", "false")
    if not env.get("APP_SECRET_KEY"):
        env["APP_SECRET_KEY"] = secrets.token_urlsafe(48)

    install_deps(root)
    os.chdir(backend)
    sys.path.insert(0, str(backend))

    import uvicorn

    from app.api.app import configure_logging, create_app
    from app.config import get_settings

    # Exactly what `python -m app.api.app` (app.api.app.main) does, except
    # the served object is the Gradio-mounted app and host/port are the
    # Space's. create_app's lifespan performs DB init and MCP connect.
    settings = get_settings()
    configure_logging(settings.log_level)
    combined = build_combined(create_app(settings))
    print(f"[launcher] starting MCP Business Assistant on 0.0.0.0:{PORT} (cwd={backend})", flush=True)
    uvicorn.run(combined, host="0.0.0.0", port=PORT, log_config=None)


if __name__ == "__main__":
    main()
