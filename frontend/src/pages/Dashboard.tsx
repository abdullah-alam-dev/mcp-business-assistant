import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { money, pct } from '../api'
import { useApi } from '../hooks'
import { Badge, Card, Empty, ErrorState, Spinner, Stat } from '../components/ui'

const k = (v: number) => (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(0)}k` : `${v}`)
const tip = { contentStyle: { borderRadius: 8, fontSize: 12 }, formatter: (v: any) => money(Number(v)) }

export default function Dashboard() {
  const [period, setPeriod] = useState('this_month')
  const [compare, setCompare] = useState('previous_period')
  const [months, setMonths] = useState(12)
  const { data: d, error, loading, reload } = useApi<any>(`/dashboard?period=${period}&compare_to=${compare}&trend_months=${months}`)
  if (loading && !d) return <Spinner label="Computing live metrics…" />
  if (error) return <div className="p-6"><ErrorState message={error} onRetry={reload} /></div>
  if (!d) return null
  const kp = d.kpis
  const aging = Object.entries(d.aging_buckets).map(([bucket, amount]) => ({ bucket, amount }))
  return (
    <div className="mx-auto max-w-7xl space-y-6 p-4 md:p-6">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">Business dashboard</h1>
          <p className="text-sm text-slate-500">{d.period.start_date} – {d.period.end_date}, compared with {d.comparison_period.start_date} – {d.comparison_period.end_date}. All figures are computed live from the database.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <select aria-label="Period" className="input w-auto py-1" value={period} onChange={(e) => setPeriod(e.target.value)}>
            {['this_month', 'last_month', 'this_quarter', 'last_quarter', 'year_to_date', 'last_30_days', 'last_90_days'].map((p) => <option key={p} value={p}>{p.replaceAll('_', ' ')}</option>)}
          </select>
          <select aria-label="Compare to" className="input w-auto py-1" value={compare} onChange={(e) => setCompare(e.target.value)}>
            <option value="previous_period">vs previous period</option><option value="same_period_last_year">vs same period last year</option>
          </select>
          <select aria-label="Trend months" className="input w-auto py-1" value={months} onChange={(e) => setMonths(+e.target.value)}>
            {[6, 12, 18, 24].map((m) => <option key={m} value={m}>{m} months</option>)}
          </select>
          <button className="btn-ghost" onClick={reload}><RefreshCw className="h-4 w-4" />Refresh</button>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Revenue (period)" value={money(kp.revenue_mtd)} delta={kp.revenue_change_pct} hint={`vs ${money(kp.revenue_prior)}`} />
        <Stat label="Net operating profit (period)" value={money(kp.net_profit_mtd)} delta={kp.net_profit_change_pct} hint={`vs ${money(kp.net_profit_prior)}`} />
        <Stat label="Operating expenses (period)" value={money(kp.expenses_mtd)} delta={kp.expenses_change_pct} invert hint={`vs ${money(kp.expenses_prior)}`} />
        <Stat label="Gross margin (period)" value={kp.gross_margin_pct == null ? '—' : `${kp.gross_margin_pct}%`} />
        <Stat label="Accounts receivable" value={money(kp.accounts_receivable)} hint={`${money(kp.overdue_total)} overdue`} />
        <Stat label="Overdue invoices" value={kp.overdue_invoice_count} />
        <Stat label="Low-stock products" value={kp.low_stock_count} hint={`${kp.out_of_stock_count} out of stock`} />
        <Stat label="Pending approvals" value={kp.pending_approvals} hint={`Inventory value ${money(kp.inventory_value)}`} />
      </div>
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title={`Revenue, expenses & profit — last ${months} months`} className="lg:col-span-2">
          <div className="h-72">
            <ResponsiveContainer>
              <AreaChart data={d.monthly}>
                <CartesianGrid strokeDasharray="3 3" stroke="#94a3b833" />
                <XAxis dataKey="month" fontSize={11} /><YAxis tickFormatter={k} fontSize={11} />
                <Tooltip {...tip} labelFormatter={(l, p) => `${l}${p?.[0]?.payload?.partial_month ? ' (partial)' : ''}`} /><Legend />
                <Area type="monotone" dataKey="revenue" name="Revenue" stroke="#4f46e5" fill="#4f46e533" />
                <Area type="monotone" dataKey="operating_expenses" name="Operating expenses" stroke="#e11d48" fill="#e11d4822" />
                <Area type="monotone" dataKey="net_operating_profit" name="Net operating profit" stroke="#059669" fill="#05966922" />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </Card>
        <Card title="Expenses by category (period)">
          {d.expenses_by_category_mtd.length === 0 ? <Empty title="No expenses this month" /> : (
            <div className="h-72"><ResponsiveContainer>
              <BarChart data={d.expenses_by_category_mtd} layout="vertical" margin={{ left: 30 }}>
                <XAxis type="number" tickFormatter={k} fontSize={11} /><YAxis type="category" dataKey="category" width={110} fontSize={11} />
                <Tooltip {...tip} /><Bar dataKey="amount" name="Amount" fill="#e11d48" radius={[0, 4, 4, 0]} />
              </BarChart>
            </ResponsiveContainer></div>
          )}
        </Card>
        <Card title="Receivables aging">
          <div className="h-56"><ResponsiveContainer>
            <BarChart data={aging}><XAxis dataKey="bucket" fontSize={11} /><YAxis tickFormatter={k} fontSize={11} /><Tooltip {...tip} />
              <Bar dataKey="amount" name="Overdue" radius={[4, 4, 0, 0]}>{aging.map((_, i) => <Cell key={i} fill={['#f59e0b', '#f97316', '#ef4444', '#b91c1c'][i]} />)}</Bar>
            </BarChart>
          </ResponsiveContainer></div>
        </Card>
        <Card title="Inventory value by category">
          <div className="h-56"><ResponsiveContainer>
            <BarChart data={d.inventory_by_category}><XAxis dataKey="category" fontSize={10} /><YAxis tickFormatter={k} fontSize={11} /><Tooltip {...tip} />
              <Bar dataKey="value" name="Stock value (cost)" fill="#4f46e5" radius={[4, 4, 0, 0]} />
            </BarChart>
          </ResponsiveContainer></div>
        </Card>
        <Card title="Top outstanding balances">
          <ul className="divide-y divide-slate-100 text-sm dark:divide-slate-800">
            {d.top_receivables.map((c: any) => (
              <li key={c.customer_id} className="flex items-center justify-between py-2">
                <span className="truncate">{c.name}{c.oldest_days_overdue > 60 && <> <Badge tone="red">{c.oldest_days_overdue}d overdue</Badge></>}</span>
                <span className="font-medium tabular-nums">{money(c.outstanding_balance)}</span>
              </li>
            ))}
          </ul>
        </Card>
      </div>
      <Card title="Products requiring restocking">
        {d.low_stock_preview.length === 0 ? <Empty title="Stock levels are healthy" /> : (
          <div className="overflow-x-auto"><table className="w-full text-left text-sm">
            <thead className="text-xs uppercase text-slate-500"><tr><th className="py-2">Product</th><th>On hand</th><th>Reorder level</th><th>Days of cover</th><th>Suggested qty</th><th className="text-right">Est. cost</th></tr></thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800">{d.low_stock_preview.map((p: any) => (
              <tr key={p.product_id}><td className="py-2">{p.name} <span className="text-xs text-slate-500">{p.sku}</span></td>
                <td>{p.quantity_on_hand === 0 ? <Badge tone="red">0</Badge> : p.quantity_on_hand}</td><td>{p.reorder_level}</td>
                <td>{p.days_of_cover ?? '—'}</td><td>{p.suggested_order_quantity}</td><td className="text-right tabular-nums">{money(p.estimated_restock_cost)}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
      <p className="text-xs text-slate-500">Revenue change MTD: {pct(kp.revenue_change_pct)} · Definitions: revenue = non-void invoices by issue date; net operating profit = revenue − COGS − operating expenses.</p>
    </div>
  )
}
