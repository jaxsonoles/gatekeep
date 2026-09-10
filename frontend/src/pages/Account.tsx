import { FormEvent, useState } from 'react'
import { api } from '../lib/api'
import { useSession } from '../lib/session'
import { Alert, Avatar, Spinner } from '../components/ui'

export function AccountPage() {
  const { user, refresh } = useSession()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [again, setAgain] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)

  if (!user) return null

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (next !== again) { setError('The new passwords do not match'); return }
    setBusy(true); setError(null); setSaved(false)
    try {
      await api.post('/api/password', { current_password: current, new_password: next })
      setCurrent(''); setNext(''); setAgain('')
      setSaved(true)
      await refresh()
    } catch (err: any) {
      setError(err.message ?? 'Could not change the password')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page-narrow">
      <div className="section-head">
        <Avatar name={user.username} size="xl" />
        <div>
          <h1 className="h1">{user.display_name}</h1>
          <div className="muted tiny mono">{user.username}{user.is_admin && ' · admin'}</div>
        </div>
      </div>

      {user.must_change_password && (
        <Alert kind="warn">
          This password was set by an admin. Pick your own before going further.
        </Alert>
      )}

      <form className="panel" onSubmit={submit}>
        <div className="panel-head"><b>Change password</b></div>
        <div className="panel-body">
          {error && <Alert>{error}</Alert>}
          {saved && <Alert kind="ok">Password changed.</Alert>}
          <div className="field">
            <label htmlFor="cp">Current password</label>
            <input id="cp" className="input" type="password" value={current}
              autoComplete="current-password" autoFocus
              onChange={(e) => setCurrent(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="np">New password</label>
            <input id="np" className="input" type="password" value={next}
              autoComplete="new-password" onChange={(e) => setNext(e.target.value)} />
            <span className="hint">At least 8 characters.</span>
          </div>
          <div className="field">
            <label htmlFor="ap">Repeat it</label>
            <input id="ap" className="input" type="password" value={again}
              autoComplete="new-password" onChange={(e) => setAgain(e.target.value)} />
          </div>
          <button className="btn primary" disabled={busy || !current || next.length < 8}>
            {busy ? <Spinner /> : 'Change password'}
          </button>
        </div>
      </form>
    </div>
  )
}
