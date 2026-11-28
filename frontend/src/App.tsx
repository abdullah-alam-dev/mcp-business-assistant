import { Suspense, lazy, useEffect, useState } from 'react'
import { BrowserRouter, Navigate, NavLink, Route, Routes } from 'react-router-dom'
import { BarChart3, ClipboardCheck, Database, History, Lightbulb, LogOut, MessageSquare, Moon, Sun, Wrench } from 'lucide-react'
import { AuthProvider, useAuth } from './auth'
import { useApi } from './hooks'
import { Spinner, cx } from './components/ui'
import Login from './pages/Login'
import Chat from './pages/Chat'

// Route-level code splitting: charts (recharts) and secondary pages load on demand.
const Dashboard = lazy(() => import('./pages/Dashboard'))
const Approvals = lazy(() => import('./pages/Approvals'))
const Explorer = lazy(() => import('./pages/Explorer'))
const Audit = lazy(() => import('./pages/Audit'))
const Insights = lazy(() => import('./pages/Insights'))

function useTheme() {
  const [dark, setDark] = useState(() => localStorage.getItem('ba.theme') === 'dark' ||
    (!localStorage.getItem('ba.theme') && window.matchMedia?.('(prefers-color-scheme: dark)').matches))
  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
    localStorage.setItem('ba.theme', dark ? 'dark' : 'light')
  }, [dark])
  return { dark, toggle: () => setDark((d) => !d) }
}

function Shell() {
  const { user, logout, can } = useAuth()
  const { dark, toggle } = useTheme()
  const health = useApi<any>('/health/details')
  const pending = useApi<{ pending_count: number }>('/approvals?status=pending')
  useEffect(() => { const t = setInterval(pending.reload, 15000); return () => clearInterval(t) }, [pending.reload])
  const nav = [
    { to: '/', label: 'Assistant', icon: MessageSquare },
    { to: '/dashboard', label: 'Dashboard', icon: BarChart3 },
    { to: '/insights', label: 'Insights', icon: Lightbulb },
    { to: '/approvals', label: 'Approvals', icon: ClipboardCheck, badge: pending.data?.pending_count },
    { to: '/explorer', label: 'Records', icon: Database },
    { to: '/history', label: can('audit:view') ? 'Audit & History' : 'Tool History', icon: History },
  ]
  const p = health.data?.provider
  return (
    <div className="flex h-full flex-col md:flex-row">
      <aside className="flex shrink-0 flex-row items-center gap-1 overflow-x-auto border-b border-slate-200 bg-white px-3 py-2 md:w-60 md:flex-col md:items-stretch md:border-b-0 md:border-r md:px-3 md:py-4 dark:border-slate-800 dark:bg-slate-900">
        <div className="mr-3 flex items-center gap-2 px-2 md:mb-6 md:mr-0">
          <div className="grid h-8 w-8 place-items-center rounded-lg bg-indigo-600 text-sm font-bold text-white">BA</div>
          <div className="hidden md:block"><p className="text-sm font-semibold">Business Assistant</p><p className="text-xs text-slate-500">MCP-powered</p></div>
        </div>
        {nav.map(({ to, label, icon: Icon, badge }) => (
          <NavLink key={to} to={to} end={to === '/'} className={({ isActive }) => cx('flex items-center gap-3 whitespace-nowrap rounded-lg px-3 py-2 text-sm font-medium',
            isActive ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300' : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800')}>
            <Icon className="h-4 w-4" /><span>{label}</span>
            {!!badge && <span className="ml-auto rounded-full bg-amber-500 px-1.5 text-xs text-white">{badge}</span>}
          </NavLink>
        ))}
        <div className="ml-auto flex items-center gap-1 md:mt-auto md:ml-0 md:flex-col md:items-stretch md:gap-2">
          {p && (
            <div className="hidden rounded-lg bg-slate-50 p-2 text-xs md:block dark:bg-slate-800/60">
              <div className="flex items-center gap-1 font-medium"><Wrench className="h-3 w-3" />{health.data.mcp.tool_count} MCP tools · {health.data.mcp.healthy_connections}/{health.data.mcp.pool_size} {health.data.mcp.transport}</div>
              <div className={cx('mt-1', p.simulated ? 'text-amber-700 dark:text-amber-400' : 'text-emerald-700 dark:text-emerald-400')}>{p.label}</div>
            </div>
          )}
          <div className="hidden px-2 text-xs md:block"><p className="font-medium">{user?.full_name}</p><p className="capitalize text-slate-500">{user?.role}</p></div>
          <div className="flex gap-1">
            <button className="btn-ghost" onClick={toggle} aria-label="Toggle theme">{dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}</button>
            <button className="btn-ghost" onClick={logout} aria-label="Sign out"><LogOut className="h-4 w-4" /></button>
          </div>
        </div>
      </aside>
      <main className="min-h-0 min-w-0 flex-1 overflow-auto">
        <Suspense fallback={<Spinner />}>
        <Routes>
          <Route path="/" element={<Chat />} />
          <Route path="/c/:conversationId" element={<Chat />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/approvals" element={<Approvals onChange={pending.reload} />} />
          <Route path="/explorer" element={<Explorer />} />
          <Route path="/history" element={<Audit />} />
          <Route path="/insights" element={<Insights />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
        </Suspense>
      </main>
    </div>
  )
}

function Gate() {
  const { user, loading } = useAuth()
  if (loading) return <Spinner />
  return user ? <Shell /> : <Login />
}

export default function App() {
  return <AuthProvider><BrowserRouter><Gate /></BrowserRouter></AuthProvider>
}
