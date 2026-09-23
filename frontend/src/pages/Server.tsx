import { FormEvent, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, DeployServerState, MergeGateState, ServerNotify, WorkerState } from '../lib/api'
import { usePinGate } from '../lib/pin'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../lib/session'
import { timeAgo } from '../lib/format'
import { Alert, Icon, Loading, Spinner } from '../components/ui'

/** The switch that executes runs. It is the one control here that starts
 *  spending — every queued run on the box, as its owner — so it asks for the
 *  PIN, and it never interrupts a run already going: off means nothing new
 *  is claimed. Once flipped here it wins over GATEKEEP_WORKER for good. */
function WorkerPanel() {
  const { refresh } = useSession()
  const { withPin } = usePinGate()
  const state = useAsync(() => api.get<WorkerState>('/api/server/worker'), [])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const data = state.data

  // Queue and running-run counts move on their own; keep them honest.
  useEffect(() => {
    const t = setInterval(() => {
      api.get<WorkerState>('/api/server/worker').then(state.setData).catch(() => {})
    }, 5000)
    return () => clearInterval(t)
  }, [state.setData])

  async function flip() {
    if (!data) return
    const on = !data.enabled
    setBusy(true); setError(null)
    try {
      const next = await withPin(
        on ? 'Turn the worker on. Every queued run on this server starts executing, as its owner.'
           : 'Turn the worker off. Nothing new starts; a run already going finishes.',
        (pin) => api.put<WorkerState>('/api/server/worker', { enabled: on }, { pin }))
      if (next) { state.setData(next); await refresh() }
    } catch (e: any) {
      setError(e.message ?? String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={`panel${data?.enabled ? '' : ' flagged'}`}>
      <div className="panel-head">
        <Icon name="run" /> <b>Worker</b>
        <span className="grow" />
        {data && (data.enabled
          ? <span className="badge green"><span className="dot-ind" /> On</span>
          : <span className="badge plain">Off</span>)}
      </div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        {state.error && <Alert>{state.error}</Alert>}
        {!data ? <Loading label="Checking the worker" /> : (
          <>
            <p style={{ margin: '0 0 12px' }}>
              {data.enabled
                ? 'Dispatched cards are picked up within a few seconds and executed with each owner\'s own Claude Code.'
                : 'Dispatched cards queue and wait. Nothing executes until this is on.'}
              {' '}
              {data.source === 'setting'
                ? 'Set here; it holds across restarts.'
                : <>Following <code>GATEKEEP_WORKER</code> from the environment until you flip it here.</>}
            </p>
            <div className="row tiny faint wrap" style={{ gap: 12, marginBottom: 12 }}>
              <span>{data.queued} queued</span>
              {data.queued_checks != null && data.queued_checks > 0 && (
                <span title="Checks a push queued for open pull requests, run with no agent">
                  {data.queued_checks} check{data.queued_checks === 1 ? '' : 's'} queued
                </span>
              )}
              <span>
                {(data.running_run_ids ?? (data.running_run_id ? [data.running_run_id] : [])).length
                  ? <>running {(data.running_run_ids ?? [data.running_run_id!]).map((id, i) => (
                      <span key={id}>{i > 0 && ', '}<Link to={`/runs/${id}`}>#{id}</Link></span>
                    ))}</>
                  : 'nothing running'}
              </span>
              {data.slots != null && (
                <span title="GATEKEEP_WORKER_SLOTS overall; GATEKEEP_REPO_SLOTS per repository">
                  {data.slots} slot{data.slots === 1 ? '' : 's'}
                  {data.repo_slots != null && <>, {data.repo_slots} per repo</>}
                </span>
              )}
              {data.sandbox && (
                <span title="GATEKEEP_RUN_SANDBOX: a same-account run's CLI inside bubblewrap"
                  style={data.sandbox === 'refusing' ? { color: 'var(--attention)' } : undefined}>
                  sandbox {data.sandbox === 'refusing' ? 'on, but bwrap is missing — runs are refused' : data.sandbox}
                </span>
              )}
            </div>
            <div className="row">
              <button className={`btn ${data.enabled ? 'danger' : 'primary'}`} disabled={busy} onClick={() => void flip()}>
                {busy ? <Spinner /> : data.enabled ? 'Turn the worker off' : 'Turn the worker on'}
              </button>
              <span className="hint" style={{ margin: 0 }}>Asks for your PIN.</span>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

/** The switch that lets a repository be put on the tailnet at all. Off starts
 *  nothing new and leaves whatever is running to its owner's own switch. The
 *  panel also says whether this server can change its Tailscale serve config,
 *  with the one command that fixes it when it cannot. */
function DeployPanel() {
  const { withPin } = usePinGate()
  const state = useAsync(() => api.get<DeployServerState>('/api/server/deploy'), [])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const data = state.data

  useEffect(() => {
    const t = setInterval(() => {
      api.get<DeployServerState>('/api/server/deploy').then(state.setData).catch(() => {})
    }, 5000)
    return () => clearInterval(t)
  }, [state.setData])

  async function flip() {
    if (!data) return
    const on = !data.enabled
    setBusy(true); setError(null)
    try {
      const next = await withPin(
        on ? 'Turn deployments on. Owners can then put a repository on the tailnet from its page, with their PIN.'
           : 'Turn deployments off. Nothing new starts; what is running stays up until its owner turns it off.',
        (pin) => api.put<DeployServerState>('/api/server/deploy', { enabled: on }, { pin }))
      if (next) state.setData(next)
    } catch (e: any) {
      setError(e.message ?? String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={`panel${data?.enabled ? '' : ' flagged'}`}>
      <div className="panel-head">
        <Icon name="globe" /> <b>Deploy to tailnet</b>
        <span className="grow" />
        {data && (data.enabled
          ? <span className="badge green"><span className="dot-ind" /> On</span>
          : <span className="badge plain">Off</span>)}
      </div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        {state.error && <Alert>{state.error}</Alert>}
        {!data ? <Loading label="Checking deployments" /> : (
          <>
            <p style={{ margin: '0 0 12px' }}>
              {data.enabled
                ? 'A repository owner can switch its default branch on from the repository page. It runs on this server and every device on the tailnet can open it.'
                : 'No repository can be put on the tailnet until this is on.'}
              {' '}
              {data.source === 'setting'
                ? 'Set here; it holds across restarts.'
                : <>Following <code>GATEKEEP_DEPLOY</code> from the environment until you flip it here.</>}
            </p>
            <div className="row tiny faint wrap" style={{ gap: 12, marginBottom: 12 }}>
              <span>{data.count} of {data.max} on</span>
              {data.tailnet.ok
                ? <span>served as <span className="mono">https://{data.tailnet.dns_name}:{data.tsport_min}</span> and up</span>
                : <span style={{ color: 'var(--attention)' }}>{data.tailnet.error}</span>}
            </div>
            <div className="row">
              <button className={`btn ${data.enabled ? 'danger' : 'primary'}`} disabled={busy} onClick={() => void flip()}>
                {busy ? <Spinner /> : data.enabled ? 'Turn deployments off' : 'Turn deployments on'}
              </button>
              <span className="hint" style={{ margin: 0 }}>Asks for your PIN.</span>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

/** The merge gate: its mode, and the newest decisions across every
 *  repository, so what the gate would do is readable before it does it. */
function MergeGatePanel() {
  const { withPin } = usePinGate()
  const state = useAsync(() => api.get<MergeGateState>('/api/server/merge-gate'), [])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const data = state.data

  useEffect(() => {
    const t = setInterval(() => {
      api.get<MergeGateState>('/api/server/merge-gate').then(state.setData).catch(() => {})
    }, 15000)
    return () => clearInterval(t)
  }, [state.setData])

  async function flip() {
    if (!data) return
    const live = data.mode !== 'live'
    setBusy(true); setError(null)
    try {
      const next = await withPin(
        live ? 'Turn the merge gate live. On repositories with Auto merge on, a low-risk pull request whose every readiness check is true merges by itself and deploys if the repository is deployed.'
             : 'Put the merge gate back in dry run. It keeps deciding and writing its answers down, and merges nothing.',
        (pin) => api.put<MergeGateState>('/api/server/merge-gate', { mode: live ? 'live' : 'dry_run' }, { pin }))
      if (next) state.setData(next)
    } catch (e: any) {
      setError(e.message ?? String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="merge" /> <b>Merge gate</b>
        <span className="grow" />
        {data && (data.mode === 'live'
          ? <span className="badge green"><span className="dot-ind" /> Live</span>
          : <span className="badge plain">Dry run</span>)}
      </div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        {state.error && <Alert>{state.error}</Alert>}
        {!data ? <Loading label="Reading the gate" /> : (
          <>
            <p style={{ margin: '0 0 12px' }}>
              {data.mode === 'live'
                ? `Low-risk pull requests whose every readiness check is true merge by themselves on repositories with Auto merge on, at most ${data.max_per_sweep} per sweep, each under a numbered decision, and the phone hears each one.`
                : 'The gate decides on every open pull request and writes its answer down, and merges nothing. Each pull request page shows what it would have done.'}
            </p>
            <div className="row" style={{ marginBottom: 12 }}>
              <button className={`btn ${data.mode === 'live' ? 'danger' : 'primary'}`} disabled={busy} onClick={() => void flip()}>
                {busy ? <Spinner /> : data.mode === 'live' ? 'Back to dry run' : 'Turn the gate live'}
              </button>
              <span className="hint" style={{ margin: 0 }}>Asks for your PIN.</span>
            </div>
            {data.decisions.length === 0
              ? <span className="tiny faint">No decisions yet.</span>
              : (
                <div className="itemlist">
                  {data.decisions.map((d) => (
                    <div className="itemrow" key={d.id} style={{ padding: '6px 0' }}>
                      <span className={`badge ${d.decision === 'merge' ? 'green' : d.decision === 'human' ? 'amber' : 'plain'}`}>
                        {d.decision}
                      </span>
                      <div className="grow" style={{ minWidth: 0 }}>
                        <Link className="title truncate" to={`/${d.repo}/pulls/${d.pull_number}`}
                          style={{ display: 'block', fontSize: 13 }}>
                          {d.repo} #{d.pull_number} {d.pull_title}
                        </Link>
                        <div className="meta">
                          risk {d.risk_level} · {d.mode === 'dry_run' ? 'dry run' : 'live'} · #{d.id} · {timeAgo(d.created_at)}
                          {d.reasons.length > 0 && <> · {d.reasons[0]}</>}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
          </>
        )}
      </div>
    </div>
  )
}

/** Instance settings an admin sets in the app: the worker switch, the one bot
 *  every account's phone links to, and the address messages link back to. The
 *  bot token is written here and never read back. */
export function ServerPage() {
  const { host } = useSession()
  const state = useAsync(() => api.get<ServerNotify>('/api/server/notify'), [])
  const [token, setToken] = useState('')
  const [baseUrl, setBaseUrl] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const data = state.data
  const tg = data?.telegram

  useEffect(() => { if (data && baseUrl === null) setBaseUrl(data.base_url) }, [data, baseUrl])

  async function save(body: { bot_token?: string; base_url?: string }, done: string, label: string) {
    setBusy(label); setError(null); setNote(null)
    try {
      state.setData(await api.put<ServerNotify>('/api/server/notify', body))
      setNote(done)
    } catch (e: any) {
      setError(e.message ?? String(e))
    } finally {
      setBusy(null)
    }
  }

  function saveToken(e: FormEvent) {
    e.preventDefault()
    void save({ bot_token: token.trim() }, 'Bot connected. Everyone can now link a phone from their account page.', 'token')
      .then(() => setToken(''))
  }

  function saveUrl(e: FormEvent) {
    e.preventDefault()
    void save({ base_url: (baseUrl ?? '').trim() }, 'Address saved.', 'url')
  }

  return (
    <div className="page-narrow">
      <div className="section-head">
        <div>
          <h1 className="h1">Server</h1>
          <p className="lede-text">
            Settings for this gatekeep on <b>{host}</b>. Anything here is set once for
            everyone; what each person does with it is on their own account page.
          </p>
        </div>
      </div>

      <WorkerPanel />
      <DeployPanel />
      <MergeGatePanel />
      <div style={{ height: 16 }} />

      {error && <Alert>{error}</Alert>}
      {note && <Alert kind="ok">{note}</Alert>}
      {state.loading && !data && <Loading />}
      {state.error && <Alert>{state.error}</Alert>}

      {data && tg && (
        <>
          <form className="panel" onSubmit={saveToken}>
            <div className="panel-head">
              <Icon name="activity" /> <b>Telegram bot</b>
              <span className="grow" />
              {tg.configured
                ? <span className="badge green"><Icon name="check" /> @{tg.bot_username}</span>
                : <span className="badge plain">Not connected</span>}
            </div>
            <div className="panel-body">
              {!tg.enabled && (
                <Alert kind="warn">Sending is switched off (<code>GATEKEEP_NOTIFY=0</code>). The bot can be
                  set up, but nothing leaves the server until it is turned on.</Alert>
              )}
              {tg.poll_error && <Alert kind="warn">Telegram: {tg.poll_error}</Alert>}
              <p style={{ margin: '0 0 12px' }}>
                One bot serves every account on this server: each person links their
                own phone to it and gets their own messages. Make one in Telegram with{' '}
                <b>@BotFather</b> (<code>/newbot</code>), paste its token here, and use
                a bot of its own — a token can only be polled by one program at a time.
              </p>
              {tg.configured && (
                <div className="row tiny faint wrap" style={{ gap: 12, marginBottom: 12 }}>
                  <span>{data.linked_accounts} linked {data.linked_accounts === 1 ? 'phone' : 'phones'}</span>
                  <span>{tg.polled_at ? `last heard from Telegram ${timeAgo(tg.polled_at)}` : 'not polled yet'}</span>
                </div>
              )}
              <div className="field">
                <label htmlFor="bt">{tg.configured ? 'Replace the token' : 'Bot token'}</label>
                <input id="bt" className="input mono" type="password" value={token}
                  autoComplete="off" spellCheck={false} placeholder="123456789:AAH…"
                  onChange={(e) => setToken(e.target.value)} />
                <span className="hint">
                  Checked with Telegram before it is kept, and never shown again.
                  {tg.configured && ' Switching to a different bot unlinks every phone.'}
                </span>
              </div>
              <div className="row">
                <button className="btn primary" disabled={!!busy || !token.trim()}>
                  {busy === 'token' ? <Spinner /> : tg.configured ? 'Replace bot' : 'Connect bot'}
                </button>
                {tg.configured && (
                  <button type="button" className="btn danger" disabled={!!busy} onClick={() => {
                    if (confirm('Remove the bot? Every linked phone is unlinked and queued messages are dropped.'))
                      void save({ bot_token: '' }, 'Bot removed.', 'remove')
                  }}>Remove</button>
                )}
              </div>
            </div>
          </form>

          <div style={{ height: 16 }} />

          <form className="panel" onSubmit={saveUrl}>
            <div className="panel-head"><Icon name="globe" /> <b>Address for links</b></div>
            <div className="panel-body">
              <p style={{ margin: '0 0 12px' }}>
                Where a message's <b>Open in gatekeep</b> button points. Use the address
                phones can reach — over Tailscale that is the <code>tailscale serve</code>{' '}
                name, e.g. <code>https://{host || 'host'}.your-tailnet.ts.net</code>. Leave it
                empty and messages carry no link.
              </p>
              <div className="field">
                <label htmlFor="bu">Address</label>
                <input id="bu" className="input mono" value={baseUrl ?? ''} spellCheck={false}
                  placeholder="https://…" onChange={(e) => setBaseUrl(e.target.value)} />
              </div>
              <button className="btn primary" disabled={!!busy || baseUrl === null || baseUrl === data.base_url}>
                {busy === 'url' ? <Spinner /> : 'Save address'}
              </button>
            </div>
          </form>
        </>
      )}
    </div>
  )
}
