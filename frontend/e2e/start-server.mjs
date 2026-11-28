// Starts the real API (serving frontend/dist) on a temporary copy of the business database.
import { spawn } from 'node:child_process'
import { copyFileSync, mkdtempSync, existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const backend = resolve(import.meta.dirname, '../../backend')
const dir = mkdtempSync(join(tmpdir(), 'ba-e2e-'))
const db = join(dir, 'business.db')
const src = join(backend, 'data', 'business.db')
if (existsSync(src)) copyFileSync(src, db)
const py = join(backend, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const child = spawn(py, ['-m', 'app.api.app'], {
  cwd: backend, stdio: 'inherit',
  env: { ...process.env, DATABASE_PATH: db, LLM_PROVIDER: 'deterministic', DEMO_MODE: 'true', PORT: process.env.E2E_PORT,
         LOG_LEVEL: 'WARNING', LOGIN_RATE_LIMIT_PER_MINUTE: '1000', LOGIN_IP_RATE_LIMIT_PER_MINUTE: '1000',
         CHAT_RATE_LIMIT_PER_MINUTE: '1000' },
})
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { child.kill(); process.exit(0) })
child.on('exit', (code) => process.exit(code ?? 0))
