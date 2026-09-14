import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, Commit, DiffFile, DiffStats, Repo, Run, RunEvent } from '../lib/api'
import { usePinGate } from '../lib/pin'
import { useAsync } from '../lib/useAsync'
import { fullDate, timeAgo } from '../lib/format'
import { DiffSummary, DiffView } from '../components/DiffView'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge, VerifyBadge } from '../components/ui'
import { StageBadge } from '../components/Pipeline'

type Compare = { files: DiffFile[]; stats: DiffStats; commits: Commit[] }

export function RunDetailPage() {
  const { runId } = useParams()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { withPin } = usePinGate()

  const data = useAsync(
    () => api.get<{ run: Run; events: RunEvent[] }>(`/api/runs/${runId}`), [runId])

  const run = data.data?.run
  const slug = run?.repo_owner && run?.repo_name ? `${run.repo_owner}/${run.repo_name}` : null

  // The branch is only worth diffing once the run has actually produced it.
  const landed = !!run && run.status === 'succeeded' && !!run.branch && !!slug

  const repo = useAsync(
    () => (slug ? api.get<Repo>(`/api/repos/${slug}`) : Promise.resolve(null)), [slug])

  const base = repo.data?.default_branch
  const diff = useAsync(
    () => (landed && base
      ? api.get<Compare>(
        `/api/repos/${slug}/compare?base=${encodeURIComponent(base)}` +
        `&head=${encodeURIComponent(run!.branch)}`)
      : Promise.resolve(null)),
    [landed, base, run?.branch])

  async function act(path: string) {
    setBusy(true); setError(null)
    try {
      // Approve starts spending, so it asks for the PIN like the phone does.
      // Deny is one click, as it is one tap.
      if (path === 'approve') {
        const done = await withPin('Approve this run. The agent starts, and the spend begins.',
          (pin) => api.post(`/api/runs/${runId}/approve`, undefined, { pin }).then(() => true))
        if (!done) return
      } else {
        await api.post(`/api/runs/${runId}/${path}`)
      }
      data.reload()
    }
    catch (e: any) { setError(e.message) }
    finally { setBusy(false) }
  }

  const status = run?.status
  const live = !!status && ['awaiting_approval', 'queued', 'running'].includes(status)

  // The log was only ever "live" if you kept pressing Refresh. Poll while the
  // run is going and stop the moment it is not, so a finished page is idle.
  // Each poll asks only for events past the last one it has, and appends: a
  // long run's log is read once, not once every three seconds.
  const lastId = data.data?.events.length ? data.data.events[data.data.events.length - 1].id : 0
  useEffect(() => {
    if (!live) return
    const id = setInterval(async () => {
      try {
        const next = await api.get<{ run: Run; events: RunEvent[] }>(
          `/api/runs/${runId}?after=${lastId}`)
        // Filtered on id as well as asked for by id: a backend from before
        // the cursor answers with the whole log, and must not double it.
        data.setData((prev) => {
          const seen = prev ? prev.events[prev.events.length - 1]?.id ?? 0 : 0
          const fresh = next.events.filter((e) => e.id > seen)
          return prev ? { run: next.run, events: [...prev.events, ...fresh] } : next
        })
      } catch { /* the next tick tries again */ }
    }, 3000)
    return () => clearInterval(id)
  }, [live, runId, lastId])

  if (data.loading && !data.data) return <Loading />
  if (data.error || !data.data || !run) return <Alert>{data.error ?? 'Run not found'}</Alert>
  const { events } = data.data

  // A short one-line task is fully said by the heading; only show it again
  // verbatim when there is more to it than the heading fits.
  const title = run.task.split('\n')[0]
  const hasBody = run.task.includes('\n') || run.task.length > 140

  return (
    <div className="stack" style={{ gap: 18 }}>
      <div className="row tiny faint" style={{ gap: 8 }}>
        {slug ? <Link to={`/${slug}`}>{slug}</Link> : <span>runs</span>}
        <span>/</span>
        <Link to={slug ? `/${slug}/runs` : '/runs'}>Runs</Link>
        <span>/</span>
        <span className="mono" style={{ color: 'var(--fg)' }}>#{run.id}</span>
      </div>

      <div className="row" style={{ alignItems: 'flex-start', gap: 16 }}>
        <div className="grow">
          <h1 className="h1">{title}</h1>
          <div className="row wrap tiny muted" style={{ gap: 10, marginTop: 6 }}>
            <RunBadge status={run.status} />
            <StageBadge stage={run.stage ?? ''} />
            <span>opened {timeAgo(run.created_at)}</span>
            <span>·</span>
            <span className="row" style={{ gap: 6 }}>
              run by
              <Avatar name={run.agent_name ?? 'agent'} size="sm" agent />
              <Link to={`/agents/${run.agent_id}`}>{run.agent_name}</Link>
              <span className="badge violet">agent</span>
            </span>
            {run.branch && (
              <>
                <span>·</span>
                <span className="card-branch"><Icon name="branch" size={11} />{run.branch}</span>
              </>
            )}
          </div>
        </div>
        <div className="row" style={{ gap: 8 }}>
          {live && run.status !== 'awaiting_approval' && (
            <button className="btn danger" disabled={busy} onClick={() => act('deny')}>
              <Icon name="x" size={13} /> Stop run
            </button>
          )}
          {landed && (
            <Link className="btn primary"
              to={`/${slug}/pulls/new?head=${encodeURIComponent(run.branch)}`}>
              <Icon name="pull" size={13} /> Open pull request
            </Link>
          )}
        </div>
      </div>

      {error && <Alert>{error}</Alert>}

      {run.status === 'awaiting_approval' && (
        <div className="panel flagged">
          <div className="panel-head"><Icon name="shield" /> <b>Waiting on you</b></div>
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

      {/* What the run produced, when it produced something. Outcome first. */}
      {landed && (
        <div className="review-grid">
          <div className="summary-card">
            <div className="rail-label">Agent summary</div>
            {run.summary
              ? <div className="lede">{run.summary}</div>
              : <div className="lede muted">This run finished without reporting a summary.</div>}
            <div className="row tiny faint" style={{ gap: 10, marginTop: 2 }}>
              {diff.data && <span>{diff.data.commits.length} commits</span>}
              {run.num_turns != null && <><span>·</span><span>{run.num_turns} turns</span></>}
              {run.duration_ms != null && (
                <><span>·</span><span>{(run.duration_ms / 1000).toFixed(1)}s</span></>
              )}
            </div>
          </div>

          <div className="panel">
            <div className="panel-head">
              <span className="rail-label">Files touched</span>
              <span className="grow" />
              {diff.data && <DiffSummary stats={diff.data.stats} />}
            </div>
            {diff.loading && <Loading label="Comparing" />}
            {diff.error && <div className="panel-body"><Alert>{diff.error}</Alert></div>}
            {diff.data && (diff.data.files.length === 0
              ? <Empty title="No changes against the default branch" />
              : (
                <div className="itemlist">
                  {diff.data.files.map((f) => (
                    <div className="itemrow" key={f.path + f.status} style={{ padding: '8px 14px' }}>
                      <span className="rail-label" style={{ width: 34, flex: 'none' }}>
                        {f.status.slice(0, 3)}
                      </span>
                      <span className="grow mono tiny truncate">{f.path}</span>
                      <span className="diffstat tiny">
                        <span className="add">+{f.additions}</span>{' '}
                        <span className="del">−{f.deletions}</span>
                      </span>
                    </div>
                  ))}
                </div>
              ))}
          </div>
        </div>
      )}

      <div className="grid-2">
        <div className="stack">
          {hasBody && (
            <div className="panel">
              <div className="panel-head">
                <span className="rail-label">Task · sent to the agent verbatim</span>
              </div>
              <div className="panel-body">
                <p className="muted" style={{ margin: 0, whiteSpace: 'pre-wrap', maxWidth: 760 }}>
                  {run.task}
                </p>
              </div>
            </div>
          )}

          <div className="panel">
            <div className="panel-head">
              <span className="h2">
                Run <span className="mono faint" style={{ fontSize: 14 }}>#{run.id}</span>
              </span>
              {live && (
                <span className="live-ind">
                  <span className="dot-ind" />
                  live · {events.length} events
                </span>
              )}
              <span className="grow" />
              <button className="btn ghost sm" onClick={data.reload}>Refresh</button>
            </div>
            {events.length === 0 ? <Empty title="No events yet" /> : (
              <div className="runlog">
                {events.map((e, i) => (
                  <div key={e.id}
                    className={`ev ${e.kind}${live && i === events.length - 1 ? ' live' : ''}`}>
                    <span className="ts" title={fullDate(e.ts)}>
                      {timeAgo(e.ts).replace(' ago', '')}
                    </span>
                    <span className="thread"><i /><span className="node" /><i /></span>
                    <span className="body">
                      <span className="row" style={{ gap: 8, alignItems: 'baseline' }}>
                        <span className="kind">{e.kind}</span>
                        <span className="msg">{e.message}</span>
                      </span>
                    </span>
                  </div>
                ))}
                {live && (
                  <div className="waiting">
                    <span /><i /><span>waiting for the next event…</span>
                  </div>
                )}
              </div>
            )}
          </div>

          {landed && diff.data && diff.data.files.length > 0 && (
            <div>
              <div className="section-head" style={{ marginBottom: 10 }}>
                <span className="h2">Diff against {base}</span>
                <DiffSummary stats={diff.data.stats} />
              </div>
              <DiffView files={diff.data.files} />
            </div>
          )}
        </div>

        <div className="stack" style={{ gap: 20 }}>
          <div>
            <div className="h2" style={{ marginBottom: 8 }}>Details</div>
            <dl className="kv">
              <dt>Agent</dt>
              <dd><Link to={`/agents/${run.agent_id}`}>{run.agent_name}</Link></dd>
              <dt>Branch</dt>
              <dd className="mono tiny">{run.branch || <span className="faint">none</span>}</dd>
              <dt>Commit</dt>
              <dd className="mono tiny">
                {run.commit_sha
                  ? <Link to={`/${slug}/commit/${run.commit_sha}`}>{run.commit_sha.slice(0, 10)}</Link>
                  : <span className="faint">none</span>}
              </dd>
              <dt>Permission mode</dt><dd className="mono tiny">acceptEdits</dd>
              <dt>Opened</dt><dd>{fullDate(run.created_at)}</dd>
              <dt>Started</dt>
              <dd>{run.started_at ? fullDate(run.started_at) : <span className="faint">—</span>}</dd>
              <dt>Finished</dt>
              <dd>{run.finished_at ? fullDate(run.finished_at) : <span className="faint">—</span>}</dd>
              <dt>Approved</dt>
              <dd>
                {run.approved_at
                  ? fullDate(run.approved_at)
                  : run.status === 'awaiting_approval'
                    ? <span style={{ color: 'var(--attention)' }}>pending your decision</span>
                    : <span className="faint">not required</span>}
              </dd>
              <dt>Cost</dt>
              <dd>
                {run.cost_usd == null
                  ? <span className="faint">not reported</span>
                  : (
                    <span className="row wrap mono tiny" style={{ gap: '2px 10px' }}>
                      <span>${run.cost_usd.toFixed(4)}</span>
                      {run.input_tokens != null && (
                        <span className="faint">
                          {tokens(run.input_tokens)} in / {tokens(run.output_tokens ?? 0)} out
                          {run.cache_read_tokens != null && run.input_tokens > 0 && (
                            <> · {Math.round(100 * run.cache_read_tokens / run.input_tokens)}% cached</>
                          )}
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
          </div>

          <div className="blast">
            <div className="rail-label">Blast radius</div>
            <span>
              The agent only ever saw a disposable worktree. Only{' '}
              <span className="mono strong">
                {run.branch || 'its own branch'}
              </span>{' '}
              could be written — no default-branch writes, nothing force-pushed —
              and <span className="mono">ANTHROPIC_*</span> was stripped from the
              environment before the CLI started.
            </span>
          </div>
        </div>
      </div>
    </div>
  )
}


/** Token counts run to six figures; the exact number is never the point. */
function tokens(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n)
}
