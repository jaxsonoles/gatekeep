import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, Commit } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { RefPicker } from '../../components/RefPicker'
import { Alert, Avatar, Empty, Icon, Loading } from '../../components/ui'
import { timeAgo } from '../../lib/format'

export function CommitsPage() {
  const { repo, ref, setRef } = useRepo()
  const [params] = useSearchParams()
  const path = params.get('path') ?? ''
  const [page, setPage] = useState(1)

  const commits = useAsync(
    () => api.get<{ commits: Commit[]; has_more: boolean }>(
      `/api/repos/${repo.owner}/${repo.name}/commits?ref=${encodeURIComponent(ref)}` +
      `&path=${encodeURIComponent(path)}&page=${page}`),
    [repo.id, ref, path, page])

  const base = `/${repo.owner}/${repo.name}`

  return (
    <>
      <div className="section-head">
        <RefPicker repo={repo} value={ref} onChange={(r) => { setPage(1); setRef(r) }} />
        <h2 className="h2">Commits</h2>
        {path && <span className="badge plain mono">{path}</span>}
      </div>

      {commits.loading && <Loading />}
      {commits.error && <Alert>{commits.error}</Alert>}

      {commits.data && (
        <div className="panel">
          {commits.data.commits.length === 0 ? (
            <Empty title="No commits on this ref yet" />
          ) : (
            <div className="itemlist">
              {commits.data.commits.map((c) => (
                <div className="itemrow" key={c.sha}>
                  <Avatar name={c.author.name} />
                  <div className="grow">
                    <Link className="title truncate" to={`${base}/commit/${c.sha}`}
                      style={{ display: 'block' }}>{c.subject}</Link>
                    <div className="meta">
                      {c.author.name} committed {timeAgo(c.committed_at)}
                    </div>
                  </div>
                  <Link to={`${base}/commit/${c.sha}`} className="badge plain mono">
                    {c.short_sha}
                  </Link>
                  <Link to={`${base}/tree/?ref=${encodeURIComponent(c.sha)}`}
                    className="btn ghost sm" title="Browse the tree at this commit">
                    <Icon name="code" size={13} />
                  </Link>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {(page > 1 || commits.data?.has_more) && (
        <div className="row" style={{ justifyContent: 'center', marginTop: 16 }}>
          <button className="btn" disabled={page === 1} onClick={() => setPage(page - 1)}>Newer</button>
          <span className="tiny faint">page {page}</span>
          <button className="btn" disabled={!commits.data?.has_more}
            onClick={() => setPage(page + 1)}>Older</button>
        </div>
      )}
    </>
  )
}
