import { useState } from 'react'
import { ShieldAlert, ShieldCheck } from 'lucide-react'
import { fmtDate } from '../api'
import { useAuth } from '../auth'
import { useApi } from '../hooks'
import { Badge, Card, Empty, ErrorState, Spinner, cx, statusTone } from '../components/ui'

export default function Audit() {
  const { can } = useAuth()
  const [tab, setTab] = useState(can('audit:view') ? 'audit' : 'tools')
  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 md:p-6">
      <div><h1 className="text-xl font-semibold">Audit & operation history</h1><p className="text-sm text-slate-500">Tamper-evident audit trail and every MCP tool execution.</p></div>
      <div className="flex gap-1">
        {can('audit:view') && <button className={cx('btn-ghost', tab === 'audit' && 'bg-slate-200 dark:bg-slate-800')} onClick={() => setTab('audit')}>Audit log</button>}
        <button className={cx('btn-ghost', tab === 'tools' && 'bg-slate-200 dark:bg-slate-800')} onClick={() => setTab('tools')}>MCP tool executions</button>
      </div>
      {tab === 'audit' ? <AuditLog /> : <ToolHistory />}
    </div>
  )
}

function AuditLog() {
  const [action, setAction] = useState('')
  const log = useApi<any>(`/audit?limit=200${action ? `&action=${encodeURIComponent(action)}` : ''}`)
  const chain = useApi<any>('/audit/verify')
  return (
    <Card title="Audit log" actions={chain.data && (
      <span className={cx('flex items-center gap-1 text-xs', chain.data.valid ? 'text-emerald-600' : 'text-rose-600')}>
        {chain.data.valid ? <ShieldCheck className="h-4 w-4" /> : <ShieldAlert className="h-4 w-4" />}
        Hash chain {chain.data.valid ? 'verified' : `BROKEN at #${chain.data.first_invalid_id}`} ({chain.data.entries_checked} entries)
      </span>)}>
      <div className="mb-3 flex flex-wrap gap-1">
        {['', 'approval.', 'record.', 'auth.', 'mcp.'].map((a) => <button key={a} className={cx('btn-ghost text-xs', action === a && 'bg-slate-200 dark:bg-slate-800')} onClick={() => setAction(a)}>{a || 'all'}</button>)}
      </div>
      {log.loading && !log.data && <Spinner />}
      {log.error && <ErrorState message={log.error} />}
      {log.data?.entries.length === 0 && <Empty title="No audit entries" />}
      {log.data && log.data.entries.length > 0 && (
        <div className="overflow-x-auto"><table className="w-full text-left text-xs">
          <thead className="text-slate-500"><tr><th className="py-2">Time</th><th>Actor</th><th>Action</th><th>Entity</th><th>Details</th><th>Hash</th></tr></thead>
          <tbody className="divide-y divide-slate-100 dark:divide-slate-800">{log.data.entries.map((e: any) => (
            <tr key={e.id} className="align-top">
              <td className="whitespace-nowrap py-1.5 pr-2">{fmtDate(e.ts)}</td>
              <td className="whitespace-nowrap pr-2">{e.actor_username ?? '—'} <Badge tone={e.actor_type === 'ai' ? 'blue' : e.actor_type === 'human' ? 'green' : 'gray'}>{e.actor_type}</Badge></td>
              <td className="whitespace-nowrap pr-2 font-mono">{e.action}</td>
              <td className="whitespace-nowrap pr-2">{e.entity ?? ''}{e.entity_id ? ` #${e.entity_id}` : ''}</td>
              <td className="max-w-md pr-2"><code className="line-clamp-2 break-all text-[11px] text-slate-500">{JSON.stringify(e.details)}</code></td>
              <td className="font-mono text-[10px] text-slate-400">{e.entry_hash.slice(0, 10)}</td>
            </tr>))}</tbody>
        </table></div>
      )}
    </Card>
  )
}

function ToolHistory() {
  const { data, error, loading } = useApi<any>('/tool-executions?limit=200')
  if (loading && !data) return <Spinner />
  if (error) return <ErrorState message={error} />
  if (!data?.executions.length) return <Card><Empty title="No tool executions yet" hint="Ask the assistant a question." /></Card>
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {data.stats.slice(0, 8).map((s: any) => (
          <div key={s.tool_name} className="card p-3 text-xs"><p className="font-mono font-semibold">{s.tool_name}</p>
            <p className="mt-1 text-slate-500">{s.n} calls · {s.ok} ok · {s.denied} denied · avg {s.avg_ms} ms</p></div>
        ))}
      </div>
      <Card title="Recent executions">
        <div className="overflow-x-auto"><table className="w-full text-left text-xs">
          <thead className="text-slate-500"><tr><th className="py-2">Time</th><th>User</th><th>Tool</th><th>Status</th><th>Duration</th><th>Arguments</th><th>Result / error</th></tr></thead>
          <tbody className="divide-y divide-slate-100 dark:divide-slate-800">{data.executions.map((e: any) => (
            <tr key={e.id} className="align-top">
              <td className="whitespace-nowrap py-1.5 pr-2">{fmtDate(e.created_at)}</td><td className="pr-2">{e.username}</td>
              <td className="pr-2 font-mono">{e.tool_name}</td><td className="pr-2"><Badge tone={statusTone(e.status)}>{e.status}</Badge></td>
              <td className="pr-2">{e.duration_ms} ms</td>
              <td className="max-w-xs pr-2"><code className="line-clamp-2 break-all text-[11px] text-slate-500">{JSON.stringify(e.arguments)}</code></td>
              <td className="max-w-xs">{e.error ? <span className="text-rose-600">{e.error}</span> : e.result_summary}</td>
            </tr>))}</tbody>
        </table></div>
      </Card>
    </div>
  )
}
