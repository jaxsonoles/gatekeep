import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, CheckState, DiffFile, DiffStats, Commit, GateDecision, MergeMethod, MergeStatus, Pull, Readiness, RiskDecision } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { DiffSummary, DiffView } from '../../components/DiffView'
import { Markdown } from '../../components/Markdown'
import { Alert, Avatar, Dropdown, Icon, Loading, StateBadge } from '../../components/ui'
import { timeAgo } from '../../lib/format'

interface PullPayload {
  pull: Pull
  diff: { files: DiffFile[]; stats: DiffStats; commits: Commit[] } | null
  /** Null once the pull is no longer open. */
  merge: MergeStatus | null
  /** What the tip has been checked with; null once the pull is no longer open. */
  check: CheckState | null
  risk: RiskDecision | null
  readiness: Readiness | null
  /** The gate's newest decision; null when it has never looked. */
  gate: GateDecision | null
}

const GATE_WORDS: Record<GateDecision['decision'], string> = {
  merge: 'The gate would merge this',
  hold: 'The gate is holding this',
  human: 'The gate leaves this to you',
}

const READY_ROWS: { key: keyof Readiness; label: string }[] = [
  { key: 'check_passed', label: 'checks passed on this tip' },
  { key: 'approved', label: 'a review approved this tip' },
  { key: 'no_blocking_findings', label: 'no blocking findings' },
  { key: 'up_to_date', label: 'up to date with the base' },
  { key: 'mergeable', label: 'merges cleanly' },
]

/** Two separate answers, kept apart on purpose: how much this change could
 *  break, and whether the evidence is in and green. */
function ReadinessBox({ risk, ready, gate }: {
  risk: RiskDecision | null; ready: Readiness; gate: GateDecision | null
}) {
  const tone = risk?.level === 'low' ? 'green' : risk?.level === 'high' ? 'red'
    : risk?.level === 'medium' ? 'amber' : 'plain'
  return (
    <div className="panel" style={{ marginBottom: 18 }}>
      <div className="panel-head">
        <Icon name="shield" size={14} /> <b>{ready.ready ? 'Ready' : 'Not ready'}</b>
        <span className="grow" />
        {risk && (
          <span className={`badge ${tone}`} title={`Decided under policy ${risk.policy_version} for ${risk.head_sha.slice(0, 7)}`}>
            risk {risk.level}
          </span>
        )}
      </div>
      <div className="panel-body">
        <div className="row wrap" style={{ gap: '4px 16px' }}>
          {READY_ROWS.map((r) => (
            <span key={r.key} className="tiny" style={{ color: ready[r.key] ? 'var(--success)' : 'var(--attention)' }}>
              <Icon name={ready[r.key] ? 'check' : 'x'} size={11} /> {r.label}
            </span>
          ))}
        </div>
        {risk && risk.reasons.length > 0 && (
          <p className="tiny muted" style={{ margin: '8px 0 0' }}>
            Risk: {risk.reasons.join('; ')}.
          </p>
        )}
        {ready.findings.length > 0 && (
          <div className="stack tiny" style={{ gap: 2, marginTop: 8 }}>
            {ready.findings.map((f) => (
              <div key={f.id}>
                <span className={`badge ${f.severity === 'block' ? 'red' : 'plain'}`}>{f.severity}</span>{' '}
                <span className="badge plain">{f.lens}</span>{' '}
                <span className="mono">{f.path}{f.line != null ? `:${f.line}` : ''}</span> {f.text}
              </div>
            ))}
          </div>
        )}
        {gate && (
          <div className="tiny" style={{ marginTop: 10, paddingTop: 8, borderTop: '1px solid var(--border)' }}>
            <b>{GATE_WORDS[gate.decision]}</b>
            <span className="faint"> · decision #{gate.id} · {gate.mode === 'dry_run' ? 'dry run' : 'live'}
              {' '}· on {gate.head_sha.slice(0, 7)}</span>
            {gate.reasons.length > 0 && <div className="muted">{gate.reasons.join('; ')}.</div>}
            {gate.decision === 'merge' && gate.merge_sha && (
              <div className="muted">Merged by the gate as <span className="mono">{gate.merge_sha.slice(0, 7)}</span>.</div>
            )}
          </div>
        )}
        <p className="tiny faint" style={{ margin: '8px 0 0' }}>
          Readiness is read off the rows and the refs each time; risk is decided once per commit
          from the paths it touches, under the policy on the base branch. The merge button is yours
          either way, and merging or closing over the gate's answer is recorded as such.
        </p>
      </div>
    </div>
  )
}

