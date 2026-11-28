# Frontend

React 19 + TypeScript + Tailwind 4 + Vite. See the [root README](../README.md).

```bash
npm ci
npm run dev          # http://localhost:5173 (proxies /api to :8000)
npx vitest run       # unit + accessibility tests
npx playwright test  # real-browser E2E (starts the real backend on a temp DB copy)
```
