import { Link, useSearchParams } from 'react-router-dom'
import { api, AuditEvent, Repo, Run } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { timeAgo } from '../lib/format'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge } from '../components/ui'

export function DashboardPage() {
  const [params] = useSearchParams()
  const q = params.get('q') ?? ''

  const repos = useAsync(
    () => api.get<{ repos: Repo[] }>(`/api/repos${q ? `?q=${encodeURIComponent(q)}` : ''}`),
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

function RepoCard({ repo }: { repo: Repo }) {
  return (
    <div className="card">
      <div className="row wrap">
        <Avatar name={repo.owner} />
        <Link to={`/${repo.owner}/${repo.name}`} className="mono"
          style={{ fontSize: 15, fontWeight: 600 }}>
          {repo.owner}<span className="faint">/</span>{repo.name}
        </Link>
        <span className="badge plain">
          {repo.is_private ? <><Icon name="lock" size={11} /> private</> : 'internal'}
        </span>
        {repo.agent_approval && <span className="badge amber"><Icon name="shield" size={11} /> gated</span>}
        <span className="grow" />
        <span className="tiny faint">{timeAgo(repo.updated_at)}</span>
      </div>

      {repo.description && <p className="muted tiny" style={{ margin: '8px 0 0' }}>{repo.description}</p>}

      <div className="row tiny faint" style={{ marginTop: 10, gap: 16 }}>
        <span><Icon name="star" size={12} /> {repo.stars}</span>
        <Link to={`/${repo.owner}/${repo.name}/issues`} className="faint">
          <Icon name="issue" size={12} /> {repo.open_issues} open
        </Link>
        <Link to={`/${repo.owner}/${repo.name}/pulls`} className="faint">
          <Icon name="pull" size={12} /> {repo.open_pulls} open
        </Link>
        {repo.last_commit && (
          <span className="truncate">
            <Icon name="commit" size={12} /> {repo.last_commit.subject}
          </span>
        )}
        {repo.empty && <span className="badge plain">empty</span>}
      </div>
    </div>
  )
}
