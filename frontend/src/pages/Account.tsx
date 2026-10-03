import { FormEvent, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../lib/api'
import { useSession } from '../lib/session'
import { safeNext } from '../lib/next'
import { Alert, Avatar, Icon, Spinner } from '../components/ui'
import { ClaudeConnect } from '../components/ClaudeConnect'
import { PhoneNotify } from '../components/PhoneNotify'
import { Connectors } from '../components/Connectors'

/** The PIN's standing, and the way to the page that manages it. The page is
 *  its own route because an action that finds no PIN sends you there and back. */
function PinPanel() {
  const { pin } = useSession()
  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="lock" /> <b>PIN</b>
        <span className="grow" />
        {pin.set
          ? pin.locked
            ? <span className="badge red">Locked</span>
            : <span className="badge green"><Icon name="check" /> Set</span>
          : <span className="badge amber">Not set</span>}
      </div>
      <div className="panel-body">
        <p style={{ margin: '0 0 12px' }}>
          {pin.locked
            ? 'Locked after too many wrong guesses. Nothing that asks for the PIN can go ahead until you reset it with your password.'
            : pin.set
              ? 'Asked for on top of your session when you approve a run, mint a token, delete a repository, or approve from your phone.'
              : 'Approving a run, minting a token and deleting a repository ask for a PIN as well as your session. Set one now, or you will be sent here the first time you need it.'}
        </p>
        <Link className={`btn sm${pin.set && !pin.locked ? '' : ' primary'}`} to="/account/pin">
          {pin.locked ? 'Reset PIN' : pin.set ? 'Change or remove PIN' : 'Set a PIN'}
        </Link>
      </div>
    </div>
  )
}

export function AccountPage() {
  const { user, refresh, auth, host } = useSession()
  const location = useLocation()
  const navigate = useNavigate()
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
      const handedOver = user?.must_change_password
      await refresh()
      // The forced change was standing between them and the page they came for.
      if (handedOver) navigate(safeNext(location.search, '/account'), { replace: true })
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

      {auth === 'system' ? (
        <div className="panel">
          <div className="panel-head"><b>Server account</b></div>
          <div className="panel-body">
            <p style={{ margin: 0 }}>
              You sign in as <b className="mono">{user.os_user}</b> on <b>{host}</b>.
              Your password is that account's — change it on the server
              with <code>passwd</code>.
            </p>
          </div>
        </div>
      ) : (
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
      )}

      <div style={{ height: 16 }} />
      <PinPanel />
      <div style={{ height: 16 }} />
      <ClaudeConnect />
      <div style={{ height: 16 }} />
      <PhoneNotify />
      <div style={{ height: 16 }} />
      <Connectors />
    </div>
  )
}
