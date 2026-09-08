import { DragEvent, FormEvent, useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Agent, BoardColumn, BoardData, Card } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { timeAgo } from '../../lib/format'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Avatar, Icon, Loading, RunBadge, Spinner, VerifyBadge } from '../../components/ui'

const LIVE = ['queued', 'running', 'awaiting_approval']
// Statuses that mean the worker actually got as far as creating the branch.
const LANDED = ['succeeded', 'failed']

/** Columns whose role says something about automation get a hint in the header. */
const ROLE_HINT: Partial<Record<string, string>> = {
  ready: 'Agents pick work up from here',
  doing: 'A run is in flight',
  review: 'Finished — a branch is waiting for you',
}

export function BoardPage() {
  const { repo } = useRepo()
  const base = `/api/repos/${repo.owner}/${repo.name}/board`
  const board = useAsync(() => api.get<BoardData>(base), [repo.id])
  const agents = useAsync(() => api.get<{ agents: Agent[] }>('/api/agents'), [])
  const [error, setError] = useState<string | null>(null)
  const [dragging, setDragging] = useState<Card | null>(null)
  const [over, setOver] = useState<number | null>(null)

  const data = board.data
  const live = useMemo(
    () => (data?.cards ?? []).some((c) => c.run_status && LIVE.includes(c.run_status)),
    [data],
  )

  // Only poll while something is actually in flight — an idle board sits still.
  const reload = board.reload
  useEffect(() => {
    if (!live) return
    const t = setInterval(reload, 4000)
    return () => clearInterval(t)
  }, [live, reload])

  const act = useCallback(async (fn: () => Promise<unknown>) => {
    setError(null)
    try { await fn(); board.reload() } catch (e: any) { setError(e.message ?? 'Failed') }
  }, [board])

  async function drop(column: BoardColumn, index: number) {
    const card = dragging
    setDragging(null); setOver(null)
    if (!card) return
    if (card.column_id === column.id) return
    await act(() => api.post(`${base}/cards/${card.number}/move`,
      { column_id: column.id, index }))
  }

  // Only on the first load: `loading` flips true on every 4s poll too, and
  // returning here would blank the whole board each time it refreshed.
  if (board.loading && !board.data) return <Loading label="Loading board" />
  if (board.error || !data) return <Alert>{board.error ?? 'No board'}</Alert>

  const byColumn = (id: number) =>
    data.cards.filter((c) => c.column_id === id).sort((a, b) => a.position - b.position)

  return (
    <div>
      <div className="section-head">
        <div>
          <h2 className="h2" style={{ margin: 0 }}>{data.board.name}</h2>
          <p className="muted tiny" style={{ margin: '4px 0 0', maxWidth: 620 }}>
            Plan work as cards, then hand one to an agent. Dispatching a card opens a
            run: gitit builds a throwaway worktree, drives your coding CLI inside it,
            and brings the card back here with a branch to review.
          </p>
        </div>
        <span className="grow" />
        {live && <span className="badge cyan"><Spinner /> run in flight</span>}
      </div>

      {error && <Alert>{error}</Alert>}

      <div className="board">
        {data.columns.map((col) => {
          const cards = byColumn(col.id)
          const full = col.wip_limit > 0 && cards.length >= col.wip_limit
          return (
            <section
              key={col.id}
              className={`board-col${over === col.id ? ' over' : ''}`}
              onDragOver={(e: DragEvent) => { e.preventDefault(); setOver(col.id) }}
              onDragLeave={() => setOver((v) => (v === col.id ? null : v))}
              onDrop={() => drop(col, cards.length)}
            >
              <header className="board-col-head">
                <span className={`role-dot ${col.role}`} />
                <b>{col.name}</b>
                <span className="count">{cards.length}</span>
                {col.wip_limit > 0 && (
                  <span className={`wip${full ? ' full' : ''}`} title="WIP limit">
                    / {col.wip_limit}
                  </span>
                )}
              </header>
              {ROLE_HINT[col.role] && (
                <div className="board-col-hint">{ROLE_HINT[col.role]}</div>
              )}

              <div className="board-col-body">
                {cards.map((card) => (
                  <CardTile
                    key={card.id} card={card} repo={`${repo.owner}/${repo.name}`}
                    agents={agents.data?.agents ?? []}
                    onDragStart={() => setDragging(card)}
                    onChange={act} base={base}
                  />
                ))}
                <Composer base={base} columnId={col.id} onDone={board.reload} />
              </div>
            </section>
          )
        })}
      </div>
    </div>
  )
}

