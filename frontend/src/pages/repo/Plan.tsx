import { useState } from 'react'
import { Link } from 'react-router-dom'
import {
  api, Conversation, ConversationMessage, PlanApplied,
} from '../../lib/api'
import { ConversationView } from '../../components/Conversation'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Icon, Spinner } from '../../components/ui'

const SUGGESTIONS = [
  "I want to build a small tool for myself, but I'm not sure of the shape yet.",
  "Here's the idea — tell me what's wrong with it before we start.",
  'I know roughly what I want. Ask me what you need to set this up.',
]

export function PlanPage() {
  return (
    <ConversationView
      kind="plan"
      heading="Plan"
      emptyTitle="Talk this project through"
      emptyHint="Describe what you want to build. It will ask what it needs to know, tell you honestly what it thinks, and then propose a README, a decisions doc and the first cards for your board. Nothing is written until you approve it."
      sideBlurb="No planning conversation yet. Describe what you want to build and it will ask from there."
      suggestions={SUGGESTIONS}
      placeholder="What do you want to build?"
      extra={(message, convo, reload) => (
        <Proposal message={message} convo={convo} reload={reload} />
      )}
    />
  )
}

function Proposal({ message, convo, reload }: {
  message: ConversationMessage
  convo: Conversation
  reload: () => void
}) {
  const { repo } = useRepo()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<PlanApplied | null>(null)
  const [open, setOpen] = useState<string | null>(null)

  const proposal = message.proposal
  if (!proposal) return null

  const base = `/${repo.owner}/${repo.name}`
  const state = message.proposal_state
  const paths = Object.keys(proposal.files).sort()

  async function approve() {
    setBusy(true)
    setError(null)
    try {
      setDone(await api.post<PlanApplied>(
        `/api/repos/${repo.owner}/${repo.name}/conversations`
        + `/${convo.number}/messages/${message.seq}/apply`))
      reload()
    } catch (err: any) {
      setError(err.message ?? 'Could not apply that')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={`proposal-card${state === 'superseded' ? ' stale' : ''}`}>
      <div className="proposal-head">
        <Icon name="check-circle" size={14} />
        <b>Proposed setup</b>
        {proposal.summary && <span className="muted">— {proposal.summary}</span>}
        {state === 'applied' && <span className="badge green">applied</span>}
        {state === 'superseded' && <span className="badge plain">replaced</span>}
      </div>

      {paths.length > 0 && (
        <div className="proposal-group">
          <div className="proposal-label">
            {paths.length} file{paths.length === 1 ? '' : 's'}
          </div>
          {paths.map((path) => (
            <div key={path} className="proposal-file">
              <button type="button"
                className={`proposal-file-head${open === path ? ' open' : ''}`}
                onClick={() => setOpen(open === path ? null : path)}>
                <Icon name="chevron" size={12} />
                <code>{path}</code>
              </button>
              {open === path && (
                <pre className="proposal-preview">{proposal.files[path]}</pre>
              )}
            </div>
          ))}
        </div>
      )}

      {proposal.cards.length > 0 && (
        <div className="proposal-group">
          <div className="proposal-label">
            {proposal.cards.length} card{proposal.cards.length === 1 ? '' : 's'} for the backlog
          </div>
          {proposal.cards.map((card, i) => (
            <div key={i} className="proposal-item">
              <b>{card.title}</b>
              {card.body && <span className="muted">{card.body}</span>}
            </div>
          ))}
        </div>
      )}

      {proposal.errors.length > 0 && (
        <Alert>
          This proposal cannot be applied:
          <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
            {proposal.errors.map((e) => <li key={e}>{e}</li>)}
          </ul>
          Ask for a version that only writes documentation.
        </Alert>
      )}

      {error && <Alert>{error}</Alert>}

      {done && (
        <div className="proposal-done">
          Committed to <code>{done.branch}</code>
          {done.pull_number != null && (
            <> as <Link to={`${base}/pulls/${done.pull_number}`}>
              pull #{done.pull_number}</Link></>
          )}
          {done.cards.length > 0 && (
            <> · <Link to={`${base}/board`}>
              {done.cards.length} card{done.cards.length === 1 ? '' : 's'} on the board
            </Link></>
          )}
        </div>
      )}

      {state === 'open' && proposal.errors.length === 0 && !done && (
        <div className="row">
          <span className="hint grow">
            gatekeep makes the commit, not the agent. Ask for changes instead if
            this isn't right.
          </span>
          <button type="button" className="btn primary" disabled={busy}
            onClick={approve}>
            {busy ? <Spinner /> : 'Approve and set up'}
          </button>
        </div>
      )}
    </div>
  )
}
