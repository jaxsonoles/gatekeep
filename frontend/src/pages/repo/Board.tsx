import { DragEvent, FormEvent, useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Agent, BoardColumn, BoardData, Card } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { timeAgo } from '../../lib/format'
import { useRepo } from '../../components/RepoLayout'
import { LIVE, PipelineBadges, PipelineSettings, StageButtons, changesRequested } from '../../components/Pipeline'
import { Alert, Avatar, Icon, Loading, Spinner } from '../../components/ui'

/** What each lane means. The role decides; the name is yours. */
const ROLE_HINT: Partial<Record<string, string>> = {
  backlog: 'Issues land here, and a card comes back here when its review asked for changes. Send one to spec, or straight to implement.',
  ready: 'Queued — the worker picks these up in order',
  doing: 'An agent is working',
  review: 'A pull request is waiting for you',
  done: 'Merged',
}

export function BoardPage() {
  const { repo, mine } = useRepo()
  const full = `${repo.owner}/${repo.name}`
  const base = `/api/repos/${full}/board`
  const board = useAsync(() => api.get<BoardData>(base), [repo.id])
  const agents = useAsync(() => api.get<{ agents: Agent[] }>('/api/agents'), [])
  const [error, setError] = useState<string | null>(null)
  const [dragging, setDragging] = useState<Card | null>(null)
  const [over, setOver] = useState<number | null>(null)
  const [editing, setEditing] = useState<number | null>(null)
  const [settings, setSettings] = useState(false)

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
  const agentList = agents.data?.agents ?? []
  const unset = !data.board.implement_agent_id

  return (
    <div>
      <div className="section-head">
        <div>
          <h2 className="h2" style={{ margin: 0 }}>{data.board.name}</h2>
          <p className="muted tiny" style={{ margin: '4px 0 0', maxWidth: 620 }}>
            Every issue is a card here. Send one to an agent and watch it move:
            queued, in progress, then a pull request for you to merge. You only
            ever need the Issues and Pull requests tabs — this is the view of
            what the agents are doing.
          </p>
        </div>
        <span className="grow" />
        {live && <span className="badge cyan"><Spinner /> run in flight</span>}
        {mine && (
          <button className={`btn sm${unset ? ' primary' : ''}`}
            onClick={() => setSettings(!settings)}>
            <Icon name="agent" size={13} /> Pipeline
          </button>
        )}
      </div>

      {mine && (settings || unset) && (
        <PipelineSettings repo={full} board={data.board} agents={agentList}
          onDone={() => { setSettings(false); board.reload() }} />
      )}

      {error && <Alert>{error}</Alert>}

      <div className="board">
        {data.columns.map((col) => {
          const cards = byColumn(col.id)
          const atLimit = col.wip_limit > 0 && cards.length >= col.wip_limit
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
                  <span className={`wip${atLimit ? ' full' : ''}`} title="WIP limit">
                    / {col.wip_limit}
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
                  column={col} base={base} cardCount={cards.length}
                  onDone={() => { setEditing(null); board.reload() }} />
              )}
              {ROLE_HINT[col.role] && (
                <div className="board-col-hint">{ROLE_HINT[col.role]}</div>
              )}

              <div className="board-col-body">
                {cards.map((card) => (
                  <CardTile
                    key={card.id} card={card} repo={full} data={data}
                    agents={agentList}
                    onDragStart={() => setDragging(card)}
                    onChange={act} base={base}
                  />
                ))}
                {col.role === 'backlog' && (
                  <Composer repo={full} onDone={board.reload} />
                )}
              </div>
            </section>
          )
        })}
        <NewColumn base={base} onDone={board.reload} />
      </div>
    </div>
  )
}


