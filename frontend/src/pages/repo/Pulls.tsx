import { Link, useSearchParams } from 'react-router-dom'
import { api, Pull } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Avatar, Empty, Icon, Loading } from '../../components/ui'
import { timeAgo } from '../../lib/format'

const TONE: Record<string, string> = { open: 'var(--accent)', merged: 'var(--text-faint)', closed: 'var(--text-faint)' }

export function PullsPage() {
  const { repo } = useRepo()
  const [params, setParams] = useSearchParams()
  const state = params.get('state') ?? 'open'
  const base = `/${repo.owner}/${repo.name}`

  const data = useAsync(
    () => api.get<{ pulls: Pull[]; counts: Record<string, number> }>(
      `/api/repos/${repo.owner}/${repo.name}/pulls?state=${state}`),
    [repo.id, state])

  return (
    <>
      <div className="section-head">
        <h2 className="h1">Pull requests</h2>
        <span className="grow" />
        <Link className="btn primary" to={`${base}/pulls/new`}>
          <Icon name="plus" size={13} /> New pull request
        </Link>
      </div>

      <div className="panel">
        <div className="filterbar">
          {(['open', 'merged', 'closed'] as const).map((s) => (
            <button key={s} className={state === s ? 'on' : ''}
              onClick={() => setParams(s === 'open' ? {} : { state: s })}>
              {data.data?.counts[s] ?? 0} {s}
            </button>
          ))}
        </div>

        {data.loading && <Loading />}
        {data.error && <div className="panel-body"><Alert>{data.error}</Alert></div>}

        {data.data && (data.data.pulls.length === 0 ? (
          <Empty title={`No ${state} pull requests`}
            hint="Push a branch, then open a pull request to review it before it lands."
            action={<Link className="btn" to={`${base}/pulls/new`}>New pull request</Link>} />
        ) : (
          <div className="itemlist">
            {data.data.pulls.map((pull) => (
              <div className="itemrow" key={pull.id}>
                <span style={{ color: TONE[pull.state] }}><Icon name="pull" /></span>
                <div className="grow">
                  <Link className="title" to={`${base}/pulls/${pull.number}`}>{pull.title}</Link>
                  <div className="meta">
                    #{pull.number} · <span className="mono">{pull.head_branch}</span> →{' '}
                    <span className="mono">{pull.base_branch}</span> ·{' '}
                    {pull.author.name}{pull.author.kind === 'agent' && ' (agent)'} ·{' '}
                    {timeAgo(pull.created_at)}
                  </div>
                </div>
                <Avatar name={pull.author.name} size="sm" agent={pull.author.kind === 'agent'} />
              </div>
            ))}
          </div>
        ))}
      </div>
    </>
  )
}
