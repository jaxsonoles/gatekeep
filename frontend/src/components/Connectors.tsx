import { FormEvent, useEffect, useState } from 'react'
import { api, Connector, ConnectorKind, ConnectorList, OAuthPoll, OAuthStart, Repo } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { timeAgo } from '../lib/format'
import { Alert, Icon, Loading, Spinner } from './ui'

const KIND_HINTS: Record<ConnectorKind, string> = {
  mail: 'A mailbox, read over IMAP. Gmail takes an app password; a personal Outlook account signs in with Microsoft.',
  http: 'A URL gatekeep fetches for you, with a header for a token if the service wants one.',
  repo: 'One of your repositories: commits, issues, pull requests, a file.',
}

interface Draft {
  kind: ConnectorKind
  name: string
  host: string; port: string; tls: boolean; address: string; auth: 'password' | 'xoauth2'
  folder: string; client_id: string
  url: string; header_name: string
  repo_id: number | null
  secret: string
}

const EMPTY: Draft = {
  kind: 'mail', name: '', host: '', port: '', tls: true, address: '', auth: 'password',
  folder: 'INBOX', client_id: '', url: '', header_name: '', repo_id: null, secret: '',
}

function fromConnector(c: Connector): Draft {
  const cfg = c.config
  return {
    ...EMPTY, kind: c.kind, name: c.name,
    host: cfg.host ?? '', port: cfg.port ? String(cfg.port) : '', tls: cfg.tls ?? true,
    address: cfg.address ?? '', auth: cfg.auth ?? 'password', folder: cfg.folder ?? 'INBOX',
    client_id: cfg.client_id ?? '', url: cfg.url ?? '', header_name: cfg.header_name ?? '',
    repo_id: cfg.repo_id ?? null,
  }
}

/** Which secret the draft calls for, mirroring the server's `secret_fields`. */
function secretField(d: Draft): string | null {
  if (d.kind === 'mail') return d.auth === 'password' ? 'password' : null
  if (d.kind === 'http') return d.header_name.trim() ? 'header_value' : null
  return null
}

function payload(d: Draft, includeSecret: boolean) {
  let config: Record<string, unknown>
  if (d.kind === 'mail') {
    config = { host: d.host.trim(), address: d.address.trim(), auth: d.auth, folder: d.folder.trim() || 'INBOX', tls: d.tls }
    if (d.port.trim()) config.port = Number(d.port)
    if (d.auth === 'xoauth2') config.client_id = d.client_id.trim()
  } else if (d.kind === 'http') {
    config = { url: d.url.trim() }
    if (d.header_name.trim()) config.header_name = d.header_name.trim()
  } else {
    config = { repo_id: d.repo_id }
  }
  const field = secretField(d)
  const body: Record<string, unknown> = { kind: d.kind, name: d.name.trim(), config }
  if (includeSecret && field && d.secret) body.secret = { [field]: d.secret }
  return body
}

function ready(d: Draft, editing: boolean): boolean {
  if (!d.name.trim()) return false
  if (d.kind === 'mail') {
    if (!d.host.trim() || !d.address.trim()) return false
    if (d.auth === 'xoauth2') return !!d.client_id.trim()
    return editing || !!d.secret
  }
  if (d.kind === 'http') {
    if (!d.url.trim()) return false
    return !d.header_name.trim() || editing || !!d.secret
  }
  return d.repo_id !== null
}

/** Your connectors: what an automation may read on your behalf. The secret
 *  goes in once and never comes back; Test is the only way to know it still
 *  works. Nothing here is reachable by an agent token. */
export function Connectors() {
  const state = useAsync(() => api.get<ConnectorList>('/api/connectors'), [])
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const data = state.data

  if (state.loading && !data) return <div className="panel"><Loading label="Loading connectors" /></div>
  if (state.error) return <Alert>{state.error}</Alert>
  if (!data) return null

  const count = data.connectors.length

  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="globe" /> <b>Connectors</b>
        <span className="grow" />
        <span className="badge plain">{count === 0 ? 'None yet' : `${count} connected`}</span>
      </div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <p style={{ margin: '0 0 12px' }}>
          A credential you lend gatekeep so an automation can read something outside it: a
          mailbox, a web API, one of your repositories. gatekeep makes the call itself and
          hands back the answer as data; the secret never reaches an agent, an app or your phone.
        </p>

        {count > 0 && (
          <div className="claude-checks" style={{ marginBottom: 12 }}>
            {data.connectors.map((c) => (
              <ConnectorRow key={c.id} connector={c} onChange={state.reload} onError={setError} />
            ))}
          </div>
        )}

        {adding ? (
          <ConnectorForm initial={EMPTY} onDone={() => { setAdding(false); state.reload() }}
            onCancel={() => setAdding(false)} />
        ) : (
          <button className="btn sm" onClick={() => setAdding(true)}>
            <Icon name="plus" size={13} /> Add a connector
          </button>
        )}
      </div>
    </div>
  )
}

