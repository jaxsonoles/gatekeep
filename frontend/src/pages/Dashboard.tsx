import { Link, useSearchParams } from 'react-router-dom'
import { api, AuditEvent, Repo, Run } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { timeAgo } from '../lib/format'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge } from '../components/ui'
import { RepoCard } from '../components/RepoCard'

export function DashboardPage() {
  const [params] = useSearchParams()
  const q = params.get('q') ?? ''

  const repos = useAsync(
    () => api.get<{ repos: Repo[] }>(`/api/repos?scope=mine${q ? `&q=${encodeURIComponent(q)}` : ''}`),
    [q])
  const runs = useAsync(() => api.get<{ runs: Run[] }>('/api/runs?limit=6'), [])
  const audit = useAsync(() => api.get<{ events: AuditEvent[] }>('/api/audit?limit=12'), [])

  const pending = (runs.data?.runs ?? []).filter((r) => r.status === 'awaiting_approval')

  return (
    <div className="grid-2">
      <div>
        <div className="section-head">
          <h2 className="h1">{q ? `Repositories matching “${q}”` : 'Repositories'}</h2>
          <span className="grow" />
          <Link to="/new" className="btn"><Icon name="plus" size={14} /> New repository</Link>
        </div>

        {pending.length > 0 && (
          <div className="alert warn" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <Icon name="shield" size={15} />
            <span className="grow">
              {pending.length} agent run{pending.length === 1 ? '' : 's'} waiting on your approval.
            </span>
            <Link to="/runs?status=awaiting_approval" className="btn sm">Review</Link>
          </div>
        )}

        {repos.loading && <Loading />}
        {repos.error && <Alert>{repos.error}</Alert>}

        {repos.data && (repos.data.repos.length === 0 ? (
          <div className="panel">
            <Empty
              title={q ? 'No repositories match that search' : 'No repositories yet'}
              hint="A repository is a bare git repo on disk that you can clone, push to, and point agents at."
              action={<Link to="/new" className="btn primary">Create your first repository</Link>}
            />
          </div>
        ) : (
          <div className="stack">
            {repos.data.repos.map((r) => <RepoCard key={r.id} repo={r} />)}
          </div>
        ))}
      </div>

      <aside className="stack">
        <div className="panel">
          <div className="panel-head">
            <Icon name="run" size={13} /> <b>Recent runs</b>
            <span className="grow" />
            <Link to="/runs" className="tiny">All</Link>
          </div>
          {runs.data?.runs.length ? (
            <div className="itemlist">
              {runs.data.runs.map((run) => (
                <Link key={run.id} to={`/runs/${run.id}`} className="itemrow" style={{ color: 'inherit' }}>
                  <Avatar name={run.agent_name ?? 'agent'} size="sm" agent />
                  <div className="grow">
                    <div className="tiny truncate">{run.task}</div>
                    <div className="meta">
                      {run.agent_name}
                      {run.repo_name ? ` · ${run.repo_name}` : ''} · {timeAgo(run.created_at)}
                    </div>
                  </div>
                  <RunBadge status={run.status} />
                </Link>
              ))}
            </div>
          ) : (
            <Empty title="No runs yet" hint="Runs appear when an agent starts work." />
          )}
        </div>

        <div className="panel">
          <div className="panel-head"><Icon name="activity" size={13} /> <b>Activity</b></div>
          {audit.data?.events.length ? (
            <div className="panel-body timeline">
              {audit.data.events.map((e) => (
                <div key={e.id} className="ev">
                  <span className="ts">{timeAgo(e.ts).replace(' ago', '')}</span>
                  <span className="msg">
                    <span style={{ color: e.actor_kind === 'agent' ? 'var(--accent-light)' : 'var(--accent)' }}>
                      {e.actor_name}
                    </span>{' '}
                    {e.action} {e.detail && <span className="faint">{e.detail}</span>}
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <Empty title="Nothing has happened yet" />
          )}
        </div>
      </aside>
    </div>
  )
}
