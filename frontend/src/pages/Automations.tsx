import { FormEvent, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Agent, api, Automation, AutomationAccess, AutomationMode, AutomationStage,
  Repo, TriggerEvent, TriggerKind,
} from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { fullDate, timeAgo } from '../lib/format'
import { Alert, Empty, Icon, Loading, Spinner } from '../components/ui'

const STAGES: { id: AutomationStage; label: string }[] = [
  { id: 'spec', label: 'Spec' },
  { id: 'implement', label: 'Implement' },
]

const EVENTS: { id: Exclude<TriggerEvent, ''>; label: string }[] = [
  { id: 'push', label: 'A push lands' },
  { id: 'issue_open', label: 'An issue is opened' },
  { id: 'pull_open', label: 'A pull request is opened' },
]

const ACCESS: { id: AutomationAccess; label: string; hint: string }[] = [
  { id: 'none', label: 'Nothing', hint: 'it works in an empty directory' },
  { id: 'read', label: 'Read a repository', hint: 'a checkout it cannot keep' },
  { id: 'write', label: 'Change a repository', hint: 'a branch of its own, and a pull request' },
]

function eventLabel(id: TriggerEvent): string {
  return EVENTS.find((e) => e.id === id)?.label ?? 'pick one'
}

function triggerLabel(a: Automation): string {
  if (a.trigger_kind === 'daily') return `daily at ${a.run_time} UTC`
  if (a.trigger_kind === 'event') return eventLabel(a.trigger_event)
  return 'manual only'
}

function reachLabel(a: Automation): string {
  if (a.mode === 'card') return `${a.repo_name ?? 'no repository'} · ${a.stage}`
  if (!a.repo_id || a.access === 'none') return 'no repository'
  return `${a.repo_name} · ${a.access === 'write' ? 'may change it' : 'read only'}`
}

interface Draft {
  repo_id: number | ''
  agent_id: number | ''
  name: string
  task: string
  mode: AutomationMode
  access: AutomationAccess
  stage: AutomationStage
  trigger_kind: TriggerKind
  trigger_event: TriggerEvent
  run_time: string
  enabled: boolean
}

const EMPTY_DRAFT: Draft = {
  repo_id: '', agent_id: '', name: '', task: '', mode: 'task', access: 'none',
  stage: 'implement', trigger_kind: 'daily', trigger_event: '',
  run_time: '09:00', enabled: true,
}

/** What the API takes, from what the form holds. A field the chosen mode does
 *  not use is sent empty rather than left over from the other one. */
function payload(draft: Draft) {
  const task = draft.mode === 'task'
  return {
    name: draft.name,
    task: draft.task,
    mode: draft.mode,
    repo_id: draft.repo_id === '' ? null : Number(draft.repo_id),
    agent_id: task && draft.agent_id !== '' ? Number(draft.agent_id) : null,
    access: task ? draft.access : 'none',
    stage: draft.stage,
    trigger_kind: draft.trigger_kind,
    trigger_event: draft.trigger_kind === 'event' ? draft.trigger_event : '',
    run_time: draft.run_time,
    enabled: draft.enabled,
  }
}

function ready(draft: Draft): boolean {
  if (!draft.name.trim() || !draft.task.trim()) return false
  if (draft.trigger_kind === 'event' && !draft.trigger_event) return false
  if (draft.mode === 'card') return draft.repo_id !== ''
  if (draft.agent_id === '') return false
  if (draft.access !== 'none' && draft.repo_id === '') return false
  return true
}

export function AutomationsPage() {
  const automations = useAsync(
    () => api.get<{ automations: Automation[] }>('/api/automations?scope=mine'), [])
  const [creating, setCreating] = useState(false)

  return (
    <div>
      <div className="section-head">
        <div>
          <h1 className="h1">Automations</h1>
          <p className="muted tiny" style={{ margin: '4px 0 0', maxWidth: 620 }}>
            A prompt you save once, with a trigger you choose: a time every day,
            something happening in a repository, or nothing until you press
            Run now. It runs on its own and leaves you the answer. Give it a
            repository only if the work needs one.
          </p>
        </div>
        <span className="grow" />
        <Link to="/community?tab=automations" className="btn">
          <Icon name="globe" size={13} /> Browse shared
        </Link>
        <button className="btn primary" onClick={() => setCreating(!creating)}>
          <Icon name="plus" size={13} /> New automation
        </button>
      </div>

      {creating && (
        <AutomationForm onDone={() => { setCreating(false); automations.reload() }} />
      )}

      {automations.loading && !automations.data && <Loading />}
      {automations.error && <Alert>{automations.error}</Alert>}

      {automations.data && (automations.data.automations.length === 0 ? (
        <div className="panel">
          <Empty title="No automations"
            hint="An automation is a prompt you don't have to type out every time. Write the prompt, pick what sets it off, and gatekeep runs it for you from then on."
            action={<button className="btn primary" onClick={() => setCreating(true)}>New automation</button>} />
        </div>
      ) : (
        <div className="stack">
          {automations.data.automations.map((a) => (
            <AutomationRow key={a.id} automation={a} onChanged={automations.reload} />
          ))}
        </div>
      ))}
    </div>
  )
}

