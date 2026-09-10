import { FormEvent, ReactNode, useEffect, useRef, useState } from 'react'
import { api, Conversation, ConversationMessage } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { useRepo } from './RepoLayout'
import { Markdown } from './Markdown'
import { Alert, Empty, Icon, Loading, Spinner } from './ui'
import { timeAgo } from '../lib/format'

const POLL_MS = 1500

export interface ConversationViewProps {
  /** ask and plan are separate threads of separate kinds; a view shows one. */
  kind: 'ask' | 'plan'
  heading: string
  emptyTitle: string
  emptyHint: string
  sideBlurb: string
  suggestions: string[]
  placeholder: string
  /** Rendered under an agent message — how a plan shows its proposal. */
  extra?: (message: ConversationMessage, convo: Conversation,
           reload: () => void) => ReactNode
}

/**
 * The chat surface, shared by Ask and Plan. The two differ in which role
 * answers and in what an answer may carry, not in how a conversation works.
 */
export function ConversationView(props: ConversationViewProps) {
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
  const mine_kind = (list.data?.conversations ?? []).filter((c) => c.kind === props.kind)

  const refresh = () => {
    if (active === null) return
    api.get<Conversation>(`${base}/${active}`).then(setConvo).catch(() => { /* next tick */ })
    list.reload()
  }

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

  useEffect(() => { foot.current?.scrollIntoView({ block: 'end' }) },
    [messages.length, pending])

  async function submit(e: FormEvent) {
    e.preventDefault()
    const message = draft.trim()
    if (!message || busy) return
    setBusy(true)
    setError(null)
    try {
      const next = convo
        ? await api.post<Conversation>(`${base}/${convo.number}/messages`, { message })
        : await api.post<Conversation>(base, { message, kind: props.kind })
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
        <h2 className="h1">{props.heading}</h2>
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
          {list.data && (mine_kind.length === 0 ? (
            <div className="panel-body tiny muted">{props.sideBlurb}</div>
          ) : (
            <div className="ask-side-list">
              {mine_kind.map((c) => (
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
              <Empty title={props.emptyTitle} hint={props.emptyHint} />
              <div className="ask-suggestions">
                {props.suggestions.map((s) => (
                  <button key={s} className="btn" onClick={() => setDraft(s)}>{s}</button>
                ))}
              </div>
            </div>
          ) : (
            <div className="ask-messages">
              {messages.map((m) => (
                <Message key={m.id} message={m}>
                  {m.author.kind === 'agent' && props.extra?.(m, convo, refresh)}
                </Message>
              ))}
              <div ref={foot} />
            </div>
          )}

          {error && <div className="panel-body"><Alert>{error}</Alert></div>}

          {mine ? (
            <form className="ask-composer" onSubmit={submit}>
              <textarea className="input" rows={3} value={draft}
                placeholder={convo ? 'Reply…' : props.placeholder}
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
                <button className="btn primary"
                  disabled={busy || pending || spent || !draft.trim()}>
                  {busy || pending ? <Spinner /> : 'Send'}
                </button>
              </div>
            </form>
          ) : (
            <div className="panel-body tiny muted">
              Only this repository's owner can take part.
            </div>
          )}
        </div>
      </div>
    </>
  )
}

function Message({ message, children }:
  { message: ConversationMessage; children?: ReactNode }) {
  const mine = message.author.kind === 'user'
  return (
    <div className={`ask-msg${mine ? ' from-user' : ''}`}>
      <div className="ask-msg-head">
        <Icon name={mine ? 'person' : 'agent'} size={14} />
        <b>{mine ? message.author.name : message.author.name || 'agent'}</b>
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
      {children}
    </div>
  )
}
