import { Link, useParams } from 'react-router-dom'
import { api, Commit } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { DiffView, DiffSummary } from '../../components/DiffView'
import { Alert, Avatar, Loading } from '../../components/ui'
import { fullDate } from '../../lib/format'

export function CommitPage() {
  const { repo } = useRepo()
  const { sha } = useParams()
  const base = `/${repo.owner}/${repo.name}`

  const commit = useAsync(
    () => api.get<Commit>(`/api/repos/${repo.owner}/${repo.name}/commits/${sha}`),
    [repo.id, sha])

  if (commit.loading) return <Loading />
  if (commit.error || !commit.data) return <Alert>{commit.error ?? 'Commit not found'}</Alert>
  const c = commit.data

  return (
    <>
      <div className="panel" style={{ marginBottom: 18 }}>
        <div className="panel-body">
          <h2 className="h2" style={{ marginBottom: 6 }}>{c.subject}</h2>
          {c.body && (
            <pre className="mono muted tiny" style={{
              whiteSpace: 'pre-wrap', margin: '0 0 12px', fontFamily: 'var(--mono)',
            }}>{c.body}</pre>
          )}
          <div className="row wrap tiny" style={{ gap: 10 }}>
            <Avatar name={c.author.name} size="sm" />
            <span><b>{c.author.name}</b> <span className="faint">committed {fullDate(c.committed_at)}</span></span>
            <span className="grow" />
            {c.stats && <DiffSummary stats={c.stats} />}
            <span className="badge plain mono">{c.short_sha}</span>
          </div>
          <div className="row wrap tiny faint" style={{ gap: 10, marginTop: 8 }}>
            <span>parents:</span>
            {c.parents?.length
              ? c.parents.map((p) => (
                  <Link key={p} className="mono" to={`${base}/commit/${p}`}>{p.slice(0, 7)}</Link>
                ))
              : <span>none (root commit)</span>}
            <span className="grow" />
            <Link to={`${base}/tree/?ref=${encodeURIComponent(c.sha)}`}>Browse files at this commit</Link>
          </div>
        </div>
      </div>

      <DiffView files={c.files ?? []} />
    </>
  )
}