function ModeFields({ draft, set, id }: {
  draft: Draft
  set: <K extends keyof Draft>(k: K, v: Draft[K]) => void
  id: string
}) {
  return (
    <div className="field">
      <label>What it does</label>
      <div className="stack" style={{ gap: 8 }}>
        <label className="checkline">
          <input type="radio" name={`mode-${id}`} checked={draft.mode === 'task'}
            onChange={() => set('mode', 'task')} />
          <span>
            <b>Run the prompt</b> — <span className="muted">
              one run, and its answer is what you read. Nothing is filed and
              nothing lands on a board.
            </span>
          </span>
        </label>
        <label className="checkline">
          <input type="radio" name={`mode-${id}`} checked={draft.mode === 'card'}
            onChange={() => set('mode', 'card')} />
          <span>
            <b>Put it on the board</b> — <span className="muted">
              files the prompt as an issue, adds a card and sends it to a
              stage, for work you want to review and merge.
            </span>
          </span>
        </label>
      </div>
    </div>
  )
}

function ReachFields({ draft, set, id, repos, agents }: {
  draft: Draft
  set: <K extends keyof Draft>(k: K, v: Draft[K]) => void
  id: string
  repos: Repo[]
  agents: Agent[]
}) {
  if (draft.mode === 'card') {
    return (
      <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
        <div className="field grow">
          <label htmlFor={`r-${id}`}>Repository</label>
          <select id={`r-${id}`} className="input" value={draft.repo_id}
            onChange={(e) => set('repo_id', e.target.value ? Number(e.target.value) : '')}>
            <option value="">pick one…</option>
            {repos.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
        </div>
        <div className="field grow">
          <label htmlFor={`s-${id}`}>Stage</label>
          <select id={`s-${id}`} className="input" value={draft.stage}
            onChange={(e) => set('stage', e.target.value as AutomationStage)}>
            {STAGES.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
          </select>
          <span className="hint">The stage's agent runs it, from the board's Pipeline.</span>
        </div>
      </div>
    )
  }

  return (
    <>
      <div className="field">
        <label htmlFor={`a-${id}`}>Agent</label>
        <select id={`a-${id}`} className="input" value={draft.agent_id}
          onChange={(e) => set('agent_id', e.target.value ? Number(e.target.value) : '')}>
          <option value="">pick one…</option>
          {agents.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}{a.role_slug ? ` — ${a.role_slug}` : ''}
            </option>
          ))}
        </select>
        <span className="hint">
          Its role decides the model, the tools and the budget one run may spend.
        </span>
      </div>
      <div className="field">
        <label>What it may reach</label>
        <div className="stack" style={{ gap: 8 }}>
          {ACCESS.map((opt) => (
            <label className="checkline" key={opt.id}>
              <input type="radio" name={`access-${id}`} checked={draft.access === opt.id}
                onChange={() => set('access', opt.id)} />
              <span><b>{opt.label}</b> — <span className="muted">{opt.hint}</span></span>
            </label>
          ))}
        </div>
      </div>
      {draft.access !== 'none' && (
        <div className="field">
          <label htmlFor={`r-${id}`}>Repository</label>
          <select id={`r-${id}`} className="input" value={draft.repo_id}
            onChange={(e) => set('repo_id', e.target.value ? Number(e.target.value) : '')}>
            <option value="">pick one…</option>
            {repos.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
          <span className="hint">
            {draft.access === 'write'
              ? 'It commits on a branch of its own and opens a pull request. The default branch is never written, and the agent’s role still decides which files it may leave.'
              : 'The checkout is thrown away when the run ends.'}
          </span>
        </div>
      )}
    </>
  )
}

