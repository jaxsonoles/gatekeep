import { Link } from 'react-router-dom'
import { api, AgentRole } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { Alert, Empty, Icon, Loading, ScopeBadge } from '../components/ui'

export function RolesPage() {
  const roles = useAsync(() => api.get<{ roles: AgentRole[] }>('/api/roles'), [])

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
      </div>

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
      </div>
    </Link>
  )
}
