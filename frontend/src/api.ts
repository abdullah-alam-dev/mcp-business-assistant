// Typed API client. Authentication uses an HttpOnly SameSite=Strict session cookie that
// JavaScript cannot read; state-changing requests echo the CSRF token (double-submit cookie).

export type User = { id: number; username: string; full_name: string; role: 'admin' | 'manager' | 'viewer'; permissions: string[]; demo_mode?: boolean }

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) { super(message); this.status = status }
}

let onUnauthorized: () => void = () => {}
export const setUnauthorizedHandler = (fn: () => void) => { onUnauthorized = fn }

export function csrfToken(): string | null {
  const m = document.cookie.match(/(?:^|;\s*)ba_csrf=([^;]+)/)
  return m ? decodeURIComponent(m[1]) : null
}

function headers(method: string, extra?: HeadersInit): HeadersInit {
  const h: Record<string, string> = { 'Content-Type': 'application/json' }
  const csrf = csrfToken()
  if (method !== 'GET' && csrf) h['X-CSRF-Token'] = csrf
  return { ...h, ...(extra as Record<string, string>) }
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? 'GET').toUpperCase()
  const res = await fetch(`/api${path}`, { ...init, credentials: 'same-origin', headers: headers(method, init.headers) })
  if (!res.ok) {
    let msg = `Request failed (${res.status})`
    try { msg = (await res.json()).error?.message ?? msg } catch { /* non-JSON */ }
    if (res.status === 401 && path !== '/auth/login') onUnauthorized()
    throw new ApiError(res.status, msg)
  }
  return res.json()
}

export type Approval = { approval_id: string; summary: string; status: string; expires_at: string; payload_hash: string; requires_second_approver?: boolean }

export type ChatEvent =
  | { type: 'start'; conversation_id: string; provider: { name: string; model: string; simulated: boolean; label: string } }
  | { type: 'text'; delta: string }
  | { type: 'text_reset'; content: string }
  | { type: 'status'; message: string }
  | { type: 'tool_call'; id: string; tool: string; purpose: string | null; arguments: unknown; kind: string }
  | { type: 'tool_result'; id: string; tool: string; status: string; duration_ms: number; summary?: string; error?: string; result_preview?: any; purpose?: string | null; arguments?: unknown }
  | { type: 'approval_created'; approval: Approval }
  | { type: 'error'; message: string }
  | { type: 'done'; message_id: number; conversation_id: string; grounding: Grounding | null; stop_reason: string; steps: number; tool_calls: number; model_used?: string }

export type GroundingIssue = { claim: string; kind: string; status: string; citations: string[]; line: string; detail: string }
export type Grounding = {
  numeric_claims: number; matched: number; unmatched: string[]; score: number | null; method: string
  verified?: number; approximate?: number; derived?: number; misattributed?: number; unsupported?: number; context?: number
  issues?: GroundingIssue[]
}

/** POST /api/chat and parse the Server-Sent Events stream incrementally. Abort via ``signal``. */
export async function streamChat(message: string, conversationId: string | null, onEvent: (e: ChatEvent) => void, signal?: AbortSignal) {
  const res = await fetch('/api/chat', {
    method: 'POST', signal, credentials: 'same-origin', headers: headers('POST'),
    body: JSON.stringify({ message, conversation_id: conversationId }),
  })
  if (!res.ok || !res.body) {
    let msg = `Chat failed (${res.status})`
    try { msg = (await res.json()).error?.message ?? msg } catch { /* ignore */ }
    if (res.status === 401) onUnauthorized()
    throw new ApiError(res.status, msg)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let idx
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const chunk = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      for (const line of chunk.split('\n')) {
        if (line.startsWith('data: ')) onEvent(JSON.parse(line.slice(6)))
      }
    }
  }
}

export const money = (v: number | null | undefined) =>
  v == null ? '—' : v.toLocaleString(undefined, { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })
export const money2 = (v: number | null | undefined) =>
  v == null ? '—' : v.toLocaleString(undefined, { style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: 2 })
export const pct = (v: number | null | undefined) => (v == null ? '—' : `${v > 0 ? '+' : ''}${v.toFixed(1)}%`)
export const fmtDate = (s?: string | null) => (s ? new Date(s).toLocaleString() : '—')
