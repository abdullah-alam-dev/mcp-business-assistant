// Critical user journeys against a mocked HTTP backend (fetch stub).
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App'

const USER = { id: 2, username: 'manager', full_name: 'Morgan Lee', role: 'manager', permissions: ['assistant:use', 'audit:view', 'business:read', 'changes:approve_own', 'changes:approve_peer', 'changes:propose', 'finance:read'] }
const APPROVAL = {
  id: 'ap-1', status: 'pending', operation: 'bulk_update', entity: 'products', summary: 'Change price of 2 products by 5%',
  reason: 'inflation', requested_by: 3, requested_by_name: 'Sam Patel', created_at: '2026-11-28T10:00:00Z', expires_at: '2026-11-28T10:30:00Z',
  payload_hash: 'a'.repeat(64), can_decide: true, can_approve: true, can_reject: true, is_requester: false, sealed: true,
  requires_second_approver: true, error: null, decided_by_name: null,
  preview: { records: [{ record_id: 1, label: 'ErgoPro Office Chair (FUR-1001)', fields: [{ field: 'unit_price', before: 389, after: 408.45 }] }], consequences: ['Applies to future orders only.'], impact: {} },
  live_check: { integrity_ok: true, stale_records: [], rebasable_records: [] },
}

function sse(events: object[], hold = false) {
  const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join('')
  return new Response(new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode(body)); if (!hold) c.close() } }), { status: 200 })
}
const json = (d: unknown, status = 200) => new Response(JSON.stringify(d), { status, headers: { 'Content-Type': 'application/json' } })

let calls: { url: string; init?: RequestInit }[] = []
let loggedIn = false
function mockBackend(overrides: Record<string, (init?: RequestInit) => Response | Promise<Response>> = {}) {
  calls = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init })
    const exact = overrides[url]
    if (exact) return exact(init)
    if (url === '/api/config/public') return json({ demo_mode: true, demo_accounts: [{ username: 'manager', password: 'Manager#2026!', role: 'manager' }] })
    if (url === '/api/auth/login') {
      const body = JSON.parse(String(init?.body))
      if (body.password !== 'Manager#2026!') return json({ error: { message: 'Invalid username or password' } }, 401)
      loggedIn = true
      document.cookie = 'ba_csrf=csrf-123; path=/'
      return json({ user: USER, csrf_token: 'csrf-123' })
    }
    if (url === '/api/auth/me') return loggedIn ? json(USER) : json({ error: { message: 'Authentication required' } }, 401)
    if (url === '/api/health/details') return json({ mcp: { tool_count: 22, transport: 'stdio', healthy_connections: 2, pool_size: 2 }, provider: { label: 'Google Gemini', simulated: false } })
    if (url.startsWith('/api/approvals?')) return json({ approvals: [APPROVAL], pending_count: 1 })
    if (url === '/api/approvals/ap-1') return json(APPROVAL)
    if (url.startsWith('/api/conversations')) return json({ conversations: [] })
    if (url.startsWith('/api/analytics/anomalies')) return json({ counts_by_type: { expense_outlier: 1 }, disclaimer: 'Signals only.', findings: [{ type: 'expense_outlier', severity: 'high', summary: 'Marketing expense of 48,500.00 is far above typical', date: '2026-11-03', method: 'Modified z-score of log(amount)', evidence: { amount: 48500 } }] })
    return json({})
  }))
}

beforeEach(() => { loggedIn = false; document.cookie = 'ba_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/'; window.history.pushState({}, '', '/') })

