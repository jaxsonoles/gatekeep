import { Link, useSearchParams } from 'react-router-dom'
import { api, Run, RunSpend } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { timeAgo } from '../lib/format'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge } from '../components/ui'

const FILTERS = ['awaiting_approval', 'running', 'queued', 'succeeded', 'failed'] as const

export function RunsPage() {
  const [params, setParams] = useSearchParams()
  const status = params.get('status') ?? ''

  const runs = useAsync(
    () => api.get<{ runs: Run[]; spend: RunSpend }>(`/api/runs${status ? `?status=${status}` : ''}`),
    [status])

  return (
    <div>
      <div className="section-head">
        <div>
          <h1 className="h1">Runs</h1>
          <p className="lede-text">
            Every piece of work an agent takes on, with the approval gate in front
            of it. Nothing an agent starts on a gated repo proceeds until you say so.
          </p>
        </div>
        {runs.data?.spend && runs.data.spend.runs > 0 && (
          <span className="tiny mono muted" title={`${runs.data.spend.priced} of ${runs.data.spend.runs} runs reported a cost`}>
            ${(runs.data.spend.cost_usd ?? 0).toFixed(2)} across {runs.data.spend.runs} run{runs.data.spend.runs === 1 ? '' : 's'}
          </span>
        )}
      </div>

      <div className="panel">
        <div className="filterbar">
          <button className={status === '' ? 'on' : ''} onClick={() => setParams({})}>All</button>
          {FILTERS.map((f) => (
            <button key={f} className={status === f ? 'on' : ''}
              onClick={() => setParams({ status: f })}>{f.replace(/_/g, ' ')}</button>
          ))}
        </div>

        {runs.loading && <Loading />}
        {runs.error && <div className="panel-body"><Alert>{runs.error}</Alert></div>}

        {runs.data && (runs.data.runs.length === 0 ? (
          <Empty title={status ? `No ${status.replace(/_/g, ' ')} runs` : 'No runs yet'}
            hint="An agent opens a run by POSTing to /api/runs with its token." />
        ) : (
          <div className="itemlist">
            {runs.data.runs.map((run) => (
              <div className="itemrow" key={run.id}>
                <Avatar name={run.agent_name ?? 'agent'} agent />
                <div className="grow">
                  <Link className="title" to={`/runs/${run.id}`}>{run.task}</Link>
                  <div className="meta">
                    <span className="mono">{run.agent_name}</span>
                    {run.repo_owner && run.repo_name && (
                      <> · <Link className="faint" to={`/${run.repo_owner}/${run.repo_name}`}>
                        {run.repo_owner}/{run.repo_name}
                      </Link></>
                    )}
                    {run.branch && <> · <span className="mono">{run.branch}</span></>}
                    {' · '}{timeAgo(run.created_at)}
                  </div>
                </div>
                {!!run.pending_prompts && (
                  <Link to={`/runs/${run.id}`} className="btn sm primary"
                    title="A tool call is waiting for your answer">
                    <Icon name="shield" size={12} /> Answer
                  </Link>
                )}
                {run.status === 'awaiting_approval' && (
                  <Link to={`/runs/${run.id}`} className="btn sm">
                    <Icon name="shield" size={12} /> Review
                  </Link>
                )}
                <RunBadge status={run.status} />
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}
