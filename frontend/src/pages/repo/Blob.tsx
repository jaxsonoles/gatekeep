import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { api, Blob } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { CodeView } from '../../components/CodeView'
import { Markdown } from '../../components/Markdown'
import { Alert, Empty, Icon, Loading } from '../../components/ui'
import { bytes, timeAgo } from '../../lib/format'

export function BlobPage() {
  const { repo, ref } = useRepo()
  const location = useLocation()
  const [params] = useSearchParams()
  const [raw, setRaw] = useSearchParamState('view')

  const marker = '/blob/'
  const idx = location.pathname.indexOf(marker)
  const path = idx === -1 ? '' : decodeURIComponent(location.pathname.slice(idx + marker.length))
  const refQuery = params.get('ref') ? `?ref=${encodeURIComponent(ref)}` : ''
  const base = `/${repo.owner}/${repo.name}`

  const blob = useAsync(
    () => api.get<Blob>(
      `/api/repos/${repo.owner}/${repo.name}/blob?ref=${encodeURIComponent(ref)}&path=${encodeURIComponent(path)}`),
    [repo.id, ref, path])

  const segments = path.split('/')
  const isMarkdown = /\.(md|markdown)$/i.test(path)
  const rawUrl = `/api/repos/${repo.owner}/${repo.name}/raw?ref=${encodeURIComponent(ref)}&path=${encodeURIComponent(path)}`

  return (
    <>
      <div className="filebar">
        <nav className="breadcrumb grow">
          <Link to={`${base}${refQuery}`}>{repo.name}</Link>
          {segments.map((seg, i) => {
            const upto = segments.slice(0, i + 1).join('/')
            const last = i === segments.length - 1
            return (
              <span key={upto}>
                <span className="sep">/</span>
                {last ? <span className="cur">{seg}</span>
                      : <Link to={`${base}/tree/${upto}${refQuery}`}>{seg}</Link>}
              </span>
            )
          })}
        </nav>
        <Link className="btn" to={`${base}/commits${refQuery ? refQuery + '&' : '?'}path=${encodeURIComponent(path)}`}>
          <Icon name="commit" size={13} /> History
        </Link>
        <a className="btn" href={rawUrl} target="_blank" rel="noreferrer">Raw</a>
      </div>

      {blob.loading && <Loading />}
      {blob.error && <Alert>{blob.error}</Alert>}

      {blob.data && (
        <div className="panel">
          <div className="panel-head">
            <span className="grow tiny muted">
              {blob.data.binary ? 'Binary' : `${countLines(blob.data.content)} lines`} · {bytes(blob.data.size)}
            </span>
            {isMarkdown && !blob.data.binary && (
              <button className="btn sm" onClick={() => setRaw(raw === 'source' ? '' : 'source')}>
                {raw === 'source' ? 'Rendered' : 'Source'}
              </button>
            )}
          </div>

          {blob.data.last_commit && (
            <div className="commit-strip">
              <Icon name="commit" size={13} />
              <Link to={`${base}/commit/${blob.data.last_commit.sha}`} className="subject truncate grow">
                {blob.data.last_commit.subject}
              </Link>
              <span className="faint">{timeAgo(blob.data.last_commit.committed_at)}</span>
            </div>
          )}

          {blob.data.binary ? (
            <Empty title="Binary file" hint="Not shown in the browser."
              action={<a className="btn" href={rawUrl} target="_blank" rel="noreferrer">Download</a>} />
          ) : blob.data.truncated ? (
            <Empty title="File is too large to display"
              action={<a className="btn" href={rawUrl} target="_blank" rel="noreferrer">Open raw</a>} />
          ) : isMarkdown && raw !== 'source' ? (
            <div className="panel-body"><Markdown source={blob.data.content ?? ''} /></div>
          ) : (
            <CodeView content={blob.data.content ?? ''} filename={blob.data.name} />
          )}
        </div>
      )}
    </>
  )
}

function countLines(content: string | null): number {
  if (!content) return 0
  return content.replace(/\n$/, '').split('\n').length
}

/** Keeps one extra key in the query string without clobbering ?ref=. */
function useSearchParamState(key: string): [string, (v: string) => void] {
  const [params, setParams] = useSearchParams()
  const set = (value: string) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }
  return [params.get(key) ?? '', set]
}
