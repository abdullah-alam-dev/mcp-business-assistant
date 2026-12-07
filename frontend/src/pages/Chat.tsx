import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { AlertTriangle, Bot, CheckCircle2, ChevronDown, ChevronRight, ClipboardCheck, History as HistoryIcon, Loader2, Plus, Send, ShieldAlert, Square, Trash2, User as UserIcon, Wrench, X, XCircle } from 'lucide-react'
import { api, streamChat, type ChatEvent, type Grounding } from '../api'
import { useApi } from '../hooks'
import { Badge, Empty, ErrorState, cx, statusTone } from '../components/ui'

type Step = { id: string; tool: string; purpose?: string | null; arguments?: unknown; status?: string; duration_ms?: number; summary?: string; error?: string; result_preview?: any; kind?: string }
type Msg = { role: 'user' | 'assistant'; content: string; timeline?: Step[]; approvals?: any[]; grounding?: Grounding | null; provider?: any; error?: string | null; streaming?: boolean; status?: string }

const SUGGESTIONS = [
  'Which customers have the highest outstanding balances?',
  'Compare revenue across the last six months.',
  'Why did our profit decrease this month?',
  'Identify products that require restocking.',
  'Find customers whose payments are more than 30 days overdue.',
  'Identify unusual transactions and explain why they appear unusual.',
  'Generate a financial performance report.',
  'What if we raised Furniture prices by 5%?',
]