const CHECK_WORDS: Record<CheckState['status'], { tone: string; text: string }> = {
  passed: { tone: 'ok', text: 'The checks passed on this commit' },
  failed: { tone: 'err', text: 'A check failed on this commit' },
  timeout: { tone: 'err', text: 'A check timed out on this commit' },
  error: { tone: 'err', text: 'A check could not run on this commit' },
  running: { tone: 'warn', text: 'A check is running on this commit' },
  queued: { tone: 'warn', text: 'A check is queued for this commit' },
  stale: { tone: 'warn', text: 'The last check is stale' },
  none: { tone: 'warn', text: 'This commit has not been checked' },
}

/** The checks on the pull's current tip, read off the rows. Says stale when
 *  the branch or the base moved after the last check, never "passed once". */
function ChecksBox({ check, base }: { check: CheckState; base: string }) {
  const [open, setOpen] = useState<number | null>(null)
  const word = CHECK_WORDS[check.status]
  return (
    <div className="panel" style={{ marginBottom: 18 }}>
      <div className={`mergebox-status ${word.tone}`}>
        <span className="mergebox-icon">
          <Icon name={word.tone === 'ok' ? 'check' : word.tone === 'err' ? 'x' : 'alert'} size={14} />
        </span>
        <div className="grow">
          <b>{word.text}</b>
          <div className="tiny muted">
            {check.status === 'stale' && (check.stale_base
              ? <>The base branch moved after the last check. </>
              : <>The branch moved after the last check. </>)}
            {check.status === 'none' && <>Nothing has run against this tip yet. </>}
            {check.head_sha && <>Tip <span className="mono">{check.head_sha.slice(0, 7)}</span>. </>}
            {check.run_id && <>From <Link to={`/runs/${check.run_id}`}>run #{check.run_id}</Link>
              {' '}(<Link to={`/runs/${check.run_id}`}>evidence</Link>). </>}
          </div>
        </div>
      </div>
      {check.checks.length > 0 && (
        <div className="itemlist">
          {check.checks.map((c) => (
            <div key={c.id} className="itemrow" style={{ padding: '8px 14px', alignItems: 'flex-start' }}>
              <span className={`badge ${c.status === 'passed' ? 'green' : c.status === 'failed' ? 'red' : 'amber'}`}>
                {c.status}
              </span>
              <div className="grow" style={{ minWidth: 0 }}>
                <span className="mono tiny">{c.name}</span>
                {c.exit_code != null && c.status !== 'passed' && (
                  <span className="faint tiny mono"> exit {c.exit_code}</span>
                )}
                {c.output && (
                  <button className="btn ghost sm" style={{ marginLeft: 8 }}
                    onClick={() => setOpen(open === c.id ? null : c.id)}>
                    {open === c.id ? 'Hide output' : 'Output'}
                  </button>
                )}
                {open === c.id && (
                  <pre className="codeblock tiny" style={{ margin: '6px 0 0' }}>{c.output}</pre>
                )}
              </div>
              <span className="tiny faint">{c.finished_at ? timeAgo(c.finished_at) : ''}</span>
            </div>
          ))}
        </div>
      )}
      {check.endpoints !== 'none' && (
        <div className="itemlist">
          <div className="itemrow" style={{ padding: '8px 14px' }}>
            <span className={`badge ${check.endpoints === 'passed' ? 'green' : 'red'}`}>
              {check.endpoints}
            </span>
            <span className="mono tiny grow">endpoints</span>
            <span className="tiny faint">the branch's app, booted and probed</span>
          </div>
        </div>
      )}
      <div className="panel-body tiny faint" style={{ paddingTop: 8 }}>
        A check is bound to the commit it ran on. A new commit on the branch, or on{' '}
        <span className="mono">{base}</span>, needs a new one.
      </div>
    </div>
  )
}

const METHODS: { id: MergeMethod; label: string; hint: string }[] = [
  { id: 'merge', label: 'Create a merge commit',
    hint: 'All commits from this branch are added to the base branch with a merge commit.' },
  { id: 'squash', label: 'Squash and merge',
    hint: 'The commits from this branch are combined into one commit on the base branch.' },
  { id: 'rebase', label: 'Rebase and merge',
    hint: 'The commits from this branch are replayed onto the base branch, one by one.' },
]

const METHOD_KEY = 'gatekeep.mergeMethod'

function rememberedMethod(): MergeMethod {
  try {
    const v = localStorage.getItem(METHOD_KEY)
    if (v === 'merge' || v === 'squash' || v === 'rebase') return v
  } catch { /* storage may be unavailable */ }
  return 'merge'
}

