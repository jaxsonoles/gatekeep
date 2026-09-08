import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, Run, RunEvent } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { fullDate, timeAgo } from '../lib/format'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge, VerifyBadge } from '../components/ui'

export function RunDetailPage() {
  const { runId } = useParams()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const data = useAsync(
    () => api.get<{ run: Run; events: RunEvent[] }>(`/api/runs/${runId}`), [runId])

  async function act(path: string) {
    setBusy(true); setError(null)
    try { await api.post(`/api/runs/${runId}/${path}`); data.reload() }
    catch (e: any) { setError(e.message) }
    finally { setBusy(false) }
  }

  const status = data.data?.run.status
  const live = !!status && ['awaiting_approval', 'queued', 'running'].includes(status)

  // The log was only ever "live" if you kept pressing Refresh. Poll while the
  // run is going and stop the moment it is not, so a finished page is idle.
  useEffect(() => {
    if (!live) return
    const id = setInterval(() => data.reload(), 3000)
    return () => clearInterval(id)
  }, [live, runId])

  if (data.loading && !data.data) return <Loading />
  if (data.error || !data.data) return <Alert>{data.error ?? 'Run not found'}</Alert>
  const { run, events } = data.data

  return (
    <div style={{ maxWidth: 820, margin: '0 auto' }}>
      <div className="section-head">
        <Avatar name={run.agent_name ?? 'agent'} size="lg" agent />
        <div className="grow">
          <h1 className="h2">{run.task}</h1>
          <div className="tiny faint">
            run #{run.id} ·{' '}
            <Link to={`/agents/${run.agent_id}`} className="mono">{run.agent_name}</Link>
            {run.repo_owner && run.repo_name && (
              <> · <Link to={`/${run.repo_owner}/${run.repo_name}`}>
                {run.repo_owner}/{run.repo_name}
              </Link></>
            )}
          </div>
        </div>
        <RunBadge status={run.status} />
      </div>

      {error && <Alert>{error}</Alert>}

      {run.status === 'awaiting_approval' && (
        <div className="panel" style={{ marginBottom: 18, borderColor: 'var(--amber)' }}>
          <div className="panel-head"><Icon name="shield" size={13} /> <b>Waiting on you</b></div>
          <div className="panel-body">
            <p className="tiny muted" style={{ marginTop: 0 }}>
              This repository has the approval gate on, so{' '}
              <span className="mono">{run.agent_name}</span> cannot proceed until you approve.
              Deny leaves the run recorded and closed.
            </p>
            <div className="row">
              <button className="btn primary" disabled={busy} onClick={() => act('approve')}>
                <Icon name="check" size={13} /> Approve
              </button>
              <button className="btn danger" disabled={busy} onClick={() => act('deny')}>
                <Icon name="x" size={13} /> Deny
              </button>
            </div>
          </div>
        </div>
      )}

      {live && run.status !== 'awaiting_approval' && (
        <div className="row" style={{ marginBottom: 18 }}>
          <button className="btn danger sm" disabled={busy} onClick={() => act('deny')}>
            <Icon name="x" size={12} /> Stop this run
          </button>
        </div>
      )}

      <div className="panel" style={{ marginBottom: 18 }}>
        <div className="panel-head"><b>Details</b></div>
        <div className="panel-body">
          <dl className="kv">
            <dt>Branch</dt>
            <dd className="mono">{run.branch || <span className="faint">none</span>}</dd>
            <dt>Opened</dt><dd>{fullDate(run.created_at)}</dd>
            <dt>Started</dt><dd>{run.started_at ? fullDate(run.started_at) : <span className="faint">—</span>}</dd>
            <dt>Finished</dt><dd>{run.finished_at ? fullDate(run.finished_at) : <span className="faint">—</span>}</dd>
            <dt>Approved</dt>
            <dd>
              {run.approved_at
                ? fullDate(run.approved_at)
                : run.status === 'awaiting_approval'
                  ? <span style={{ color: 'var(--amber)' }}>pending your decision</span>
                  : <span className="faint">not required</span>}
            </dd>
            <dt>Cost</dt>
            <dd>
              {run.cost_usd == null
                ? <span className="faint">not reported</span>
                : (
                  <span className="row mono" style={{ gap: 10 }}>
                    <span>${run.cost_usd.toFixed(4)}</span>
                    {run.num_turns != null && <span className="faint">{run.num_turns} turns</span>}
                    {run.duration_ms != null && (
                      <span className="faint">{(run.duration_ms / 1000).toFixed(1)}s</span>
                    )}
                    {run.input_tokens != null && (
                      <span className="faint">
                        {tokens(run.input_tokens)} in / {tokens(run.output_tokens ?? 0)} out
                      </span>
                    )}
                  </span>
                )}
            </dd>
            <dt>Verify</dt>
            <dd>
              {run.verify_status
                ? (
                  <span className="row" style={{ gap: 8 }}>
                    <VerifyBadge status={run.verify_status} />
                    {run.verify_status === 'skipped' && (
                      <span className="faint tiny">no verify command on this repository</span>
                    )}
                    {run.verify_exit_code != null && run.verify_status !== 'passed' && (
                      <span className="faint tiny mono">exit {run.verify_exit_code}</span>
                    )}
                  </span>
                )
                : <span className="faint">not reached</span>}
            </dd>
          </dl>
          {run.summary && (
            <>
              <div className="rail-label" style={{ padding: '16px 0 4px' }}>Summary</div>
              <p className="tiny muted" style={{ margin: 0 }}>{run.summary}</p>
            </>
          )}
        </div>
      </div>

      <div className="panel">
        <div className="panel-head">
          <Icon name="activity" size={13} /> <b>Event log</b>
          <span className="grow" />
          <button className="btn ghost sm" onClick={data.reload}>Refresh</button>
        </div>
        {events.length === 0 ? <Empty title="No events yet" /> : (
          <div className="panel-body timeline">
            {events.map((e) => (
              <div key={e.id} className={`ev ${e.kind}`}>
                <span className="ts" title={fullDate(e.ts)}>{timeAgo(e.ts).replace(' ago', '')}</span>
                <span className="msg">{e.message}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}


/** Token counts run to six figures; the exact number is never the point. */
function tokens(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n)
}