export default function Chat() {
  const { conversationId } = useParams()
  const navigate = useNavigate()
  const convs = useApi<{ conversations: any[] }>('/conversations')
  const [messages, setMessages] = useState<Msg[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [loadingConv, setLoadingConv] = useState(false)
  const [activeStep, setActiveStep] = useState<string | null>(null)
  const bottom = useRef<HTMLDivElement>(null)
  const abortRef = useRef<AbortController | null>(null)
  const [drawer, setDrawer] = useState<'history' | 'timeline' | null>(null)
  const skipLoad = useRef(false)

  useEffect(() => {
    if (skipLoad.current) { skipLoad.current = false; return }
    if (!conversationId) { setMessages([]); return }
    setLoadingConv(true)
    api<any>(`/conversations/${conversationId}`)
      .then((d) => setMessages(d.messages.map((m: any) => ({ role: m.role, content: m.content, ...m.metadata }))))
      .catch((e) => setError(e.message)).finally(() => setLoadingConv(false))
  }, [conversationId])
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages])

  async function send(text: string) {
    if (!text.trim() || busy) return
    setError(null); setBusy(true); setInput('')
    setMessages((m) => [...m, { role: 'user', content: text }, { role: 'assistant', content: '', timeline: [], approvals: [], streaming: true }])
    const update = (fn: (a: Msg) => Msg) => setMessages((m) => [...m.slice(0, -1), fn(m[m.length - 1])])
    const controller = new AbortController()
    abortRef.current = controller
    try {
      await streamChat(text, conversationId ?? null, (e: ChatEvent) => {
        if (e.type === 'start') {
          update((a) => ({ ...a, provider: e.provider }))
          if (!conversationId) { skipLoad.current = true; navigate(`/c/${e.conversation_id}`, { replace: true }) }
        } else if (e.type === 'text') update((a) => ({ ...a, content: a.content + e.delta, status: undefined }))
        else if (e.type === 'status') update((a) => ({ ...a, status: e.message }))  // e.g. AI service busy, retrying
        else if (e.type === 'text_reset') update((a) => ({ ...a, content: e.content }))  // provider retried mid-answer
        else if (e.type === 'tool_call') update((a) => ({ ...a, timeline: [...(a.timeline ?? []), { ...e, status: 'running' }] }))
        else if (e.type === 'tool_result') update((a) => ({ ...a, timeline: (a.timeline ?? []).map((s) => (s.id === e.id ? { ...s, ...e } : s)) }))
        else if (e.type === 'approval_created') update((a) => ({ ...a, approvals: [...(a.approvals ?? []), e.approval] }))
        else if (e.type === 'error') update((a) => ({ ...a, error: e.message }))
        else if (e.type === 'done') { update((a) => ({ ...a, grounding: e.grounding, streaming: false, provider: { ...a.provider, model_used: e.model_used } })); convs.reload() }
      }, controller.signal)
    } catch (e: any) {
      if (e?.name === 'AbortError') {
        update((a) => ({ ...a, streaming: false, content: a.content + (a.content ? '\n\n' : '') + '_(response stopped)_' }))
      } else {
        setError(e.message)
        update((a) => ({ ...a, streaming: false, error: e.message }))
      }
    } finally {
      abortRef.current = null
      setBusy(false)
      update((a) => ({ ...a, streaming: false }))
    }
  }

  async function remove(id: string) {
    await api(`/conversations/${id}`, { method: 'DELETE' })
    convs.reload()
    if (id === conversationId) navigate('/')
  }

  const lastTimeline = [...messages].reverse().find((m) => m.timeline?.length)?.timeline ?? []

  return (
    <div className="flex h-full min-h-[600px]">
      {/* Conversation history */}
      <aside aria-label="Conversation history" className={cx('w-64 shrink-0 flex-col border-r border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900',
        drawer === 'history' ? 'fixed inset-y-0 left-0 z-40 flex shadow-xl' : 'hidden lg:flex')}>
        {drawer === 'history' && <button className="btn-ghost m-2 self-end lg:hidden" onClick={() => setDrawer(null)} aria-label="Close history"><X className="h-4 w-4" /></button>}
        <div className="p-3"><button className="btn-primary w-full" onClick={() => navigate('/')}><Plus className="h-4 w-4" />New conversation</button></div>
        <div className="flex-1 overflow-auto px-2 pb-3">
          {convs.data?.conversations.length === 0 && <p className="p-3 text-xs text-slate-500">No conversations yet.</p>}
          {convs.data?.conversations.map((c) => (
            <div key={c.id} className={cx('group flex items-center rounded-lg text-sm', c.id === conversationId ? 'bg-slate-100 dark:bg-slate-800' : 'hover:bg-slate-50 dark:hover:bg-slate-800/50')}>
              <Link to={`/c/${c.id}`} onClick={() => setDrawer(null)} className="flex-1 truncate px-3 py-2" title={c.title}>{c.title}</Link>
              <button className="hidden p-2 text-slate-400 hover:text-rose-600 group-hover:block" aria-label="Delete conversation" onClick={() => remove(c.id)}><Trash2 className="h-3.5 w-3.5" /></button>
            </div>
          ))}
        </div>
      </aside>

      {/* Messages */}
      {drawer && <div className="fixed inset-0 z-30 bg-black/30 xl:hidden" onClick={() => setDrawer(null)} aria-hidden="true" />}
      <section className="flex min-w-0 flex-1 flex-col">
        <div className="flex gap-2 border-b border-slate-200 px-3 py-2 xl:hidden dark:border-slate-800">
          <button className="btn-ghost text-xs lg:hidden" onClick={() => setDrawer('history')}><HistoryIcon className="h-4 w-4" />History</button>
          <button className="btn-ghost text-xs" onClick={() => setDrawer('timeline')}><Wrench className="h-4 w-4" />Tool timeline{lastTimeline.length ? ` (${lastTimeline.length})` : ''}</button>
        </div>
        <div className="flex-1 overflow-auto px-4 py-6">
          <div className="mx-auto max-w-3xl space-y-6">
            {loadingConv && <p className="text-sm text-slate-500">Loading conversation…</p>}
            {!loadingConv && messages.length === 0 && (
              <div className="pt-8 text-center">
                <Bot className="mx-auto h-10 w-10 text-indigo-600" />
                <h1 className="mt-3 text-xl font-semibold">Ask about your business</h1>
                <p className="mt-1 text-sm text-slate-500">The assistant discovers MCP tools, queries live data and cites its evidence. Changes always require your approval.</p>
                <div className="mt-6 grid gap-2 sm:grid-cols-2">
                  {SUGGESTIONS.map((s) => <button key={s} onClick={() => send(s)} className="card p-3 text-left text-sm hover:border-indigo-400">{s}</button>)}
                </div>
              </div>
            )}
            {messages.map((m, i) => <Message key={i} m={m} onCite={setActiveStep} />)}
            {error && !busy && <ErrorState message={error} />}
            <div ref={bottom} />
          </div>
        </div>
        <form onSubmit={(e: FormEvent) => { e.preventDefault(); send(input) }} className="border-t border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
          <div className="mx-auto flex max-w-3xl gap-2">
            <input className="input" placeholder="Ask a business question or request a change…" value={input} onChange={(e) => setInput(e.target.value)} maxLength={4000} aria-label="Message" />
            {busy
              ? <button type="button" className="btn-danger" onClick={() => abortRef.current?.abort()} aria-label="Stop generating"><Square className="h-4 w-4" />Stop</button>
              : <button className="btn-primary" disabled={!input.trim()} aria-label="Send"><Send className="h-4 w-4" /></button>}
          </div>
        </form>
      </section>

      {/* MCP tool execution timeline */}
      <aside aria-label="MCP execution timeline" className={cx('w-80 shrink-0 overflow-auto border-l border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900',
        drawer === 'timeline' ? 'fixed inset-y-0 right-0 z-40 block shadow-xl' : 'hidden xl:block')}>
        <div className="mb-3 flex items-center justify-between"><h2 className="flex items-center gap-2 text-sm font-semibold"><Wrench className="h-4 w-4" />MCP execution timeline</h2>
          {drawer === 'timeline' && <button className="btn-ghost xl:hidden" onClick={() => setDrawer(null)} aria-label="Close timeline"><X className="h-4 w-4" /></button>}</div>
        {lastTimeline.length === 0 ? <Empty title="No tool calls yet" hint="Tool calls for the latest answer appear here." /> :
          <ol className="space-y-2">{lastTimeline.map((s) => <TimelineStep key={s.id} s={s} active={activeStep === s.id} />)}</ol>}
      </aside>
    </div>
  )
}

