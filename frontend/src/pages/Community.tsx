import { useSearchParams } from 'react-router-dom'
import { api, Repo } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { Alert, Empty, Icon, Loading } from '../components/ui'
import { RepoCard } from '../components/RepoCard'

interface Catalog { repos: Repo[]; topics: { name: string; count: number }[] }

export function CommunityPage() {
  const [params, setParams] = useSearchParams()
  const q = params.get('q') ?? ''
  const topic = params.get('topic') ?? ''

  const catalog = useAsync(() => {
    const p = new URLSearchParams({ scope: 'community' })
    if (q) p.set('q', q)
    if (topic) p.set('topic', topic)
    return api.get<Catalog>(`/api/repos?${p}`)
  }, [q, topic])

  const setTopic = (t: string) => {
    const p = new URLSearchParams(params)
    if (t && t !== topic) p.set('topic', t); else p.delete('topic')
    setParams(p)
  }

  return (
    <div style={{ maxWidth: 900, margin: '0 auto' }}>
      <div className="section-head">
        <div>
          <h1 className="h1">Community Tools</h1>
          <p className="muted tiny" style={{ margin: '4px 0 0', maxWidth: 560 }}>
            Tools other people on this gitit chose to share. Everyone here has an
            account, so you know who built each one — open it to read the code,
            clone it, or tell them what broke.
          </p>
        </div>
      </div>

      {catalog.loading && <Loading />}
      {catalog.error && <Alert>{catalog.error}</Alert>}

      {catalog.data && (
        <>
          {(catalog.data.topics.length > 0 || topic) && (
            <div className="row wrap" style={{ gap: 6, marginBottom: 14 }}>
              <span className="tiny faint">Topics</span>
              {topic && !catalog.data.topics.some((t) => t.name === topic) && (
                <button className="badge violet linkish" onClick={() => setTopic('')}>{topic} ×</button>
              )}
              {catalog.data.topics.map((t) => (
                <button key={t.name} className={`badge linkish ${t.name === topic ? 'violet' : 'plain'}`}
                  onClick={() => setTopic(t.name)}>
                  {t.name} <span className="faint">{t.count}</span>
                </button>
              ))}
            </div>
          )}

          {catalog.data.repos.length === 0 ? (
            <div className="panel">
              <Empty title={q || topic ? 'Nothing matches' : 'Nothing shared yet'}
                hint="A repo shows up here once its owner publishes it from Settings. Yours are not listed to you — they are already on your dashboard." />
            </div>
          ) : (
            <div className="stack">
              {catalog.data.repos.map((r) => <RepoCard key={r.id} repo={r} onTopic={setTopic} />)}
            </div>
          )}
        </>
      )}
      <p className="tiny faint" style={{ marginTop: 18 }}>
        <Icon name="shield" size={11} /> Shared means readable, not vetted. Read
        before you run; a start command runs as this server's user.
      </p>
    </div>
  )
}