function CardTile({ card, repo, agents, base, onDragStart, onChange }: {
  card: Card; repo: string; agents: Agent[]; base: string
  onDragStart: () => void
  onChange: (fn: () => Promise<unknown>) => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const inFlight = !!card.run_status && LIVE.includes(card.run_status)

  return (
    <article className={`board-card${inFlight ? ' live' : ''}`}
      draggable onDragStart={onDragStart}>
      <div className="row" style={{ gap: 6, alignItems: 'flex-start' }}>
        <span className="card-num mono">#{card.number}</span>
        <span className="grow card-title" onClick={() => setOpen(!open)}>{card.title}</span>
      </div>

      {(card.agent_name || card.run_status || card.branch) && (
        <div className="row wrap card-meta">
          {card.agent_name && (
            <span className="row" style={{ gap: 5 }}>
              <Avatar name={card.agent_name} size="sm" agent />
              <span className="mono tiny">{card.agent_name}</span>
            </span>
          )}
          {card.run_status && <RunBadge status={card.run_status} />}
          <VerifyBadge status={card.verify_status} />
        </div>
      )}

      {/* Failed as well as succeeded: a branch that failed its check is exactly
          the one you want to open. Not denied or cancelled though — card.branch
          is stamped at dispatch, before the branch exists, so those would link
          to a ref that was never created. */}
      {card.branch && LANDED.includes(card.run_status ?? '') && (
        <Link className="card-branch mono tiny"
          to={`/${repo}/commits?ref=${encodeURIComponent(card.branch)}`}>
          <Icon name="branch" size={11} /> {card.branch}
        </Link>
      )}

      {open && (
        <CardDetail card={card} agents={agents} base={base}
          onChange={onChange} onClose={() => setOpen(false)} />
      )}
    </article>
  )
}

function CardDetail({ card, agents, base, onChange, onClose }: {
  card: Card; agents: Agent[]; base: string
  onChange: (fn: () => Promise<unknown>) => Promise<void>
  onClose: () => void
}) {
  const [agentId, setAgentId] = useState(card.agent_id ?? 0)
  const [busy, setBusy] = useState(false)
  const canDispatch = !!agentId &&
    (!card.run_status || !LIVE.includes(card.run_status))

  async function dispatch() {
    setBusy(true)
    await onChange(() => api.post(`${base}/cards/${card.number}/dispatch`,
      { agent_id: agentId }))
    setBusy(false)
  }

  return (
    <div className="card-detail">
      {card.body && <p className="tiny muted card-body">{card.body}</p>}

      <div className="field" style={{ marginBottom: 8 }}>
        <label className="tiny">Agent</label>
        <select className="input sm" value={agentId}
          onChange={(e) => {
            const id = Number(e.target.value)
            setAgentId(id)
            onChange(() => api.patch(`${base}/cards/${card.number}`,
              { agent_id: id || null }))
          }}>
          <option value={0}>Unassigned</option>
          {agents.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
      </div>

      <div className="row" style={{ gap: 6 }}>
        <button className="btn sm primary" disabled={!canDispatch || busy}
          onClick={dispatch}
          title={canDispatch ? 'Open a run for this card' : 'Assign an agent first'}>
          {busy ? <Spinner /> : <><Icon name="run" size={12} /> Dispatch</>}
        </button>
        {card.run_id && (
          <Link className="btn sm" to={`/runs/${card.run_id}`}>Run #{card.run_id}</Link>
        )}
        <span className="grow" />
        <button className="btn sm danger"
          onClick={() => onChange(() => api.del(`${base}/cards/${card.number}`))}>
          <Icon name="x" size={12} />
        </button>
        <button className="btn sm" onClick={onClose}><Icon name="chevron" size={12} /></button>
      </div>
      <div className="tiny faint" style={{ marginTop: 6 }}>
        opened {timeAgo(card.created_at)} by {card.author.name}
      </div>
    </div>
  )
}

function Composer({ base, columnId, onDone }: {
  base: string; columnId: number; onDone: () => void
}) {
  const [open, setOpen] = useState(false)
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!title.trim()) return
    setBusy(true)
    try {
      await api.post(`${base}/cards`, { title, body, column_id: columnId })
      setTitle(''); setBody(''); setOpen(false); onDone()
    } finally { setBusy(false) }
  }

  if (!open) {
    return (
      <button className="board-add" onClick={() => setOpen(true)}>
        <Icon name="plus" size={12} /> Add card
      </button>
    )
  }

  return (
    <form className="board-card composing" onSubmit={submit}>
      <input className="input sm" autoFocus placeholder="What needs doing?"
        value={title} onChange={(e) => setTitle(e.target.value)} />
      <textarea className="textarea sm" rows={3}
        placeholder="Context for the agent — files to touch, constraints, done-when."
        value={body} onChange={(e) => setBody(e.target.value)} />
      <div className="row" style={{ gap: 6 }}>
        <button className="btn sm primary" disabled={busy || !title.trim()}>
          {busy ? <Spinner /> : 'Add'}
        </button>
        <button type="button" className="btn sm" onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </form>
  )
}
