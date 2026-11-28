import { useEffect, useMemo, useState } from 'react'
import { ChevronLeft, ChevronRight, Filter, Search, X } from 'lucide-react'
import { money2 } from '../api'
import { useApi } from '../hooks'
import { Card, Empty, ErrorState, Spinner, cx } from '../components/ui'

const ENTITIES = ['customers', 'suppliers', 'products', 'inventory', 'orders', 'invoices', 'payments', 'expenses']
const PAGE = 25

export default function Explorer() {
  const [entity, setEntity] = useState('customers')
  const [q, setQ] = useState('')
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState<{ by: string | null; dir: 'asc' | 'desc' }>({ by: null, dir: 'asc' })
  const [offset, setOffset] = useState(0)
  const [selected, setSelected] = useState<number | null>(null)
  const [flt, setFlt] = useState<{ field: string; op: string; value: string } | null>(null)
  const [draft, setDraft] = useState({ field: '', op: 'eq', value: '' })
  useEffect(() => { const t = setTimeout(() => { setQuery(q); setOffset(0) }, 300); return () => clearTimeout(t) }, [q])
  const path = useMemo(() => {
    const p = new URLSearchParams({ limit: String(PAGE), offset: String(offset), sort_dir: sort.dir })
    if (query) p.set('q', query)
    if (sort.by) p.set('sort_by', sort.by)
    if (flt) {
      const num = Number(flt.value)
      const value = flt.op === 'in' ? flt.value.split(',').map((v) => v.trim()) : flt.value !== '' && !Number.isNaN(num) ? num : flt.value
      p.set('filters', JSON.stringify([{ field: flt.field, op: flt.op, value }]))
    }
    return `/records/${entity}?${p}`
  }, [entity, query, sort, offset, flt])
  const { data, error, loading, reload } = useApi<any>(path)
  const cols = data?.records?.[0] ? Object.keys(data.records[0]) : []

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 md:p-6">
      <div><h1 className="text-xl font-semibold">Record explorer</h1><p className="text-sm text-slate-500">Read-only, searchable view of business records (same whitelisted query engine the AI uses).</p></div>
      <div className="flex flex-wrap gap-1">
        {ENTITIES.map((e) => <button key={e} onClick={() => { setEntity(e); setSort({ by: null, dir: 'asc' }); setOffset(0); setFlt(null); setSelected(null) }} className={cx('btn-ghost text-xs capitalize', entity === e && 'bg-slate-200 dark:bg-slate-800')}>{e}</button>)}
      </div>
      <Card title={<span className="capitalize">{entity}{data && <span className="ml-2 font-normal text-slate-500">{data.total_matches.toLocaleString()} records</span>}</span>}
        actions={<div className="relative w-64"><Search className="absolute left-2 top-2.5 h-4 w-4 text-slate-400" /><input className="input pl-8" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search records" /></div>}>
        <form className="mb-3 flex flex-wrap items-end gap-2 text-xs" onSubmit={(e) => { e.preventDefault(); if (draft.field) { setFlt({ ...draft }); setOffset(0) } }}>
          <Filter className="mb-2 h-4 w-4 text-slate-400" />
          <select aria-label="Filter field" className="input w-40 py-1" value={draft.field} onChange={(e) => setDraft({ ...draft, field: e.target.value })}>
            <option value="">Filter field…</option>{cols.map((c) => <option key={c}>{c}</option>)}
          </select>
          <select aria-label="Filter operator" className="input w-28 py-1" value={draft.op} onChange={(e) => setDraft({ ...draft, op: e.target.value })}>
            {['eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'contains', 'in'].map((o) => <option key={o}>{o}</option>)}
          </select>
          <input aria-label="Filter value" className="input w-40 py-1" placeholder="value (a,b for 'in')" value={draft.value} onChange={(e) => setDraft({ ...draft, value: e.target.value })} />
          <button className="btn-ghost border border-slate-200 dark:border-slate-700">Apply</button>
          {flt && <button type="button" className="btn-ghost" onClick={() => setFlt(null)}><X className="h-3 w-3" />{flt.field} {flt.op} {flt.value}</button>}
        </form>
        {loading && !data && <Spinner />}
        {error && <ErrorState message={error} onRetry={reload} />}
        {data && data.records.length === 0 && <Empty title="No matching records" />}
        {data && data.records.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500"><tr>{cols.map((c) => (
                <th key={c} className="cursor-pointer whitespace-nowrap px-2 py-2 hover:text-slate-900 dark:hover:text-white" onClick={() => setSort((s) => ({ by: c, dir: s.by === c && s.dir === 'asc' ? 'desc' : 'asc' }))}>
                  {c}{sort.by === c && (sort.dir === 'asc' ? ' ▲' : ' ▼')}
                </th>))}</tr></thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                {data.records.map((r: any, i: number) => (
                  <tr key={i} tabIndex={0} onClick={() => setSelected(r.id ?? r.product_id)} onKeyDown={(e) => e.key === 'Enter' && setSelected(r.id ?? r.product_id)}
                    className="cursor-pointer hover:bg-slate-50 focus:bg-indigo-50 focus:outline-none dark:hover:bg-slate-800/40">{cols.map((c) => (
                    <td key={c} className="max-w-xs truncate whitespace-nowrap px-2 py-1.5" title={String(r[c] ?? '')}>{typeof r[c] === 'number' ? r[c].toLocaleString() : typeof r[c] === 'boolean' ? (r[c] ? 'yes' : 'no') : r[c] ?? '—'}</td>
                  ))}</tr>
                ))}
              </tbody>
            </table>
            <div className="mt-3 flex items-center justify-end gap-2 text-xs">
              <span>{offset + 1}–{offset + data.returned} of {data.total_matches}</span>
              <button className="btn-ghost" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} aria-label="Previous page"><ChevronLeft className="h-4 w-4" /></button>
              <button className="btn-ghost" disabled={offset + PAGE >= data.total_matches} onClick={() => setOffset(offset + PAGE)} aria-label="Next page"><ChevronRight className="h-4 w-4" /></button>
            </div>
          </div>
        )}
      </Card>
      {selected != null && <RecordDrawer entity={entity} id={selected} onClose={() => setSelected(null)} />}
    </div>
  )
}

