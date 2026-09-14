import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Run, RunSpend } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { timeAgo } from '../../lib/format'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge, VerifyBadge } from '../../components/ui'

const FILTERS = ['', 'awaiting_approval', 'running', 'queued', 'succeeded', 'failed'] as const

export function RepoRunsPage() {
  const { repo } = useRepo()
  const [status, setStatus] = useState<string>('')

  const runs = useAsync(
    () => api.get<{ runs: Run[]; spend: RunSpend }>(
      `/api/runs?repo_id=${repo.id}${status ? `&status=${status}` : ''}`),
    [repo.id, status])

  return (
    <div className="stack">
      <div className="section-head">
        <h1 className="h1">Runs</h1>
        <span className="muted tiny" style={{ maxWidth: 620 }}>
          Every execution against this repository. A run only ever writes its own
          branch, and on a gated repo it waits for you before it starts.
        </span>
        <span className="grow" />
        {runs.data?.spend && runs.data.spend.runs > 0 && (
          <span className="tiny mono muted" title={`${runs.data.spend.priced} of ${runs.data.spend.runs} runs reported a cost`}>
            ${(runs.data.spend.cost_usd ?? 0).toFixed(2)} across {runs.data.spend.runs} run{runs.data.spend.runs === 1 ? '' : 's'}
          </span>
        )}
      </div>

      <div className="panel">
        <div className="filterbar">
          {FILTERS.map((f) => (
            <button key={f} className={status === f ? 'on' : ''} onClick={() => setStatus(f)}>
              {f === '' ? 'All' : f.replace(/_/g, ' ')}
            </button>
          ))}
        </div>

        {runs.loading && !runs.data && <Loading />}
        {runs.error && <div className="panel-body"><Alert>{runs.error}</Alert></div>}

        {runs.data && (runs.data.runs.length === 0 ? (
          <Empty title={status ? `No ${status.replace(/_/g, ' ')} runs` : 'No runs yet'}
            hint="Dispatch a card from the board, or let an agent claim one from Ready." />
        ) : (
          <div className="itemlist">
            {runs.data.runs.map((run) => (
              <div className="itemrow" key={run.id}>
                <Avatar name={run.agent_name ?? 'agent'} agent />
                <div className="grow">
                  <Link className="title" to={`/runs/${run.id}`}>{run.task}</Link>
                  <div className="meta">
                    <span className="mono">#{run.id}</span> · {run.agent_name}
                    {run.branch && <> · <span className="mono">{run.branch}</span></>}
                    {' · '}{timeAgo(run.created_at)}
                  </div>
                </div>
                {run.verify_status && <VerifyBadge status={run.verify_status} />}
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