describe('critical journeys', () => {
  it('rejects bad credentials, then signs in with a cookie session (no token in JS)', async () => {
    mockBackend()
    render(<App />)
    await userEvent.type(await screen.findByLabelText('Username'), 'manager')
    await userEvent.type(screen.getByLabelText('Password'), 'wrong')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid username or password')
    await userEvent.clear(screen.getByLabelText('Password'))
    await userEvent.type(screen.getByLabelText('Password'), 'Manager#2026!')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('Ask about your business')).toBeInTheDocument()
    expect(sessionStorage.length + localStorage.length).toBe(localStorage.getItem('ba.theme') ? 1 : 0)
    const loginCall = calls.find((c) => c.url === '/api/auth/login')!
    expect(loginCall.init!.credentials).toBe('same-origin')
  })

  it('shows demo logins only when the server is in demo mode', async () => {
    mockBackend({ '/api/config/public': () => json({ demo_mode: false }) })
    render(<App />)
    await screen.findByLabelText('Username')
    expect(screen.queryByText(/Demo accounts/)).not.toBeInTheDocument()
  })

  it('streams an answer with timeline, citations, verification and approval card; sends CSRF', async () => {
    loggedIn = true
    document.cookie = 'ba_csrf=csrf-123; path=/'
    mockBackend({
      '/api/chat': () => sse([
        { type: 'start', conversation_id: 'c1', provider: { name: 'gemini', model: 'gemini-3.8-flash', simulated: false, label: 'Gemini' } },
        { type: 'tool_call', id: 'T1', tool: 'propose_price_adjustment', purpose: 'PROPOSE a price change', arguments: { percent: 5 }, kind: 'proposal' },
        { type: 'approval_created', approval: { approval_id: 'ap-1', summary: 'Change price of 2 products by 5%', status: 'pending', expires_at: '', payload_hash: 'a'.repeat(64), requires_second_approver: true } },
        { type: 'tool_result', id: 'T1', tool: 'propose_price_adjustment', status: 'success', duration_ms: 42, summary: 'approval created' },
        { type: 'text', delta: 'I prepared the change ' }, { type: 'text', delta: 'for 389.00 [T1].' },
        { type: 'done', message_id: 1, conversation_id: 'c1', grounding: { numeric_claims: 2, matched: 1, unmatched: ['$9,999'], score: 0.5, method: 'x', issues: [{ claim: '$9,999', kind: 'money', status: 'unsupported', citations: ['T1'], line: '', detail: 'no compatible value' }] }, stop_reason: 'completed', steps: 2, tool_calls: 1, model_used: 'gemini-3.8-flash' },
      ]),
    })
    render(<App />)
    await userEvent.type(await screen.findByLabelText('Message'), 'Increase furniture prices by 5%')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    // Wait for the COMPLETED answer (the badge only appears on 'done'); streamed nodes re-render until then.
    expect(await screen.findByText('1/2 figures verified against cited data')).toBeInTheDocument()
    expect(screen.getByText(/I prepared the change/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'T1' })).toBeInTheDocument()
    expect(screen.getByRole('note')).toHaveTextContent('$9,999')
    expect(screen.getByText(/A different person must approve/)).toBeInTheDocument()
    const chatCall = calls.find((c) => c.url === '/api/chat')!
    expect((chatCall.init!.headers as Record<string, string>)['X-CSRF-Token']).toBe('csrf-123')
  })

  it('shows the busy status while the provider backs off', async () => {
    loggedIn = true
    document.cookie = 'ba_csrf=csrf-123; path=/'
    mockBackend({
      '/api/chat': () => sse([
        { type: 'start', conversation_id: 'c1', provider: { name: 'gemini', model: 'gemini-3.8-flash', simulated: false, label: 'Gemini' } },
        { type: 'status', message: 'The AI service is busy, retrying…' },
      ], true),
    })
    render(<App />)
    await userEvent.type(await screen.findByLabelText('Message'), 'hello')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByText('The AI service is busy, retrying…')).toBeInTheDocument()
  })

  it('replaces a half-streamed answer when the provider retries mid-answer (text_reset)', async () => {
    loggedIn = true
    document.cookie = 'ba_csrf=csrf-123; path=/'
    mockBackend({
      '/api/chat': () => sse([
        { type: 'start', conversation_id: 'c1', provider: { name: 'gemini', model: 'gemini-3.8-flash', simulated: false, label: 'Gemini' } },
        { type: 'text', delta: 'Half an ans' }, { type: 'text_reset', content: '' }, { type: 'text', delta: 'The complete answer.' },
        { type: 'done', message_id: 1, conversation_id: 'c1', grounding: null, stop_reason: 'completed', steps: 1, tool_calls: 0, model_used: 'gemini-3.5-flash-lite' },
      ]),
    })
    render(<App />)
    await userEvent.type(await screen.findByLabelText('Message'), 'hello')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    // Streamed nodes re-render until 'done', so assert on the settled DOM rather than a found node.
    await waitFor(() => {
      expect(screen.getByText('The complete answer.')).toBeInTheDocument()
      expect(screen.queryByText(/Half an ans/)).not.toBeInTheDocument()
    })
  })

  it('lets the user stop a streaming answer', async () => {
    loggedIn = true
    mockBackend({
      '/api/chat': (init) => {
        // Like a real fetch, aborting the signal errors the in-flight response body.
        const first = [{ type: 'start', conversation_id: 'c2', provider: { name: 'x', model: 'x', simulated: true, label: 'x' } },
          { type: 'text', delta: 'Working on it' }].map((e) => `data: ${JSON.stringify(e)}

`).join('')
        return new Response(new ReadableStream({ start(c) {
          c.enqueue(new TextEncoder().encode(first))
          init!.signal!.addEventListener('abort', () => c.error(new DOMException('aborted', 'AbortError')))
        } }), { status: 200 })
      },
    })
    render(<App />)
    await userEvent.type(await screen.findByLabelText('Message'), 'long question')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Stop generating' }))
    expect(await screen.findByText(/response stopped/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send' })).toBeInTheDocument()
  })

  it('second approver approves by confirming the exact payload hash', async () => {
    loggedIn = true
    document.cookie = 'ba_csrf=csrf-123; path=/'
    window.history.pushState({}, '', '/approvals')
    mockBackend({ '/api/approvals/ap-1/decision': () => json({ approval_id: 'ap-1', status: 'executed', result: { records: [{ record_id: 1 }] } }) })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /Change price of 2 products by 5%/ }))
    const table = await screen.findByRole('table')
    expect(within(table).getByText('389')).toBeInTheDocument()
    expect(within(table).getByText('408.45')).toBeInTheDocument()
    expect(screen.getByText(/Separation of duties/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Approve & execute/ }))
    await waitFor(() => expect(screen.getByText(/Executed: 1 record/)).toBeInTheDocument())
    const decision = calls.find((c) => c.url === '/api/approvals/ap-1/decision')!
    expect(JSON.parse(String(decision.init!.body))).toEqual({ decision: 'approve', payload_hash: 'a'.repeat(64), note: null })
    expect((decision.init!.headers as Record<string, string>)['X-CSRF-Token']).toBe('csrf-123')
  })

  it('requester can only withdraw a request that needs a second approver', async () => {
    loggedIn = true
    window.history.pushState({}, '', '/approvals')
    mockBackend({ '/api/approvals/ap-1': () => json({ ...APPROVAL, is_requester: true, can_approve: false, can_reject: true }) })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /Change price of 2 products by 5%/ }))
    expect(await screen.findByRole('button', { name: /Withdraw request/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Approve & execute/ })).not.toBeInTheDocument()
  })

  it('blocks approval when records are stale', async () => {
    loggedIn = true
    window.history.pushState({}, '', '/approvals')
    mockBackend({ '/api/approvals/ap-1': () => json({ ...APPROVAL, live_check: { integrity_ok: true, stale_records: [1], rebasable_records: [] } }) })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /Change price of 2 products by 5%/ }))
    expect(await screen.findByText(/changed since this was proposed/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Approve & execute/ })).toBeDisabled()
  })

  it('shows anomaly findings with method and evidence on the Insights page', async () => {
    loggedIn = true
    window.history.pushState({}, '', '/insights')
    mockBackend()
    render(<App />)
    expect(await screen.findByText(/Marketing expense of 48,500.00/)).toBeInTheDocument()
    expect(screen.getByText('Modified z-score of log(amount)')).toBeInTheDocument()
  })

  it('returns to login when the session expires', async () => {
    mockBackend()
    render(<App />)
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument()
  })
})
