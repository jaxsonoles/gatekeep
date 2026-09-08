import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { LIVE_PREVIEW, Preview, PreviewList, PreviewSuggestions, Repo, api } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { RefPicker } from '../../components/RefPicker'
import { Alert, Empty, Icon, Loading, Spinner } from '../../components/ui'
import { timeAgo } from '../../lib/format'

const TONE: Record<string, string> = {
  starting: 'cyan', running: 'green', failed: 'red', exited: 'amber', stopped: 'plain',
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

  // The field is owner-only in the payload, so undefined means "not yours" and
  // '' means "yours, not set up yet". Offering a button that 403s is worse than
  // not offering one.
  if (repo.preview_cmd === undefined) return null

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

  async function go() {
    setBusy(true)
    try {
      await api.post<Preview>(`/api/repos/${repo.owner}/${repo.name}/previews`,
        { ref: refName })
    } catch { /* the preview page shows why, and it is where we are going */ }
    navigate(to)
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

  const previews = list.data?.previews ?? []
  const configured = !!list.data?.configured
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

  async function start() {
    setBusy(true); setError(null)
    try {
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
      <div className="filebar">
        <RefPicker repo={repo} value={ref} onChange={setRef} />
        <span className="grow tiny faint">
          {configured
            ? "Checks this ref out on its own and runs the repository's start command."
            : 'Needs a start command first — one line, below.'}
        </span>
        {/* Never a disabled primary button here. One that cannot be pressed and
            does not say why reads as broken, which is exactly how this landed
            the first time. Unconfigured, it points at the field instead. */}
        {configured
          ? (
            <button className="btn primary" onClick={start} disabled={busy}>
              {busy ? <Spinner /> : <Icon name="run" size={13} />} Quick start
            </button>
          ) : (
            <button className="btn primary" onClick={() => commandField.current?.focus()}>
              <Icon name="settings" size={13} /> Set a start command
            </button>
          )}
      </div>

      {error && <Alert>{error}</Alert>}

      {!configured
        ? <StartCommand repo={repo} refName={ref} inputRef={commandField} autoFocus
            onSaved={() => { reloadRepo(); list.reload() }} />
        : focused
          ? <Pane preview={focused} onStop={() => stop(focused.id)}
              owner={repo.owner} name={repo.name} />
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
                <span className={`badge ${TONE[p.status] ?? 'plain'}`}>
                  <span className="dot-ind" />{p.status}
                </span>
                {LIVE_PREVIEW.includes(p.status) && (
                  <button className="btn sm danger" onClick={() => stop(p.id)}>Stop</button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {configured && (
        <StartCommand repo={repo} refName={ref} collapsed
          onSaved={() => { reloadRepo(); list.reload() }} />
      )}
    </div>
  )
}

/* ---------- the app itself ---------- */

function Pane({ preview, owner, name, onStop }:
  { preview: Preview; owner: string; name: string; onStop: () => void }) {
  const [nonce, setNonce] = useState(0)
  const running = preview.status === 'running'

  return (
    <div className="panel">
      <div className="panel-head">
        <span className={`badge ${TONE[preview.status] ?? 'plain'}`}>
          <span className="dot-ind" />{preview.status}
        </span>
        <span className="mono tiny">{preview.ref}</span>
        <span className="grow" />
        {running && (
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
        {LIVE_PREVIEW.includes(preview.status) && (
          <button className="btn sm danger" onClick={onStop}>Stop</button>
        )}
      </div>

      {preview.status === 'starting' && (
        <div className="loading" style={{ padding: 28 }}>
          <Spinner /> <span style={{ marginLeft: 8 }}>waiting for it to listen…</span>
        </div>
      )}

      {running && (
        <iframe key={nonce} className="preview-frame" src={preview.url}
          title={`${owner}/${name} at ${preview.ref}`} />
      )}

      {!LIVE_PREVIEW.includes(preview.status) && (
        <div className="panel-body">
          <Alert kind={preview.status === 'stopped' ? 'warn' : 'error'}>
            {preview.detail || `This preview is ${preview.status}.`}
          </Alert>
        </div>
      )}

      <Log owner={owner} name={name} preview={preview} />
    </div>
  )
}

/* ---------- what the command printed ---------- */

function Log({ owner, name, preview }:
  { owner: string; name: string; preview: Preview }) {
  // Open by default when there is nothing to look at but the log.
  const [open, setOpen] = useState(!LIVE_PREVIEW.includes(preview.status))
  const [text, setText] = useState('')
  const box = useRef<HTMLPreElement>(null)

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
    <div className="preview-log">
      <button className="btn sm ghost" onClick={() => setOpen(!open)}>
        <Icon name="chevron" size={12} /> {open ? 'Hide' : 'Show'} output
      </button>
      {open && (
        <pre className="log-box mono" ref={box}>{text || 'no output yet'}</pre>
      )}
    </div>
  )
}

/* ---------- the command ---------- */

function StartCommand({ repo, refName, onSaved, collapsed = false, inputRef, autoFocus }:
  { repo: { owner: string; name: string; preview_cmd?: string }
    refName: string; onSaved: () => void; collapsed?: boolean
    inputRef?: React.RefObject<HTMLInputElement>; autoFocus?: boolean }) {
  const [open, setOpen] = useState(!collapsed)
  const [value, setValue] = useState(repo.preview_cmd ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const dirty = value !== (repo.preview_cmd ?? '')

  // Only worth asking once the panel is open, and it re-asks per ref: a branch
  // that added a package.json should be suggested a different command.
  const guess = useAsync(
    () => open
      ? api.get<PreviewSuggestions>(
          `/api/repos/${repo.owner}/${repo.name}/preview-suggestions?ref=${encodeURIComponent(refName)}`)
      : Promise.resolve(null),
    [repo.owner, repo.name, refName, open])

  async function save() {
    setSaving(true); setError('')
    try {
      await api.put(`/api/repos/${repo.owner}/${repo.name}/preview-cmd`,
        { preview_cmd: value })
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
          Bind those and nothing else — a server on a hardcoded port is one gitit
          cannot reach.
        </p>
        <div className="row" style={{ gap: 8 }}>
          <input className="input mono grow" value={value} spellCheck={false}
            ref={inputRef} autoFocus={autoFocus}
            placeholder="python3 -m sampleapp --host $HOST --port $PORT"
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && dirty && !saving) save() }} />
          <button className="btn primary" disabled={!dirty || saving} onClick={save}>
            {saving ? <Spinner /> : 'Save'}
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
            Nothing on <span className="mono">{refName}</span> told gitit how this
            starts — no package.json script, no runnable module, no manage.py. Write
            the command you would type, with <span className="mono">$PORT</span> in
            place of the port.
          </p>
        )}
        <p className="tiny faint" style={{ marginBottom: 0, marginTop: 12 }}>
          {guess.data?.next_port
            ? <>gitit picks the port when you press Quick start — right now it would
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
