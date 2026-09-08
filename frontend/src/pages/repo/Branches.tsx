import { Link } from 'react-router-dom'
import { api, Branch, Tag } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Empty, Icon, Loading } from '../../components/ui'
import { QuickStartButton } from './Preview'
import { timeAgo } from '../../lib/format'

export function BranchesPage() {
  const { repo } = useRepo()
  const base = `/${repo.owner}/${repo.name}`
  const data = useAsync(
    () => api.get<{ branches: Branch[]; tags: Tag[] }>(
      `/api/repos/${repo.owner}/${repo.name}/branches`),
    [repo.id])

  if (data.loading) return <Loading />
  if (data.error || !data.data) return <Alert>{data.error ?? 'Could not load refs'}</Alert>

  return (
    <div className="stack">
      <div className="panel">
        <div className="panel-head">
          <Icon name="branch" size={13} /> <b>Branches</b>
          <span className="grow" />
          <Link className="btn sm" to={`${base}/pulls/new`}>Open a pull request</Link>
        </div>
        {data.data.branches.length === 0 ? <Empty title="No branches yet" /> : (
          <div className="itemlist">
            {data.data.branches.map((b) => (
              <div className="itemrow" key={b.name}>
                <div className="grow">
                  <Link className="title mono" to={`${base}/tree/?ref=${encodeURIComponent(b.name)}`}>
                    {b.name}
                  </Link>
                  {b.is_default && <span className="badge violet" style={{ marginLeft: 8 }}>default</span>}
                  <div className="meta truncate">{b.subject} · updated {timeAgo(b.date)}</div>
                </div>
                <Link className="badge plain mono" to={`${base}/commit/${b.sha}`}>{b.sha.slice(0, 7)}</Link>
                <QuickStartButton repo={repo} refName={b.name} size="sm" />
                {!b.is_default && (
                  <Link className="btn sm"
                    to={`${base}/pulls/new?head=${encodeURIComponent(b.name)}`}>
                    <Icon name="pull" size={12} /> PR
                  </Link>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="panel">
        <div className="panel-head"><Icon name="star" size={13} /> <b>Tags</b></div>
        {data.data.tags.length === 0 ? <Empty title="No tags" hint="Push a tag with git push --tags." /> : (
          <div className="itemlist">
            {data.data.tags.map((t) => (
              <div className="itemrow" key={t.name}>
                <div className="grow">
                  <Link className="title mono" to={`${base}/tree/?ref=${encodeURIComponent(t.name)}`}>
                    {t.name}
                  </Link>
                  <div className="meta">{timeAgo(t.date)}</div>
                </div>
                <Link className="badge plain mono" to={`${base}/commit/${t.sha}`}>{t.sha.slice(0, 7)}</Link>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
