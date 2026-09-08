import { Link, useSearchParams } from 'react-router-dom'
import { api, Issue } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Avatar, Empty, Icon, Loading } from '../../components/ui'
import { timeAgo } from '../../lib/format'

export function IssuesPage() {
  const { repo } = useRepo()
  const [params, setParams] = useSearchParams()
  const state = params.get('state') ?? 'open'
  const base = `/${repo.owner}/${repo.name}`

  const data = useAsync(
    () => api.get<{ issues: Issue[]; counts: { open: number; closed: number } }>(
      `/api/repos/${repo.owner}/${repo.name}/issues?state=${state}`),
    [repo.id, state])

  return (
    <>
      <div className="section-head">
        <h2 className="h1">Issues</h2>
        <span className="grow" />
        <Link className="btn primary" to={`${base}/issues/new`}>
          <Icon name="plus" size={13} /> New issue
        </Link>
      </div>

      <div className="panel">
        <div className="filterbar">
          {(['open', 'closed'] as const).map((s) => (
            <button key={s} className={state === s ? 'on' : ''}
              onClick={() => setParams(s === 'open' ? {} : { state: s })}>
              {s === 'open' ? <Icon name="issue" size={12} /> : <Icon name="check" size={12} />}{' '}
              {data.data?.counts[s] ?? 0} {s}
            </button>
          ))}
        </div>

        {data.loading && <Loading />}
        {data.error && <div className="panel-body"><Alert>{data.error}</Alert></div>}

        {data.data && (data.data.issues.length === 0 ? (
          <Empty title={`No ${state} issues`}
            hint="Issues are a place for you and your agents to trade work items."
            action={<Link className="btn" to={`${base}/issues/new`}>New issue</Link>} />
        ) : (
          <div className="itemlist">
            {data.data.issues.map((issue) => (
              <div className="itemrow" key={issue.id}>
                <span style={{ color: issue.state === 'open' ? 'var(--accent)' : 'var(--text-faint)' }}>
                  <Icon name={issue.state === 'open' ? 'issue' : 'check'} />
                </span>
                <div className="grow">
                  <Link className="title" to={`${base}/issues/${issue.number}`}>{issue.title}</Link>
                  <div className="meta">
                    #{issue.number} opened {timeAgo(issue.created_at)} by {issue.author.name}
                    {issue.author.kind === 'agent' && ' (agent)'}
                  </div>
                </div>
                <Avatar name={issue.author.name} size="sm" agent={issue.author.kind === 'agent'} />
              </div>
            ))}
          </div>
        ))}
      </div>
    </>
  )
}