function RecordDrawer({ entity, id, onClose }: { entity: string; id: number; onClose: () => void }) {
  const rec = useApi<any>(`/records/${entity}/${id}`)
  const history = useApi<any>(entity === 'customers' ? `/customers/${id}/history` : entity === 'suppliers' ? `/suppliers/${id}/history` : null)
  return (
    <>
      <div className="fixed inset-0 z-30 bg-black/30" onClick={onClose} aria-hidden="true" />
      <aside role="dialog" aria-modal="true" aria-label={`${entity} record ${id}`} className="fixed inset-y-0 right-0 z-40 w-full max-w-lg overflow-auto bg-white p-5 shadow-xl dark:bg-slate-900">
        <div className="mb-4 flex items-center justify-between"><h2 className="font-semibold capitalize">{entity.replace(/s$/, '')} #{id}</h2>
          <button className="btn-ghost" onClick={onClose} aria-label="Close details"><X className="h-4 w-4" /></button></div>
        {rec.loading && <Spinner />}
        {rec.error && <ErrorState message={rec.error} />}
        {rec.data && <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">{Object.entries(rec.data).map(([k, v]) => (
          <div key={k} className="contents"><dt className="text-slate-500">{k}</dt><dd className="break-words">{v == null ? '—' : String(v)}</dd></div>))}</dl>}
        {history.data && entity === 'customers' && (
          <div className="mt-6 space-y-3 text-sm">
            <h3 className="font-semibold">History</h3>
            <p>{history.data.lifetime.orders} orders · {money2(history.data.lifetime.order_value)} lifetime · outstanding {money2(history.data.lifetime.outstanding_balance)} · avg {history.data.lifetime.avg_days_to_pay ?? '—'} days to pay</p>
            <table className="w-full text-xs"><thead className="text-left text-slate-500"><tr><th>Invoice</th><th>Issued</th><th>Total</th><th>Status</th></tr></thead>
              <tbody>{history.data.recent_invoices.map((i: any) => <tr key={i.id} className="border-t border-slate-100 dark:border-slate-800"><td>{i.invoice_number}</td><td>{i.issue_date}</td><td>{money2(i.total)}</td><td>{i.status}</td></tr>)}</tbody></table>
          </div>
        )}
        {history.data && entity === 'suppliers' && (
          <div className="mt-6 space-y-3 text-sm">
            <h3 className="font-semibold">History</h3>
            <p>{history.data.products_supplied} products · 12-month revenue {money2(history.data.revenue_from_supplied_products_12m)}</p>
            <table className="w-full text-xs"><thead className="text-left text-slate-500"><tr><th>Product</th><th>On hand</th><th>12m units</th></tr></thead>
              <tbody>{history.data.products.map((p: any) => <tr key={p.id} className="border-t border-slate-100 dark:border-slate-800"><td>{p.name}</td><td>{p.quantity_on_hand ?? '—'}{p.below_reorder_level ? ' ⚠' : ''}</td><td>{p.units_sold_12m}</td></tr>)}</tbody></table>
          </div>
        )}
      </aside>
    </>
  )
}