function ColumnSettings({ column, base, cardCount, onDone }: {
  column: BoardColumn; base: string; cardCount: number; onDone: () => void
}) {
  const [name, setName] = useState(column.name)
  const [role, setRole] = useState(column.role)
  const [wip, setWip] = useState(column.wip_limit)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save() {
    setBusy(true); setError(null)
    try {
      await api.patch(`${base}/columns/${column.id}`, { name, role, wip_limit: wip })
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
      <p className="hint tiny">
        The role is what gatekeep moves cards by — issues land in <i>backlog</i>,
        a queued run sits in <i>ready</i>, a pull waits in <i>review</i>. The
        name is only a label.
      </p>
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
      <input className="input sm" autoFocus value={name} placeholder="Blocked"
        onChange={(e) => setName(e.target.value)} />
      <div className="row" style={{ gap: 8, marginTop: 8 }}>
        <button className="btn primary sm" disabled={busy || !name}>Add</button>
        <button type="button" className="btn sm" onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </form>
  )
}

function CardTile({ card, repo, data, agents, base, onDragStart, onChange }: {
  card: Card; repo: string; data: BoardData; agents: Agent[]; base: string
  onDragStart: () => void
  onChange: (fn: () => Promise<unknown>) => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const inFlight = !!card.run_status && LIVE.includes(card.run_status)

  return (
    <article className={`board-card${inFlight ? ' live' : ''}`}
      draggable onDragStart={onDragStart}>
      <div className="row" style={{ gap: 6, alignItems: 'flex-start' }}>
        {card.issue_number ? (
          <Link className="card-num mono" to={`/${repo}/issues/${card.issue_number}`}
            title={`Issue #${card.issue_number}`}>#{card.issue_number}</Link>
        ) : (
          <span className="card-num mono" title="A card with no issue">·{card.number}</span>
        )}
        <span className="grow card-title" onClick={() => setOpen(!open)}>{card.title}</span>
      </div>

      {(card.agent_name || card.run_status || card.pull_number || card.stage) && (
        <div className="row wrap card-meta">
          {card.agent_name && (
            <span className="row" style={{ gap: 5 }}>
              <Avatar name={card.agent_name} size="sm" agent />
              <span className="mono tiny">{card.agent_name}</span>
            </span>
          )}
          <PipelineBadges card={card} repo={repo} />
        </div>
      )}
      {card.blocked_by_number != null && (
        <div className="row wrap card-meta">
          <span className={`badge ${card.blocker_role === 'done' ? 'plain' : 'amber'}`}
            title={card.blocker_role === 'done'
              ? 'The card this one waited for is done'
              : 'Not dispatched until that card reaches Done'}>
            {card.blocker_role === 'done' ? 'after' : 'blocked by'} #{card.blocked_by_number}
          </span>
        </div>
      )}

      {open && (
        <CardDetail card={card} repo={repo} data={data} agents={agents} base={base}
          onChange={onChange} onClose={() => setOpen(false)} />
      )}
    </article>
  )
}

function CardDetail({ card, repo, data, agents, base, onChange, onClose }: {
  card: Card; repo: string; data: BoardData; agents: Agent[]; base: string
  onChange: (fn: () => Promise<unknown>) => Promise<void>
  onClose: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [blocker, setBlocker] = useState(String(card.blocked_by_number ?? ''))
  const blockerDirty = (Number(blocker) || 0) !== (card.blocked_by_number ?? 0)
  const [budget, setBudget] = useState(String(card.budget_usd || ''))
  const budgetDirty = (Number(budget) || 0) !== (card.budget_usd ?? 0)
  return (
    <div className="card-detail">
      {card.body && <p className="tiny muted card-body">{card.body}</p>}
      {changesRequested(card) && (
        <p className="tiny muted" style={{ margin: '0 0 8px' }}>
          The reviewer asked for changes. Its findings are on the issue, and
          <b> Build</b> sends them to the implementer on the same branch.
        </p>
      )}
      {error && <Alert>{error}</Alert>}

      <div className="row" style={{ gap: 6, marginBottom: 8 }}>
        <span className="tiny muted">Blocked by #</span>
        <input className="input mono tiny" type="number" min={0} value={blocker}
          style={{ width: 70 }} placeholder="none"
          onChange={(e) => setBlocker(e.target.value)} />
        {blockerDirty && (
          <button className="btn sm" onClick={() => onChange(() =>
            api.patch(`${base}/cards/${card.number}`, { blocked_by: Number(blocker) || 0 })
              .catch((e) => { setError(e.message); throw e }))}>
            Set
          </button>
        )}
      </div>

      <div className="row" style={{ gap: 6, marginBottom: 8 }}
        title="What this card's runs may cost together. Once spent, no run is dispatched for it until you raise it. 0 is no cap.">
        <span className="tiny muted">Budget $</span>
        <input className="input mono tiny" type="number" min={0} step="0.5" value={budget}
          style={{ width: 70 }} placeholder="none"
          onChange={(e) => setBudget(e.target.value)} />
        {budgetDirty && (
          <button className="btn sm" onClick={() => onChange(() =>
            api.patch(`${base}/cards/${card.number}`, { budget_usd: Number(budget) || 0 })
              .catch((e) => { setError(e.message); throw e }))}>
            Set
          </button>
        )}
      </div>

      <StageButtons repo={repo} board={data.board} agents={agents} card={card}
        onDone={() => onChange(async () => undefined)} onError={setError} />

      <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
        {card.issue_number && (
          <Link className="btn sm" to={`/${repo}/issues/${card.issue_number}`}>
            <Icon name="issue-open" size={12} /> Issue #{card.issue_number}
          </Link>
        )}
        {card.run_id && (
          <Link className="btn sm" to={`/runs/${card.run_id}`}>Run #{card.run_id}</Link>
        )}
        <span className="grow" />
        <button className="btn sm danger" title="Remove from the board"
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

/** Adding to Backlog files an issue: the card is the issue's shadow, and the
 *  Issues page is where a person reads it back. */
function Composer({ repo, onDone }: { repo: string; onDone: () => void }) {
  const [open, setOpen] = useState(false)
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!title.trim()) return
    setBusy(true)
    try {
      await api.post(`/api/repos/${repo}/issues`, { title, body })
      setTitle(''); setBody(''); setOpen(false); onDone()
    } finally { setBusy(false) }
  }

  if (!open) {
    return (
      <button className="board-add" onClick={() => setOpen(true)}>
        <Icon name="plus" size={12} /> New issue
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
          {busy ? <Spinner /> : 'Open issue'}
        </button>
        <button type="button" className="btn sm" onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </form>
  )
}
