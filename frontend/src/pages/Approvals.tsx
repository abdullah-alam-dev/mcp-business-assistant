import { useState } from 'react'
import { AlertTriangle, ArrowRight, CheckCircle2, Clock, Loader2, ShieldCheck, XCircle } from 'lucide-react'
import { api, fmtDate } from '../api'
import { useApi } from '../hooks'
import { Badge, Card, Empty, ErrorState, Spinner, cx, statusTone } from '../components/ui'

const FILTERS = ['pending', 'executed', 'rejected', 'failed', 'expired', ''] as const
const show = (v: unknown) => (v === null || v === undefined || v === '' ? '∅' : typeof v === 'number' ? v.toLocaleString() : String(v))

export default function Approvals({ onChange }: { onChange?: () => void }) {
  const [filter, setFilter] = useState<string>('pending')
  const list = useApi<{ approvals: any[] }>(`/approvals${filter ? `?status=${filter}` : ''}`)
  const [selected, setSelected] = useState<string | null>(null)
  return (
    <div className="mx-auto grid max-w-7xl gap-4 p-4 md:p-6 lg:grid-cols-5">
      <div className="space-y-3 lg:col-span-2">
        <div><h1 className="text-xl font-semibold">Approval Center</h1><p className="text-sm text-slate-500">Every data change proposed by the assistant waits here for a human decision.</p></div>
        <div className="flex flex-wrap gap-1">
          {FILTERS.map((f) => <button key={f || 'all'} onClick={() => { setFilter(f); setSelected(null) }} className={cx('btn-ghost text-xs capitalize', filter === f && 'bg-slate-200 dark:bg-slate-800')}>{f || 'all'}</button>)}
        </div>
        {list.loading && <Spinner />}
        {list.error && <ErrorState message={list.error} onRetry={list.reload} />}
        {list.data && list.data.approvals.length === 0 && <Empty title={`No ${filter || ''} requests`} hint="Ask the assistant to change something, e.g. “Increase Furniture prices by 5%”." />}
        <ul className="space-y-2">
          {list.data?.approvals.map((a) => (
            <li key={a.id}>
              <button onClick={() => setSelected(a.id)} className={cx('card w-full p-3 text-left hover:border-indigo-400', selected === a.id && 'border-indigo-500 ring-2 ring-indigo-200 dark:ring-indigo-900')}>
                <div className="flex items-center justify-between gap-2"><span className="text-sm font-medium">{a.summary}</span><Badge tone={statusTone(a.status)}>{a.status}</Badge></div>
                <p className="mt-1 text-xs text-slate-500">{a.operation} · {a.entity} · by {a.requested_by_name} · {fmtDate(a.created_at)}</p>
                {a.requires_second_approver && a.status === 'pending' && <p className="mt-1 text-xs text-indigo-600">{a.is_requester ? 'Waiting for a second approver' : 'Your review is requested (second approver)'}</p>}
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="lg:col-span-3">
        {selected ? <Detail key={selected} id={selected} onDecided={() => { list.reload(); onChange?.() }} /> : <Card><Empty title="Select a request" hint="Review the exact before-and-after values, consequences and projected impact." /></Card>}
      </div>
    </div>
  )
}

function Detail({ id, onDecided }: { id: string; onDecided: () => void }) {
  const { data: a, error, loading, reload } = useApi<any>(`/approvals/${id}`)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [result, setResult] = useState<{ ok: boolean; msg: string } | null>(null)
  if (loading && !a) return <Spinner />
  if (error) return <ErrorState message={error} onRetry={reload} />
  if (!a) return null
  const live = a.live_check
  const stale = live?.stale_records?.length > 0
  const blocked = !live?.integrity_ok || stale || !a.sealed

  async function decide(decision: 'approve' | 'reject') {
    setBusy(decision); setResult(null)
    try {
      // The payload hash binds this decision to exactly the change set displayed here.
      const r = await api<any>(`/approvals/${id}/decision`, { method: 'POST', body: JSON.stringify({ decision, payload_hash: a.payload_hash, note: note || null }) })
      setResult({ ok: true, msg: r.status === 'executed' ? `Executed: ${r.result.records.length} record(s) updated atomically.` : 'Request rejected. No data was changed.' })
    } catch (e: any) {
      setResult({ ok: false, msg: e.message })
    } finally {
      setBusy(null); reload(); onDecided()
    }
  }

  return (
    <Card title={<span className="flex items-center gap-2">{a.summary}<Badge tone={statusTone(a.status)}>{a.status}</Badge></span>}>
      <div className="space-y-4 text-sm">
        <div className="grid gap-2 text-xs text-slate-600 sm:grid-cols-2 dark:text-slate-400">
          <p>Requested by <b>{a.requested_by_name}</b> via AI assistant</p>
          <p className="flex items-center gap-1"><Clock className="h-3 w-3" />Expires {fmtDate(a.expires_at)}</p>
          {a.reason && <p className="sm:col-span-2">Reason: <i>{a.reason}</i></p>}
          {a.decided_by_name && <p>Decided by <b>{a.decided_by_name}</b> at {fmtDate(a.decided_at)}</p>}
        </div>
        {live && (
          <div className={cx('flex items-start gap-2 rounded-lg p-3 text-xs', blocked ? 'bg-rose-50 text-rose-800 dark:bg-rose-950/40 dark:text-rose-300' : 'bg-emerald-50 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300')}>
            {blocked ? <AlertTriangle className="h-4 w-4" /> : <ShieldCheck className="h-4 w-4" />}
            <div>
              {!live.integrity_ok ? <p>Integrity check failed: {live.error}</p> : stale ? <p>Records {live.stale_records.join(', ')} changed since this was proposed — approval will be refused (stale state).</p> : <p>Signature verified · records unchanged since proposal{live.rebasable_records?.length ? ` (records ${live.rebasable_records.join(', ')} changed in unrelated fields — safe to apply)` : ''}.</p>}
              {a.requires_second_approver && <p className="mt-1">Separation of duties: a person other than the requester must approve.</p>}
              <p className="mt-1 font-mono opacity-70">payload sha256 {a.payload_hash.slice(0, 16)}…</p>
            </div>
          </div>
        )}
        <div>
          <h3 className="mb-2 font-semibold">Affected records ({a.preview.records.length})</h3>
          <div className="max-h-80 overflow-auto rounded-lg border border-slate-200 dark:border-slate-700">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-slate-50 dark:bg-slate-800"><tr><th className="p-2">Record</th><th className="p-2">Field</th><th className="p-2">Before</th><th /><th className="p-2">After</th></tr></thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                {a.preview.records.flatMap((r: any) => r.fields.map((f: any, i: number) => (
                  <tr key={`${r.record_id}-${f.field}`}>
                    <td className="p-2">{i === 0 ? <>{r.label}{r.record_id && <span className="text-slate-400"> #{r.record_id}</span>}</> : ''}</td>
                    <td className="p-2 font-mono">{f.field}</td>
                    <td className="p-2 text-rose-700 line-through decoration-rose-300 dark:text-rose-400">{show(f.before)}</td>
                    <td><ArrowRight className="h-3 w-3 text-slate-400" /></td>
                    <td className="p-2 font-medium text-emerald-700 dark:text-emerald-400">{show(f.after)}</td>
                  </tr>
                )))}
              </tbody>
            </table>
          </div>
        </div>
        <div>
          <h3 className="mb-1 font-semibold">Consequences</h3>
          <ul className="list-disc space-y-1 pl-5 text-slate-600 dark:text-slate-300">{a.preview.consequences.map((c: string) => <li key={c}>{c}</li>)}</ul>
          {a.preview.warnings?.length > 0 && <ul className="mt-2 space-y-1 text-amber-700">{a.preview.warnings.map((w: string) => <li key={w}>⚠ {w}</li>)}</ul>}
        </div>
        {a.preview.impact && Object.keys(a.preview.impact).length > 0 && (
          <div className="rounded-lg bg-slate-50 p-3 text-xs dark:bg-slate-800/60">
            <h3 className="mb-1 font-semibold">What-if impact (simulation, no data changed)</h3>
            <pre className="whitespace-pre-wrap">{JSON.stringify(a.preview.impact, null, 2)}</pre>
          </div>
        )}
        {a.error && <ErrorState message={a.error} />}
        {result && (result.ok ? <p className="flex items-center gap-2 text-emerald-700"><CheckCircle2 className="h-4 w-4" />{result.msg}</p> : <ErrorState message={result.msg} />)}
        {a.can_decide && (
          <div className="space-y-2 border-t border-slate-100 pt-4 dark:border-slate-800">
            <input className="input" placeholder="Decision note (optional)" value={note} onChange={(e) => setNote(e.target.value)} maxLength={1000} />
            <div className="flex gap-2">
              {a.can_approve && <button className="btn-success" disabled={!!busy || blocked} onClick={() => decide('approve')}>{busy === 'approve' ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}Approve & execute</button>}
              {a.can_reject && <button className="btn-danger" disabled={!!busy} onClick={() => decide('reject')}>{busy === 'reject' ? <Loader2 className="h-4 w-4 animate-spin" /> : <XCircle className="h-4 w-4" />}{a.is_requester && !a.can_approve ? 'Withdraw request' : 'Reject'}</button>}
            </div>
          </div>
        )}
        {a.status === 'pending' && !a.can_decide && <p className="text-xs text-slate-500">You do not have permission to decide this request.</p>}
      </div>
    </Card>
  )
}
