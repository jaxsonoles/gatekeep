import { FormEvent, useState } from 'react'
import { api, User } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../lib/session'
import { timeAgo } from '../lib/format'
import { Alert, Avatar, Icon, Loading, Spinner } from '../components/ui'

export function PeoplePage() {
  const { user: me, auth, host } = useSession()
  const system = auth === 'system'
  const people = useAsync(() => api.get<{ users: User[] }>('/api/users'), [])
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function act(fn: () => Promise<unknown>) {
    setError(null)
    try { await fn(); people.reload() } catch (e: any) { setError(e.message) }
  }

  function reset(u: User) {
    const pw = prompt(`New password for ${u.username} (at least 8 characters).\n\nThey will be signed out and asked to pick their own next.`)
    if (!pw) return
    void act(() => api.post(`/api/users/${u.id}/password`, { password: pw }))
  }

  return (
    <div>
      <div className="section-head">
        <div>
          <h1 className="h1">People</h1>
          <p className="lede-text">
            Everyone with a login on this gatekeep. A repo that is not private is
            visible to all of them — that is what makes it internal rather than
            public. Accounts are disabled, never deleted, so what someone built
            stays attributed to them.
            {system && <> Accounts here are accounts on <b>{host}</b>: somebody
            appears the first time they sign in, and admins are whoever the
            server's admin groups say.</>}
          </p>
        </div>
        <span className="grow" />
        {!system && (
          <button className="btn primary" onClick={() => setCreating(!creating)}>
            <Icon name="plus" size={13} /> New account
          </button>
        )}
      </div>

      {creating && <NewUserForm onDone={() => { setCreating(false); people.reload() }} />}
      {error && <Alert>{error}</Alert>}
      {people.loading && <Loading />}
      {people.error && <Alert>{people.error}</Alert>}

      {people.data && (
        <div className="stack">
          {people.data.users.map((u) => (
            <div className="card" key={u.id} style={{ opacity: u.disabled ? 0.55 : 1 }}>
              <div className="row wrap">
                <Avatar name={u.username} size="lg" />
                <div className="grow" style={{ minWidth: 0 }}>
                  <span style={{ fontSize: 16, fontWeight: 600 }}>{u.username}</span>
                  {u.display_name !== u.username && (
                    <span className="muted" style={{ marginLeft: 8 }}>{u.display_name}</span>
                  )}
                  <div className="row tiny faint wrap" style={{ gap: 12, marginTop: 6 }}>
                    {u.is_admin && <span className="badge violet">admin</span>}
                    {u.os_user
                      ? <span className="badge plain mono">{u.os_user}@{host}</span>
                      : system && <span className="badge amber">not linked to a server account</span>}
                    {u.disabled && <span className="badge red">disabled</span>}
                    {u.must_change_password && <span className="badge amber">password handed over</span>}
                    {u.email && <span>{u.email}</span>}
                    <span>joined {timeAgo(u.created_at)}</span>
                  </div>
                </div>
                {u.id !== me?.id && (
                  <>
                    {!system && (
                      <>
                        <button className="btn sm" onClick={() => reset(u)}>Reset password</button>
                        <button className="btn sm"
                          onClick={() => void act(() => api.patch(`/api/users/${u.id}`, { is_admin: !u.is_admin }))}>
                          {u.is_admin ? 'Remove admin' : 'Make admin'}
                        </button>
                      </>
                    )}
                    {u.disabled
                      ? <button className="btn sm" onClick={() => void act(() => api.post(`/api/users/${u.id}/enable`))}>Enable</button>
                      : <button className="btn sm danger" onClick={() => {
                          if (confirm(`Disable ${u.username}? Their sessions and agent tokens stop working immediately.`))
                            void act(() => api.post(`/api/users/${u.id}/disable`))
                        }}>Disable</button>}
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function NewUserForm({ onDone }: { onDone: () => void }) {
  const [username, setUsername] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [password, setPassword] = useState('')
  const [isAdmin, setIsAdmin] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      await api.post('/api/users', { username, display_name: displayName, password, is_admin: isAdmin })
      onDone()
    } catch (err: any) {
      setError(err.message ?? 'Could not create the account')
      setBusy(false)
    }
  }

  return (
    <form className="panel" onSubmit={submit} style={{ marginBottom: 18 }}>
      <div className="panel-head"><b>New account</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <div className="row" style={{ gap: 12 }}>
          <div className="field grow">
            <label htmlFor="nu">Username</label>
            <input id="nu" className="input mono" value={username} autoFocus placeholder="dad"
              onChange={(e) => setUsername(e.target.value.toLowerCase())} />
            <span className="hint">Lowercase; it becomes the first part of their repo URLs.</span>
          </div>
          <div className="field grow">
            <label htmlFor="nd">Display name <span className="faint">(optional)</span></label>
            <input id="nd" className="input" value={displayName}
              onChange={(e) => setDisplayName(e.target.value)} />
          </div>
        </div>
        <div className="field">
          <label htmlFor="npw">Starting password</label>
          <input id="npw" className="input" type="password" value={password} autoComplete="new-password"
            onChange={(e) => setPassword(e.target.value)} />
          <span className="hint">At least 8 characters. They are asked to change it on first sign-in.</span>
        </div>
        <label className="checkline">
          <input type="checkbox" checked={isAdmin} onChange={(e) => setIsAdmin(e.target.checked)} />
          <span>Admin — can manage accounts</span>
        </label>
        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn primary" disabled={busy || !username || password.length < 8}>
            {busy ? <Spinner /> : 'Create account'}
          </button>
        </div>
      </div>
    </form>
  )
}
