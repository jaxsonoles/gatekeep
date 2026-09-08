import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { api, EntryMeta, Repo, TreeEntry } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { RefPicker } from '../../components/RefPicker'
import { Markdown } from '../../components/Markdown'
import { Alert, Avatar, CopyField, Empty, Icon, Loading } from '../../components/ui'
import { QuickStartButton } from './Preview'
import { timeAgo } from '../../lib/format'

export function CodePage() {
  const { repo, ref, setRef } = useRepo()
  const location = useLocation()
  const [params] = useSearchParams()

  // /:owner/:repo/tree/<path...>  — everything after /tree/ is the directory path
  const marker = '/tree/'
  const idx = location.pathname.indexOf(marker)
  const path = idx === -1 ? '' : decodeURIComponent(location.pathname.slice(idx + marker.length))
  const refQuery = params.get('ref') ? `?ref=${encodeURIComponent(ref)}` : ''

  const tree = useAsync(
    () => api.get<{ entries: TreeEntry[]; empty: boolean }>(
      `/api/repos/${repo.owner}/${repo.name}/tree?ref=${encodeURIComponent(ref)}&path=${encodeURIComponent(path)}`),
    [repo.id, ref, path])

  const meta = useAsync(
    () => api.get<{ meta: Record<string, EntryMeta> }>(
      `/api/repos/${repo.owner}/${repo.name}/tree-meta?ref=${encodeURIComponent(ref)}&path=${encodeURIComponent(path)}`),
    [repo.id, ref, path])

  const readme = useAsync(
    () => api.get<{ readme: { content: string | null } | null }>(
      `/api/repos/${repo.owner}/${repo.name}/readme?ref=${encodeURIComponent(ref)}`),
    [repo.id, ref])

  if (repo.empty) return <EmptyRepo repo={repo} />

  const base = `/${repo.owner}/${repo.name}`
  const segments = path ? path.split('/') : []

  return (
    <>
      <div className="filebar">
        <RefPicker repo={repo} value={ref} onChange={setRef} />
        <nav className="breadcrumb grow">
          <Link to={`${base}${refQuery}`} className={segments.length ? '' : 'cur'}>{repo.name}</Link>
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
        <QuickStartButton repo={repo} refName={ref} />
        <Link className="btn" to={`${base}/commits${refQuery}`}>
          <Icon name="commit" size={13} /> History
        </Link>
      </div>

      {tree.loading && <Loading />}
      {tree.error && <Alert>{tree.error}</Alert>}

      {tree.data && (
        <div className="panel">
          <div className="commit-strip">
            <Icon name="commit" size={13} />
            <span className="grow truncate">
              {meta.loading ? <span className="faint">loading history…</span> : (
                <>
                  <span className="subject">{firstSubject(meta.data?.meta)}</span>
                </>
              )}
            </span>
          </div>
          {tree.data.entries.length === 0 ? (
            <Empty title="This directory is empty" />
          ) : (
            <table className="filelist">
              <tbody>
                {path && (
                  <tr>
                    <td className="name" colSpan={3}>
                      <Link className="entry" to={parentLink(base, path, refQuery)}>
                        <Icon name="dir" /> ..
                      </Link>
                    </td>
                  </tr>
                )}
                {tree.data.entries.map((entry) => {
                  const m = meta.data?.meta[entry.path]
                  const href = entry.type === 'dir'
                    ? `${base}/tree/${entry.path}${refQuery}`
                    : `${base}/blob/${entry.path}${refQuery}`
                  return (
                    <tr key={entry.path}>
                      <td className="name">
                        <Link className="entry" to={href}>
                          <span className={entry.type === 'dir' ? 'icon-dir' : 'icon-file'}>
                            <Icon name={entry.type === 'dir' ? 'dir' : 'file'} />
                          </span>
                          {entry.name}
                        </Link>
                      </td>
                      <td className="msg truncate">
                        {m && <Link to={`${base}/commit/${m.sha}`} className="muted">{m.subject}</Link>}
                      </td>
                      <td className="age">{m ? timeAgo(m.committed_at) : ''}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </div>
      )}

      {readme.data?.readme?.content && (
        <div className="panel" style={{ marginTop: 18 }}>
          <div className="panel-head"><Icon name="book" size={13} /> <b>README.md</b></div>
          <div className="panel-body"><Markdown source={readme.data.readme.content} /></div>
        </div>
      )}
    </>
  )
}

function firstSubject(meta: Record<string, EntryMeta> | undefined): string {
  if (!meta) return ''
  const entries = Object.values(meta)
  if (!entries.length) return ''
  const newest = entries.reduce((a, b) => (a.committed_at > b.committed_at ? a : b))
  return newest.subject
}

function parentLink(base: string, path: string, refQuery: string): string {
  const parent = path.split('/').slice(0, -1).join('/')
  return parent ? `${base}/tree/${parent}${refQuery}` : `${base}${refQuery}`
}

function EmptyRepo({ repo }: { repo: Repo }) {
  const url = `${window.location.origin}/git/${repo.owner}/${repo.name}.git`
  return (
    <div className="panel">
      <div className="panel-head"><b>Quick setup</b></div>
      <div className="panel-body stack">
        <p className="muted tiny" style={{ margin: 0 }}>
          This repository is empty. Push something to it and it comes alive.
        </p>
        <div>
          <div className="field"><label>Clone URL</label><CopyField value={url} /></div>
        </div>
        <div>
          <label className="tiny" style={{ fontWeight: 600 }}>Push an existing repository</label>
          <pre className="codeblock" style={{ padding: '12px 14px', borderRadius: 6, margin: '6px 0 0', fontSize: 12.5 }}>
{`git remote add origin ${url}
git push -u origin ${repo.default_branch}`}
          </pre>
        </div>
      </div>
    </div>
  )
}

export function OwnerChip({ name }: { name: string }) {
  return <span className="row" style={{ gap: 6 }}><Avatar name={name} size="sm" />{name}</span>
}
