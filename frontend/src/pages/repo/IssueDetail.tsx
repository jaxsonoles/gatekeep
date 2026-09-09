import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { api, Issue } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { Markdown } from '../../components/Markdown'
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

  const path = `/api/repos/${repo.owner}/${repo.name}/issues/${number}`
  const data = useAsync(() => api.get<{ issue: Issue; comments: Comment[] }>(path), [repo.id, number])

  async function act(fn: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try { await fn(); data.reload() }
    catch (e: any) { setError(e.message) }
    finally { setBusy(false) }
  }

  if (data.loading) return <Loading />
  if (data.error || !data.data) return <Alert>{data.error ?? 'Issue not found'}</Alert>
  const { issue, comments } = data.data

  return (
    <div style={{ maxWidth: 900 }}>
      <h1 className="h1" style={{ marginBottom: 8, fontSize: 32, fontWeight: 400 }}>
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
