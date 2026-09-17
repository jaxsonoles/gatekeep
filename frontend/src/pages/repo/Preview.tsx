import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Deploy, LIVE_PREVIEW, Preview, PreviewList, PreviewSuggestions, Repo, api } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { RefPicker } from '../../components/RefPicker'
import { Alert, Empty, Icon, Loading, Spinner } from '../../components/ui'
import { timeAgo } from '../../lib/format'

const TONE: Record<string, string> = {
  starting: 'cyan', running: 'green', failed: 'red', exited: 'amber', stopped: 'plain',
  off: 'plain',
}


/** Start `ref` and go watch it. Lives here rather than in ui.tsx because it is
 *  the same action as the button on the preview page, and there should be one
 *  of it — Branches and Code both mount this. */
export function QuickStartButton({ repo, refName, size = '' }:
  { repo: Repo; refName: string; size?: '' | 'sm' }) {
  const navigate = useNavigate()
  const [busy, setBusy] = useState(false)
  const base = `/${repo.owner}/${repo.name}`
  const to = `${base}/preview?ref=${encodeURIComponent(refName)}`

  async function go() {
    setBusy(true)
    try {
      await api.post<Preview>(`/api/repos/${repo.owner}/${repo.name}/previews`,
        { ref: refName })
    } catch { /* the preview page shows why, and it is where we are going */ }
    navigate(to)
  }

  // The field is owner-only in the payload, so undefined means "not yours" and
  // '' means "yours, not set up yet". Offering a button that 403s is worse than
  // not offering one — so a visitor gets it only when the server says a
  // sandboxed start would work.
  if (repo.preview_cmd === undefined) {
    if (!repo.can_quick_start) return null
    return (
      <button className={`btn ${size}`.trim()} onClick={go} disabled={busy}
        title="Runs in a sandbox: no access to the repo store, this server's home, or other previews">
        {busy ? <Spinner /> : <Icon name="preview" size={12} />} Quick start
        <span className="badge plain">sandboxed</span>
      </button>
    )
  }


  // Not set up yet. Say so on the button — the previous version showed "Quick
  // start" here too, which is how you end up looking at a control that does
  // something other than what it is named.
  if (repo.preview_cmd === '') {
    return (
      <button className={`btn ${size}`.trim()} onClick={() => navigate(to)}
        title="This repository has no start command yet">
        <Icon name="preview" size={12} /> Set up preview
      </button>
    )
  }

  return (
    <button className={`btn ${size}`.trim()} onClick={go} disabled={busy}>
      {busy ? <Spinner /> : <Icon name="preview" size={12} />} Quick start
    </button>
  )
}

