import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, Agent, Board, SIZED, Size, Stage, STAGES } from '../lib/api'
import { Icon, RunBadge, Spinner, VerifyBadge } from './ui'

export const LIVE = ['queued', 'running', 'awaiting_approval']

/** The shape both pages read a card's pipeline state from: the board's card
 *  row and the Issues page's `issue.card` carry these same fields. */
export interface PipelineCard {
  number: number; stage: Stage; size?: Size; plan_gap?: string; branch: string
  run_id: number | null; run_status: string | null
  verify_status: string | null
  pull_number: number | null; pull_state: string | null
  agent_name?: string | null
}

const STAGE_LABEL: Record<string, string> = {
  spec: 'spec', implement: 'implement', review: 'review', endpoints: 'endpoints',
}

export function StageBadge({ stage }: { stage: Stage }) {
  if (!stage) return null
  return <span className={`badge tiny stage-${stage}`}>{STAGE_LABEL[stage]}</span>
}

/** The plan's estimate of the build, and so which builder took it. */
export function SizeBadge({ size }: { size?: Size }) {
  if (!size) return null
  return (
    <span className="badge tiny plain"
      title={`The plan sized this build ${size}. Small and large go to the builders named for them under Pipeline; medium to the implement agent.`}>
      {size}
    </span>
  )
}

/** A review that landed without opening a pull said "changes": approve is the
 *  only other way out of a review run, and approve opens one. An endpoints
 *  run that landed without a pull failed the same way. */
export function changesRequested(card: PipelineCard): boolean {
  return (card.stage === 'review' || card.stage === 'endpoints')
    && card.run_status === 'succeeded' && !card.pull_number
}

/** One line saying where a card is, for a reader who never opens the board. */
export function pipelineSummary(card: PipelineCard | null | undefined,
                                columnRole?: string): string {
  if (!card) return 'not on the board'
  if (card.pull_number) {
    if (card.pull_state === 'merged') return `merged as pull #${card.pull_number}`
    if (card.pull_state === 'closed') return `pull #${card.pull_number} closed`
    return `pull #${card.pull_number} waiting for you`
  }
  const status = card.run_status ?? ''
  if (LIVE.includes(status)) {
    const verb = status === 'running' ? 'running' : status.replace(/_/g, ' ')
    return `${card.stage || 'run'} · ${verb}`
  }
  if (status === 'failed') return `${card.stage || 'run'} failed`
  if (status === 'succeeded' && card.stage === 'spec') return 'spec written'
  if (changesRequested(card)) return card.stage === 'endpoints' ? 'endpoint check failed' : 'changes requested'
  if (columnRole === 'done') return 'done'
  return 'in backlog'
}

/** Inline badges for a card: stage, run status, check, and the pull or branch. */
export function PipelineBadges({ card, repo }: { card: PipelineCard; repo: string }) {
  const landed = ['succeeded', 'failed'].includes(card.run_status ?? '')
  // A spec never commits, so its branch was stamped at dispatch and never
  // created — linking to it would 404.
  const hasBranch = landed && card.branch && card.stage !== 'spec'
  return (
    <>
      <StageBadge stage={card.stage} />
      <SizeBadge size={card.size} />
      {changesRequested(card)
        ? (card.stage === 'endpoints'
          ? <span className="badge amber" title="The endpoint checker found a route that does not work. Its report is on the issue.">endpoints failed</span>
          : <span className="badge amber" title="The reviewer asked for changes. Its findings are on the issue.">changes requested</span>)
        : card.run_status && <RunBadge status={card.run_status} />}
      <VerifyBadge status={card.verify_status} />
      {card.pull_number ? (
        <Link className="card-branch mono tiny" to={`/${repo}/pulls/${card.pull_number}`}
          onClick={(e) => e.stopPropagation()}>
          <Icon name="pull" size={11} /> #{card.pull_number}
          {card.pull_state && card.pull_state !== 'open' && ` · ${card.pull_state}`}
        </Link>
      ) : hasBranch && (
        <Link className="card-branch mono tiny"
          to={`/${repo}/commits?ref=${encodeURIComponent(card.branch)}`}
          onClick={(e) => e.stopPropagation()}>
          <Icon name="branch" size={11} /> {card.branch}
        </Link>
      )}
    </>
  )
}

