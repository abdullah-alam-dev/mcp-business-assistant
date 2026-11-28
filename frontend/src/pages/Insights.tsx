import { useState, type FormEvent } from 'react'
import { FlaskConical, Loader2, ScanSearch, FileText } from 'lucide-react'
import { api, money, money2 } from '../api'
import { useApi } from '../hooks'
import { Badge, Card, Empty, ErrorState, Spinner, cx } from '../components/ui'

const TABS = [
  { id: 'anomalies', label: 'Anomalies', icon: ScanSearch },
  { id: 'reports', label: 'Reports', icon: FileText },
  { id: 'whatif', label: 'What-if simulations', icon: FlaskConical },
] as const
const PERIODS = ['this_month', 'last_month', 'this_quarter', 'last_quarter', 'year_to_date', 'last_90_days', 'last_12_months']

export default function Insights() {
  const [tab, setTab] = useState<(typeof TABS)[number]['id']>('anomalies')
  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 md:p-6">
      <div><h1 className="text-xl font-semibold">Insights</h1><p className="text-sm text-slate-500">Anomaly detection, figure-backed reports and read-only what-if simulations — computed live from the database.</p></div>
      <div role="tablist" className="flex flex-wrap gap-1">
        {TABS.map(({ id, label, icon: Icon }) => (
          <button key={id} role="tab" aria-selected={tab === id} onClick={() => setTab(id)} className={cx('btn-ghost', tab === id && 'bg-slate-200 dark:bg-slate-800')}><Icon className="h-4 w-4" />{label}</button>
        ))}
      </div>
      {tab === 'anomalies' && <Anomalies />}
      {tab === 'reports' && <Reports />}
      {tab === 'whatif' && <WhatIf />}
    </div>
  )
}

function Anomalies() {
  const [lookback, setLookback] = useState(60)
  const [sensitivity, setSensitivity] = useState('medium')
  const { data, error, loading, reload } = useApi<any>(`/analytics/anomalies?lookback_days=${lookback}&sensitivity=${sensitivity}`)
  const sevTone: Record<string, string> = { high: 'red', medium: 'amber', low: 'gray' }
  return (
    <Card title="Unusual transactions" actions={
      <div className="flex gap-2 text-xs">
        <label className="flex items-center gap-1">Lookback<select aria-label="Lookback days" className="input w-24 py-1" value={lookback} onChange={(e) => setLookback(+e.target.value)}>{[30, 60, 90, 180, 365].map((d) => <option key={d} value={d}>{d} days</option>)}</select></label>
        <label className="flex items-center gap-1">Sensitivity<select aria-label="Sensitivity" className="input w-28 py-1" value={sensitivity} onChange={(e) => setSensitivity(e.target.value)}>{['low', 'medium', 'high'].map((s) => <option key={s}>{s}</option>)}</select></label>
      </div>}>
      {loading && !data && <Spinner />}
      {error && <ErrorState message={error} onRetry={reload} />}
      {data && (data.findings.length === 0 ? <Empty title="No anomalies detected" /> : (
        <div className="space-y-3">
          <div className="flex flex-wrap gap-2 text-xs">{Object.entries(data.counts_by_type).map(([k, v]) => <Badge key={k}>{k.replaceAll('_', ' ')}: {String(v)}</Badge>)}</div>
          <ul className="divide-y divide-slate-100 dark:divide-slate-800">
            {data.findings.map((f: any, i: number) => (
              <li key={i} className="py-3 text-sm">
                <div className="flex items-start gap-2"><Badge tone={sevTone[f.severity]}>{f.severity}</Badge><span className="flex-1">{f.summary}</span><span className="text-xs text-slate-500">{f.date ?? ''}</span></div>
                <details className="mt-1 text-xs text-slate-600 dark:text-slate-400"><summary className="cursor-pointer">Method & evidence</summary>
                  <p className="mt-1">{f.method}</p><pre className="mt-1 overflow-auto rounded bg-slate-50 p-2 dark:bg-slate-800">{JSON.stringify(f.evidence, null, 2)}</pre></details>
              </li>
            ))}
          </ul>
          <p className="text-xs text-slate-500">{data.disclaimer}</p>
        </div>
      ))}
    </Card>
  )
}

function Reports() {
  const [type, setType] = useState('executive_summary')
  const [period, setPeriod] = useState('last_month')
  const { data, error, loading, reload } = useApi<any>(`/reports/${type}?period=${period}`)
  return (
    <Card title={data?.title ?? 'Report'} actions={
      <div className="flex gap-2 text-xs">
        <select aria-label="Report type" className="input py-1" value={type} onChange={(e) => setType(e.target.value)}>{['executive_summary', 'financial_performance', 'receivables', 'inventory'].map((t) => <option key={t} value={t}>{t.replaceAll('_', ' ')}</option>)}</select>
        <select aria-label="Report period" className="input py-1" value={period} onChange={(e) => setPeriod(e.target.value)}>{PERIODS.map((p) => <option key={p} value={p}>{p.replaceAll('_', ' ')}</option>)}</select>
        <button className="btn-ghost" onClick={() => window.print()}>Print</button>
      </div>}>
      {loading && !data && <Spinner />}
      {error && <ErrorState message={error} onRetry={reload} />}
      {data && (
        <div className="space-y-4 text-sm">
          <p className="text-xs text-slate-500">{data.period.start_date} – {data.period.end_date} · {data.provenance}</p>
          <ul className="list-disc space-y-1 pl-5">{data.highlights.map((h: string) => <li key={h}>{h}</li>)}</ul>
          {data.sections.map((s: any) => (
            <details key={s.title} className="rounded-lg border border-slate-200 p-3 dark:border-slate-700"><summary className="cursor-pointer font-medium">{s.title}</summary>
              <pre className="mt-2 max-h-96 overflow-auto text-xs">{JSON.stringify(s.data, null, 2)}</pre></details>
          ))}
        </div>
      )}
    </Card>
  )
}

