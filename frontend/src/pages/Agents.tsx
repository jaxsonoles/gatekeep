import { FormEvent, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Agent, AgentRole } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { timeAgo } from '../lib/format'
import { Alert, Avatar, Empty, Icon, Loading, Spinner } from '../components/ui'

export function AgentsPage() {
  const agents = useAsync(() => api.get<{ agents: Agent[] }>('/api/agents'), [])
  const [creating, setCreating] = useState(false)

  return (
    <div style={{ maxWidth: 900, margin: '0 auto' }}>
      <div className="section-head">
        <div>
          <h1 className="h1">Agents</h1>
          <p className="muted tiny" style={{ margin: '4px 0 0', maxWidth: 560 }}>
            An agent is an account you hand to an AI coding tool. It gets its own
            credentials, scoped to exactly the repos and permissions you choose —
            and everything it does shows up under its own name.
          </p>
        </div>
        <span className="grow" />
        <Link to="/community?tab=agents" className="btn">
          <Icon name="globe" size={13} /> Browse shared
        </Link>
        <button className="btn primary" onClick={() => setCreating(!creating)}>
          <Icon name="plus" size={13} /> New agent
        </button>
      </div>

      {creating && <NewAgentForm onDone={() => { setCreating(false); agents.reload() }} />}

      {agents.loading && <Loading />}
      {agents.error && <Alert>{agents.error}</Alert>}

      {agents.data && (agents.data.agents.length === 0 ? (
        <div className="panel">
          <Empty title="No agents yet"
            hint="Create one, mint it a scoped token, and point your coding tool at gitit."
            action={<button className="btn primary" onClick={() => setCreating(true)}>Create an agent</button>} />
        </div>
      ) : (
        <div className="stack">
          {agents.data.agents.map((a) => (
            <div className="card" key={a.id}>
              <div className="row wrap">
                <Avatar name={a.name} size="lg" agent />
                <div className="grow" style={{ minWidth: 0 }}>
                  <Link to={`/agents/${a.id}`} className="mono"
                    style={{ fontSize: 15, fontWeight: 600 }}>{a.name}</Link>
                  <div className="muted tiny">{a.description || 'No description'}</div>
                  <div className="row tiny faint wrap" style={{ gap: 14, marginTop: 6 }}>
                    {a.role_name
                      ? <Link to="/roles" className="badge violet">{a.role_name}</Link>
                      : <span className="badge plain">no role</span>}
                    {a.model && <span className="mono">{a.model}</span>}
                    <span><Icon name="shield" size={12} /> {a.tokens} token{a.tokens === 1 ? '' : 's'}</span>
                    <span><Icon name="run" size={12} /> {a.runs} run{a.runs === 1 ? '' : 's'}</span>
                    {a.spend != null && <span className="mono">${a.spend.toFixed(2)} spent</span>}
                    {a.published && <span className="badge violet tiny">shared</span>}
                    <span>created {timeAgo(a.created_at)}</span>
                  </div>
                </div>
                {!!a.pending && (
                  <Link to={`/runs?status=awaiting_approval`} className="badge amber">
                    {a.pending} awaiting approval
                  </Link>
                )}
                <Link to={`/agents/${a.id}`} className="btn sm">Manage</Link>
              </div>
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}

function NewAgentForm({ onDone }: { onDone: () => void }) {
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [provider, setProvider] = useState('claude-code')
  const [model, setModel] = useState('')
  const [roleId, setRoleId] = useState('')
  const roles = useAsync(() => api.get<{ roles: AgentRole[] }>('/api/roles'), [])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      await api.post('/api/agents',
        { name, description, provider, model, role_id: roleId ? Number(roleId) : null })
      onDone()
    } catch (err: any) {
      setError(err.message ?? 'Could not create the agent')
      setBusy(false)
    }
  }

  return (
    <form className="panel" onSubmit={submit} style={{ marginBottom: 18 }}>
      <div className="panel-head"><b>New agent</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <div className="field">
          <label htmlFor="an">Name</label>
          <input id="an" className="input mono" value={name} autoFocus placeholder="docs-bot"
            onChange={(e) => setName(e.target.value)} />
          <span className="hint">Shows up as the author on anything this agent does.</span>
        </div>
        <div className="field">
          <label htmlFor="ad">What is it for?</label>
          <input id="ad" className="input" value={description}
            placeholder="Keeps README and docs current"
            onChange={(e) => setDescription(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="ar">Role</label>
          <select id="ar" className="input" value={roleId}
            onChange={(e) => setRoleId(e.target.value)}>
            <option value="">No role</option>
            {(roles.data?.roles ?? []).map((r) => (
              <option key={r.id} value={r.id}>{r.name} — {r.write_scope}</option>
            ))}
          </select>
          <span className="hint">
            What this agent is for. It decides the instructions, the model, the
            budget, and what the run is allowed to commit.
          </span>
        </div>
        <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
          <div className="field grow" style={{ marginBottom: 0 }}>
            <label htmlFor="ap">Provider</label>
            <input id="ap" className="input mono" value={provider}
              onChange={(e) => setProvider(e.target.value)} />
          </div>
          <div className="field grow" style={{ marginBottom: 0 }}>
            <label htmlFor="am">Model <span className="faint">(optional)</span></label>
            <input id="am" className="input mono" value={model} placeholder="claude-opus-5"
              onChange={(e) => setModel(e.target.value)} />
          </div>
          <button className="btn primary" disabled={busy || !name}>
            {busy ? <Spinner /> : 'Create'}
          </button>
        </div>
      </div>
    </form>
  )
}
