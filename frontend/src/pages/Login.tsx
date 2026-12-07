import { useEffect, useState, type FormEvent } from 'react'
import { api } from '../api'
import { Loader2, ShieldCheck } from 'lucide-react'
import { useAuth } from '../auth'
import { ErrorState } from '../components/ui'

type DemoAccount = { username: string; password: string; role: string }

export default function Login() {
  const { login } = useAuth()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // Demo accounts come from the server and exist only in demo mode - no credentials ship in the bundle.
  const [demo, setDemo] = useState<DemoAccount[]>([])
  useEffect(() => { api<{ demo_mode: boolean; demo_accounts?: DemoAccount[] }>('/config/public').then((c) => setDemo(c.demo_accounts ?? [])).catch(() => setDemo([])) }, [])

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError(null)
    try { await login(username, password) } catch (err: any) { setError(err.message) } finally { setBusy(false) }
  }

  return (
    <div className="grid min-h-full place-items-center bg-gradient-to-br from-indigo-50 to-slate-100 p-4 dark:from-slate-950 dark:to-slate-900">
      <div className="card w-full max-w-sm p-6">
        <div className="mb-6 flex items-center gap-3">
          <div className="grid h-10 w-10 place-items-center rounded-xl bg-indigo-600 font-bold text-white">BA</div>
          <div><h1 className="text-lg font-semibold">Business Assistant</h1><p className="text-sm text-slate-500">Sign in to continue</p></div>
        </div>
        <form onSubmit={submit} className="space-y-3">
          <label className="block text-sm font-medium">Username<input className="input mt-1" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required /></label>
          <label className="block text-sm font-medium">Password<input className="input mt-1" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required /></label>
          {error && <ErrorState message={error} />}
          <button className="btn-primary w-full" disabled={busy}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}Sign in</button>
        </form>
        {demo.length > 0 && <div className="mt-6 border-t border-slate-100 pt-4 dark:border-slate-800">
          <p className="mb-2 flex items-center gap-1 text-xs font-medium text-slate-500"><ShieldCheck className="h-3 w-3" />Demo accounts (seeded data)</p>
          <div className="grid grid-cols-2 gap-2">
            {demo.map((d) => (
              <button key={d.username} type="button" className="btn-ghost border border-slate-200 text-xs capitalize dark:border-slate-700" title={d.username === 'ops' ? 'Second approver (manager role)' : `${d.role} role`} onClick={() => { setUsername(d.username); setPassword(d.password) }}>{d.username}</button>
            ))}
          </div>
        </div>}
      </div>
    </div>
  )
}
