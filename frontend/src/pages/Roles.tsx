import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, AgentRole } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { Alert, Empty, Icon, Loading, ScopeBadge, Spinner } from '../components/ui'

export function RolesPage() {
  const roles = useAsync(() => api.get<{ roles: AgentRole[] }>('/api/roles'), [])
  const [importing, setImporting] = useState(false)

  return (
    <div style={{ maxWidth: 900, margin: '0 auto' }}>
      <div className="section-head">
        <div>
          <h1 className="h1">Roles</h1>
          <p className="muted tiny" style={{ margin: '4px 0 0', maxWidth: 620 }}>
            A role is what an agent is <em>for</em>. It carries the instructions the
            agent runs under, the model and budget it may spend, and — the part that
            actually binds — the paths it is allowed to leave behind. A spec agent
            that decides to write code still cannot commit any.
          </p>
        </div>
        <span className="grow" />
        <Link to="/community?tab=roles" className="btn">
          <Icon name="globe" size={13} /> Browse shared
        </Link>
        <button className="btn" onClick={() => setImporting(!importing)}>
          <Icon name="plus" size={13} /> Import
        </button>
      </div>

      {importing && <ImportForm onDone={() => { setImporting(false); roles.reload() }} />}

      {roles.loading && !roles.data && <Loading />}
      {roles.error && <Alert>{roles.error}</Alert>}

      {roles.data && (roles.data.roles.length === 0 ? (
        <div className="panel">
          <Empty title="No roles" hint="The built-in library installs on startup." />
        </div>
      ) : (
        <div className="role-grid">
          {roles.data.roles.map((r) => <RoleCard key={r.id} role={r} />)}
        </div>
      ))}
    </div>
  )
}

function RoleCard({ role }: { role: AgentRole }) {
  return (
    <Link to={`/roles/${role.id}`} className="panel role-card">
      <div className="role-card-head">
        <Icon name="role" size={14} />
        <b>{role.name}</b>
        <span className="grow" />
        <ScopeBadge scope={role.write_scope} />
      </div>
      <p className="muted tiny role-card-desc">{role.description}</p>
      <div className="role-card-meta">
        <span className="mono faint">{role.model || 'default model'}</span>
        {role.max_budget_usd > 0 && (
          <span className="mono faint">${role.max_budget_usd.toFixed(2)} cap</span>
        )}
        {role.agent_count ? (
          <span className="faint">{role.agent_count} agent{role.agent_count === 1 ? '' : 's'}</span>
        ) : null}
        {role.edited && <span className="faint">edited</span>}
        {role.published && <span className="badge violet tiny">shared</span>}
      </div>
    </Link>
  )
}


/** Paste a Claude Code subagent definition and get a role.
 *
 *  The textarea is the whole interface on purpose: gitit takes the file's text,
 *  never a path to it, because an endpoint that opens a path the caller names is
 *  a file-read primitive whatever it is called.
 */
function ImportForm({ onDone }: { onDone: () => void }) {
  const [text, setText] = useState('')
  const [slug, setSlug] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const navigate = useNavigate()

  async function submit() {
    setBusy(true); setError(null)
    try {
      const role = await api.post<AgentRole>('/api/roles/import', { text, slug })
      onDone()
      navigate(`/roles/${role.id}`)
    } catch (e: any) { setError(e.message ?? 'Could not import'); setBusy(false) }
  }

  return (
    <div className="panel" style={{ marginBottom: 18 }}>
      <div className="panel-head"><b>Import a subagent</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <div className="field">
          <label htmlFor="im">The file</label>
          <textarea id="im" className="input mono" rows={12} value={text}
            placeholder={'---\nname: my-agent\ndescription: what it does\ntools: Read, Grep\n---\nInstructions…'}
            onChange={(e) => setText(e.target.value)} />
          <span className="hint">
            A Claude Code subagent file, pasted whole — from <code>~/.claude/agents</code>,
            a project's <code>.claude/agents</code>, or anywhere else.
          </span>
        </div>
        <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
          <div className="field grow" style={{ marginBottom: 0 }}>
            <label htmlFor="is">Name it <span className="faint">(optional)</span></label>
            <input id="is" className="input mono" value={slug} placeholder="from the file"
              onChange={(e) => setSlug(e.target.value)} />
          </div>
          <button className="btn primary" disabled={busy || !text.trim()} onClick={submit}>
            {busy ? <Spinner /> : 'Import'}
          </button>
        </div>
        <p className="hint" style={{ marginTop: 10 }}>
          It arrives able to commit nothing, with the damaging tools denied. The
          file never said what gitit should let it write, so gitit does not guess
          — widen it yourself once you have read it.
        </p>
      </div>
    </div>
  )
}