function ConnectorRow({ connector: c, onChange, onError }: {
  connector: Connector; onChange: () => void; onError: (e: string | null) => void
}) {
  const [busy, setBusy] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [oauth, setOauth] = useState<OAuthStart | null>(null)
  const ok = !!c.tested_at && !c.last_error
  const needsSignIn = c.kind === 'mail' && c.config.auth === 'xoauth2' && !c.has_secret

  async function act(label: string, fn: () => Promise<unknown>) {
    setBusy(label); onError(null); setNote(null)
    try { await fn(); onChange() }
    catch (e: any) { onError(e.message ?? String(e)) }
    finally { setBusy(null) }
  }

  // While a Microsoft sign-in is out, ask whether it has finished.
  useEffect(() => {
    if (!oauth) return
    const t = setInterval(async () => {
      try {
        const got = await api.post<OAuthPoll>(`/api/connectors/${c.id}/oauth/poll`)
        if (got.status === 'pending') return
        setOauth(null)
        setNote(got.status === 'done' ? 'Signed in.' : null)
        if (got.status === 'error') onError(got.detail)
        onChange()
      } catch (e: any) { setOauth(null); onError(e.message ?? String(e)) }
    }, 3000)
    return () => clearInterval(t)
  }, [oauth, c.id, onChange, onError])

  if (editing) {
    return (
      <div style={{ padding: '8px 0' }}>
        <ConnectorForm initial={fromConnector(c)} connectorId={c.id}
          onDone={() => { setEditing(false); onChange() }} onCancel={() => setEditing(false)} />
      </div>
    )
  }

  return (
    <div className={`claude-check${ok ? ' ok' : ''}`} style={{ flexWrap: 'wrap' }}>
      <Icon name={ok ? 'check-circle' : c.last_error ? 'x-circle' : 'info'} />
      <b>{c.name}</b>
      <span className="grow detail">
        <span className="badge tiny plain">{c.kind === 'mail' ? 'Mail' : c.kind === 'http' ? 'HTTP' : 'Repository'}</span>
        {' '}
        {c.kind === 'mail' ? c.config.address : c.kind === 'http' ? c.config.url : c.config.repo_name}
        {c.last_error
          ? <span style={{ color: 'var(--danger)' }}> · {c.last_error}</span>
          : c.tested_at ? <span className="faint"> · tested {timeAgo(c.tested_at)}</span> : null}
        {needsSignIn && !oauth && <span style={{ color: 'var(--attention)' }}> · not signed in yet</span>}
        {note && <span style={{ color: 'var(--success)' }}> · {note}</span>}
      </span>
      <span className="row" style={{ gap: 6 }}>
        {needsSignIn && !oauth && (
          <button className="btn sm primary" disabled={!!busy} onClick={() => void act('oauth', async () => {
            setOauth(await api.post<OAuthStart>(`/api/connectors/${c.id}/oauth/start`))
          })}>{busy === 'oauth' ? <Spinner /> : 'Sign in with Microsoft'}</button>
        )}
        <button className="btn sm" disabled={!!busy || needsSignIn}
          onClick={() => void act('test', async () => {
            const got = await api.post<{ ok: boolean; detail: string }>(`/api/connectors/${c.id}/test`)
            setNote(got.ok ? got.detail : null)
            if (!got.ok) onError(got.detail)
          })}>{busy === 'test' ? <Spinner /> : 'Test'}</button>
        <button className="btn sm" disabled={!!busy} onClick={() => setEditing(true)}>Edit</button>
        <button className="btn sm danger" disabled={!!busy} onClick={() => {
          if (confirm(`Delete the connector "${c.name}"? An automation that names it stops working.`))
            void act('delete', () => api.del(`/api/connectors/${c.id}`))
        }}>Delete</button>
      </span>
      {oauth && (
        <div className="claude-login" style={{ width: '100%' }}>
          <ol>
            <li>
              <span>Open Microsoft's sign-in page and enter the code <b className="mono">{oauth.user_code}</b>.</span>
              <a className="btn sm primary" href={oauth.verification_uri} target="_blank" rel="noreferrer noopener">
                Open {oauth.verification_uri.replace(/^https?:\/\//, '')} <Icon name="globe" size={13} />
              </a>
            </li>
            <li><span><Spinner /> Waiting for Microsoft. This page updates by itself.</span></li>
          </ol>
          <span className="hint">The code works for {Math.round(oauth.expires_in / 60)} minutes.</span>
        </div>
      )}
    </div>
  )
}

function ConnectorForm({ initial, connectorId, onDone, onCancel }: {
  initial: Draft; connectorId?: number; onDone: () => void; onCancel: () => void
}) {
  const [d, setD] = useState<Draft>(initial)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const editing = connectorId !== undefined
  const repos = useAsync(() => api.get<{ repos: Repo[] }>('/api/repos?scope=mine'), [])
  const set = (patch: Partial<Draft>) => setD((prev) => ({ ...prev, ...patch }))
  const field = secretField(d)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      if (editing) {
        const body = payload(d, !!d.secret)
        await api.patch(`/api/connectors/${connectorId}`, { name: body.name, config: body.config, secret: body.secret })
      } else {
        await api.post('/api/connectors', payload(d, true))
      }
      onDone()
    } catch (err: any) {
      setError(err.message ?? 'Could not save the connector')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={submit} className="stack" style={{ gap: 0 }}>
      {error && <Alert>{error}</Alert>}
      {!editing && (
        <div className="field">
          <label>Kind</label>
          {(['mail', 'http', 'repo'] as ConnectorKind[]).map((k) => (
            <label className="checkline" key={k} style={{ marginBottom: 6 }}>
              <input type="radio" name="kind" checked={d.kind === k} onChange={() => set({ kind: k, secret: '' })} />
              <span className="body"><b>{k === 'mail' ? 'Mail' : k === 'http' ? 'HTTP' : 'Repository'}</b><span>{KIND_HINTS[k]}</span></span>
            </label>
          ))}
        </div>
      )}
      <div className="field">
        <label>Name</label>
        <input className="input" value={d.name} placeholder={d.kind === 'mail' ? 'Personal inbox' : d.kind === 'http' ? 'Weather API' : 'My notes repo'}
          onChange={(e) => set({ name: e.target.value })} autoFocus />
      </div>

      {d.kind === 'mail' && (
        <>
          <div className="field">
            <label>IMAP host</label>
            <input className="input mono" value={d.host} placeholder="imap.gmail.com" onChange={(e) => set({ host: e.target.value })} />
            <span className="hint">Gmail is imap.gmail.com; a personal Outlook account is outlook.office365.com. TLS on port 993 unless you say otherwise.</span>
          </div>
          <div className="field">
            <label>Mailbox address</label>
            <input className="input" value={d.address} placeholder="you@gmail.com" onChange={(e) => set({ address: e.target.value })} />
          </div>
          <div className="field">
            <label>Sign in with</label>
            <label className="checkline" style={{ marginBottom: 6 }}>
              <input type="radio" name="auth" checked={d.auth === 'password'} onChange={() => set({ auth: 'password' })} />
              <span className="body"><b>An app password</b><span>Gmail and most providers. Made under the account's security settings, not your login password.</span></span>
            </label>
            <label className="checkline">
              <input type="radio" name="auth" checked={d.auth === 'xoauth2'} onChange={() => set({ auth: 'xoauth2', secret: '' })} />
              <span className="body"><b>A Microsoft sign-in</b><span>Personal Outlook, Hotmail and Live accounts have no app passwords. Needs an Azure app registration's client id; you sign in once after saving.</span></span>
            </label>
          </div>
          {d.auth === 'xoauth2' && (
            <div className="field">
              <label>Azure client id</label>
              <input className="input mono" value={d.client_id} onChange={(e) => set({ client_id: e.target.value })} />
            </div>
          )}
          <div className="field">
            <label>Folder</label>
            <input className="input mono" value={d.folder} onChange={(e) => set({ folder: e.target.value })} />
          </div>
        </>
      )}

      {d.kind === 'http' && (
        <>
          <div className="field">
            <label>URL</label>
            <input className="input mono" value={d.url} placeholder="https://api.example.com/v1" onChange={(e) => set({ url: e.target.value })} />
            <span className="hint">Fetched with GET. Not this machine and not a private network.</span>
          </div>
          <div className="field">
            <label>Header for a token <span className="faint">(optional)</span></label>
            <input className="input mono" value={d.header_name} placeholder="Authorization" onChange={(e) => set({ header_name: e.target.value })} />
          </div>
        </>
      )}

      {d.kind === 'repo' && (
        <div className="field">
          <label>Repository</label>
          <select className="input" value={d.repo_id ?? ''} onChange={(e) => set({ repo_id: e.target.value ? Number(e.target.value) : null })}>
            <option value="">Pick one</option>
            {(repos.data?.repos ?? []).map((r) => <option key={r.id} value={r.id}>{r.full_name}</option>)}
          </select>
        </div>
      )}

      {field && (
        <div className="field">
          <label>{field === 'password' ? 'App password' : 'Header value'}</label>
          <input className="input mono" type="password" value={d.secret} autoComplete="off"
            placeholder={editing ? 'Unchanged unless you type a new one' : field === 'password' ? '' : 'Bearer …'}
            onChange={(e) => set({ secret: e.target.value })} />
          <span className="hint">Sealed on the server and never shown again. Set a new one here to replace it.{editing && ' Changing the host removes the saved one, so type it again.'}</span>
        </div>
      )}

      <div className="row">
        <button className="btn primary sm" disabled={busy || !ready(d, editing)}>
          {busy ? <Spinner /> : editing ? 'Save' : 'Add connector'}
        </button>
        <button type="button" className="btn sm ghost" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}
