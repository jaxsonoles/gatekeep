import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, Agent, BoardData, Issue } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { Markdown } from '../../components/Markdown'
import { LIVE, PipelineBadges, pipelineSummary, StageButtons } from '../../components/Pipeline'
import { Alert, Avatar, Icon, Loading, StateBadge } from '../../components/ui'
import { timeAgo } from '../../lib/format'

interface Comment {
  id: number; body: string; created_at: string
  author: { kind: string; name: string; id: number | null }
}

export function IssueDetailPage() {
  const { repo, mine } = useRepo()
  const { number } = useParams()
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const full = `${repo.owner}/${repo.name}`

  const path = `/api/repos/${full}/issues/${number}`
  const data = useAsync(() => api.get<{ issue: Issue; comments: Comment[] }>(path), [repo.id, number])
  // The board carries which agent each stage runs; only the owner can send.
  const board = useAsync(() => mine ? api.get<BoardData>(`/api/repos/${full}/board`)
                                    : Promise.resolve(null), [repo.id, mine])
  const agents = useAsync(() => mine ? api.get<{ agents: Agent[] }>('/api/agents')
                                     : Promise.resolve(null), [mine])

  // A run in flight changes this page when it lands, so poll while one is.
  const live = !!data.data?.issue.card?.run_status
    && LIVE.includes(data.data.issue.card.run_status!)
  const reload = data.reload
  useEffect(() => {
    if (!live) return
    const t = setInterval(reload, 4000)
    return () => clearInterval(t)
  }, [live, reload])

  async function act(fn: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try { await fn(); data.reload() }
    catch (e: any) { setError(e.message) }
    finally { setBusy(false) }
  }

  if (data.loading && !data.data) return <Loading />
  if (data.error || !data.data) return <Alert>{data.error ?? 'Issue not found'}</Alert>
  const { issue, comments } = data.data
  const card = issue.card

  return (
    <div>
      <h1 className="h1 display">
        {issue.title} <span className="faint">#{issue.number}</span>
      </h1>
      <div className="row wrap" style={{ marginBottom: 20 }}>
        <StateBadge state={issue.state} />
        <span className="tiny faint">
          {issue.author.name}{issue.author.kind === 'agent' && ' (agent)'} opened this {timeAgo(issue.created_at)}
          {' · '}{comments.length} comment{comments.length === 1 ? '' : 's'}
        </span>
      </div>

      {error && <Alert>{error}</Alert>}

      <div className="stack">
        {issue.state === 'open' && (
          <div className="panel pipeline-panel">
            <div className="panel-head">
              <Icon name="board" size={14} />
              <b>{card ? pipelineSummary(card, card.column_role) : 'Not on the board'}</b>
              {card && (
                <span className="row wrap" style={{ gap: 6, marginLeft: 8 }}>
                  <PipelineBadges card={card} repo={full} />
                </span>
              )}
              <span className="grow" />
              {card && (card.card_runs ?? 0) > 0 && (
                <span className="tiny mono muted"
                  title="Every run this card has had, across stages">
                  {card.card_cost_usd == null ? 'cost not reported' : `$${card.card_cost_usd.toFixed(2)}`}
                  {' '}across {card.card_runs} run{card.card_runs === 1 ? '' : 's'}
                </span>
              )}
              {card?.run_id && (
                <Link className="btn sm" to={`/runs/${card.run_id}`}>Run #{card.run_id}</Link>
              )}
              <Link className="btn sm" to={`/${full}/board`}>Board</Link>
            </div>
            {mine && (
              <div className="panel-body">
                {card && board.data ? (
                  <StageButtons repo={full} board={board.data.board}
                    agents={agents.data?.agents ?? []} card={card}
                    onDone={() => data.reload()} onError={setError} />
                ) : !card ? (
                  <div className="row wrap">
                    <span className="tiny muted grow">
                      Put it on the board to send it to an agent.
                    </span>
                    <button className="btn sm" disabled={busy}
                      onClick={() => act(() => api.post(`${path}/card`))}>
                      <Icon name="plus" size={12} /> Add to board
                    </button>
                  </div>
                ) : null}
                {card && card.stage === 'spec' && card.run_status === 'succeeded' && (
                  <p className="hint tiny" style={{ marginTop: 8 }}>
                    The plan is below and waits for you:{' '}
                    {card.plan_gap === 'questions' ? 'it has open questions'
                      : card.plan_gap === 'done-when' ? 'it has no Done-when list'
                        : 'no implement agent is set'}.
                    Answer in a comment or edit the issue, then press Build.
                  </p>
                )}
                {card && card.stage === 'review' && card.run_status === 'succeeded'
                  && !card.pull_number && (
                  <p className="hint tiny" style={{ marginTop: 8 }}>
                    The reviewer's findings are below. Press Implement to have them
                    addressed on the same branch, or fix it yourself.
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        <CommentCard author={issue.author} at={issue.created_at} body={issue.body || '_No description._'} />
        {comments.map((c) => (
          <CommentCard key={c.id} author={c.author} at={c.created_at} body={c.body} />
        ))}

        <div className="panel">
          <div className="panel-head"><b>Add a comment</b></div>
          <div className="panel-body">
            <textarea className="textarea" value={draft} placeholder="Markdown is supported"
              onChange={(e) => setDraft(e.target.value)} />
            <div className="row" style={{ marginTop: 12 }}>
              {mine && (
                <button className="btn" disabled={busy}
                  onClick={() => act(async () => {
                    await api.patch(path, { state: issue.state === 'open' ? 'closed' : 'open' })
                  })}>
                  <Icon name={issue.state === 'open' ? 'issue-closed' : 'issue-open'} />
                  {issue.state === 'open' ? 'Close issue' : 'Reopen issue'}
                </button>
              )}

              <span className="grow" />
              <button className="btn primary" disabled={busy || !draft.trim()}
                onClick={() => act(async () => {
                  await api.post(`${path}/comments`, { body: draft })
                  setDraft('')
                })}>Comment</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

function CommentCard({ author, at, body }:
  { author: { kind: string; name: string }; at: string; body: string }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <Avatar name={author.name} size="sm" agent={author.kind === 'agent'} />
        <b>{author.name}</b>
        {author.kind === 'agent' && <span className="badge plain">agent</span>}
        <span className="grow" />
        <span className="tiny faint">{timeAgo(at)}</span>
      </div>
      <div className="panel-body"><Markdown source={body} /></div>
    </div>
  )
}
