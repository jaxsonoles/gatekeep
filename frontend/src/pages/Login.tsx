import { FormEvent, useState } from 'react'
import { useSession } from '../lib/session'
import { Alert, Mark, Spinner } from '../components/ui'

export function LoginPage() {
  const { login, auth, host } = useSession()
  const system = auth === 'system'
  const [username, setUsername] = useState(system ? '' : 'local')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await login(username, password)
    } catch (err: any) {
      setError(err.message ?? 'Sign in failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="signin">
      <span className="wordmark"><Mark /></span>
      <h1>{system ? <>Sign in to gatekeep on <b>{host}</b></> : 'Sign in to gatekeep'}</h1>
      {error && <div className="signin-error"><Alert>{error}</Alert></div>}
      <form className="signin-card" onSubmit={submit}>
        <div className="field" style={{ marginBottom: 0 }}>
          <label htmlFor="u">{system ? 'Server username' : 'Username'}</label>
          <input id="u" className="input" value={username} autoComplete="username"
            autoFocus={system} autoCapitalize="none" spellCheck={false}
            onChange={(e) => setUsername(e.target.value)} />
        </div>
        <div className="field" style={{ marginBottom: 0 }}>
          <label htmlFor="p">Password</label>
          <input id="p" className="input" type="password" value={password}
            autoComplete="current-password" autoFocus={!system}
            onChange={(e) => setPassword(e.target.value)} />
        </div>
        <button className="btn primary" disabled={busy || !username || !password}>
          {busy ? <Spinner /> : 'Sign in'}
        </button>
      </form>
      {system ? (
        <p className="signin-note">
          Use the account you log in to <code>{host}</code> with. Your agents
          run as that account, on its own Claude Code sign-in.
        </p>
      ) : (
        <p className="signin-note">
          First run uses <code>local</code> / <code>gatekeep</code> unless you set{' '}
          <code>GATEKEEP_USER</code> and <code>GATEKEEP_PASSWORD</code>. Change the
          password before exposing this anywhere.
        </p>
      )}
      <span className="signin-host">{window.location.host} · a local git forge for coding agents</span>
    </div>
  )
}
