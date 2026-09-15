import { FormEvent, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Automation, AutomationStage, Repo, TriggerEvent, TriggerKind } from '../lib/api'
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

function eventLabel(id: TriggerEvent): string {
  return EVENTS.find((e) => e.id === id)?.label ?? 'pick one'
}

function triggerLabel(a: Automation): string {
  if (a.trigger_kind === 'daily') return `daily at ${a.run_time} UTC`
  if (a.trigger_kind === 'event') return eventLabel(a.trigger_event)
  return 'manual only'
}

interface Draft {
  repo_id: number | ''
  name: string
  task: string
  stage: AutomationStage
  trigger_kind: TriggerKind
  trigger_event: TriggerEvent
  run_time: string
  enabled: boolean
}

const EMPTY_DRAFT: Draft = {
  repo_id: '', name: '', task: '', stage: 'implement',
  trigger_kind: 'daily', trigger_event: '', run_time: '09:00', enabled: true,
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
            A task you save once, with a trigger you choose: a time every day,
            something happening in a repository, or nothing until you press
            Run now. A fired automation is an ordinary card — it queues, it
            waits on the worker, it can be reviewed.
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
            hint="An automation is a card you don't have to file by hand every time. Set the task, pick what sets it off, and gatekeep queues it for you from then on."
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

function TriggerFields({ draft, set }: {
  draft: Draft
  set: <K extends keyof Draft>(k: K, v: Draft[K]) => void
}) {
  return (
    <div className="field">
      <label>Trigger</label>
      <div className="stack" style={{ gap: 8 }}>
        <label className="checkline">
          <input type="radio" name="trigger-kind" checked={draft.trigger_kind === 'daily'}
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
          <input type="radio" name="trigger-kind" checked={draft.trigger_kind === 'event'}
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
          <input type="radio" name="trigger-kind" checked={draft.trigger_kind === 'manual'}
            onChange={() => set('trigger_kind', 'manual')} />
          <span><b>Only when I press Run now</b></span>
        </label>
      </div>
      <span className="hint">
        A burst of matching events between sweeps still fires it once. Only a
        person's own action counts; an agent's push, issue or run never fires it.
      </span>
    </div>
  )
}

function AutomationForm({ onDone }: { onDone: () => void }) {
  const repos = useAsync(() => api.get<{ repos: Repo[] }>('/api/repos?scope=mine'), [])
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setDraft({ ...draft, [k]: v })

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      await api.post('/api/automations', {
        repo_id: Number(draft.repo_id), name: draft.name, task: draft.task,
        stage: draft.stage, trigger_kind: draft.trigger_kind,
        trigger_event: draft.trigger_kind === 'event' ? draft.trigger_event : '',
        run_time: draft.run_time, enabled: draft.enabled,
      })
      onDone()
    } catch (err: any) {
      setError(err.message ?? 'Could not create the automation')
      setBusy(false)
    }
  }

  const ready = draft.repo_id !== '' && draft.name.trim() && draft.task.trim()
    && (draft.trigger_kind !== 'event' || draft.trigger_event)

  return (
    <form className="panel" onSubmit={submit} style={{ marginBottom: 18 }}>
      <div className="panel-head"><b>New automation</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <div className="field">
          <label htmlFor="an">Name</label>
          <input id="an" className="input" value={draft.name} autoFocus
            placeholder="Morning progress report"
            onChange={(e) => set('name', e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="at">Task</label>
          <textarea id="at" className="input" rows={4} value={draft.task}
            placeholder="Send me a progress report of project_x"
            onChange={(e) => set('task', e.target.value)} />
        </div>
        <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
          <div className="field grow" style={{ marginBottom: 0 }}>
            <label htmlFor="ar">Repository</label>
            <select id="ar" className="input" value={draft.repo_id}
              onChange={(e) => set('repo_id', e.target.value ? Number(e.target.value) : '')}>
              <option value="">pick one…</option>
              {(repos.data?.repos ?? []).map((r) => (
                <option key={r.id} value={r.id}>{r.name}</option>
              ))}
            </select>
          </div>
          <div className="field grow" style={{ marginBottom: 0 }}>
            <label htmlFor="as">Stage</label>
            <select id="as" className="input" value={draft.stage}
              onChange={(e) => set('stage', e.target.value as AutomationStage)}>
              {STAGES.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
            </select>
          </div>
        </div>
        <TriggerFields draft={draft} set={set} />
        <button className="btn primary" disabled={busy || !ready}>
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
            {!automation.enabled && <span className="badge plain">off</span>}
            {automation.published && <span className="badge violet tiny">shared</span>}
          </div>
          <div className="muted tiny">{automation.repo_name ?? 'no repository picked'}</div>
          <div className="row tiny faint wrap" style={{ gap: 14, marginTop: 6 }}>
            <span className="mono">{automation.stage}</span>
            <span>{triggerLabel(automation)}</span>
            {automation.last_run_at && <span>last ran {timeAgo(automation.last_run_at)}</span>}
            {automation.trigger_kind === 'daily' && automation.next_run_at && (
              <span>next {fullDate(automation.next_run_at)}</span>
            )}
          </div>
        </div>
        <label className="checkline" title={automation.enabled ? 'Disable' : 'Enable'}>
          <input type="checkbox" checked={automation.enabled} disabled={busy}
            onChange={toggleEnabled} />
        </label>
        <button className="btn sm" disabled={busy || !automation.repo_id} onClick={runNow}
          title={automation.repo_id ? 'Fire it now' : 'Pick a repository first'}>
          {busy ? <Spinner /> : <><Icon name="run" size={12} /> Run now</>}
        </button>
        <button className="btn sm" onClick={() => setEditing(!editing)}>
          {editing ? 'Close' : 'Edit'}
        </button>
        <button className="btn sm ghost" onClick={remove} disabled={busy} title="Delete">
          <Icon name="x" size={12} />
        </button>
      </div>
      {error && <Alert>{error}</Alert>}
      {editing && <AutomationEditor automation={automation} onSaved={onChanged} />}
    </div>
  )
}

function AutomationEditor({ automation, onSaved }: {
  automation: Automation
  onSaved: () => void
}) {
  const repos = useAsync(() => api.get<{ repos: Repo[] }>('/api/repos?scope=mine'), [])
  const [draft, setDraft] = useState<Draft>({
    repo_id: automation.repo_id ?? '', name: automation.name, task: automation.task,
    stage: automation.stage, trigger_kind: automation.trigger_kind,
    trigger_event: automation.trigger_event, run_time: automation.run_time,
    enabled: automation.enabled,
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
      await api.patch(`/api/automations/${automation.id}`, {
        repo_id: draft.repo_id === '' ? null : Number(draft.repo_id),
        name: draft.name, task: draft.task, stage: draft.stage,
        trigger_kind: draft.trigger_kind,
        trigger_event: draft.trigger_kind === 'event' ? draft.trigger_event : '',
        run_time: draft.run_time, enabled: draft.enabled,
      })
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
        <div className="field">
          <label htmlFor={`en-${automation.id}`}>Name</label>
          <input id={`en-${automation.id}`} className="input" value={draft.name}
            onChange={(e) => set('name', e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor={`et-${automation.id}`}>Task</label>
          <textarea id={`et-${automation.id}`} className="input" rows={4} value={draft.task}
            onChange={(e) => set('task', e.target.value)} />
        </div>
        <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
          <div className="field grow" style={{ marginBottom: 0 }}>
            <label htmlFor={`er-${automation.id}`}>Repository</label>
            <select id={`er-${automation.id}`} className="input" value={draft.repo_id}
              onChange={(e) => set('repo_id', e.target.value ? Number(e.target.value) : '')}>
              <option value="">none picked</option>
              {(repos.data?.repos ?? []).map((r) => (
                <option key={r.id} value={r.id}>{r.name}</option>
              ))}
            </select>
          </div>
          <div className="field grow" style={{ marginBottom: 0 }}>
            <label htmlFor={`es-${automation.id}`}>Stage</label>
            <select id={`es-${automation.id}`} className="input" value={draft.stage}
              onChange={(e) => set('stage', e.target.value as AutomationStage)}>
              {STAGES.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
            </select>
          </div>
        </div>
        <TriggerFields draft={draft} set={set} />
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
              lists it under Community Tools. Your repository, whether it is on,
              and when it last or next ran never come with it.
            </span>
          </span>
        </label>
        <button className="btn primary" onClick={save} disabled={busy}>
          {busy ? <Spinner /> : saved ? 'Saved' : 'Save'}
        </button>
      </div>
    </div>
  )
}