const STAGE_HINT: Record<string, string> = {
  spec: 'Reads the code and posts a plan on the issue, then the implement agent builds it. A plan with open questions or no Done-when list waits for you.',
  implement: 'Builds the change and its tests on a branch, then hands it to the reviewer, or opens the pull request if there is none.',
  review: 'Reviews the branch again and posts the verdict on the issue.',
  endpoints: 'Boots the branch and calls its routes. gatekeep runs this itself after a review approves.',
}

/** The buttons that send a card to a stage. Shown wherever a person meets a
 *  card — the issue page first, the board second. */
export function StageButtons({ repo, board, agents, card, onDone, onError }: {
  repo: string; board: Board; agents: Agent[]; card: PipelineCard
  onDone: () => void; onError: (message: string) => void
}) {
  const [picking, setPicking] = useState<Stage>('')
  const [agentId, setAgentId] = useState(0)
  const [busy, setBusy] = useState<Stage>('')
  const inFlight = !!card.run_status && LIVE.includes(card.run_status)
  const configured = (stage: Stage) =>
    (board as unknown as Record<string, number | null>)[`${stage}_agent_id`] ?? null

  async function send(stage: Stage, agent: number | null) {
    setBusy(stage)
    try {
      await api.post(`/api/repos/${repo}/board/cards/${card.number}/dispatch`,
        { stage, agent_id: agent })
      setPicking(''); onDone()
    } catch (e: any) { onError(e.message ?? 'Could not start the run') }
    finally { setBusy('') }
  }

  function press(stage: Stage) {
    const agent = configured(stage)
    if (agent) send(stage, agent)
    else { setPicking(stage); setAgentId(0) }
  }

  const offered: Stage[] = card.branch && card.stage !== 'spec' && card.run_status === 'succeeded'
    ? ['implement', 'review'] : ['spec', 'implement']
  // A plan the automatic hop refused. Build still works: pressing it is the
  // person deciding, so the button warns and does not stop.
  const gap = card.stage === 'spec' && card.run_status === 'succeeded' ? card.plan_gap ?? '' : ''
  const warning = gap === 'done-when'
    ? 'The plan has no Done-when list, so the reviewer has nothing to check against. Build uses it anyway.'
    : gap === 'questions'
      ? 'The plan has open questions. Build uses it anyway, unanswered.' : ''

  return (
    <div className="stage-buttons">
      <div className="row wrap" style={{ gap: 6 }}>
        {offered.map((stage) => (
          <button key={stage} className={`btn sm${stage === 'implement' ? ' primary' : ''}`}
            disabled={inFlight || !!busy}
            title={stage === 'implement' && warning ? warning : STAGE_HINT[stage]}
            onClick={() => press(stage)}>
            {busy === stage ? <Spinner /> : <Icon name="run" size={12} />}
            {' '}{stage === 'spec' ? 'Plan' : stage === 'implement' ? 'Build' : 'Review again'}
          </button>
        ))}
        {inFlight && <span className="tiny muted">a run is in flight</span>}
      </div>
      {warning && !inFlight && <p className="hint tiny" style={{ marginTop: 6 }}>{warning}</p>}
      {picking && (
        <div className="row wrap stage-pick">
          <span className="tiny muted">
            No {picking} agent is set under Pipeline. Run it once with:
          </span>
          <select className="input sm" value={agentId}
            onChange={(e) => setAgentId(Number(e.target.value))}>
            <option value={0}>pick an agent</option>
            {agents.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}{a.role_name ? ` (${a.role_name})` : ''}
              </option>
            ))}
          </select>
          <button className="btn sm primary" disabled={!agentId || !!busy}
            onClick={() => send(picking, agentId)}>Go</button>
          <button className="btn sm" onClick={() => setPicking('')}>Cancel</button>
        </div>
      )}
    </div>
  )
}

