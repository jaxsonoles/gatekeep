import { FormEvent, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { api, PinStatus } from '../lib/api'
import { useSession } from '../lib/session'
import { NEXT_PARAM, safeNext } from '../lib/next'
import { Alert, Icon, Spinner } from '../components/ui'

const GUARDS = [
  'approving an agent\'s run — that starts spending',
  'minting a token — that hands an agent authority',
  'deleting a repository',
  'turning the worker on or off (admins)',
  'approving from your phone, over Telegram',
]

/** Set, change, forget or remove the PIN. Three states, one form:
 *
 *  - none yet: the session is enough to set the first one;
 *  - set: the current PIN is the proof, or the account password if it has
 *    been forgotten;
 *  - locked: the PIN is no proof of anything any more, so only the password.
 *
 *  Arriving with `?reason=` means an action sent you here; `?next=` is the
 *  way back once the PIN is sorted. */
export function PinPage() {
  const { pin, auth, refresh } = useSession()
  const location = useLocation()
  const navigate = useNavigate()
  const params = new URLSearchParams(location.search)
  const reason = params.get('reason')
  const hasNext = params.has(NEXT_PARAM)
  const next = safeNext(location.search, '/account')

  const [forgot, setForgot] = useState(false)
  const [current, setCurrent] = useState('')
  const [password, setPassword] = useState('')
  const [fresh, setFresh] = useState('')
  const [again, setAgain] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)

  const usePassword = pin.locked || forgot
  const proofOk = !pin.set || (usePassword ? password.length > 0 : current.length >= 4)

  function proof() {
    if (!pin.set) return {}
    return usePassword ? { password } : { current_pin: current }
  }

  async function done(state: PinStatus, said: string) {
    await refresh()
    setCurrent(''); setPassword(''); setFresh(''); setAgain('')
    if (hasNext && state.set && !state.locked) {
      navigate(next, { replace: true })
      return
    }
    setNote(said)
  }

  async function save(e: FormEvent) {
    e.preventDefault()
    if (fresh !== again) { setError('The two PINs do not match.'); return }
    setBusy('save'); setError(null); setNote(null)
    try {
      const state = await api.put<PinStatus>('/api/pin', { pin: fresh, ...proof() })
      await done(state, pin.set ? 'PIN changed.' : 'PIN set.')
    } catch (err: any) {
      setError(err.message ?? String(err))
    } finally {
      setBusy(null)
    }
  }

  async function remove() {
    if (!confirm('Remove your PIN? Until you set a new one, nothing that asks for it can go ahead — on the web or from your phone.')) return
    setBusy('remove'); setError(null); setNote(null)
    try {
      const state = await api.post<PinStatus>('/api/pin/clear', proof())
      await done(state, 'PIN removed.')
    } catch (err: any) {
      setError(err.message ?? String(err))
    } finally {
      setBusy(null)
    }
  }

  const passwordHint = auth === 'system'
    ? 'Your password is your account\'s on this server — the one you sign in with.'
    : 'The password you sign in to gatekeep with.'

  return (
    <div className="page-narrow">
      <div className="row tiny faint" style={{ gap: 8, marginBottom: 12 }}>
        <Link to="/account">Account</Link><span>/</span><span style={{ color: 'var(--fg)' }}>PIN</span>
      </div>
      <div className="section-head">
        <div>
          <h1 className="h1">{pin.set ? 'Your PIN' : 'Set a PIN'}</h1>
          <p className="lede-text">
            A short code you confirm the consequential things with, on top of
            being signed in. A browser left open on a shared screen is not
            enough to spend money or hand out authority as you.
          </p>
        </div>
      </div>

      {reason === 'unset' && (
        <Alert kind="warn">What you were doing needs a PIN, and you have not set one yet. Set it here
          and you will be taken back.</Alert>
      )}
      {reason === 'locked' && !note && (
        <Alert kind="warn">Your PIN is locked after too many wrong guesses. Set a new one with your
          password to unlock it.</Alert>
      )}
      {pin.locked && reason !== 'locked' && !note && (
        <Alert kind="warn">Locked after too many wrong guesses. Only your password can set a new one.</Alert>
      )}
      {error && <Alert>{error}</Alert>}
      {note && <Alert kind="ok">{note}</Alert>}

      <form className="panel" onSubmit={save}>
        <div className="panel-head">
          <Icon name="lock" /> <b>{pin.set ? (pin.locked ? 'Reset the PIN' : 'Change the PIN') : 'Choose a PIN'}</b>
          <span className="grow" />
          {pin.set
            ? pin.locked
              ? <span className="badge red">Locked</span>
              : <span className="badge green"><Icon name="check" /> Set</span>
            : <span className="badge plain">Not set</span>}
        </div>
        <div className="panel-body">
          {pin.set && (
            usePassword ? (
              <div className="field">
                <label htmlFor="pw">Your password</label>
                <input id="pw" className="input" type="password" value={password} autoFocus
                  autoComplete="current-password" onChange={(e) => setPassword(e.target.value)} />
                <span className="hint">
                  {passwordHint}
                  {!pin.locked && <> {' '}<button type="button" className="linkish" onClick={() => setForgot(false)}>Use the current PIN instead.</button></>}
                </span>
              </div>
            ) : (
              <div className="field">
                <label htmlFor="cur">Current PIN</label>
                <input id="cur" className="input mono pin-field" type="password" inputMode="numeric"
                  value={current} autoFocus autoComplete="off"
                  onChange={(e) => setCurrent(e.target.value.replace(/\D/g, '').slice(0, 8))} />
                <span className="hint">
                  {pin.failures_left < pin.max && <>{pin.failures_left} {pin.failures_left === 1 ? 'guess' : 'guesses'} left before it locks. </>}
                  <button type="button" className="linkish" onClick={() => setForgot(true)}>Forgot it? Use your password.</button>
                </span>
              </div>
            )
          )}
          <div className="row wrap" style={{ alignItems: 'flex-end', gap: 12 }}>
            <div className="field grow" style={{ marginBottom: 0 }}>
              <label htmlFor="np">{pin.set ? 'New PIN' : 'PIN'}</label>
              <input id="np" className="input mono pin-field" type="password" inputMode="numeric" value={fresh}
                autoComplete="off" placeholder="4 to 8 digits" autoFocus={!pin.set}
                onChange={(e) => setFresh(e.target.value.replace(/\D/g, '').slice(0, 8))} />
            </div>
            <div className="field grow" style={{ marginBottom: 0 }}>
              <label htmlFor="np2">Repeat it</label>
              <input id="np2" className="input mono pin-field" type="password" inputMode="numeric" value={again}
                autoComplete="off" onChange={(e) => setAgain(e.target.value.replace(/\D/g, '').slice(0, 8))} />
            </div>
          </div>
          <span className="hint">Digits only. Five wrong guesses — here, on an action, or from the phone — lock it
            until you reset it with your password.</span>
          <div className="row" style={{ marginTop: 14 }}>
            <button className="btn primary" disabled={!!busy || fresh.length < 4 || !proofOk}>
              {busy === 'save' ? <Spinner /> : pin.set ? 'Change PIN' : 'Set PIN'}
            </button>
            {pin.set && (
              <button type="button" className="btn danger" disabled={!!busy || !proofOk} onClick={remove}>
                {busy === 'remove' ? <Spinner /> : 'Remove PIN'}
              </button>
            )}
            {hasNext && <Link className="btn" to={next}>Back without changing</Link>}
          </div>
        </div>
      </form>

      <div style={{ height: 16 }} />
      <div className="panel">
        <div className="panel-head"><Icon name="shield" /> <b>What asks for it</b></div>
        <div className="panel-body">
          <ul className="plain-list">
            {GUARDS.map((g) => <li key={g}>{g}</li>)}
          </ul>
          <p className="muted tiny" style={{ margin: '10px 0 0' }}>
            Denying a run, reading, and everything an agent token does never ask.
            The PIN is yours, never an agent's: no token can set, check or clear one.
          </p>
        </div>
      </div>
    </div>
  )
}