function TriggerFields({ draft, set, id }: {
  draft: Draft
  set: <K extends keyof Draft>(k: K, v: Draft[K]) => void
  id: string
}) {
  return (
    <div className="field">
      <label>Trigger</label>
      <div className="stack" style={{ gap: 8 }}>
        <label className="checkline">
          <input type="radio" name={`trigger-kind-${id}`} checked={draft.trigger_kind === 'daily'}
            onChange={() => set('trigger_kind', 'daily')} />
          <span>
            <b>Every day at a time</b>
            {draft.trigger_kind === 'daily' && (
              <span className="row" style={{ gap: 8, marginTop: 6 }}>
                <input className="input mono" style={{ width: 100 }} value={draft.run_time}
                  placeholder="09:00" onChange={(e) => set('run_time', e.target.value)} />
                <span className="faint tiny">UTC, 24-hour</span>
              </span>
            )}
          </span>
        </label>
        <label className="checkline">
          <input type="radio" name={`trigger-kind-${id}`} checked={draft.trigger_kind === 'event'}
            onChange={() => set('trigger_kind', 'event')} />
          <span>
            <b>When something happens</b>
            {draft.trigger_kind === 'event' && (
              <select className="input" style={{ marginTop: 6 }} value={draft.trigger_event}
                onChange={(e) => set('trigger_event', e.target.value as TriggerEvent)}>
                <option value="">pick one…</option>
                {EVENTS.map((ev) => <option key={ev.id} value={ev.id}>{ev.label}</option>)}
              </select>
            )}
          </span>
        </label>
        <label className="checkline">
          <input type="radio" name={`trigger-kind-${id}`} checked={draft.trigger_kind === 'manual'}
            onChange={() => set('trigger_kind', 'manual')} />
          <span><b>Only when I press Run now</b></span>
        </label>
      </div>
      <span className="hint">
        An event needs a repository to watch. A burst of matching events between
        sweeps still fires it once, and only a person's own action counts; an
        agent's push, issue or run never fires it.
      </span>
    </div>
  )
}

/** Everything both the create form and the editor show, in the same order. */
function AutomationFields({ draft, set, id }: {
  draft: Draft
  set: <K extends keyof Draft>(k: K, v: Draft[K]) => void
  id: string
}) {
  const repos = useAsync(() => api.get<{ repos: Repo[] }>('/api/repos?scope=mine'), [])
  const agents = useAsync(() => api.get<{ agents: Agent[] }>('/api/agents'), [])

  return (
    <>
      <div className="field">
        <label htmlFor={`n-${id}`}>Name</label>
        <input id={`n-${id}`} className="input" value={draft.name}
          placeholder="Morning progress report"
          onChange={(e) => set('name', e.target.value)} />
      </div>
      <div className="field">
        <label htmlFor={`t-${id}`}>Prompt</label>
        <textarea id={`t-${id}`} className="input" rows={5} value={draft.task}
          placeholder="Read the last day of commits and tell me what changed."
          onChange={(e) => set('task', e.target.value)} />
        <span className="hint">
          Sent as you write it, word for word. Say what you want back.
        </span>
      </div>
      <ModeFields draft={draft} set={set} id={id} />
      <ReachFields draft={draft} set={set} id={id}
        repos={repos.data?.repos ?? []} agents={agents.data?.agents ?? []} />
      <TriggerFields draft={draft} set={set} id={id} />
    </>
  )
}

function AutomationForm({ onDone }: { onDone: () => void }) {
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setDraft({ ...draft, [k]: v })

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      await api.post('/api/automations', payload(draft))
      onDone()
    } catch (err: any) {
      setError(err.message ?? 'Could not create the automation')
      setBusy(false)
    }
  }

  return (
    <form className="panel" onSubmit={submit} style={{ marginBottom: 18 }}>
      <div className="panel-head"><b>New automation</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <AutomationFields draft={draft} set={set} id="new" />
        <button className="btn primary" disabled={busy || !ready(draft)}>
          {busy ? <Spinner /> : 'Create'}
        </button>
      </div>
    </form>
  )
}

