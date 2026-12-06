#!/usr/bin/env python3
"""Hugging Face (Gradio SDK) Space launcher for the MCP Business Assistant.

The Space serves this repo's files; this launcher makes sure the Python
dependencies and the prebuilt frontend are present, sets demo-friendly
environment defaults, then runs the real API server (python -m app.api.app,
from backend/) on port 7860 in the foreground. If the app files are somehow
missing next to this file, it downloads the `hf-space` branch of the public
GitHub repo and runs from there instead.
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
PORT = "7860"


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


def ensure_deps(root: Path) -> None:
    try:
        import fastapi  # noqa: F401
        import httpx  # noqa: F401
        import mcp  # noqa: F401
        import pydantic_settings  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        backend = root / "backend"
        req = backend / "requirements.lock"
        if not req.is_file():
            req = backend / "requirements.txt"
        print(f"[launcher] installing dependencies from {req}", flush=True)
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "-q", "-r", str(req)]
        )


def main() -> None:
    root = app_root()
    ensure_deps(root)
    env = os.environ
    env["HOST"] = "0.0.0.0"
    env["PORT"] = PORT
    env.setdefault("DATABASE_PATH", "/tmp/business.db")
    env.setdefault("DEMO_MODE", "true")
    env.setdefault("LLM_PROVIDER", "deterministic")
    env.setdefault("COOKIE_SECURE", "false")
    if not env.get("APP_SECRET_KEY"):
        env["APP_SECRET_KEY"] = secrets.token_urlsafe(48)
    backend = root / "backend"
    os.chdir(backend)
    cmd = [sys.executable, "-m", "app.api.app"]
    print(f"[launcher] starting MCP Business Assistant: {' '.join(cmd)} (cwd={backend})", flush=True)
    os.execvpe(cmd[0], cmd, env)


if __name__ == "__main__":
    main()