function WhatIf() {
  const [category, setCategory] = useState('Furniture')
  const [percent, setPercent] = useState(5)
  const [elasticity, setElasticity] = useState(0)
  const [res, setRes] = useState<any>(null)
  const [restock, setRestock] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  async function run(e: FormEvent) {
    e.preventDefault(); setBusy(true); setError(null)
    try { setRes(await api('/simulations/price', { method: 'POST', body: JSON.stringify({ percent, category, price_elasticity: elasticity }) })) }
    catch (err: any) { setError(err.message) } finally { setBusy(false) }
  }
  async function runRestock() {
    setError(null)
    try { setRestock(await api('/simulations/restock', { method: 'POST', body: '{}' })) } catch (err: any) { setError(err.message) }
  }
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card title="Price change simulation (no data is changed)">
        <form onSubmit={run} className="grid grid-cols-2 gap-3 text-sm">
          <label>Category<select className="input mt-1" value={category} onChange={(e) => setCategory(e.target.value)}>{['Furniture', 'Electronics', 'Networking', 'Office Supplies', 'Printing', 'Software'].map((c) => <option key={c}>{c}</option>)}</select></label>
          <label>Price change %<input className="input mt-1" type="number" min={-90} max={200} step={0.5} value={percent} onChange={(e) => setPercent(+e.target.value)} /></label>
          <label className="col-span-2">Price elasticity: {elasticity} <span className="text-xs text-slate-500">(0 = demand unchanged, -1.5 = elastic)</span>
            <input className="mt-1 w-full" type="range" min={-3} max={0} step={0.1} value={elasticity} onChange={(e) => setElasticity(+e.target.value)} aria-label="Price elasticity" /></label>
          <button className="btn-primary col-span-2" disabled={busy}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}Run simulation</button>
        </form>
        {error && <div className="mt-3"><ErrorState message={error} /></div>}
        {res && (
          <div className="mt-4 space-y-2 text-sm">
            <div className="grid grid-cols-2 gap-2">
              <Metric label="Annualized revenue change" value={money(res.annualized_estimate.revenue_change)} />
              <Metric label="Annualized gross profit change" value={money(res.annualized_estimate.gross_profit_change)} />
              <Metric label="Products affected" value={res.products_affected} />
              <Metric label="Volume change" value={`${res.assumptions.volume_change_pct}%`} />
            </div>
            <p className="text-xs text-slate-500">{res.assumptions.basis}</p>
            <div className="max-h-60 overflow-auto"><table className="w-full text-left text-xs"><thead className="text-slate-500"><tr><th className="py-1">Product</th><th>Price</th><th>New</th><th>Margin</th></tr></thead>
              <tbody>{res.products.map((p: any) => <tr key={p.product_id} className="border-t border-slate-100 dark:border-slate-800"><td className="py-1">{p.name}</td><td>{money2(p.current_price)}</td><td>{money2(p.new_price)}</td><td>{p.new_margin_pct}%</td></tr>)}</tbody></table></div>
          </div>
        )}
      </Card>
      <Card title="Restock simulation (no data is changed)" actions={<button className="btn-primary" onClick={runRestock}>Simulate restocking low-stock items</button>}>
        {!restock ? <Empty title="Run the simulation" hint="Costs all low-stock products at their reorder quantity." /> : (
          <div className="space-y-2 text-sm">
            <div className="grid grid-cols-2 gap-2"><Metric label="Total cost" value={money(restock.total_cost)} /><Metric label="% of last-30-day cash collected" value={restock.cost_as_pct_of_last_30d_cash_collected == null ? '—' : `${restock.cost_as_pct_of_last_30d_cash_collected}%`} /></div>
            <ul className="text-xs">{restock.by_supplier.map((s: any) => <li key={s.supplier} className="flex justify-between border-t border-slate-100 py-1 dark:border-slate-800"><span>{s.supplier} ({s.lines} lines, {s.payment_terms_days ?? '—'}d terms)</span><span>{money(s.cost)}</span></li>)}</ul>
          </div>
        )}
      </Card>
    </div>
  )
}

function Metric({ label, value }: { label: string; value: React.ReactNode }) {
  return <div className="rounded-lg bg-slate-50 p-2 dark:bg-slate-800/60"><p className="text-xs text-slate-500">{label}</p><p className="font-semibold tabular-nums">{value}</p></div>
}
