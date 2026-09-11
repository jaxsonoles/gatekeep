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
  const [editing, setEditing] = useState<number | null>(null)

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
            run: gatekeep builds a throwaway worktree, drives your coding CLI inside it,
            and brings the card back here with a branch to review.
          </p>
        </div>
        <span className="grow" />
        {live && <span className="badge cyan"><Spinner /> run in flight</span>}
      </div>

      <PipelineSummary columns={data.columns} agents={agents.data?.agents ?? []} />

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
                {!!col.auto_dispatch && (
                  <span className="badge cyan tiny" title="Automated">auto</span>
                )}
                {!!col.open_pull && (
                  <span className="badge violet tiny" title="Opens a pull request">
                    <Icon name="pull" size={10} />
                  </span>
                )}
                <span className="grow" />
                <button className="icon-btn" title="Column settings"
                  onClick={() => setEditing(editing === col.id ? null : col.id)}>
                  <Icon name="settings" size={13} />
                </button>
              </header>
              {editing === col.id && (
                <ColumnSettings
                  column={col} columns={data.columns} base={base}
                  agents={agents.data?.agents ?? []} cardCount={cards.length}
                  onDone={() => { setEditing(null); board.reload() }} />
              )}
              {!col.auto_dispatch && ROLE_HINT[col.role] && (
                <div className="board-col-hint">{ROLE_HINT[col.role]}</div>
              )}
              {!!col.auto_dispatch && (
                <div className="board-col-hint auto">
                  Runs {agents.data?.agents.find((a) => a.id === col.agent_id)?.name
                        ?? 'an agent'} on arrival
                </div>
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
        <NewColumn base={base} onDone={board.reload} />
      </div>
    </div>
  )
}


/** The board's automation in one line. This is the whole feature's story, and
 *  it is the fastest way to see that a gate is where you meant it to be. */
function PipelineSummary({ columns, agents }: {
  columns: BoardColumn[]; agents: Agent[]
}) {
  const automated = columns.filter((c) => c.auto_dispatch).length
  if (!automated) return null
  const name = (id: number | null) => agents.find((a) => a.id === id)?.name
  return (
    <div className="pipeline-summary">
      {columns.map((c, i) => (
        <span key={c.id}>
          {i > 0 && <span className="faint"> → </span>}
          <span className={c.auto_dispatch ? 'auto' : 'manual'}
            title={c.auto_dispatch ? `runs ${name(c.agent_id) ?? 'an agent'}`
                                   : 'waits for you'}>
            {c.name}
          </span>
        </span>
      ))}
      <span className="faint"> · {automated} automated</span>
    </div>
  )
}


