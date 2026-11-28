import clsx from 'clsx'
import { AlertTriangle, Inbox, Loader2 } from 'lucide-react'
import type { ReactNode } from 'react'

export const cx = clsx

export function Card({ title, actions, children, className }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cx('card', className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-2 border-b border-slate-100 px-4 py-3 dark:border-slate-800">
          <h2 className="text-sm font-semibold text-slate-700 dark:text-slate-200">{title}</h2>
          {actions}
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  )
}

const tones: Record<string, string> = {
  gray: 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300',
  green: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300',
  red: 'bg-rose-100 text-rose-800 dark:bg-rose-900/40 dark:text-rose-300',
  amber: 'bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300',
  blue: 'bg-indigo-100 text-indigo-800 dark:bg-indigo-900/40 dark:text-indigo-300',
}
export function Badge({ tone = 'gray', children }: { tone?: keyof typeof tones | string; children: ReactNode }) {
  return <span className={cx('inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium', tones[tone] ?? tones.gray)}>{children}</span>
}

export const statusTone = (s: string) =>
  ({ executed: 'green', success: 'green', pending: 'amber', cached: 'blue', rejected: 'red', failed: 'red', error: 'red', denied: 'red', expired: 'gray' } as Record<string, string>)[s] ?? 'gray'

export function Spinner({ label = 'Loading…' }: { label?: string }) {
  return <div className="flex items-center gap-2 p-6 text-sm text-slate-500" role="status"><Loader2 className="h-4 w-4 animate-spin" />{label}</div>
}
export function Empty({ title, hint }: { title: string; hint?: string }) {
  return <div className="flex flex-col items-center gap-2 p-8 text-center text-slate-500"><Inbox className="h-8 w-8" /><p className="font-medium">{title}</p>{hint && <p className="text-sm">{hint}</p>}</div>
}
export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex items-center gap-3 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-300">
      <AlertTriangle className="h-5 w-5 shrink-0" /><span className="flex-1">{message}</span>
      {onRetry && <button className="btn-ghost" onClick={onRetry}>Retry</button>}
    </div>
  )
}
export function Stat({ label, value, delta, hint, invert }: { label: string; value: ReactNode; delta?: number | null; hint?: string; invert?: boolean }) {
  const good = delta == null ? null : invert ? delta < 0 : delta > 0
  return (
    <div className="card p-4">
      <p className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</p>
      <p className="mt-1 text-2xl font-semibold tabular-nums">{value}</p>
      <p className="mt-1 text-xs text-slate-500">
        {delta != null && <span className={good ? 'text-emerald-600' : 'text-rose-600'}>{delta > 0 ? '▲' : '▼'} {Math.abs(delta).toFixed(1)}% </span>}
        {hint}
      </p>
    </div>
  )
}
