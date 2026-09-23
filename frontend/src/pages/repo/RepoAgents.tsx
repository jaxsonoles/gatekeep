import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Agent, AuditEvent, Run } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { timeAgo } from '../../lib/format'
import { Alert, Avatar, Empty, Icon, Loading, RunBadge } from '../../components/ui'

export function RepoAgentsPage() {
  const { repo, reload } = useRepo()
  const runs = useAsync(() => api.get<{ runs: Run[] }>(`/api/runs?repo_id=${repo.id}`), [repo.id])
  const agents = useAsync(() => api.get<{ agents: Agent[] }>('/api/agents'), [])
  const activity = useAsync(
    () => api.get<{ events: AuditEvent[] }>(`/api/repos/${repo.owner}/${repo.name}/activity?limit=40`),
    [repo.id])

  const [verifyCmd, setVerifyCmd] = useState(repo.verify_cmd ?? '')
  const [savingVerify, setSavingVerify] = useState(false)
  const [verifyError, setVerifyError] = useState('')
  const verifyDirty = verifyCmd !== (repo.verify_cmd ?? '')

  const [setupCmd, setSetupCmd] = useState(repo.setup_cmd ?? '')
  const [budget, setBudget] = useState(String(repo.budget_usd_month ?? 0))
  const [savingSetup, setSavingSetup] = useState(false)
  const [savingBudget, setSavingBudget] = useState(false)
  const [setupError, setSetupError] = useState('')
  const [budgetError, setBudgetError] = useState('')
  const setupDirty = setupCmd !== (repo.setup_cmd ?? '')
  const budgetDirty = Number(budget) !== (repo.budget_usd_month ?? 0)

  // Host execution before the agent starts: the same rule as the verify
  // command, so the same endpoint shape and the same human-only gate.
  async function saveSetupCmd() {
    setSavingSetup(true); setSetupError('')
    try {
      await api.put(`/api/repos/${repo.owner}/${repo.name}/setup-cmd`, { setup_cmd: setupCmd })
      reload()
    } catch (e) { setSetupError(e instanceof Error ? e.message : String(e)) }
    finally { setSavingSetup(false) }
  }

  async function saveBudget() {
    setSavingBudget(true); setBudgetError('')
    try {
      await api.put(`/api/repos/${repo.owner}/${repo.name}/budget`,
        { budget_usd_month: Number(budget) || 0 })
      reload()
    } catch (e) { setBudgetError(e instanceof Error ? e.message : String(e)) }
    finally { setSavingBudget(false) }
  }

  const [notes, setNotes] = useState(repo.agent_notes ?? '')
  const [savingNotes, setSavingNotes] = useState(false)
  const [notesError, setNotesError] = useState('')
  const notesDirty = notes !== (repo.agent_notes ?? '')

  // Data every future run reads, so it is the owner's to write, like the rest
  // of this panel; it reaches the agent fenced, like the ticket.
  async function saveNotes() {
    setSavingNotes(true)
    setNotesError('')
    try {
      await api.put(`/api/repos/${repo.owner}/${repo.name}/agent-notes`, { agent_notes: notes })
      reload()
    } catch (e) {
      setNotesError(e instanceof Error ? e.message : String(e))
    } finally {
      setSavingNotes(false)
    }
  }

  // Its own endpoint, not the repo PATCH: these five flags are what bound an
  // agent token, so a token must not be able to reach them.
  async function toggle(field: 'agent_write' | 'agent_approval' | 'auto_approve' | 'auto_mode' | 'auto_loop' | 'auto_merge', value: boolean) {
    await api.put(`/api/repos/${repo.owner}/${repo.name}/agent-policy`, { [field]: value })
    reload()
  }

  // Likewise: this is arbitrary host execution, so it is human-only and no
  // agent token can reach it.
  async function saveVerifyCmd() {
    setSavingVerify(true)
    setVerifyError('')
    try {
      await api.put(`/api/repos/${repo.owner}/${repo.name}/verify-cmd`,
        { verify_cmd: verifyCmd })
      reload()
    } catch (e) {
      setVerifyError(e instanceof Error ? e.message : String(e))
    } finally {
      setSavingVerify(false)
    }
  }

  return (
    <div className="stack">
      <div className="panel">
        <div className="panel-head"><Icon name="shield" size={13} /> <b>Agent policy for this repository</b></div>
        <div className="panel-body">
          <div className="checkline">
            <input type="checkbox" id="aw" checked={repo.agent_write}
              onChange={(e) => toggle('agent_write', e.target.checked)} />
            <label htmlFor="aw" className="body">
              <b>Agents may push</b>
              <span>
                When off, every agent token is refused at push time and on write APIs,
                no matter what scopes it holds. Your own pushes are unaffected.
              </span>
            </label>
          </div>
          <div className="checkline">
            <input type="checkbox" id="aa" checked={repo.agent_approval}
              onChange={(e) => toggle('agent_approval', e.target.checked)} />
            <label htmlFor="aa" className="body">
              <b>Approval gate</b>
              <span>
                A run an agent opens against this repository starts in{' '}
                <span className="mono">awaiting_approval</span> and cannot advance
                until you approve it from the Runs page.
              </span>
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0 }}>
            <input type="checkbox" id="ax" checked={repo.auto_approve} disabled={repo.auto_mode}
              onChange={(e) => toggle('auto_approve', e.target.checked)} />
            <label htmlFor="ax" className="body">
              <b>Auto-approve safe commands</b>
              <span>
                Lets a run answer its own obviously-safe questions — reading a file,
                <span className="mono"> git status</span>, <span className="mono">pytest</span> — without
                waiting on you. Unsafe commands still stop and ask, exactly as today.
                {repo.auto_mode && ' Subsumed by auto mode below: with that on, this no longer changes anything.'}
              </span>
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0 }}>
            <input type="checkbox" id="am" checked={repo.auto_mode}
              onChange={(e) => toggle('auto_mode', e.target.checked)} />
            <label htmlFor="am" className="body">
              <b>Auto mode</b>
              <span>
                Answers every tool call a run makes without asking, not just the
                safe ones — press Implement, read the pull request. What a run can
                still reach is bounded only by the worktree, the sandbox and the
                role's tool policy, not by a command list. Turn this on only for a
                repository you already trust.
              </span>
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0 }}>
            <input type="checkbox" id="al" checked={repo.auto_loop}
              onChange={(e) => toggle('auto_loop', e.target.checked)} />
            <label htmlFor="al" className="body">
              <b>Loop until it lands</b>
              <span>
                When a run fails or the reviewer asks for changes, gatekeep sends
                the card back to the implementer itself, with the reason on the
                issue, instead of parking it in Backlog for you. Capped at a few
                automatic passes per card; a card that still has not landed after
                that waits for you. Only the pull request needs your eyes.
              </span>
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0 }}>
            <input type="checkbox" id="amg" checked={repo.auto_merge}
              onChange={(e) => toggle('auto_merge', e.target.checked)} />
            <label htmlFor="amg" className="body">
              <b>Auto merge</b>
              <span>
                Lets the merge gate land a pull request here by itself, and only
                one that is low risk with every readiness check true: checks
                passed on the tip, a review approved that tip, no blocking
                finding, up to date, mergeable. Nothing merges until the
                server's gate is live as well; until then the pull request page
                says what would have happened.
              </span>
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0, alignItems: 'flex-start' }}>
            <Icon name="check" size={13} />
            <label className="body" style={{ width: '100%' }}>
              <b>Verify command</b>
              <span>
                Run inside the run's worktree after the agent commits. A card only
                reaches Review if this exits zero — leave it empty and Review means
                nothing more than "the agent stopped here".
              </span>
              <div className="row" style={{ gap: 8, marginTop: 8 }}>
                <input className="input mono grow" value={verifyCmd} spellCheck={false}
                  placeholder="cd backend &amp;&amp; .venv/bin/python -m pytest"
                  onChange={(e) => setVerifyCmd(e.target.value)} />
                <button className="btn" disabled={!verifyDirty || savingVerify}
                  onClick={saveVerifyCmd}>
                  {savingVerify ? 'Saving…' : 'Save'}
                </button>
              </div>
              {verifyError && <Alert>{verifyError}</Alert>}
              <span className="tiny faint" style={{ marginTop: 6 }}>
                Runs as you, on this machine, outside the agent's permission mode.
                Only you can set it — no agent token can, whatever its scopes.
              </span>
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0, alignItems: 'flex-start' }}>
            <Icon name="settings" size={13} />
            <label className="body" style={{ width: '100%' }}>
              <b>Setup command</b>
              <span>
                Run inside the run's worktree before the agent starts: install
                what the verify command needs. If it fails, the agent never
                starts and the card comes back to Backlog with the output.
              </span>
              <div className="row" style={{ gap: 8, marginTop: 8 }}>
                <input className="input mono grow" value={setupCmd} spellCheck={false}
                  placeholder="cd backend &amp;&amp; uv sync"
                  onChange={(e) => setSetupCmd(e.target.value)} />
                <button className="btn" disabled={!setupDirty || savingSetup}
                  onClick={saveSetupCmd}>
                  {savingSetup ? 'Saving…' : 'Save'}
                </button>
              </div>
              {setupError && <Alert>{setupError}</Alert>}
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0, alignItems: 'flex-start' }}>
            <Icon name="run" size={13} />
            <label className="body" style={{ width: '100%' }}>
              <b>Monthly budget</b>
              <span>
                What this repository's runs may cost in a calendar month, as the
                CLI reports it. Once it is spent no card is dispatched here until
                the month turns or you raise it. 0 means no cap.
                {repo.spent_usd_month != null && (
                  <> Spent so far this month: <span className="mono">${repo.spent_usd_month.toFixed(2)}</span>.</>
                )}
              </span>
              <div className="row" style={{ gap: 8, marginTop: 8 }}>
                <span className="mono">$</span>
                <input className="input mono" type="number" min={0} step="1" value={budget}
                  style={{ width: 120 }} onChange={(e) => setBudget(e.target.value)} />
                <span className="tiny faint">per month</span>
                <button className="btn" disabled={!budgetDirty || savingBudget}
                  onClick={saveBudget}>
                  {savingBudget ? 'Saving…' : 'Save'}
                </button>
              </div>
              {budgetError && <Alert>{budgetError}</Alert>}
            </label>
          </div>
          <div className="checkline" style={{ marginBottom: 0, alignItems: 'flex-start' }}>
            <Icon name="issue-open" size={13} />
            <label className="body" style={{ width: '100%' }}>
              <b>Notes for agents</b>
              <span>
                Sent with every run against this repository, after the ticket and
                fenced as data the same way: how to run the tests, what not to
                touch, where the docs live. Not instructions, and not a place for
                secrets.
              </span>
              <textarea className="input mono" rows={4} value={notes} spellCheck={false}
                style={{ width: '100%', marginTop: 8, resize: 'vertical' }}
                placeholder={'Tests: cd backend && .venv/bin/python -m pytest\nNever edit files under vendor/.'}
                onChange={(e) => setNotes(e.target.value)} />
              <div className="row" style={{ gap: 8, marginTop: 8 }}>
                <span className="grow" />
                <button className="btn" disabled={!notesDirty || savingNotes}
                  onClick={saveNotes}>
                  {savingNotes ? 'Saving…' : 'Save'}
                </button>
              </div>
              {notesError && <Alert>{notesError}</Alert>}
            </label>
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head">
          <Icon name="run" size={13} /> <b>Runs on this repository</b>
          <span className="grow" />
          <Link to="/runs" className="tiny">All runs</Link>
        </div>
        {runs.loading && <Loading />}
        {runs.error && <div className="panel-body"><Alert>{runs.error}</Alert></div>}
        {runs.data && (runs.data.runs.length === 0 ? (
          <Empty title="No agent has worked on this repository yet"
            hint="Mint a repo-scoped token from the Agents page to get started."
            action={<Link className="btn" to="/agents">Go to agents</Link>} />
        ) : (
          <div className="itemlist">
            {runs.data.runs.map((run) => (
              <div className="itemrow" key={run.id}>
                <Avatar name={run.agent_name ?? 'agent'} size="sm" agent />
                <div className="grow">
                  <Link className="title" style={{ fontSize: 13.5 }} to={`/runs/${run.id}`}>{run.task}</Link>
                  <div className="meta">
                    {run.agent_name}{run.branch && <> · <span className="mono">{run.branch}</span></>}
                    {' · '}{timeAgo(run.created_at)}
                  </div>
                </div>
                <RunBadge status={run.status} />
              </div>
            ))}
          </div>
        ))}
      </div>

      <div className="panel">
        <div className="panel-head">
          <Icon name="activity" size={13} /> <b>Audit trail</b>
          <span className="faint tiny">every write, human or agent</span>
        </div>
        {activity.data?.events.length ? (
          <div className="panel-body timeline">
            {activity.data.events.map((e) => (
              <div key={e.id} className="ev">
                <span className="ts">{timeAgo(e.ts).replace(' ago', '')}</span>
                <span className="msg">
                  <span className={`actor${e.actor_kind === 'agent' ? ' agent' : ''}`}>
                    {e.actor_name || 'anonymous'}
                  </span>{' '}{e.action}{' '}
                  {e.detail && <span className="faint">{e.detail}</span>}
                </span>
              </div>
            ))}
          </div>
        ) : <Empty title="Nothing recorded yet" />}
      </div>

      {agents.data && agents.data.agents.length > 0 && (
        <div className="panel">
          <div className="panel-head"><Icon name="agent" size={13} /> <b>Your agents</b></div>
          <div className="itemlist">
            {agents.data.agents.map((a) => (
              <Link key={a.id} to={`/agents/${a.id}`} className="itemrow" style={{ color: 'inherit' }}>
                <Avatar name={a.name} size="sm" agent />
                <div className="grow">
                  <div className="title mono" style={{ fontSize: 13.5 }}>{a.name}</div>
                  <div className="meta">{a.description || 'No description'}</div>
                </div>
                <span className="badge plain">{a.tokens} token{a.tokens === 1 ? '' : 's'}</span>
              </Link>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