export function PreviewPage() {
  const { repo, ref, setRef, reload: reloadRepo } = useRepo()
  const root = `/api/repos/${repo.owner}/${repo.name}/previews`

  const list = useAsync(() => api.get<PreviewList>(root), [repo.id])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showing, setShowing] = useState<number | null>(null)

  const commandField = useRef<HTMLInputElement>(null)
  const [editing, setEditing] = useState(false)

  const previews = list.data?.previews ?? []
  const configured = !!list.data?.configured
  // A visitor never composes or edits the command; they only run the one the
  // owner saved, in a sandbox.
  const mine = list.data?.mine ?? true


  // Lifted out of the panel: the top suggestion is what Quick start runs when
  // nothing is set up, so the page needs it before the panel is even shown.
  const guess = useAsync(
    () => configured || !mine
      ? Promise.resolve(null)

      : api.get<PreviewSuggestions>(
          `/api/repos/${repo.owner}/${repo.name}/preview-suggestions?ref=${encodeURIComponent(ref)}`),
    [repo.owner, repo.name, ref, configured])
  const proposed = guess.data?.suggestions[0] ?? null
  const live = previews.filter((p) => LIVE_PREVIEW.includes(p.status))
  const running = live.find((p) => p.status === 'running')
  const anyLive = live.length > 0

  // Only while something is in flight. A finished list is static, and polling
  // it forever would be the one thing on this page burning cycles at rest.
  const { reload } = list
  useEffect(() => {
    if (!anyLive) return
    const t = setInterval(reload, 2000)
    return () => clearInterval(t)
  }, [anyLive, reload])

  // Whatever is running is what you want on screen; falling back to the newest
  // one keeps a failure visible instead of collapsing the pane.
  const focused = previews.find((p) => p.id === showing)
    ?? running ?? live[0] ?? previews[0] ?? null

  /** One press, whatever state the repo is in.
   *
   *  When there is no command yet but gatekeep has worked one out, pressing the
   *  button saves it and starts — the command is on screen right above the
   *  button, so this is still a person choosing to run a named thing, not
   *  gatekeep running something on its own. Filling a field, saving it, and then
   *  pressing a second button was three steps to express one intention. */
  async function start(command?: string) {
    setBusy(true); setError(null)
    try {
      if (command) {
        await api.put(`/api/repos/${repo.owner}/${repo.name}/preview-cmd`,
          { preview_cmd: command })
        reloadRepo()
      }
      const started = await api.post<Preview>(root, { ref })
      setShowing(started.id)
      list.reload()
    } catch (e: any) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  async function stop(id: number) {
    setError(null)
    try {
      await api.del(`${root}/${id}`)
      list.reload()
    } catch (e: any) { setError(e.message) }
  }

  if (list.loading && !list.data) return <Loading />
  if (list.error) return <Alert>{list.error}</Alert>

  return (
    <div className="stack">
      {mine && repo.deploy && (repo.deploy.enabled || repo.deploy.status !== 'off') && (
        <Deployment repo={repo} state={repo.deploy} onChange={reloadRepo} />
      )}

      <div className="filebar">
        <RefPicker repo={repo} value={ref} onChange={setRef} />
        <span className="grow tiny faint">
          {configured
            ? "Checks this ref out on its own and runs the repository's start command."
            : proposed
              ? 'Nothing set up yet — Quick start will use what gatekeep found.'
              : 'Needs a start command first — one line, below.'}
        </span>
        {/* Never a disabled primary button here. One that cannot be pressed and
            does not say why reads as broken, which is how this first landed. */}
        {configured || proposed
          ? (
            <button className="btn primary" disabled={busy}
              onClick={() => start(configured ? undefined : proposed?.command)}>
              {busy ? <Spinner /> : <Icon name="run" size={13} />} Quick start
            </button>
          ) : (
            <button className="btn primary" onClick={() => commandField.current?.focus()}>
              <Icon name="settings" size={13} /> Set a start command
            </button>
          )}
      </div>

      {error && <Alert>{error}</Alert>}

      {!mine && (
        <p className="tiny muted" style={{ margin: '0 0 12px' }}>
          <Icon name="shield" size={11} /> This is {repo.owner}'s tool. Quick start
          runs their saved command in a sandbox — it cannot see this server's
          repositories, home directory, or other previews. It shares the network,
          so read before you run.
        </p>
      )}

      {/* What the button is about to run, before it runs it. One press is only
          fair if the thing it will do is legible without pressing it. */}
      {mine && !configured && proposed && (

        <div className="proposed">
          <div>
            <span className="mono">{proposed.command}</span>
            <div className="tiny faint">{proposed.why}</div>
          </div>
          <span className="grow" />
          <button className="btn sm ghost" onClick={() => setEditing(true)}>
            Use a different command
          </button>
        </div>
      )}

      {mine && !configured && (editing || !proposed)
        ? <StartCommand repo={repo} refName={ref} inputRef={commandField}

            autoFocus={!proposed} startOnSave={start}
            onSaved={() => { reloadRepo(); list.reload() }} />
        : focused
          ? <Pane preview={focused} onStop={() => stop(focused.id)}
              owner={repo.owner} name={repo.name} />
          : !configured ? null
          : <Empty title="Nothing running"
              hint={`Pick a ref and press Quick start. Up to ${list.data?.max} at a time.`} />}

      {previews.length > 1 && (
        <div className="panel">
          <div className="panel-head">
            <Icon name="activity" size={13} /> <b>Previews</b>
            <span className="grow" />
            <span className="tiny faint">
              stopped after {Math.round((list.data?.idle_seconds ?? 0) / 60)} minutes idle
            </span>
          </div>
          <div className="itemlist">
            {previews.map((p) => (
              <div className="itemrow" key={p.id}>
                <div className="grow" style={{ minWidth: 0 }}>
                  <button className="title mono linkish" onClick={() => setShowing(p.id)}>
                    {p.ref}
                  </button>
                  <div className="meta truncate">
                    {p.sha.slice(0, 7)} · started {timeAgo(p.created_at)} by {p.started_by}
                    {p.detail ? ` · ${p.detail}` : ''}
                  </div>
                </div>
                <span className={`badge ${label(p).tone}`}>
                  <span className="dot-ind" />{label(p).text}
                </span>
                {LIVE_PREVIEW.includes(p.status) && (
                  <button className="btn sm danger" onClick={() => stop(p.id)}>Stop</button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {mine && configured && (
        <StartCommand repo={repo} refName={ref} collapsed
          onSaved={() => { reloadRepo(); list.reload() }} />
      )}

    </div>
  )
}

/* ---------- the deployment ---------- */

/** What the switch in the head started: where it is, which commit, and what
 *  went wrong if anything did. The switch itself stays in the head; this is
 *  the owner's view of it, above the previews because it is the one that
 *  matters most while it is on. */
function Deployment({ repo, state, onChange }:
  { repo: Repo; state: Deploy; onChange: () => void }) {
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const path = `/api/repos/${repo.owner}/${repo.name}/deploy`
  const live = state.enabled && state.status !== 'off'
  const degraded = state.status === 'running' && !!state.detail

  // A boot takes a while; keep the panel honest without the person reloading.
  useEffect(() => {
    if (state.status !== 'starting' && !degraded) return
    const t = setInterval(onChange, 3000)
    return () => clearInterval(t)
  }, [state.status, degraded, onChange])

  async function act(label: string, run: () => Promise<unknown>) {
    setBusy(label); setError(null)
    try { await run(); onChange() }
    catch (e: any) { setError(e.message ?? String(e)) }
    finally { setBusy(null) }
  }

  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="globe" size={13} /> <b>Deployment</b>
        <span className={`badge ${TONE[state.status] ?? 'plain'}`}>
          <span className="dot-ind" />{state.status}
        </span>
        {state.sha && <span className="mono tiny">{state.sha.slice(0, 7)}</span>}
        <span className="grow" />
        {state.url && (
          <a className="btn sm primary" href={state.url} target="_blank" rel="noreferrer">
            <Icon name="globe" size={12} /> Open
          </a>
        )}
        {live && (
          <button className="btn sm ghost" disabled={busy !== null}
            title="Build and start the default branch again, on the same address"
            onClick={() => void act('redeploy', () => api.post(`${path}/redeploy`, {}))}>
            {busy === 'redeploy' ? <Spinner /> : <Icon name="activity" size={12} />} Redeploy
          </button>
        )}
        {live && (
          <button className="btn sm danger" disabled={busy !== null}
            onClick={() => void act('off', () => api.put(path, { enabled: false }))}>
            {busy === 'off' ? <Spinner /> : null} Turn off
          </button>
        )}
      </div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        {state.status === 'failed' && (
          <Alert>{state.detail || 'The deployment failed.'}</Alert>
        )}
        {degraded && <Alert kind="warn">{state.detail}</Alert>}
        <p className="tiny faint" style={{ margin: 0 }}>
          {state.address
            ? <>Served at <span className="mono">{state.address}</span> for every device on
                the tailnet, without signing in. </>
            : null}
          The default branch, checked out fresh at every push: the setup command, then the
          start command. State written inside the checkout does not survive a redeploy.
          {state.status === 'starting' && <> <Spinner /> starting…</>}
        </p>
      </div>
      <DeployLog repo={repo} state={state} />
    </div>
  )
}

function DeployLog({ repo, state }: { repo: Repo; state: Deploy }) {
  const [open, setOpen] = useState(state.status === 'failed')
  const [text, setText] = useState('')
  const box = useRef<HTMLPreElement>(null)
  const path = `/api/repos/${repo.owner}/${repo.name}/deploy/log`
  const pull = useCallback(async () => {
    try {
      const res = await api.get<{ log: string }>(path)
      setText(res.log)
    } catch { /* between generations the log may not exist yet */ }
  }, [path])

  useEffect(() => {
    if (!open) return
    pull()
    const t = setInterval(pull, 2000)
    return () => clearInterval(t)
  }, [open, pull, state.generation])

  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight
  }, [text])

  return (
    <div className="preview-log">
      <button className="btn sm ghost" onClick={() => setOpen(!open)}>
        <Icon name="chevron" size={12} /> {open ? 'Hide' : 'Show'} output
      </button>
      {open && <pre className="log-box mono" ref={box}>{text || 'no output yet'}</pre>}
    </div>
  )
}

/* ---------- the app itself ---------- */

/** What to call a preview in its own words.
 *
 *  A command that exits 0 has succeeded, and "exited" in amber next to a
 *  collapsed log made a clean CLI run read as a crash. The status alone was
 *  never enough — it takes the kind and the exit code together. */
function label(p: Preview): { text: string; tone: string } {
  if (p.status === 'exited') {
    if (p.exit_code === 0) return { text: 'finished', tone: 'green' }
    return { text: `failed · exit ${p.exit_code}`, tone: 'red' }
  }
  if (p.status === 'running' && p.kind === 'cli') return { text: 'running', tone: 'cyan' }
  return { text: p.status, tone: TONE[p.status] ?? 'plain' }
}

function Pane({ preview, owner, name, onStop }:
  { preview: Preview; owner: string; name: string; onStop: () => void }) {
  const [nonce, setNonce] = useState(0)
  const live = LIVE_PREVIEW.includes(preview.status)
  const servesPages = preview.kind === 'web' && preview.status === 'running'
  // No page to show and none coming: the output is the preview, not a footnote.
  const outputIsTheView = preview.kind === 'cli' || (!live && preview.kind !== 'web')
  const tag = label(preview)

  return (
    <div className="panel">
      <div className="panel-head">
        <span className={`badge ${tag.tone}`}>
          <span className="dot-ind" />{tag.text}
        </span>
        <span className="mono tiny">{preview.ref}</span>
        {preview.kind === 'cli' && (
          <span className="tiny faint">command output</span>
        )}
        <span className="grow" />
        {servesPages && (
          <>
            <button className="btn sm ghost" title="Reload the app"
              onClick={() => setNonce((n) => n + 1)}>
              <Icon name="activity" size={12} /> Reload
            </button>
            {/* A tab, not just the frame: an app that sets frame-ancestors in
                its own CSP cannot be embedded, and this always works. */}
            <a className="btn sm" href={preview.url} target="_blank" rel="noreferrer">
              <Icon name="code" size={12} /> Open in a new tab
            </a>
          </>
        )}
        {live && <button className="btn sm danger" onClick={onStop}>Stop</button>}
      </div>

      {preview.status === 'starting' && (
        <div className="loading" style={{ padding: 28 }}>
          <Spinner /> <span style={{ marginLeft: 8 }}>starting…</span>
        </div>
      )}

      {servesPages && (
        <iframe key={nonce} className="preview-frame" src={preview.url}
          title={`${owner}/${name} at ${preview.ref}`} />
      )}

      {/* Only a genuine problem gets an alert. A command that ran and finished
          is reported by the badge and its output, not by a red box. */}
      {preview.status === 'failed' && (
        <div className="panel-body">
          <Alert>{preview.detail || 'This preview failed.'}</Alert>
        </div>
      )}
      {preview.status === 'stopped' && (
        <div className="panel-body">
          <Alert kind="warn">{preview.detail || 'This preview was stopped.'}</Alert>
        </div>
      )}

      <Log owner={owner} name={name} preview={preview} primary={outputIsTheView} />
    </div>
  )
}

/* ---------- what the command printed ---------- */

function Log({ owner, name, preview, primary = false }:
  { owner: string; name: string; preview: Preview
    /** This preview has no page, so the output is the main view: shown open,
     *  full height, with no toggle to find first. */
    primary?: boolean }) {
  const [open, setOpen] = useState(primary || !LIVE_PREVIEW.includes(preview.status))
  const [text, setText] = useState('')
  const box = useRef<HTMLPreElement>(null)

  // A preview can be classified after the pane first renders — a command that
  // turns out to be a CLI arrives as 'pending' — so opening once at mount is
  // not enough.
  useEffect(() => { if (primary) setOpen(true) }, [primary])

  const path = `/api/repos/${owner}/${name}/previews/${preview.id}/log`
  const pull = useCallback(async () => {
    try {
      const res = await api.get<{ log: string }>(path)
      setText(res.log)
    } catch { /* the preview may have been reaped mid-poll */ }
  }, [path])

  useEffect(() => {
    if (!open) return
    pull()
    if (!LIVE_PREVIEW.includes(preview.status)) return
    const t = setInterval(pull, 2000)
    return () => clearInterval(t)
  }, [open, pull, preview.status])

  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight
  }, [text])

  return (
    <div className={`preview-log${primary ? ' primary' : ''}`}>
      {!primary && (
        <button className="btn sm ghost" onClick={() => setOpen(!open)}>
          <Icon name="chevron" size={12} /> {open ? 'Hide' : 'Show'} output
        </button>
      )}
      {open && (
        <pre className="log-box mono" ref={box}>{text || 'no output yet'}</pre>
      )}
    </div>
  )
}

/* ---------- the command ---------- */

function StartCommand({ repo, refName, onSaved, collapsed = false, inputRef,
                       autoFocus, startOnSave }:
  { repo: { owner: string; name: string; preview_cmd?: string }
    refName: string; onSaved: () => void; collapsed?: boolean
    inputRef?: React.RefObject<HTMLInputElement>; autoFocus?: boolean
    /** Setting a command for the first time is always because you want to run
     *  it, so Save runs it. Editing an existing one just saves. */
    startOnSave?: (command: string) => Promise<void> }) {
  const [open, setOpen] = useState(!collapsed)
  const [value, setValue] = useState(repo.preview_cmd ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const dirty = value !== (repo.preview_cmd ?? '')

  // Re-asks per ref: a branch that added a package.json deserves a different
  // suggestion from the one main got.
  const guess = useAsync(
    () => open
      ? api.get<PreviewSuggestions>(
          `/api/repos/${repo.owner}/${repo.name}/preview-suggestions?ref=${encodeURIComponent(refName)}`)
      : Promise.resolve(null),
    [repo.owner, repo.name, refName, open])

  async function save() {
    setSaving(true); setError('')
    try {
      if (startOnSave) {
        await startOnSave(value)
      } else {
        await api.put(`/api/repos/${repo.owner}/${repo.name}/preview-cmd`,
          { preview_cmd: value })
      }
      onSaved()
    } catch (e: any) {
      setError(e.message)
    } finally {
      setSaving(false)
    }
  }

  if (!open) {
    return (
      <button className="btn sm ghost" onClick={() => setOpen(true)}>
        <Icon name="settings" size={12} /> Start command
      </button>
    )
  }

  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="settings" size={13} /> <b>Start command</b>
      </div>
      <div className="panel-body">
        <p className="hint" style={{ marginTop: 0 }}>
          Run from the root of a throwaway checkout of the ref you picked, with{' '}
          <span className="mono">$PORT</span> and <span className="mono">$HOST</span> set.
          Bind those and nothing else — a server on a hardcoded port is one gatekeep
          cannot reach.
        </p>
        <div className="row" style={{ gap: 8 }}>
          <input className="input mono grow" value={value} spellCheck={false}
            ref={inputRef} autoFocus={autoFocus}
            placeholder="python3 -m sampleapp --host $HOST --port $PORT"
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && dirty && !saving) save() }} />
          <button className="btn primary" disabled={!dirty || saving} onClick={save}>
            {saving ? <Spinner /> : startOnSave ? 'Save and start' : 'Save'}
          </button>
        </div>
        {error && <Alert>{error}</Alert>}

        {guess.loading && <div className="tiny faint" style={{ marginTop: 8 }}>
          <Spinner /> <span style={{ marginLeft: 6 }}>reading {refName}…</span>
        </div>}

        {guess.data && guess.data.suggestions.length > 0 && (
          <div className="suggestions">
            <div className="tiny faint">
              From <span className="mono">{refName}</span> — click one to fill it in:
            </div>
            {guess.data.suggestions.map((s) => (
              <button key={s.command} className="suggestion"
                onClick={() => { setValue(s.command); inputRef?.current?.focus() }}>
                <span className="mono">{s.command}</span>
                <span className="tiny faint">{s.why}</span>
              </button>
            ))}
          </div>
        )}

        {guess.data && guess.data.suggestions.length === 0 && (
          <p className="tiny faint" style={{ marginTop: 10, marginBottom: 0 }}>
            Nothing on <span className="mono">{refName}</span> told gatekeep how this
            starts — no package.json script, no runnable module, no manage.py. Write
            the command you would type, with <span className="mono">$PORT</span> in
            place of the port.
          </p>
        )}
        <p className="tiny faint" style={{ marginBottom: 0, marginTop: 12 }}>
          The same command is what <b>Deploy to tailnet</b> runs, after the setup
          command if one is set under Agents.{' '}
          {guess.data?.next_port
            ? <>gatekeep picks the port when you press Quick start — right now it would
                be <span className="mono">{guess.data.next_port}</span>, with{' '}
                {guess.data.free_ports} free on{' '}
                <span className="mono">{guess.data.preview_host}</span>. </>
            : null}
          Arbitrary shell on this machine, so only you can set it and only you can
          press Quick start — no agent token reaches either.
        </p>
      </div>
    </div>
  )
}