function Message({ m, onCite }: { m: Msg; onCite: (id: string) => void }) {
  if (m.role === 'user') {
    return <div className="flex justify-end gap-3"><div className="max-w-[85%] rounded-2xl bg-indigo-600 px-4 py-2 text-sm text-white">{m.content}</div><UserIcon className="mt-1 h-5 w-5 text-slate-400" /></div>
  }
  return (
    <div className="flex gap-3">
      <Bot className="mt-1 h-5 w-5 shrink-0 text-indigo-600" />
      <div className="min-w-0 flex-1 space-y-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {m.provider && <Badge tone={m.provider.simulated ? 'amber' : 'blue'}>{m.provider.simulated ? m.provider.label : (m.provider.model_used ?? m.provider.model)}</Badge>}
          {!!m.timeline?.length && <Badge>{m.timeline.length} tool call{m.timeline.length > 1 ? 's' : ''}</Badge>}
          {m.grounding && m.grounding.numeric_claims > 0 && (
            <span title={m.grounding.method}>
              <Badge tone={m.grounding.unmatched.length ? 'amber' : 'green'}>{m.grounding.matched}/{m.grounding.numeric_claims} figures verified against cited data</Badge>
            </span>
          )}
        </div>
        {m.timeline && m.timeline.length > 0 && (
          <div className="flex flex-wrap gap-1.5 xl:hidden">
            {m.timeline.map((s) => <Badge key={s.id} tone={statusTone(s.status ?? '')}>{s.id} {s.tool}</Badge>)}
          </div>
        )}
        <div className="prose prose-sm max-w-none dark:prose-invert prose-table:block prose-table:overflow-x-auto">
          {m.content ? <Markdown remarkPlugins={[remarkGfm]} components={{
            p: ({ children }) => <p>{cite(children, onCite)}</p>,
            li: ({ children }) => <li>{cite(children, onCite)}</li>,
          }}>{m.content}</Markdown> : m.streaming ? <span className="inline-flex items-center gap-2 text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />{m.status ?? 'Thinking with MCP tools…'}</span> : null}
        </div>
        {m.grounding && m.grounding.unmatched.length > 0 && (
          <div role="note" className="flex gap-2 rounded-lg border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <div><p className="font-medium">Figures not supported by the cited tool data — treat with caution:</p>
              <ul className="list-disc pl-4">{(m.grounding.issues ?? []).filter((i) => i.status !== 'approximate').map((i, k) => <li key={k}><b>{i.claim}</b> ({i.status}{i.detail ? `: ${i.detail}` : ''})</li>)}</ul></div>
          </div>
        )}
        {m.approvals?.map((a) => (
          <div key={a.approval_id} className="flex items-center gap-3 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm dark:border-amber-800 dark:bg-amber-950/30">
            <ClipboardCheck className="h-5 w-5 text-amber-600" />
            <div className="flex-1"><p className="font-medium">Approval required: {a.summary}</p><p className="text-xs text-slate-600 dark:text-slate-400">No data has changed. {a.requires_second_approver ? 'A different person must approve this change. ' : ''}Review before-and-after values in the Approval Center.</p></div>
            <Link to="/approvals" className="btn-primary">Review</Link>
          </div>
        ))}
        {m.error && <ErrorState message={m.error} />}
      </div>
    </div>
  )
}

/** Turn [T1] / [T2, T3] evidence references into clickable chips. */
function cite(children: any, onCite: (id: string) => void): any {
  const walk = (c: any): any => {
    if (typeof c !== 'string') return Array.isArray(c) ? c.map(walk) : c
    const parts = c.split(/(\[T\d+(?:,\s*T\d+)*\])/g)
    return parts.map((p, i) => {
      const ids = p.match(/^\[(T\d+(?:,\s*T\d+)*)\]$/)?.[1].split(/,\s*/)
      return ids ? ids.map((id) => <button key={`${i}-${id}`} onClick={() => onCite(id)} className="mx-0.5 rounded bg-indigo-100 px-1 text-[10px] font-semibold text-indigo-700 no-underline hover:bg-indigo-200 dark:bg-indigo-900/60 dark:text-indigo-300" title="Evidence: tool call">{id}</button>) : p
    })
  }
  return walk(children)
}

function TimelineStep({ s, active }: { s: Step; active: boolean }) {
  const [open, setOpen] = useState(false)
  const Icon = s.status === 'running' ? Loader2 : s.status === 'success' || s.status === 'cached' ? CheckCircle2 : s.status === 'denied' ? ShieldAlert : XCircle
  useEffect(() => { if (active) setOpen(true) }, [active])
  return (
    <li className={cx('rounded-lg border p-2 text-xs', active ? 'border-indigo-400 ring-2 ring-indigo-200 dark:ring-indigo-900' : 'border-slate-200 dark:border-slate-700')}>
      <button className="flex w-full items-start gap-2 text-left" onClick={() => setOpen((o) => !o)}>
        <Icon className={cx('mt-0.5 h-4 w-4 shrink-0', s.status === 'running' && 'animate-spin', s.status === 'success' || s.status === 'cached' ? 'text-emerald-600' : s.status === 'running' ? 'text-slate-400' : 'text-rose-600')} />
        <div className="min-w-0 flex-1">
          <p className="font-mono font-semibold">{s.id} · {s.tool}</p>
          {s.purpose && <p className="text-slate-500">{s.purpose}</p>}
          <p className="mt-1 flex flex-wrap gap-1">
            <Badge tone={statusTone(s.status ?? '')}>{s.status}</Badge>
            {s.kind === 'proposal' && <Badge tone="amber">proposal</Badge>}
            {s.duration_ms != null && <Badge>{s.duration_ms} ms</Badge>}
          </p>
        </div>
        {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
      </button>
      {open && (
        <div className="mt-2 space-y-1">
          <p className="font-medium">Arguments</p>
          <pre className="max-h-40 overflow-auto rounded bg-slate-50 p-2 dark:bg-slate-800">{JSON.stringify(s.arguments, null, 2)}</pre>
          {s.summary && <p><span className="font-medium">Result:</span> {s.summary}</p>}
          {s.error && <p className="text-rose-600">{s.error}</p>}
          {s.result_preview && <pre className="max-h-48 overflow-auto rounded bg-slate-50 p-2 dark:bg-slate-800">{JSON.stringify(s.result_preview, null, 2)}</pre>}
        </div>
      )}
    </li>
  )
}
