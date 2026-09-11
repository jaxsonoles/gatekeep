import { Link, useSearchParams } from 'react-router-dom'
import { api, Issue } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { LIVE, pipelineSummary } from '../../components/Pipeline'
import { Alert, Avatar, Empty, Icon, Loading, StateIcon } from '../../components/ui'
import { timeAgo } from '../../lib/format'

/** Which colour the one-line pipeline state gets. */
function tone(issue: Issue): string {
  const card = issue.card
  if (!card) return 'plain'
  if (card.pull_number && card.pull_state === 'open') return 'violet'
  if (card.run_status && LIVE.includes(card.run_status)) return 'cyan'
  if (card.run_status === 'failed') return 'red'
  if (card.run_status === 'succeeded' && card.stage === 'review') return 'amber'
  if (card.run_status === 'succeeded' && card.stage === 'spec') return 'green'
  return 'plain'
}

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
        <div>
          <h2 className="h1">Issues</h2>
          <p className="muted tiny" style={{ margin: '4px 0 0', maxWidth: 620 }}>
            Every issue is a card on the board. Open one to send it to an agent;
            what comes back — a spec, a review, a pull request — lands here too.
          </p>
        </div>
        <span className="grow" />
        <Link className="btn primary" to={`${base}/issues/new`}>
          New issue
        </Link>
      </div>

      <div className="panel">
        <div className="filterbar">
          {(['open', 'closed'] as const).map((s) => (
            <button key={s} className={state === s ? 'on' : ''}
              onClick={() => setParams(s === 'open' ? {} : { state: s })}>
              <Icon name={s === 'open' ? 'issue-open' : 'check'} />
              {data.data?.counts[s] ?? 0} {s === 'open' ? 'Open' : 'Closed'}
            </button>
          ))}
        </div>

        {data.loading && <Loading />}
        {data.error && <div className="panel-body"><Alert>{data.error}</Alert></div>}

        {data.data && (data.data.issues.length === 0 ? (
          <Empty title={`No ${state} issues`}
            hint="An issue is the unit of work: file one, then send it to an agent from its page."
            action={<Link className="btn" to={`${base}/issues/new`}>New issue</Link>} />
        ) : (
          <div className="itemlist">
            {data.data.issues.map((issue) => (
              <div className="itemrow" key={issue.id}>
                <StateIcon kind="issue" state={issue.state} />
                <div className="grow">
                  <Link className="title" to={`${base}/issues/${issue.number}`}>{issue.title}</Link>
                  <div className="meta">
                    #{issue.number} opened {timeAgo(issue.created_at)} by {issue.author.name}
                    {issue.author.kind === 'agent' && ' (agent)'}
                  </div>
                </div>
                {issue.state === 'open' && (
                  issue.card?.pull_number && issue.card.pull_state === 'open' ? (
                    <Link className={`badge ${tone(issue)}`}
                      to={`${base}/pulls/${issue.card.pull_number}`}>
                      <Icon name="pull" size={12} /> pull #{issue.card.pull_number}
                    </Link>
                  ) : (
                    <span className={`badge ${tone(issue)}`}>
                      {pipelineSummary(issue.card, issue.card?.column_role)}
                    </span>
                  )
                )}
                <Avatar name={issue.author.name} size="sm" agent={issue.author.kind === 'agent'} />
              </div>
            ))}
          </div>
        ))}
      </div>
    </>
  )
}