function ColumnSettings({ column, columns, agents, base, cardCount, onDone }: {
  column: BoardColumn; columns: BoardColumn[]; agents: Agent[]
  base: string; cardCount: number; onDone: () => void
}) {
  const [name, setName] = useState(column.name)
  const [role, setRole] = useState(column.role)
  const [wip, setWip] = useState(column.wip_limit)
  const [agentId, setAgentId] = useState(column.agent_id ?? 0)
  const [auto, setAuto] = useState(!!column.auto_dispatch)
  const [then, setThen] = useState(column.on_success_column_id ?? 0)
  const [pull, setPull] = useState(!!column.open_pull)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save() {
    setBusy(true); setError(null)
    try {
      await api.patch(`${base}/columns/${column.id}`,
        { name, role, wip_limit: wip })
      // Automation is a separate, human-only endpoint on purpose: the general
      // column PATCH only needs 'board:write', which agent tokens hold.
      await api.put(`${base}/columns/${column.id}/automation`, {
        agent_id: agentId || null,
        auto_dispatch: auto,
        on_success_column_id: then || null,
        open_pull: pull,
      })
      onDone()
    } catch (e: any) { setError(e.message ?? 'Could not save'); setBusy(false) }
  }

  async function remove() {
    if (!confirm(`Delete the “${column.name}” column?`)) return
    setBusy(true); setError(null)
    try { await api.del(`${base}/columns/${column.id}`); onDone() }
    catch (e: any) { setError(e.message ?? 'Could not delete'); setBusy(false) }
  }

  return (
    <div className="col-settings">
      {error && <Alert>{error}</Alert>}
      <label className="tiny">Name
        <input className="input sm" value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <div className="row" style={{ gap: 8 }}>
        <label className="tiny grow">Role
          <select className="input sm" value={role}
            onChange={(e) => setRole(e.target.value as BoardColumn['role'])}>
            {['backlog', 'ready', 'doing', 'review', 'done', 'plain'].map((r) => (
              <option key={r} value={r}>{r}</option>
            ))}
          </select>
        </label>
        <label className="tiny" style={{ width: 78 }}>WIP
          <input className="input sm" type="number" min={0} value={wip}
            onChange={(e) => setWip(Number(e.target.value))} />
        </label>
      </div>

      <div className="col-settings-auto">
        <label className="checkline tiny">
          <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
          <span><b>Run an agent when a card arrives here</b></span>
        </label>
        <label className="tiny">Agent
          <select className="input sm" value={agentId}
            onChange={(e) => setAgentId(Number(e.target.value))}>
            <option value={0}>none</option>
            {agents.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}{a.role_name ? ` (${a.role_name})` : ''}
              </option>
            ))}
          </select>
        </label>
        <label className="tiny">Then move to
          <select className="input sm" value={then}
            onChange={(e) => setThen(Number(e.target.value))}>
            <option value={0}>the next column</option>
            {columns.filter((c) => c.id !== column.id).map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </label>
        <p className="hint tiny">
          Whoever moves the card — you or the previous stage. A column with this
          off is where the chain waits for you.
        </p>
        <label className="checkline tiny">
          <input type="checkbox" checked={pull} onChange={(e) => setPull(e.target.checked)} />
          <span><b>Open a pull request on arrival</b> — <span className="muted">
            usually the column where the chain stops, so what waits for you is a
            diff rather than a branch name.
          </span></span>
        </label>
      </div>

      <div className="row" style={{ gap: 8 }}>
        <button className="btn primary sm" disabled={busy} onClick={save}>
          {busy ? <Spinner /> : 'Save'}
        </button>
        <span className="grow" />
        <button className="btn danger sm" disabled={busy || cardCount > 0}
          title={cardCount > 0 ? 'Move its cards out first' : 'Delete this column'}
          onClick={remove}>Delete</button>
      </div>
    </div>
  )
}


function NewColumn({ base, onDone }: { base: string; onDone: () => void }) {
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)

  async function add(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    try { await api.post(`${base}/columns`, { name, role: 'plain' }); setName(''); setOpen(false); onDone() }
    finally { setBusy(false) }
  }

  if (!open) {
    return (
      <button className="board-col add" onClick={() => setOpen(true)}>
        <Icon name="plus" size={14} /> Column
      </button>
    )
  }
  return (
    <form className="board-col" onSubmit={add}>
      <input className="input sm" autoFocus value={name} placeholder="Spec"
        onChange={(e) => setName(e.target.value)} />
      <div className="row" style={{ gap: 8, marginTop: 8 }}>
        <button className="btn primary sm" disabled={busy || !name}>Add</button>
        <button type="button" className="btn sm" onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </form>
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

      {(card.agent_name || card.run_status || card.branch || card.auto_runs > 0) && (
        <div className="row wrap card-meta">
          {card.agent_name && (
            <span className="row" style={{ gap: 5 }}>
              <Avatar name={card.agent_name} size="sm" agent />
              <span className="mono tiny">{card.agent_name}</span>
            </span>
          )}
          {card.run_status && <RunBadge status={card.run_status} />}
          <VerifyBadge status={card.verify_status} />
          {card.auto_runs > 0 && (
            <span className="tiny card-autoruns"
              title="Runs the pipeline has handed this card. Move it yourself to reset.">
              ↻ {card.auto_runs}
            </span>
          )}
        </div>
      )}

      {/* Failed as well as succeeded: a branch that failed its check is exactly
          the one you want to open. Not denied or cancelled though — card.branch
          is stamped at dispatch, before the branch exists, so those would link
          to a ref that was never created. */}
      {card.pull_number ? (
        <Link className="card-branch mono tiny" to={`/${repo}/pulls/${card.pull_number}`}>
          <Icon name="pull" size={11} /> #{card.pull_number}
          {card.pull_state && card.pull_state !== 'open' && ` · ${card.pull_state}`}
        </Link>
      ) : card.branch && LANDED.includes(card.run_status ?? '') && (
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
