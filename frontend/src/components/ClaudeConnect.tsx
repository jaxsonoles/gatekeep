import { FormEvent, useEffect, useState } from 'react'
import { api, ClaudeJob, ClaudeState } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../lib/session'
import { Alert, CopyField, Icon, Loading, Spinner } from './ui'

/** Your account's own Claude Code: whether it is installed and signed in, and
 *  the two buttons that fix it. Everything here runs as your server account, so
 *  "signed in" means the login your runs will actually spend. */
export function ClaudeConnect({ onState }: { onState?: (s: ClaudeState) => void }) {
  const { auth, host } = useSession()
  const state = useAsync(() => api.get<ClaudeState>('/api/claude'), [])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [code, setCode] = useState('')

  const data = state.data
  const install = data?.jobs.install
  const login = data?.jobs.login
  const installing = install?.state === 'running'
  const signingIn = login?.state === 'running'

  useEffect(() => { if (data) onState?.(data) }, [data, onState])

  // An install streams its log; poll while one is going.
  useEffect(() => {
    if (!installing) return
    const t = setInterval(() => {
      api.get<ClaudeState>('/api/claude').then(state.setData).catch(() => {})
    }, 1500)
    return () => clearInterval(t)
  }, [installing, state.setData])

  async function act(label: string, fn: () => Promise<unknown>) {
    setBusy(label); setError(null)
    try {
      await fn()
      state.setData(await api.get<ClaudeState>(`/api/claude?fresh=true`))
    } catch (e: any) {
      setError(e.message ?? String(e))
    } finally {
      setBusy(null)
    }
  }

  async function submitCode(e: FormEvent) {
    e.preventDefault()
    await act('code', async () => {
      const done = await api.post<ClaudeJob>('/api/claude/login/code', { code: code.trim() })
      setCode('')
      if (done.state !== 'done') throw new Error(lastLine(done.output) || 'Signing in did not work — try again')
    })
  }

  if (state.loading && !data) return <div className="panel"><Loading label="Asking Claude Code" /></div>
  if (state.error) return <Alert>{state.error}</Alert>
  if (!data) return null

  const s = data.status
  const account = data.account
  const who = account ? `${account.name}@${host}` : host
  const canChange = auth === 'system' && data.can_act
  const command = data.install_command ?? 'curl -fsSL https://claude.ai/install.sh | bash'

  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="agent" /> <b>Claude Code</b>
        <span className="grow" />
        {s?.ready
          ? <span className="badge green"><Icon name="check" /> Connected</span>
          : <span className="badge amber">Not connected</span>}
      </div>

      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        {!data.can_act && data.problem && <Alert kind="warn">{data.problem}</Alert>}

        <div className="claude-checks">
          <Check ok label="Server account" detail={<span className="mono">{who}</span>} />
          <Check ok={!!s?.installed} label="Installed"
            detail={s?.installed
              ? <span className="mono">{s.version || 'yes'}</span>
              : 'Not installed on this account'}
            action={canChange && s && !s.installed && (
              <button className="btn sm primary" disabled={installing || !!busy}
                onClick={() => void act('install', () => api.post('/api/claude/install'))}>
                {installing ? <><Spinner /> Installing</> : 'Download and install'}
              </button>
            )} />
          <Check ok={!!s?.ready} label="Signed in"
            detail={s?.signed_in
              ? <>{s.email || 'signed in'}{s.subscription && <span className="faint"> · {s.subscription}</span>}</>
              : 'Not signed in'}
            action={canChange && s?.installed && !s.ready && !signingIn && (
              <button className="btn sm primary" disabled={!!busy}
                onClick={() => void act('login', () => api.post('/api/claude/login'))}>
                {busy === 'login' ? <Spinner /> : s.signed_in ? 'Sign in again' : 'Sign in to Claude'}
              </button>
            )} />
        </div>

        {s?.problem && s.installed && s.signed_in && <Alert kind="warn">{s.problem}</Alert>}

        {install && (install.state !== 'done' || !s?.installed) && install.output && (
          <pre className="codeblock claude-log">{install.output}</pre>
        )}
        {install?.state === 'failed' && <Alert>The installer stopped (exit {install.exit_code}).</Alert>}

        {signingIn && login && (
          <div className="claude-login">
            <ol>
              <li>
                <span>Open the Claude sign-in page and approve access.</span>
                {login.url
                  ? <a className="btn sm" href={login.url} target="_blank" rel="noreferrer noopener">
                      Open sign-in page <Icon name="globe" size={13} />
                    </a>
                  : <span className="faint tiny"><Spinner /> waiting for the link</span>}
              </li>
              <li>
                <span>Paste the code it shows you.</span>
                <form className="row" onSubmit={submitCode}>
                  <input className="input mono grow" value={code} placeholder="Authentication code"
                    autoComplete="off" spellCheck={false} onChange={(e) => setCode(e.target.value)} />
                  <button className="btn sm primary" disabled={code.trim().length < 8 || !!busy}>
                    {busy === 'code' ? <Spinner /> : 'Finish'}
                  </button>
                </form>
              </li>
            </ol>
            <button className="btn sm" disabled={!!busy}
              onClick={() => void act('cancel', () => api.post('/api/claude/login/cancel'))}>
              Cancel
            </button>
          </div>
        )}

        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn sm" disabled={!!busy || state.loading}
            onClick={() => void act('refresh', async () => {})}>
            {busy === 'refresh' ? <Spinner /> : 'Check again'}
          </button>
        </div>
      </div>

      {!s?.ready && (
        <div className="panel-body">
          <details className="claude-manual">
            <summary>Prefer a terminal?</summary>
            <p className="tiny muted">
              Log in to {host || 'the server'} as <b>{account?.name ?? 'your account'}</b> and run:
            </p>
            <CopyField value={command} />
            <div style={{ height: 8 }} />
            <CopyField value="claude auth login" />
            <p className="tiny muted">Then press <b>Check again</b>.</p>
          </details>
          {auth !== 'system' && (
            <p className="tiny muted" style={{ margin: '8px 0 0' }}>
              This gatekeep keeps its own passwords, so every run uses the Claude Code
              of the account gatekeep runs as. Set <code>GATEKEEP_AUTH=system</code> to
              give each person their own.
            </p>
          )}
        </div>
      )}
    </div>
  )
}

function Check({ ok, label, detail, action }: {
  ok: boolean; label: string; detail: React.ReactNode; action?: React.ReactNode
}) {
  return (
    <div className={`claude-check${ok ? ' ok' : ''}`}>
      <Icon name={ok ? 'check-circle' : 'x-circle'} />
      <b>{label}</b>
      <span className="grow detail">{detail}</span>
      {action || null}
    </div>
  )
}

function lastLine(text: string) {
  return text.trim().split('\n').pop() ?? ''
}
