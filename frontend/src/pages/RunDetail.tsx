import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, Commit, DiffFile, DiffStats, Evidence, Repo, Run, RunEvent, RunPrompt, Transcript, TranscriptEntry } from '../lib/api'
import { usePinGate } from '../lib/pin'
import { useAsync } from '../lib/useAsync'
import { fullDate, timeAgo } from '../lib/format'
import { DiffSummary, DiffView } from '../components/DiffView'
import { Markdown } from '../components/Markdown'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge, VerifyBadge } from '../components/ui'
import { StageBadge } from '../components/Pipeline'

type Compare = { files: DiffFile[]; stats: DiffStats; commits: Commit[] }
type Previous = { id: number; commit_sha: string } | null
type RunPage = { run: Run; events: RunEvent[]; previous?: Previous; prompts?: RunPrompt[] }

export function RunDetailPage() {
  const { runId } = useParams()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { withPin } = usePinGate()
  const navigate = useNavigate()

  const data = useAsync(() => api.get<RunPage>(`/api/runs/${runId}`), [runId])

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

  // The same act as pressing the stage button again: a new run on the same
  // card, stage and branch, so a stopped run is continued the same way.
  async function again() {
    setBusy(true); setError(null)
    try {
      const made = await api.post<{ run: Run }>(`/api/runs/${runId}/again`)
      navigate(`/runs/${made.run.id}`)
    }
    catch (e: any) { setError(e.message) }
    finally { setBusy(false) }
  }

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
        const next = await api.get<RunPage>(`/api/runs/${runId}?after=${lastId}`)
        // Filtered on id as well as asked for by id: a backend from before
        // the cursor answers with the whole log, and must not double it.
        data.setData((prev) => {
          const seen = prev ? prev.events[prev.events.length - 1]?.id ?? 0 : 0
          const fresh = next.events.filter((e) => e.id > seen)
          return prev
            ? { ...prev, run: next.run, events: [...prev.events, ...fresh], prompts: next.prompts }
            : next
        })
      } catch { /* the next tick tries again */ }
    }, 3000)
    return () => clearInterval(id)
  }, [live, runId, lastId])

  if (data.loading && !data.data) return <Loading />
  if (data.error || !data.data || !run) return <Alert>{data.error ?? 'Run not found'}</Alert>
  const { events } = data.data
  const previous = data.data.previous ?? null
  const prompts = data.data.prompts ?? []

  async function answer(prompt: RunPrompt, decision: 'allow' | 'deny') {
    setBusy(true); setError(null)
    try {
      await api.post(`/api/runs/${runId}/prompts/${prompt.id}/${decision}`)
      data.reload()
    }
    catch (e: any) { setError(e.message) }
    finally { setBusy(false) }
  }

  // A short one-line task is fully said by the heading; only show it again
  // verbatim when there is more to it than the heading fits.
  // A task from a card opens with a "# Ticket" envelope; the card line under
  // it is the heading a person wants.
  const lines = run.task.split('\n').filter((l) => l.trim())
  const title = lines[0]?.trim() === '# Ticket' ? (lines[1] ?? lines[0]) : lines[0] ?? ''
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
          {run.status === 'queued' && (
            <button className="btn" disabled={busy} onClick={() => act('next')}
              title="Move this run to the front of the queue">
              <Icon name="chevron" size={13} /> Run next
            </button>
          )}
          {!live && run.card_id != null && (
            <button className="btn" disabled={busy} onClick={again}
              title="A new run on the same card, stage and branch, with everything posted since">
              <Icon name="run" size={13} /> {run.status === 'cancelled' ? 'Continue' : 'Run again'}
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

      {prompts.map((p) => (
        <div className="panel flagged" key={p.id}>
          <div className="panel-head"><Icon name="shield" /> <b>The agent wants to use {p.tool_name}</b></div>
          <div className="panel-body">
            <p className="tiny muted" style={{ marginTop: 0 }}>
              This call is outside what the permission mode allows on its own, so the run is
              paused until you answer. Allow is for this one call only; it changes nothing
              about the role. No answer within the wait is a deny.
            </p>
            <pre className="codeblock tiny" style={{ margin: '0 0 10px' }}>{p.input}</pre>
            <div className="row">
              <button className="btn primary" disabled={busy} onClick={() => answer(p, 'allow')}>
                <Icon name="check" size={13} /> Allow this call
              </button>
              <button className="btn danger" disabled={busy} onClick={() => answer(p, 'deny')}>
                <Icon name="x" size={13} /> Deny
              </button>
              <span className="tiny faint">asked {timeAgo(p.created_at)}</span>
            </div>
          </div>
        </div>
      ))}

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

      {run.status === 'failed' && run.fail_reason && (
        <div className="panel flagged">
          <div className="panel-head"><Icon name="x" /> <b>Why it failed</b></div>
          <div className="panel-body">
            <div className="lede">{run.fail_reason}</div>
            <p className="tiny muted" style={{ marginBottom: 0 }}>{run.fail_fix}</p>
          </div>
        </div>
      )}

      {/* What the run produced, when it produced something. Outcome first. */}
      {landed && (
        <div className="review-grid">
          <div className="summary-card">
            <div className="rail-label">Agent summary</div>
            {run.summary
              ? <Markdown source={run.summary} />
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

      {!live && run.card_id != null && <EvidencePanel runId={run.id} slug={slug} />}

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

          {!live && run.transcript_path && slug && (
            <TranscriptPanel runId={run.id} />
          )}

          {landed && diff.data && diff.data.files.length > 0 && (
            <div>
              <div className="section-head" style={{ marginBottom: 10 }}>
                <span className="h2">Diff against {base}</span>
                <DiffSummary stats={diff.data.stats} />
              </div>
              <DiffView files={diff.data.files} />
            </div>
          )}

          {previous && run.commit_sha && slug && (
            <SincePrevious slug={slug} previous={previous} head={run.commit_sha} />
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


/** The run's bundle, read from rows: the checks on the head it left, the
 *  diff against the base, what the card has spent against its budget and its
 *  passes, and what the plan said should prove the change. The check state
 *  is the newest batch on that head, so a later run on the same branch shows
 *  here too; that is what binding a check to a commit means. */
function EvidencePanel({ runId, slug }: { runId: number; slug: string | null }) {
  const data = useAsync(() => api.get<Evidence>(`/api/runs/${runId}/evidence`), [runId])
  const [open, setOpen] = useState<number | null>(null)
  const ev = data.data
  if (data.loading && !ev) return <Loading label="Gathering evidence" />
  if (data.error || !ev) return null
  const check = ev.check
  const tone = check.status === 'passed' ? 'ok'
    : ['failed', 'timeout', 'error'].includes(check.status) ? 'err' : 'warn'
  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="shield" size={14} /> <b>Evidence</b>
        <span className="tiny faint">rows and refs, not the agent's word</span>
        <span className="grow" />
        {ev.pull_number && slug && (
          <Link className="btn sm" to={`/${slug}/pulls/${ev.pull_number}`}>Pull #{ev.pull_number}</Link>
        )}
      </div>
      <div className="panel-body">
        <dl className="kv">
          <dt>Check</dt>
          <dd>
            <span className={`badge ${tone === 'ok' ? 'green' : tone === 'err' ? 'red' : 'plain'}`}>
              {check.status === 'none' ? 'not checked' : check.status}
            </span>
            {ev.head_sha && <span className="faint tiny mono"> on {ev.head_sha.slice(0, 7)}</span>}
            {check.checks.map((c) => (
              <div key={c.id} className="tiny" style={{ marginTop: 4 }}>
                <span className="mono">{c.name}</span> {c.status}
                {c.exit_code != null && c.status !== 'passed' && <span className="faint"> exit {c.exit_code}</span>}
                {c.output && (
                  <button className="btn ghost sm" style={{ marginLeft: 6 }}
                    onClick={() => setOpen(open === c.id ? null : c.id)}>
                    {open === c.id ? 'Hide output' : 'Output'}
                  </button>
                )}
                {open === c.id && <pre className="codeblock tiny" style={{ margin: '4px 0 0' }}>{c.output}</pre>}
              </div>
            ))}
          </dd>
          <dt>Change</dt>
          <dd>
            {ev.diff
              ? <span className="tiny">{ev.diff.stats.files} file{ev.diff.stats.files === 1 ? '' : 's'},{' '}
                  <span className="add">+{ev.diff.stats.additions}</span>{' '}
                  <span className="del">−{ev.diff.stats.deletions}</span>
                  {ev.base_sha && <span className="faint"> against {ev.base_sha.slice(0, 7)}</span>}</span>
              : <span className="faint">no branch to compare</span>}
          </dd>
          {ev.card && (
            <>
              <dt>Card spend</dt>
              <dd className="tiny">
                ${ev.card.spent_usd.toFixed(2)} across {ev.card.runs} run{ev.card.runs === 1 ? '' : 's'}
                {ev.card.budget_usd > 0
                  ? <> of a ${ev.card.budget_usd.toFixed(2)} budget</>
                  : <span className="faint"> (no card budget)</span>}
                {' · '}automatic passes {ev.card.auto_runs} of {ev.card.passes}
              </dd>
            </>
          )}
          {ev.plan_done_when.length > 0 && (
            <>
              <dt>Done when</dt>
              <dd className="tiny">
                {ev.plan_done_when.map((l, i) => <div key={i}>{l}</div>)}
              </dd>
            </>
          )}
          {ev.plan_checks.length > 0 && (
            <>
              <dt>Plan's checks</dt>
              <dd className="tiny">
                {ev.plan_checks.map((l, i) => <div key={i} className="mono">{l}</div>)}
                <span className="faint">evidence the reviewer reads; gatekeep runs only the repository's own check</span>
              </dd>
            </>
          )}
        </dl>
      </div>
    </div>
  )
}

/** Token counts run to six figures; the exact number is never the point. */
/** What this run changed on top of the last run that landed on the same
 *  card: the second pass, not the whole branch again. */
function SincePrevious({ slug, previous, head }: {
  slug: string; previous: { id: number; commit_sha: string }; head: string
}) {
  const [open, setOpen] = useState(false)
  const diff = useAsync(
    () => (open
      ? api.get<Compare>(`/api/repos/${slug}/compare?base=${previous.commit_sha}&head=${head}`)
      : Promise.resolve(null)),
    [open, slug, previous.commit_sha, head])
  return (
    <div>
      <div className="section-head" style={{ marginBottom: 10 }}>
        <span className="h2">Since run <Link to={`/runs/${previous.id}`}>#{previous.id}</Link></span>
        {diff.data && <DiffSummary stats={diff.data.stats} />}
        <span className="grow" />
        <button className="btn ghost sm" onClick={() => setOpen((o) => !o)}>
          {open ? 'Hide' : 'Show what this run added'}
        </button>
      </div>
      {open && diff.loading && <Loading label="Comparing" />}
      {open && diff.error && <Alert>{diff.error}</Alert>}
      {open && diff.data && (diff.data.files.length === 0
        ? <Empty title="Nothing changed since that run" />
        : <DiffView files={diff.data.files} />)}
    </div>
  )
}

/** The raw stream, reduced to tool calls with what they got back. Loaded on
 *  request: it is the biggest thing about a run, and most visits never need it. */
function TranscriptPanel({ runId }: { runId: number }) {
  const [open, setOpen] = useState(false)
  const data = useAsync(
    () => (open ? api.get<Transcript>(`/api/runs/${runId}/transcript?limit=500`)
                : Promise.resolve(null)),
    [open, runId])
  return (
    <div className="panel">
      <div className="panel-head">
        <span className="h2">Transcript</span>
        {data.data && (
          <span className="tiny faint">
            {data.data.tool_calls} tool call{data.data.tool_calls === 1 ? '' : 's'}
            {data.data.truncated && ' · cut at the size cap'}
            {data.data.total > data.data.entries.length && ` · first ${data.data.entries.length} of ${data.data.total}`}
          </span>
        )}
        <span className="grow" />
        <button className="btn ghost sm" onClick={() => setOpen((o) => !o)}>
          {open ? 'Hide' : 'Show'}
        </button>
      </div>
      {open && data.loading && <Loading label="Reading the transcript" />}
      {open && data.error && <div className="panel-body"><Alert>{data.error}</Alert></div>}
      {open && data.data && (
        <div className="itemlist">
          {data.data.entries.map((e, i) => <TranscriptRow key={i} entry={e} />)}
        </div>
      )}
    </div>
  )
}

function TranscriptRow({ entry }: { entry: TranscriptEntry }) {
  const [open, setOpen] = useState(false)
  if (entry.kind === 'system') {
    return (
      <div className="itemrow tiny faint" style={{ padding: '6px 14px' }}>
        session started{entry.model ? ` · ${entry.model}` : ''} · {entry.tools?.length ?? 0} tools
      </div>
    )
  }
  if (entry.kind === 'text') {
    return (
      <div className="itemrow" style={{ padding: '8px 14px' }}>
        <span className="rail-label" style={{ width: 60, flex: 'none' }}>said</span>
        <pre className="tiny" style={{ margin: 0, whiteSpace: 'pre-wrap' }}>{entry.text}</pre>
      </div>
    )
  }
  if (entry.kind === 'result') {
    return (
      <div className="itemrow" style={{ padding: '8px 14px' }}>
        <span className="rail-label" style={{ width: 60, flex: 'none' }}>result</span>
        <pre className="tiny" style={{ margin: 0, whiteSpace: 'pre-wrap' }}>{entry.text}</pre>
      </div>
    )
  }
  const first = (entry.input ?? '').split('\n').find((l) => l.includes(':')) ?? ''
  return (
    <div className="itemrow" style={{ padding: '8px 14px', alignItems: 'flex-start' }}>
      <span className="rail-label" style={{ width: 60, flex: 'none' }}>tool</span>
      <div className="grow" style={{ minWidth: 0 }}>
        <button className="btn ghost sm mono" onClick={() => setOpen((o) => !o)}
          style={{ padding: '0 4px' }}>
          {open ? '▾' : '▸'} {entry.name}
          <span className="faint"> {first.trim().slice(0, 100)}</span>
          {entry.is_error && <span className="badge amber" style={{ marginLeft: 6 }}>error</span>}
        </button>
        {open && (
          <div className="stack" style={{ gap: 6, marginTop: 6 }}>
            <pre className="codeblock tiny" style={{ margin: 0 }}>{entry.input}</pre>
            <pre className="codeblock tiny" style={{ margin: 0 }}>
              {entry.result == null ? '(no result came back)' : entry.result || '(empty)'}
            </pre>
          </div>
        )}
      </div>
    </div>
  )
}

function tokens(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n)
}
