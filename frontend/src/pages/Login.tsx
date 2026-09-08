import { FormEvent, useState } from 'react'
import { useSession } from '../lib/session'
import { Alert, Spinner } from '../components/ui'

export function LoginPage() {
  const { login } = useSession()
  const [username, setUsername] = useState('local')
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
      <form className="signin-card" onSubmit={submit}>
        <div className="row">
          <span className="wordmark" style={{ fontSize: 26 }}>
            <span className="mark" style={{ width: 26, height: 26 }} />gitit
          </span>
          <span className="mono tiny faint" style={{ marginLeft: 'auto' }}>
            {window.location.host}
          </span>
        </div>
        <p className="muted tiny" style={{ margin: 0 }}>
          A local git forge for working with coding agents. No cloud, no account —
          sign in to the machine.
        </p>
        {error && <Alert>{error}</Alert>}
        <div className="field" style={{ marginBottom: 0 }}>
          <label htmlFor="u">Username</label>
          <input id="u" className="input" value={username} autoComplete="username"
            onChange={(e) => setUsername(e.target.value)} />
        </div>
        <div className="field" style={{ marginBottom: 0 }}>
          <label htmlFor="p">Password</label>
          <input id="p" className="input" type="password" value={password}
            autoComplete="current-password" autoFocus
            onChange={(e) => setPassword(e.target.value)} />
        </div>
        <button className="btn primary" style={{ height: 38, justifyContent: 'center' }}
          disabled={busy || !password}>
          {busy ? <Spinner /> : 'Sign in'}
        </button>
        <p className="signin-note">
          First run uses <code>local</code> / <code>gitit</code> unless you set{' '}
          <code>GITIT_USER</code> and <code>GITIT_PASSWORD</code>. Change the
          password before exposing this anywhere.
        </p>
      </form>
    </div>
  )
}
