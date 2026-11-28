"""Load / latency test against a REAL uvicorn server (stdio MCP pool, deterministic provider,
temporary DB copy). Measures p50/p95/max per endpoint under concurrent users.

Usage: python scripts/load_test.py [users] [rounds]
"""

from __future__ import annotations

import asyncio
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
PORT = 8765
PASSWORDS = {"manager": "Manager#2026!", "viewer": "Viewer#2026!", "admin": "Admin#2026!"}
QUESTIONS = ["Which customers have the highest outstanding balances?", "Identify products that require restocking.",
             "Why did our profit decrease this month?", "Find customers whose payments are more than 30 days overdue."]


async def user(i: int, rounds: int, lat: dict[str, list[float]], errors: list[str]) -> None:
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=60) as c:
        name = ["manager", "viewer", "admin"][i % 3]
        r = await c.post("/api/auth/login", json={"username": name, "password": PASSWORDS[name], "token_mode": True})
        if r.status_code != 200:
            errors.append(f"login {r.status_code}")
            return
        h = {"Authorization": f"Bearer {r.json()['token']}"}
        for k in range(rounds):
            for label, req in (("dashboard", lambda: c.get("/api/dashboard", headers=h)),
                               ("records", lambda: c.get("/api/records/invoices?limit=25&sort_by=outstanding", headers=h)),
                               ("chat", lambda: c.post("/api/chat", json={"message": QUESTIONS[(i + k) % 4]}, headers=h))):
                t0 = time.perf_counter()
                resp = await req()
                body = resp.text
                lat[label].append((time.perf_counter() - t0) * 1000)
                if resp.status_code != 200 or (label == "chat" and '"type": "done"' not in body):
                    errors.append(f"{label} {resp.status_code}")


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


async def main() -> None:
    users = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    tmp = Path(tempfile.mkdtemp())
    db = tmp / "load.db"
    src = BACKEND / "data" / "business.db"
    if src.exists():
        shutil.copy(src, db)
    env = {**os.environ, "DATABASE_PATH": str(db), "LLM_PROVIDER": "deterministic", "PORT": str(PORT),
           "CHAT_RATE_LIMIT_PER_MINUTE": "100000", "LOGIN_RATE_LIMIT_PER_MINUTE": "100000",
           "LOGIN_IP_RATE_LIMIT_PER_MINUTE": "100000", "LOG_LEVEL": "WARNING", "DEMO_MODE": "true",
           "MAX_SESSIONS_PER_USER": "1000"}
    proc = subprocess.Popen([sys.executable, "-m", "app.api.app"], cwd=BACKEND, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            for _ in range(120):
                try:
                    if (await c.get(f"http://127.0.0.1:{PORT}/api/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
        lat: dict[str, list[float]] = {"dashboard": [], "records": [], "chat": []}
        errors: list[str] = []
        t0 = time.perf_counter()
        await asyncio.gather(*(user(i, rounds, lat, errors) for i in range(users)))
        wall = time.perf_counter() - t0
        total = sum(len(v) for v in lat.values())
        print(f"users={users} rounds={rounds} requests={total} wall={wall:.1f}s throughput={total / wall:.1f} req/s "
              f"errors={len(errors)}")
        for k, v in lat.items():
            print(f"{k:10s} n={len(v):4d} p50={statistics.median(v):7.0f}ms p95={pct(v, 95):7.0f}ms max={max(v):7.0f}ms")
        if errors:
            print("sample errors:", errors[:5])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    asyncio.run(main())
