import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, DiffFile, DiffStats, Commit, Pull } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { DiffSummary, DiffView } from '../../components/DiffView'
import { Markdown } from '../../components/Markdown'
import { Alert, Avatar, Icon, Loading, StateBadge } from '../../components/ui'
import { timeAgo } from '../../lib/format'

interface PullPayload {
  pull: Pull
  diff: { files: DiffFile[]; stats: DiffStats; commits: Commit[] } | null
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
  const { pull, diff } = data.data

  return (
    <>
      <h1 className="h1" style={{ marginBottom: 8, fontSize: 32, fontWeight: 400 }}>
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

      {pull.state === 'open' && (
        <div className="panel" style={{ marginBottom: 18 }}>
          <div className="panel-body row wrap">
            <Icon name="pull" />
            <span className="grow tiny muted">
              Fast-forward merge moves <span className="mono">{pull.base_branch}</span> to the tip of{' '}
              <span className="mono">{pull.head_branch}</span>.
            </span>
            <button className="btn" disabled={busy}
              onClick={() => act(() => api.patch(path, { state: 'closed' }))}>Close</button>
            <button className="btn primary" disabled={busy}
              onClick={() => act(() => api.post(`${path}/merge`))}>
              <Icon name="check" size={13} /> Merge pull request
            </button>
          </div>
        </div>
      )}

      {pull.state === 'merged' && (
        <Alert kind="ok">Merged {timeAgo(pull.merged_at)} into {pull.base_branch}.</Alert>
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
