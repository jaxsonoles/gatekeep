import { FormEvent, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { AppState, api } from '../../lib/api'
import { usePinGate } from '../../lib/pin'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Icon, Loading, Spinner } from '../../components/ui'
import { QuickStartButton } from './Preview'

const BUILDING = new Set(['queued', 'running', 'awaiting_approval'])

/** One page from a sentence to the tailnet: where the build is, the keys the
 *  app asks for, Try it, and Deploy. Everything here is the owner's. */
export function AppPage() {
  const { repo, reload: reloadRepo } = useRepo()
  const path = `/api/repos/${repo.owner}/${repo.name}`
  const { data, error, loading, reload, setData } =
    useAsync(() => api.get<AppState>(`${path}/app`), [path])

  // While a run is going or the deployment is booting, look again now and then.
  const live = !!data && ((data.card?.run_status && BUILDING.has(data.card.run_status))
    || data.deploy.status === 'starting')
  useEffect(() => {
    if (!live) return
    const t = window.setInterval(reload, 4000)
    return () => window.clearInterval(t)
  }, [live, reload])

  if (loading && !data) return <Loading />
  if (error) return <Alert>{error}</Alert>
  if (!data) return null

  const base = `/${repo.owner}/${repo.name}`
  return (
    <div className="stack" style={{ gap: 18, maxWidth: 760 }}>
      <BuildPanel data={data} base={base} />
      <NeedsPanel data={data} path={path} onChange={setData} />
      <div className="panel">
        <div className="panel-head"><b>Try it</b></div>
        <div className="panel-body stack" style={{ gap: 10 }}>
          <p className="muted tiny" style={{ margin: 0 }}>
            {data.pull
              ? `Runs the build waiting in pull #${data.pull.number} on this server, with your keys, for you only.`
              : 'Runs what is on main on this server, with your keys, for you only.'}
          </p>
          <div><QuickStartButton repo={repo}
            refName={data.pull ? data.pull.head_branch : repo.default_branch} /></div>
        </div>
      </div>
      <DeployPanel data={data} path={path}
        onChange={(next) => { setData(next); reloadRepo() }} />
    </div>
  )
}

