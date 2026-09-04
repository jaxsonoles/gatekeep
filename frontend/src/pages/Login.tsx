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
    <div style={{ display: 'grid', placeItems: 'center', minHeight: '100vh', padding: 20 }}>
      <div style={{ width: 340 }}>
        <div style={{ textAlign: 'center', marginBottom: 26 }}>
          <div className="wordmark" style={{ fontSize: 30 }}>git<span className="dot">·</span>it</div>
          <p className="faint tiny" style={{ marginTop: 6 }}>
            A local forge, built for you and your agents
          </p>
        </div>
        <form className="panel" onSubmit={submit}>
          <div className="panel-body">
            {error && <Alert>{error}</Alert>}
            <div className="field">
              <label htmlFor="u">Username</label>
              <input id="u" className="input" value={username} autoComplete="username"
                onChange={(e) => setUsername(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="p">Password</label>
              <input id="p" className="input" type="password" value={password}
                autoComplete="current-password" autoFocus
                onChange={(e) => setPassword(e.target.value)} />
            </div>
            <button className="btn primary" style={{ width: '100%', justifyContent: 'center' }}
              disabled={busy || !password}>
              {busy ? <Spinner /> : 'Sign in'}
            </button>
          </div>
        </form>
        <p className="faint tiny" style={{ textAlign: 'center', marginTop: 14 }}>
          First run uses <code>local</code> / <code>gitit</code> unless you set{' '}
          <code>GITIT_USER</code> and <code>GITIT_PASSWORD</code>.
        </p>
      </div>
    </div>
  )
}
