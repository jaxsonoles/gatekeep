import { FormEvent, useEffect, useRef, useState } from 'react'
import { api, Conversation, ConversationMessage } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { Markdown } from '../../components/Markdown'
import { Alert, Empty, Icon, Loading, Spinner } from '../../components/ui'
import { timeAgo } from '../../lib/format'

/** Openers that show what the supervisor is actually for: it can see the board
 *  and every run's verdict, so the useful questions are about state, not code. */
const SUGGESTIONS = [
  'What is this project, and what state is it in?',
  'What is not working right now?',
  'What should I pick up next, and why that?',
  'Where do the docs disagree with the code?',
]

const POLL_MS = 1500

export function AskPage() {
  const { repo, mine } = useRepo()
  const base = `/api/repos/${repo.owner}/${repo.name}/conversations`

  const list = useAsync(
    () => api.get<{ conversations: Conversation[] }>(base), [repo.id])

  const [active, setActive] = useState<number | null>(null)
  const [convo, setConvo] = useState<Conversation | null>(null)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const foot = useRef<HTMLDivElement>(null)

  const messages = convo?.messages ?? []
  const pending = messages.some((m) => m.state === 'pending')
  const spent = convo != null && convo.budget_left <= 0

  useEffect(() => {
    if (active === null) { setConvo(null); return }
    let live = true
    api.get<Conversation>(`${base}/${active}`)
      .then((c) => { if (live) setConvo(c) })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [active, base])

  // The answer is written by a background thread, so the page asks again until
  // the row stops saying pending. Only while one actually is.
  useEffect(() => {
    if (!pending || active === null) return
    const timer = setInterval(() => {
      api.get<Conversation>(`${base}/${active}`)
        .then(setConvo)
        .catch(() => { /* transient; the next tick tries again */ })
    }, POLL_MS)
    return () => clearInterval(timer)
  }, [pending, active, base])

  useEffect(() => {
    foot.current?.scrollIntoView({ block: 'end' })
  }, [messages.length, pending])

  async function submit(e: FormEvent) {
    e.preventDefault()
    const message = draft.trim()
    if (!message || busy) return
    setBusy(true)
    setError(null)
    try {
      const next = convo
        ? await api.post<Conversation>(`${base}/${convo.number}/messages`, { message })
        : await api.post<Conversation>(base, { message })
      setDraft('')
      setConvo(next)
      setActive(next.number)
      list.reload()
    } catch (err: any) {
      setError(err.message ?? 'Could not send that')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="section-head">
        <h2 className="h1">Ask</h2>
        <span className="grow" />
        {convo && (
          <button className="btn" onClick={() => { setActive(null); setError(null) }}>
            <Icon name="plus" /> New conversation
          </button>
        )}
      </div>

      <div className="ask-layout">
        <aside className="panel ask-side">
          <div className="panel-head"><Icon name="ask" /> <b>Conversations</b></div>
          {list.loading && <Loading />}
          {list.data && (list.data.conversations.length === 0 ? (
            <div className="panel-body tiny muted">
              Nothing asked yet. The supervisor reads this repo's docs, its board
              and every run's verdict, and answers on the side — it changes
              nothing.
            </div>
          ) : (
            <div className="ask-side-list">
              {list.data.conversations.map((c) => (
                <button key={c.id}
                  className={`ask-side-row${c.number === active ? ' on' : ''}`}
                  onClick={() => { setActive(c.number); setError(null) }}>
                  <span className="title">{c.title || `Conversation ${c.number}`}</span>
                  <span className="meta">
                    {c.message_count} message{c.message_count === 1 ? '' : 's'}
                    {' · '}{timeAgo(c.updated_at)}
                    {c.status === 'closed' && ' · closed'}
                  </span>
                </button>
              ))}
            </div>
          ))}
        </aside>

        <div className="panel ask-thread">
          {convo === null ? (
            <div className="panel-body">
              <Empty title="Ask about this project"
                hint="It reads the docs and the code, and it knows what the board holds and which runs passed. Ask it for status, for an honest opinion, or for what to do next." />
              <div className="ask-suggestions">
                {SUGGESTIONS.map((s) => (
                  <button key={s} className="btn" onClick={() => setDraft(s)}>{s}</button>
                ))}
              </div>
            </div>
          ) : (
            <div className="ask-messages">
              {messages.map((m) => <Message key={m.id} message={m} />)}
              <div ref={foot} />
            </div>
          )}

          {error && <div className="panel-body"><Alert>{error}</Alert></div>}

          {mine ? (
            <form className="ask-composer" onSubmit={submit}>
              <textarea className="input" rows={3} value={draft}
                placeholder={convo ? 'Ask a follow-up…' : 'Ask about this project…'}
                disabled={spent || convo?.status === 'closed'}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) submit(e)
                }} />
              <div className="row">
                <span className="hint grow">
                  {spent
                    ? `This conversation has spent its $${convo!.budget_total.toFixed(2)} budget — start a new one.`
                    : convo
                      ? `$${convo.cost_usd.toFixed(4)} spent · $${convo.budget_left.toFixed(2)} left`
                      : 'Cmd/Ctrl + Enter to send.'}
                </span>
                <button className="btn primary" disabled={busy || pending || spent || !draft.trim()}>
                  {busy || pending ? <Spinner /> : 'Send'}
                </button>
              </div>
            </form>
          ) : (
            <div className="panel-body tiny muted">
              Only this repository's owner can ask.
            </div>
          )}
        </div>
      </div>
    </>
  )
}

function Message({ message }: { message: ConversationMessage }) {
  const mine = message.author.kind === 'user'
  return (
    <div className={`ask-msg${mine ? ' from-user' : ''}`}>
      <div className="ask-msg-head">
        <Icon name={mine ? 'person' : 'agent'} size={14} />
        <b>{mine ? message.author.name : message.author.name || 'supervisor'}</b>
        <span className="muted tiny">{timeAgo(message.created_at)}</span>
        {message.cost_usd !== null && (
          <span className="muted tiny">${message.cost_usd.toFixed(4)}</span>
        )}
      </div>

      {message.state === 'pending' && (
        <div className="ask-thinking"><Spinner /> reading the repo…</div>
      )}
      {message.state === 'failed' && (
        <Alert>{message.detail || 'The agent did not answer.'}</Alert>
      )}
      {message.state === 'done' && (
        mine
          ? <div className="ask-msg-body plain">{message.body}</div>
          : <div className="ask-msg-body"><Markdown source={message.body} /></div>
      )}
    </div>
  )
}
