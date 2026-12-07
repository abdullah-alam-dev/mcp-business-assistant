#!/usr/bin/env python3
"""HF ZeroGPU Space launcher v3 for the MCP Business Assistant."""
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
    print(f"[launcher] downloading {ZIP_URL}", flush=True)
    urllib.request.urlretrieve(ZIP_URL, archive)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(dest)
    return dest / f"{REPO}-{BRANCH}"

def main() -> None:
    root = app_root()
    backend = root / "backend"
    env = os.environ
    env["HOST"] = "0.0.0.0"
    env["PORT"] = PORT
    env.setdefault("DATABASE_PATH", "/tmp/business.db")
    env.setdefault("DEMO_MODE", "true")
    env.setdefault("LLM_PROVIDER", "deterministic")
    env.setdefault("COOKIE_SECURE", "false")
    if not env.get("APP_SECRET_KEY"):
        env["APP_SECRET_KEY"] = secrets.token_urlsafe(48)
    req = backend / "requirements.lock"
    if not req.is_file():
        req = backend / "requirements.txt"
    print(f"[launcher] installing dependencies from {req}", flush=True)
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "-r", str(req)])
    try:
        import spaces

        @spaces.GPU(duration=10)
        def _gpu_noop(text: str) -> str:
            return text

        print(f"[launcher] GPU registration call -> {_gpu_noop('ok')!r}", flush=True)
    except Exception as exc:
        print(f"[launcher] GPU registration skipped: {exc!r}", flush=True)
    os.chdir(backend)
    cmd = [sys.executable, "-m", "app.api.app"]
    print(f"[launcher] starting MCP Business Assistant: {' '.join(cmd)} (cwd={backend})", flush=True)
    os.execvpe(cmd[0], cmd, env)

if __name__ == "__main__":
    main()