function AutomationRow({ automation, onChanged }: {
  automation: Automation
  onChanged: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function toggleEnabled() {
    setBusy(true); setError(null)
    try {
      await api.patch(`/api/automations/${automation.id}`, { enabled: !automation.enabled })
      onChanged()
    } catch (e: any) { setError(e.message ?? 'Could not change it') }
    finally { setBusy(false) }
  }

  async function runNow() {
    setBusy(true); setError(null)
    try {
      await api.post(`/api/automations/${automation.id}/run`)
      onChanged()
    } catch (e: any) { setError(e.message ?? 'Could not start it') }
    finally { setBusy(false) }
  }

  async function remove() {
    if (!confirm(`Delete automation "${automation.name}"?`)) return
    setBusy(true); setError(null)
    try {
      await api.del(`/api/automations/${automation.id}`)
      onChanged()
    } catch (e: any) { setError(e.message ?? 'Could not delete it'); setBusy(false) }
  }

  return (
    <div className="card">
      <div className="row wrap">
        <span className="state-icon draft"><Icon name="clock" /></span>
        <div className="grow" style={{ minWidth: 0 }}>
          <div className="row wrap" style={{ gap: 8 }}>
            <b>{automation.name}</b>
            <span className="badge plain tiny">
              {automation.mode === 'task' ? 'prompt' : 'card'}
            </span>
            {!automation.enabled && <span className="badge plain">off</span>}
            {automation.published && <span className="badge violet tiny">shared</span>}
          </div>
          <div className="muted tiny">
            {reachLabel(automation)}
            {automation.mode === 'task' && automation.agent_name
              && ` · ${automation.agent_name}`}
          </div>
          <div className="row tiny faint wrap" style={{ gap: 14, marginTop: 6 }}>
            <span>{triggerLabel(automation)}</span>
            {automation.last_run_at && (
              automation.last_run_id
                ? <Link to={`/runs/${automation.last_run_id}`}>
                    last ran {timeAgo(automation.last_run_at)}
                  </Link>
                : <span>last ran {timeAgo(automation.last_run_at)}</span>
            )}
            {automation.trigger_kind === 'daily' && automation.next_run_at && (
              <span>next {fullDate(automation.next_run_at)}</span>
            )}
          </div>
        </div>
        <label className="checkline" title={automation.enabled ? 'Disable' : 'Enable'}>
          <input type="checkbox" checked={automation.enabled} disabled={busy}
            onChange={toggleEnabled} />
        </label>
        <button className="btn sm" disabled={busy || !!automation.blocker} onClick={runNow}
          title={automation.blocker || 'Fire it now'}>
          {busy ? <Spinner /> : <><Icon name="run" size={12} /> Run now</>}
        </button>
        <button className="btn sm" onClick={() => setEditing(!editing)}>
          {editing ? 'Close' : 'Edit'}
        </button>
        <button className="btn sm ghost" onClick={remove} disabled={busy} title="Delete">
          <Icon name="x" size={12} />
        </button>
      </div>
      {automation.blocker && (
        <div className="muted tiny" style={{ marginTop: 8 }}>
          <Icon name="alert" size={12} /> {automation.blocker}
        </div>
      )}
      {error && <Alert>{error}</Alert>}
      {editing && <AutomationEditor automation={automation} onSaved={onChanged} />}
    </div>
  )
}

function AutomationEditor({ automation, onSaved }: {
  automation: Automation
  onSaved: () => void
}) {
  const [draft, setDraft] = useState<Draft>({
    repo_id: automation.repo_id ?? '', agent_id: automation.agent_id ?? '',
    name: automation.name, task: automation.task, mode: automation.mode,
    access: automation.access, stage: automation.stage,
    trigger_kind: automation.trigger_kind, trigger_event: automation.trigger_event,
    run_time: automation.run_time, enabled: automation.enabled,
  })
  const [topics, setTopics] = useState(automation.topics.join(', '))
  const [published, setPublished] = useState(automation.published)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => {
    setDraft({ ...draft, [k]: v }); setSaved(false)
  }

  async function save() {
    setBusy(true); setError(null)
    try {
      await api.patch(`/api/automations/${automation.id}`, payload(draft))
      const newTopics = topics.split(',').map((t) => t.trim()).filter(Boolean)
      const topicsChanged = newTopics.join(',') !== automation.topics.join(',')
      if (published !== automation.published || topicsChanged) {
        await api.put(`/api/automations/${automation.id}/publish`, {
          published, topics: newTopics,
        })
      }
      setSaved(true)
      onSaved()
    } catch (e: any) {
      setError(e.message ?? 'Could not save')
    } finally { setBusy(false) }
  }

  return (
    <div className="panel" style={{ marginTop: 12 }}>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <AutomationFields draft={draft} set={set} id={String(automation.id)} />
        <div className="field">
          <label htmlFor={`ep-${automation.id}`}>Topics</label>
          <input id={`ep-${automation.id}`} className="input mono" value={topics}
            placeholder="reports, daily"
            onChange={(e) => { setTopics(e.target.value); setSaved(false) }} />
        </div>
        <label className="checkline">
          <input type="checkbox" checked={published}
            onChange={(e) => { setPublished(e.target.checked); setSaved(false) }} />
          <span>
            <b>Share this automation</b> — <span className="muted">
              lists it under Community Tools. The name, prompt and trigger go
              with it. Your repository, your agent, what it may reach and when
              it last ran never do.
            </span>
          </span>
        </label>
        <button className="btn primary" onClick={save} disabled={busy || !ready(draft)}>
          {busy ? <Spinner /> : saved ? 'Saved' : 'Save'}
        </button>
      </div>
    </div>
  )
}
