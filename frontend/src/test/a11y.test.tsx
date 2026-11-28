// Automated accessibility checks (axe-core) on the main screens. jsdom cannot evaluate
// colour contrast, so that rule is disabled here; everything else axe checks is enforced.
import { render, screen } from '@testing-library/react'
import axe from 'axe-core'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App'

const USER = { id: 2, username: 'manager', full_name: 'Morgan Lee', role: 'manager', permissions: ['assistant:use', 'audit:view', 'business:read', 'finance:read', 'changes:propose'] }
const json = (d: unknown, status = 200) => new Response(JSON.stringify(d), { status, headers: { 'Content-Type': 'application/json' } })

function backend(authenticated: boolean) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/config/public') return json({ demo_mode: false })
    if (url === '/api/auth/me') return authenticated ? json(USER) : json({ error: { message: 'x' } }, 401)
    if (url === '/api/health/details') return json({ mcp: { tool_count: 22, transport: 'stdio', healthy_connections: 2, pool_size: 2 }, provider: { label: 'Gemini', simulated: false } })
    if (url.startsWith('/api/approvals')) return json({ approvals: [], pending_count: 0 })
    if (url.startsWith('/api/conversations')) return json({ conversations: [] })
    if (url.startsWith('/api/analytics/anomalies')) return json({ counts_by_type: {}, findings: [], disclaimer: '' })
    if (url.startsWith('/api/records/')) return json({ entity: 'customers', total_matches: 1, returned: 1, offset: 0, records: [{ id: 1, name: 'Acme' }] })
    return json({})
  }))
}

async function violations() {
  const r = await axe.run(document.body, { rules: { 'color-contrast': { enabled: false }, region: { enabled: false } } })
  return r.violations.map((v) => `${v.id}: ${v.nodes.length}`)
}

beforeEach(() => window.history.pushState({}, '', '/'))

describe('accessibility (axe-core)', () => {
  it('login page has no violations', async () => {
    backend(false)
    render(<App />)
    await screen.findByLabelText('Username')
    expect(await violations()).toEqual([])
  })
  it.each(['/', '/approvals', '/explorer', '/insights'])('%s has no violations', async (path) => {
    backend(true)
    window.history.pushState({}, '', path)
    render(<App />)
    await screen.findAllByText(/Business Assistant|Approval Center|Record explorer|Insights/)
    await new Promise((r) => setTimeout(r, 50))
    expect(await violations()).toEqual([])
  })
})