export function PullDetailPage() {
  const { repo, reload: reloadRepo } = useRepo()
  const { number } = useParams()
  const [tab, setTab] = useState<'files' | 'commits'>('files')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const base = `/${repo.owner}/${repo.name}`

  const path = `/api/repos/${repo.owner}/${repo.name}/pulls/${number}`
  const data = useAsync(() => api.get<PullPayload>(path), [repo.id, number])

  async function act(fn: () => Promise<unknown>) {
    setBusy(true); setError(null)
    try { await fn(); data.reload(); reloadRepo() }
    catch (e: any) { setError(e.message) }
    finally { setBusy(false) }
  }

  if (data.loading) return <Loading />
  if (data.error || !data.data) return <Alert>{data.error ?? 'Pull request not found'}</Alert>
  const { pull, diff, merge, check, risk, readiness, gate } = data.data

  return (
    <>
      <h1 className="h1 display">
        {pull.title} <span className="faint">#{pull.number}</span>
      </h1>
      <div className="row wrap" style={{ marginBottom: 18 }}>
        <StateBadge state={pull.state} kind="pull" />
        <span className="tiny faint">
          {pull.author.name}{pull.author.kind === 'agent' && ' (agent)'} wants to merge{' '}
          <span className="mono">{pull.head_branch}</span> into{' '}
          <span className="mono">{pull.base_branch}</span> · {timeAgo(pull.created_at)}
        </span>
      </div>

      {error && <Alert>{error}</Alert>}

      {pull.body && (
        <div className="panel" style={{ marginBottom: 18 }}>
          <div className="panel-head">
            <Avatar name={pull.author.name} size="sm" agent={pull.author.kind === 'agent'} />
            <b>{pull.author.name}</b>
          </div>
          <div className="panel-body"><Markdown source={pull.body} /></div>
        </div>
      )}

      {pull.state === 'open' && readiness && <ReadinessBox risk={risk} ready={readiness} gate={gate} />}
      {pull.state === 'open' && check && <ChecksBox check={check} base={pull.base_branch} />}

      {pull.state === 'open' && merge && (
        <MergeBox pull={pull} merge={merge} busy={busy}
          onMerge={(body) => act(() => api.post(`${path}/merge`, body))}
          onClose={() => act(() => api.patch(path, { state: 'closed' }))} />
      )}

      {pull.state === 'merged' && (
        <Alert kind="ok">
          Merged {timeAgo(pull.merged_at)} into <span className="mono">{pull.base_branch}</span>
          {pull.merge_sha && (
            <> as <Link className="mono" to={`${base}/commit/${pull.merge_sha}`}>
              {pull.merge_sha.slice(0, 7)}</Link></>
          )}
          {pull.merge_method === 'squash' && ' (squashed)'}
          {pull.merge_method === 'rebase' && ' (rebased)'}.
        </Alert>
      )}

      {diff ? (
        <>
          <div className="panel" style={{ marginBottom: 18 }}>
            <div className="filterbar">
              <button className={tab === 'files' ? 'on' : ''} onClick={() => setTab('files')}>
                {diff.stats.files} files changed
              </button>
              <button className={tab === 'commits' ? 'on' : ''} onClick={() => setTab('commits')}>
                {diff.commits.length} commits
              </button>
              <span className="grow" />
              <DiffSummary stats={diff.stats} />
            </div>
            {tab === 'commits' && (
              <div className="itemlist">
                {diff.commits.map((c) => (
                  <div className="itemrow" key={c.sha}>
                    <Avatar name={c.author.name} size="sm" />
                    <div className="grow">
                      <Link className="title truncate" to={`${base}/commit/${c.sha}`}
                        style={{ display: 'block', fontSize: 14 }}>{c.subject}</Link>
                      <div className="meta">{c.author.name} · {timeAgo(c.committed_at)}</div>
                    </div>
                    <span className="badge plain mono">{c.short_sha}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
          {tab === 'files' && <DiffView files={diff.files} />}
        </>
      ) : (
        <Alert kind="warn">
          Could not diff these branches — one of them may have been deleted.
        </Alert>
      )}
    </>
  )
}

/** The box under the description that GitHub has: what merging would meet,
 *  which way to land it, and a confirm step with the commit text in it. */
function MergeBox({ pull, merge, busy, onMerge, onClose }: {
  pull: Pull
  merge: MergeStatus
  busy: boolean
  onMerge: (body: { method: MergeMethod; commit_title: string; commit_message: string }) => void
  onClose: () => void
}) {
  const [method, setMethod] = useState<MergeMethod>(rememberedMethod)
  const [confirming, setConfirming] = useState(false)
  const [title, setTitle] = useState('')
  const [message, setMessage] = useState('')

  // The commit text follows the method until the person starts editing it.
  useEffect(() => {
    setTitle(merge.defaults[method].title)
    setMessage(merge.defaults[method].message)
  }, [method, merge])

  function choose(m: MergeMethod) {
    setMethod(m)
    try { localStorage.setItem(METHOD_KEY, m) } catch { /* fine */ }
  }

  const chosen = METHODS.find((m) => m.id === method)!
  const canMerge = merge.mergeable && merge.ahead > 0
  const status = merge.ahead === 0
    ? { tone: 'warn', icon: 'alert', head: 'There is nothing to merge',
        text: <>This branch has no commits that <span className="mono">{pull.base_branch}</span> does not already have.</> }
    : merge.conflicts.length > 0
    ? { tone: 'err', icon: 'x', head: 'This branch has conflicts that must be resolved',
        text: <>Bring <span className="mono">{pull.head_branch}</span> up to date with{' '}
          <span className="mono">{pull.base_branch}</span>, resolve the conflicts and push.
          The conflicting {merge.conflicts.length === 1 ? 'file is' : 'files are'}{' '}
          {merge.conflicts.map((f, i) => (
            <span key={f}>{i > 0 && ', '}<span className="mono">{f}</span></span>
          ))}.</> }
    : !merge.mergeable
    ? { tone: 'err', icon: 'x', head: 'This branch cannot be merged',
        text: <>The two branches share no history.</> }
    : { tone: 'ok', icon: 'check', head: 'This branch has no conflicts with the base branch',
        text: merge.behind > 0
          ? <>It is {merge.behind} {merge.behind === 1 ? 'commit' : 'commits'} behind{' '}
              <span className="mono">{pull.base_branch}</span>. Merging can be performed automatically.</>
          : <>Merging can be performed automatically.</> }

  return (
    <div className="panel mergebox" style={{ marginBottom: 18 }}>
      <div className={`mergebox-status ${status.tone}`}>
        <span className="mergebox-icon"><Icon name={status.icon} size={14} /></span>
        <div className="grow">
          <b>{status.head}</b>
          <div className="tiny muted">{status.text}</div>
        </div>
      </div>

      {!confirming ? (
        <div className="panel-body row wrap mergebox-actions">
          <div className="btn-split">
            <button className="btn primary" disabled={busy || !canMerge}
              onClick={() => setConfirming(true)}>
              <Icon name="merge" size={13} /> {chosen.label}
            </button>
            <Dropdown align="left" width={360} trigger={(toggle) => (
              <button className="btn primary caret" disabled={busy || !canMerge}
                aria-label="Choose how to merge" onClick={toggle}>
                <Icon name="caret" size={12} />
              </button>
            )}>
              {(close) => METHODS.map((m) => (
                <button key={m.id} className={`menu-item mergebox-method${m.id === method ? ' on' : ''}`}
                  onClick={() => { choose(m.id); close() }}>
                  <span className="check">{m.id === method && <Icon name="check" size={13} />}</span>
                  <span>
                    <span style={{ display: 'block' }}>{m.label}</span>
                    <span className="tiny muted" style={{ display: 'block', fontWeight: 400 }}>{m.hint}</span>
                  </span>
                </button>
              ))}
            </Dropdown>
          </div>
          <span className="grow tiny muted">{chosen.hint}</span>
          <button className="btn" disabled={busy} onClick={onClose}>Close pull request</button>
        </div>
      ) : (
        <div className="panel-body mergebox-confirm">
          {method !== 'rebase' ? (
            <>
              <input className="input" value={title} maxLength={250}
                onChange={(e) => setTitle(e.target.value)} placeholder="Commit title" />
              <textarea className="textarea" rows={4} value={message}
                onChange={(e) => setMessage(e.target.value)}
                placeholder="Add an optional extended description…" />
            </>
          ) : (
            <p className="tiny muted" style={{ margin: 0 }}>
              The {merge.ahead} {merge.ahead === 1 ? 'commit' : 'commits'} on{' '}
              <span className="mono">{pull.head_branch}</span> will be rebased onto{' '}
              <span className="mono">{pull.base_branch}</span>, keeping their messages and authors.
            </p>
          )}
          <div className="row wrap">
            <button className="btn primary" disabled={busy || (method !== 'rebase' && !title.trim())}
              onClick={() => onMerge({ method, commit_title: title, commit_message: message })}>
              <Icon name="check" size={13} />
              {method === 'merge' ? 'Confirm merge' : method === 'squash' ? 'Confirm squash and merge' : 'Confirm rebase and merge'}
            </button>
            <button className="btn" disabled={busy} onClick={() => setConfirming(false)}>Cancel</button>
          </div>
        </div>
      )}
    </div>
  )
}