function BuildPanel({ data, base }: { data: AppState; base: string }) {
  const card = data.card
  let line = 'Nothing is building.'
  if (card) {
    const stage = card.stage === 'spec' ? 'Plan' : card.stage === 'implement' ? 'Build' : card.stage
    if (card.run_status && BUILDING.has(card.run_status)) line = `${stage} is ${card.run_status.replace('_', ' ')}.`
    else if (data.pull) line = `Built. Pull #${data.pull.number} is waiting.`
    else if (card.column_role === 'done') line = 'Built and merged.'
    else if (card.column_role === 'backlog') line = `${stage} stopped and is waiting for you on the card.`
    else line = `${stage}: ${card.run_status ?? 'not started'}.`
  }
  const check = data.pull?.check
  return (
    <div className="panel">
      <div className="panel-head"><b>Build</b></div>
      <div className="panel-body stack" style={{ gap: 8 }}>
        <div className="row wrap" style={{ gap: 10 }}>
          {card?.run_status && BUILDING.has(card.run_status) && <Spinner />}
          <span>{line}</span>
          {check && (
            <span className={`badge ${check === 'passed' ? 'green' : 'red'}`}>check {check}</span>
          )}
        </div>
        <div className="row wrap tiny" style={{ gap: 14 }}>
          {card && <Link to={`${base}/board`}>Card #{card.number}</Link>}
          {card?.run_id && <Link to={`/runs/${card.run_id}`}>Run #{card.run_id}</Link>}
          {data.pull && <Link to={`${base}/pulls/${data.pull.number}`}>Pull #{data.pull.number}</Link>}
        </div>
      </div>
    </div>
  )
}

function NeedsPanel({ data, path, onChange }: {
  data: AppState; path: string; onChange: (next: AppState) => void
}) {
  const [extra, setExtra] = useState('')
  return (
    <div className="panel">
      <div className="panel-head"><b>Keys</b></div>
      <div className="panel-body stack" style={{ gap: 12 }}>
        <p className="muted tiny" style={{ margin: 0 }}>
          The app reads these from its environment. A value is never shown again
          once saved, and no agent, check or phone message ever sees it.
        </p>
        {data.needs.length === 0 && (
          <p className="tiny" style={{ margin: 0 }}>This app has not asked for any keys.</p>
        )}
        {data.needs.map((need) => (
          <SecretRow key={need.name} path={path} name={need.name}
            description={need.description} set={need.set} unused={!!need.unused}
            onChange={onChange} />
        ))}
        <input className="input sm mono" value={extra} placeholder="Add another key by name"
          onChange={(e) => setExtra(e.target.value.toUpperCase())} style={{ maxWidth: 260 }} />
        {extra && !data.needs.some((n) => n.name === extra) && (
          <SecretRow path={path} name={extra} description="" set={false} unused={false}
            onChange={(next) => { setExtra(''); onChange(next) }} />
        )}
      </div>
    </div>
  )
}

function SecretRow({ path, name, description, set, unused, onChange }: {
  path: string; name: string; description: string; set: boolean; unused: boolean
  onChange: (next: AppState) => void
}) {
  const [value, setValue] = useState('')
  const [editing, setEditing] = useState(!set)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const url = `${path}/env/${encodeURIComponent(name)}`

  async function save(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      onChange(await api.put<AppState>(url, { value }))
      setValue(''); setEditing(false)
    } catch (err: any) {
      setError(err.message ?? String(err))
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    setBusy(true); setError(null)
    try {
      onChange(await api.del<AppState>(url))
    } catch (err: any) {
      setError(err.message ?? String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="stack" style={{ gap: 4 }} onSubmit={save}>
      <div className="row wrap" style={{ gap: 8 }}>
        <code>{name}</code>
        {set ? <span className="badge green">set</span> : <span className="badge amber">needed</span>}
        {unused && <span className="badge plain">not used by the code</span>}
        {description && <span className="tiny muted">{description}</span>}
      </div>
      {editing ? (
        <div className="row" style={{ gap: 8 }}>
          <input className="input sm mono" type="password" autoComplete="off" value={value}
            placeholder="Paste the value" onChange={(e) => setValue(e.target.value)} />
          <button className="btn sm primary" disabled={busy || !value}>
            {busy ? <Spinner /> : 'Save'}
          </button>
          {set && <button type="button" className="btn sm" onClick={() => setEditing(false)}>Cancel</button>}
        </div>
      ) : (
        <div className="row" style={{ gap: 8 }}>
          <button type="button" className="btn sm" onClick={() => setEditing(true)}>Replace</button>
          <button type="button" className="btn sm" disabled={busy} onClick={() => void remove()}>
            Remove
          </button>
        </div>
      )}
      {error && <span className="tiny" style={{ color: 'var(--attention)' }}>{error}</span>}
    </form>
  )
}

function DeployPanel({ data, path, onChange }: {
  data: AppState; path: string; onChange: (next: AppState) => void
}) {
  const { withPin } = usePinGate()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const d = data.deploy
  const missing = data.needs.filter((n) => !n.set && !n.unused).map((n) => n.name)

  async function go() {
    setBusy(true); setError(null)
    try {
      const what = data.pull
        ? `Merge pull #${data.pull.number} into main and deploy it to the tailnet. Every device on the tailnet can open it without signing in.`
        : 'Deploy main to the tailnet. Every device on the tailnet can open it without signing in.'
      const next = await withPin(what, (pin) =>
        api.post<AppState>(`${path}/app/deploy`, undefined, { pin }))
      if (next) onChange(next)
    } catch (err: any) {
      setError(err.message ?? String(err))
    } finally {
      setBusy(false)
    }
  }

  const label = data.pull
    ? (d.enabled ? `Merge #${data.pull.number} and redeploy` : `Merge #${data.pull.number} and deploy`)
    : 'Deploy'
  const offer = !d.enabled || !!data.pull
  return (
    <div className="panel">
      <div className="panel-head"><b>Deploy</b></div>
      <div className="panel-body stack" style={{ gap: 10 }}>
        <div className="row wrap" style={{ gap: 10 }}>
          <span className="badge plain">{d.status}</span>
          {d.url && (
            <a href={d.url} target="_blank" rel="noreferrer">
              <Icon name="globe" size={12} /> {d.url}
            </a>
          )}
          {!d.url && d.address && <span className="tiny muted">{d.address}</span>}
        </div>
        {d.detail && <p className="tiny muted" style={{ margin: 0 }}>{d.detail}</p>}
        {missing.length > 0 && (
          <p className="tiny" style={{ margin: 0 }}>
            Still needs {missing.join(', ')}. It deploys without, and says so on its page.
          </p>
        )}
        {data.refusal && <p className="tiny" style={{ margin: 0 }}>{data.refusal}</p>}
        {offer && (
          <div>
            <button className="btn primary" disabled={busy || !!data.refusal} onClick={() => void go()}>
              {busy ? <Spinner /> : <Icon name="globe" size={12} />} {label}
            </button>
          </div>
        )}
        {error && <span className="tiny" style={{ color: 'var(--attention)' }}>{error}</span>}
      </div>
    </div>
  )
}