/** Which agent runs each stage. Human-only to change, so only drawn for the owner. */
export function PipelineSettings({ repo, board, agents, onDone }: {
  repo: string; board: Board; agents: Agent[]; onDone: () => void
}) {
  const [ids, setIds] = useState<Record<string, number>>({
    spec: board.spec_agent_id ?? 0,
    implement: board.implement_agent_id ?? 0,
    review: board.review_agent_id ?? 0,
    implement_small: board.implement_small_agent_id ?? 0,
    implement_large: board.implement_large_agent_id ?? 0,
    endpoints: board.endpoints_agent_id ?? 0,
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save() {
    setBusy(true); setError(null)
    try {
      await api.put(`/api/repos/${repo}/board/pipeline`, {
        spec_agent_id: ids.spec || null,
        implement_agent_id: ids.implement || null,
        review_agent_id: ids.review || null,
        implement_small_agent_id: ids.implement_small || null,
        implement_large_agent_id: ids.implement_large || null,
        endpoints_agent_id: ids.endpoints || null,
      })
      onDone()
    } catch (e: any) { setError(e.message ?? 'Could not save') }
    finally { setBusy(false) }
  }

  const fit = (stage: string) => agents.filter((a) =>
    !a.role_slug || a.role_slug === stage || a.role_slug.startsWith(stage))
  const options = (stage: string) =>
    [...fit(stage), ...agents.filter((a) => !fit(stage).includes(a))].map((a) => (
      <option key={a.id} value={a.id}>
        {a.name}{a.role_name ? ` (${a.role_name})` : ''}
      </option>
    ))

  return (
    <div className="pipeline-settings">
      {error && <div className="alert error tiny">{error}</div>}
      <div className="pipeline-flow tiny muted">
        issue → <b>spec</b> (Plan, optional, builds on its own) → <b>implement</b> (Build) → <b>review</b> → <b>endpoints</b> (apps only) → pull request → you
      </div>
      <div className="row wrap" style={{ gap: 10, alignItems: 'flex-end' }}>
        {STAGES.map((stage) => (
          <label key={stage} className="tiny">
            {stage}
            <select className="input sm" value={ids[stage]}
              onChange={(e) => setIds({ ...ids, [stage]: Number(e.target.value) })}>
              <option value={0}>
                {stage === 'review' ? 'none — open the pull straight away'
                  : stage === 'endpoints' ? 'none — skip the endpoint check'
                  : 'none — ask each time'}
              </option>
              {options(stage)}
            </select>
          </label>
        ))}
        <button className="btn sm primary" disabled={busy} onClick={save}>
          {busy ? <Spinner /> : 'Save'}
        </button>
      </div>
      <div className="row wrap" style={{ gap: 10, alignItems: 'flex-end', marginTop: 8 }}>
        {SIZED.map((size) => (
          <label key={size} className="tiny">
            {size} builds
            <select className="input sm" value={ids[`implement_${size}`]}
              onChange={(e) => setIds({ ...ids, [`implement_${size}`]: Number(e.target.value) })}>
              <option value={0}>same as implement</option>
              {options(`implement-${size}`)}
            </select>
          </label>
        ))}
      </div>
      <p className="hint tiny">
        Naming a review agent is what lets gatekeep hand every finished implement
        run on without asking. It reviews, posts the verdict on the issue, and
        only an explicit approve opens the pull request.
      </p>
      <p className="hint tiny">
        Naming an endpoints agent adds one more hop on a repository with a start
        command: after the review approves, gatekeep starts the branch's app on
        this machine with no secrets, the agent calls every route it can find,
        and the pull request opens only on an explicit pass. A repository with
        no start command skips it.
      </p>
      <p className="hint tiny">
        A plan ends with a size: small, medium or large. A card whose plan said
        small or large is built by the agent named here for it, and by the
        implement agent when that slot is empty or the plan said medium. Only
        the plan sets it.
      </p>
    </div>
  )
}
