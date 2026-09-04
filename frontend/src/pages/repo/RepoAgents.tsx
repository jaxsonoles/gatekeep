import { Link } from 'react-router-dom'
import { api, Agent, AuditEvent, Run } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { timeAgo } from '../../lib/format'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge } from '../../components/ui'

export function RepoAgentsPage() {
  const { repo, reload } = useRepo()
  const runs = useAsync(() => api.get<{ runs: Run[] }>(`/api/runs?repo_id=${repo.id}`), [repo.id])
  const agents = useAsync(() => api.get<{ agents: Agent[] }>('/api/agents'), [])
  const activity = useAsync(
    () => api.get<{ events: AuditEvent[] }>(`/api/repos/${repo.owner}/${repo.name}/activity?limit=40`),
    [repo.id])

  async function toggle(field: 'agent_write' | 'agent_approval', value: boolean) {
    await api.patch(`/api/repos/${repo.owner}/${repo.name}`, { [field]: value })
    reload()
  }

  return (
    <div className="stack">
      <div className="panel">
        <div className="panel-head"><Icon name="shield" size={13} /> <b>Agent policy for this repository</b></div>
        <div className="panel-body">
          <div className="checkline">
            <input type="checkbox" id="aw" checked={repo.agent_write}
              onChange={(e) => toggle('agent_write', e.target.checked)} />
            <label htmlFor="aw" className="body">
              <b>Agents may push</b>
              <span>
                When off, every agent token is refused at push time and on write APIs,
                no matter what scopes it holds. Your own pushes are unaffected.
              </span>
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0 }}>
            <input type="checkbox" id="aa" checked={repo.agent_approval}
              onChange={(e) => toggle('agent_approval', e.target.checked)} />
            <label htmlFor="aa" className="body">
              <b>Approval gate</b>
              <span>
                A run an agent opens against this repository starts in{' '}
                <span className="mono">awaiting_approval</span> and cannot advance
                until you approve it from the Runs page.
              </span>
            </label>
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head">
          <Icon name="run" size={13} /> <b>Runs on this repository</b>
          <span className="grow" />
          <Link to="/runs" className="tiny">All runs</Link>
        </div>
        {runs.loading && <Loading />}
        {runs.error && <div className="panel-body"><Alert>{runs.error}</Alert></div>}
        {runs.data && (runs.data.runs.length === 0 ? (
          <Empty title="No agent has worked on this repository yet"
            hint="Mint a repo-scoped token from the Agents page to get started."
            action={<Link className="btn" to="/agents">Go to agents</Link>} />
        ) : (
          <div className="itemlist">
            {runs.data.runs.map((run) => (
              <div className="itemrow" key={run.id}>
                <Avatar name={run.agent_name ?? 'agent'} size="sm" agent />
                <div className="grow">
                  <Link className="title" style={{ fontSize: 13.5 }} to={`/runs/${run.id}`}>{run.task}</Link>
                  <div className="meta">
                    {run.agent_name}{run.branch && <> · <span className="mono">{run.branch}</span></>}
                    {' · '}{timeAgo(run.created_at)}
                  </div>
                </div>
                <RunBadge status={run.status} />
              </div>
            ))}
          </div>
        ))}
      </div>

      <div className="panel">
        <div className="panel-head">
          <Icon name="activity" size={13} /> <b>Audit trail</b>
          <span className="faint tiny">every write, human or agent</span>
        </div>
        {activity.data?.events.length ? (
          <div className="panel-body timeline">
            {activity.data.events.map((e) => (
              <div key={e.id} className="ev">
                <span className="ts">{timeAgo(e.ts).replace(' ago', '')}</span>
                <span className="msg">
                  <span style={{ color: e.actor_kind === 'agent' ? 'var(--amber)' : 'var(--violet)' }}>
                    {e.actor_name || 'anonymous'}
                  </span>{' '}{e.action}{' '}
                  {e.detail && <span className="faint">{e.detail}</span>}
                </span>
              </div>
            ))}
          </div>
        ) : <Empty title="Nothing recorded yet" />}
      </div>

      {agents.data && agents.data.agents.length > 0 && (
        <div className="panel">
          <div className="panel-head"><Icon name="agent" size={13} /> <b>Your agents</b></div>
          <div className="itemlist">
            {agents.data.agents.map((a) => (
              <Link key={a.id} to={`/agents/${a.id}`} className="itemrow" style={{ color: 'inherit' }}>
                <Avatar name={a.name} size="sm" agent />
                <div className="grow">
                  <div className="title mono" style={{ fontSize: 13.5 }}>{a.name}</div>
                  <div className="meta">{a.description || 'No description'}</div>
                </div>
                <span className="badge plain">{a.tokens} token{a.tokens === 1 ? '' : 's'}</span>
              </Link>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
