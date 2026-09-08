import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, Agent, AgentRole, AgentToken, Repo, Run } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { fullDate, timeAgo } from '../lib/format'
import { Alert, Avatar, CopyField, Empty, Icon, Loading, RunBadge, Spinner } from '../components/ui'

const SCOPES: { id: string; label: string; hint: string }[] = [
  { id: 'repo:read', label: 'Read code', hint: 'Clone and fetch, browse the API' },
  { id: 'repo:write', label: 'Push code', hint: 'Push branches over HTTP' },
  { id: 'issues:write', label: 'Issues', hint: 'Open, comment on, and close issues' },
  { id: 'runs:write', label: 'Runs', hint: 'Open runs and report progress' },
  { id: 'board:write', label: 'Board', hint: 'Create, move and dispatch cards' },
  { id: 'pulls:write', label: 'Pull requests', hint: 'Open and merge pull requests' },
]

export function AgentDetailPage() {
  const { agentId } = useParams()
  const navigate = useNavigate()
  const data = useAsync(
    () => api.get<{ agent: Agent; tokens: AgentToken[]; runs: Run[] }>(`/api/agents/${agentId}`),
    [agentId])
  const repos = useAsync(() => api.get<{ repos: Repo[] }>('/api/repos'), [])
  const roles = useAsync(() => api.get<{ roles: AgentRole[] }>('/api/roles'), [])
  const [minted, setMinted] = useState<{ token: string; scopes: string[] } | null>(null)
  const [error, setError] = useState<string | null>(null)

  if (data.loading) return <Loading />
  if (data.error || !data.data) return <Alert>{data.error ?? 'Agent not found'}</Alert>
  const { agent, tokens, runs } = data.data

  async function remove() {
    if (!confirm(`Delete agent “${agent.name}”? Its tokens stop working immediately.`)) return
    try { await api.del(`/api/agents/${agentId}`); navigate('/agents') }
    catch (e: any) { setError(e.message) }
  }

  return (
    <div style={{ maxWidth: 900, margin: '0 auto' }}>
      <div className="section-head">
        <Avatar name={agent.name} size="lg" agent />
        <div className="grow">
          <h1 className="h1 mono">{agent.name}</h1>
          <div className="muted tiny">{agent.description || 'No description'}</div>
        </div>
        <span className="badge plain">{agent.provider}</span>
        {agent.model && <span className="badge violet mono">{agent.model}</span>}
        <button className="btn danger sm" onClick={remove}>Delete</button>
      </div>

      <RolePicker agent={agent} roles={roles.data?.roles ?? []} onSaved={data.reload} />

      {error && <Alert>{error}</Alert>}

      {minted && (
        <div className="panel" style={{ marginBottom: 18, borderColor: 'var(--amber)' }}>
          <div className="panel-head"><Icon name="shield" size={13} /> <b>New token — copy it now</b></div>
          <div className="panel-body">
            <p className="tiny muted" style={{ marginTop: 0 }}>
              gitit stores only a hash of this token. It will never be shown again.
            </p>
            <CopyField value={minted.token} />
            <div className="row wrap tiny faint" style={{ marginTop: 12, gap: 8 }}>
              <span>Use it as the password when pushing:</span>
            </div>
            <pre className="codeblock" style={{ padding: '10px 12px', borderRadius: 6, margin: '6px 0 0', fontSize: 12 }}>
{`git remote add gitit http://${agent.name}:${minted.token}@${window.location.host}/git/<owner>/<repo>.git`}
            </pre>
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn sm" onClick={() => setMinted(null)}>Done</button>
            </div>
          </div>
        </div>
      )}

      <TokenSection
        agentId={Number(agentId)}
        tokens={tokens}
        repos={repos.data?.repos ?? []}
        onMinted={(t) => { setMinted(t); data.reload() }}
        onRevoked={data.reload}
      />

      <div className="panel">
        <div className="panel-head">
          <Icon name="run" size={13} /> <b>Runs</b>
          <span className="grow" />
          <Link to="/runs" className="tiny">All runs</Link>
        </div>
        {runs.length === 0 ? (
          <Empty title="This agent has not run yet"
            hint="Runs appear when the agent posts to /api/runs with its token." />
        ) : (
          <div className="itemlist">
            {runs.map((run) => (
              <Link key={run.id} to={`/runs/${run.id}`} className="itemrow" style={{ color: 'inherit' }}>
                <div className="grow">
                  <div className="title truncate" style={{ fontSize: 13.5 }}>{run.task}</div>
                  <div className="meta">
                    {run.repo_name ? `${run.repo_name} · ` : ''}
                    {run.branch ? <span className="mono">{run.branch}</span> : 'no branch'} ·{' '}
                    {timeAgo(run.created_at)}
                  </div>
                </div>
                <RunBadge status={run.status} />
              </Link>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

function TokenSection({ agentId, tokens, repos, onMinted, onRevoked }: {
  agentId: number
  tokens: AgentToken[]
  repos: Repo[]
  onMinted: (t: { token: string; scopes: string[] }) => void
  onRevoked: () => void
}) {
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState<string[]>(['repo:read'])
  const [repoId, setRepoId] = useState<string>('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function mint() {
    setBusy(true); setError(null)
    try {
      const res = await api.post<{ token: string }>(`/api/agents/${agentId}/tokens`, {
        name, scopes, repo_id: repoId ? Number(repoId) : null,
      })
      onMinted({ token: res.token, scopes })
      setOpen(false); setName(''); setScopes(['repo:read']); setRepoId('')
    } catch (e: any) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  const toggle = (id: string) =>
    setScopes((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]))

  return (
    <div className="panel" style={{ marginBottom: 18 }}>
      <div className="panel-head">
        <Icon name="shield" size={13} /> <b>Tokens</b>
        <span className="grow" />
        <button className="btn sm" onClick={() => setOpen(!open)}>
          <Icon name="plus" size={12} /> Mint token
        </button>
      </div>

      {open && (
        <div className="panel-body" style={{ borderBottom: '1px solid var(--border)' }}>
          {error && <Alert>{error}</Alert>}
          <div className="field">
            <label>Label</label>
            <input className="input" value={name} placeholder="laptop / CI / claude-code"
              onChange={(e) => setName(e.target.value)} />
          </div>

          <div className="field">
            <label>Scope to a repository</label>
            <select className="select" value={repoId} onChange={(e) => setRepoId(e.target.value)}>
              <option value="">All of your repositories</option>
              {repos.map((r) => <option key={r.id} value={r.id}>{r.full_name}</option>)}
            </select>
            <span className="hint">
              Pinning a token to one repo is the tightest blast radius — the token
              is rejected anywhere else.
            </span>
          </div>

          <div className="field">
            <label>Permissions</label>
            {SCOPES.map((s) => (
              <div className="checkline" key={s.id}>
                <input type="checkbox" id={s.id} checked={scopes.includes(s.id)}
                  onChange={() => toggle(s.id)} />
                <label htmlFor={s.id} className="body">
                  <b className="mono">{s.id}</b>
                  <span>{s.label} — {s.hint}</span>
                </label>
              </div>
            ))}
          </div>

          <button className="btn primary" onClick={mint} disabled={busy || scopes.length === 0}>
            {busy ? <Spinner /> : 'Mint token'}
          </button>
        </div>
      )}

      {tokens.length === 0 ? (
        <Empty title="No tokens" hint="An agent cannot reach gitit until you mint it one." />
      ) : (
        <div className="itemlist">
          {tokens.map((t) => (
            <div className="itemrow" key={t.id} style={{ opacity: t.revoked ? 0.45 : 1 }}>
              <div className="grow">
                <div className="row wrap" style={{ gap: 8 }}>
                  <span className="mono tiny">gitit_{t.prefix}_…</span>
                  {t.name && <b className="tiny">{t.name}</b>}
                  {t.revoked ? <span className="badge red">revoked</span> : null}
                  {t.repo_name
                    ? <span className="badge cyan">{t.repo_name} only</span>
                    : <span className="badge plain">all repositories</span>}
                </div>
                <div className="row wrap tiny faint" style={{ gap: 6, marginTop: 4 }}>
                  {t.scopes.split(',').map((s) => (
                    <span key={s} className="badge plain mono" style={{ fontSize: 10.5 }}>{s}</span>
                  ))}
                  <span>· created {timeAgo(t.created_at)}</span>
                  <span>· {t.last_used_at ? `last used ${fullDate(t.last_used_at)}` : 'never used'}</span>
                </div>
              </div>
              {!t.revoked && (
                <button className="btn danger sm" onClick={async () => {
                  if (!confirm('Revoke this token? Anything using it stops working.')) return
                  await api.del(`/api/agents/${agentId}/tokens/${t.id}`)
                  onRevoked()
                }}>Revoke</button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}


/** The role decides what this agent's runs are told to do and what they may
 *  leave behind, so it sits at the top of the page rather than in a settings
 *  drawer. */
function RolePicker({ agent, roles, onSaved }: {
  agent: Agent; roles: AgentRole[]; onSaved: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const current = roles.find((r) => r.id === agent.role_id)

  async function pick(value: string) {
    setBusy(true); setError(null)
    try {
      await api.patch(`/api/agents/${agent.id}`,
        { role_id: value ? Number(value) : null })
      onSaved()
    } catch (e: any) { setError(e.message ?? 'Could not set the role') }
    setBusy(false)
  }

  return (
    <div className="panel" style={{ marginBottom: 18 }}>
      <div className="panel-head"><Icon name="role" size={13} /> <b>Role</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <div className="row" style={{ gap: 12, alignItems: 'center' }}>
          <select className="input grow" value={agent.role_id ?? ''} disabled={busy}
            onChange={(e) => pick(e.target.value)}>
            <option value="">No role — unbounded, and told nothing about its job</option>
            {roles.map((r) => (
              <option key={r.id} value={r.id}>{r.name} — {r.write_scope}</option>
            ))}
          </select>
          {busy && <Spinner />}
          {current && <Link className="btn sm" to={`/roles/${current.id}`}>Edit</Link>}
        </div>
        <p className="hint" style={{ marginTop: 8 }}>
          {current
            ? current.description
            : 'Without a role this agent gets no instructions, no budget and may commit anything.'}
        </p>
      </div>
    </div>
  )
}
