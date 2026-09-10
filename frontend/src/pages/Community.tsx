import { useSearchParams } from 'react-router-dom'
import { api, Repo } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { Alert, Empty, Icon, Loading } from '../components/ui'
import { RepoCard } from '../components/RepoCard'

interface Catalog { repos: Repo[]; topics: { name: string; count: number }[]; yours?: Repo[] }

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

  const yours = catalog.data?.yours ?? []
  const filtering = Boolean(q || topic)
  const emptyTitle = filtering ? 'Nothing matches'
    : yours.length > 0 ? 'Only yours so far' : 'Nothing shared yet'
  const emptyHint = filtering
    ? 'A repo shows up here once its owner publishes it from Settings.'
    : yours.length > 0
      ? `You have published ${yours.length === 1 ? 'a repo' : `${yours.length} repos`}, and everyone else on this gitit sees ${yours.length === 1 ? 'it' : 'them'} here. The catalog only ever shows you other people's work, so it stays empty until another account publishes.`
      : 'A repo shows up here once its owner publishes it from Settings. Yours are not listed to you — they are already on your dashboard.'

  return (
    <div className="page-mid">
      <div className="section-head">
        <div>
          <h1 className="h1">Community Tools</h1>
          <p className="lede-text">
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
              <Empty title={emptyTitle} hint={emptyHint} />
            </div>
          ) : (
            <div className="panel">
              <div className="itemlist">
                {catalog.data.repos.map((r) => <RepoCard key={r.id} repo={r} onTopic={setTopic} />)}
              </div>
            </div>
          )}

          {!filtering && yours.length > 0 && (
            <div className="panel">
              <div className="panel-head">
                <Icon name="star" size={13} /> <b>Published by you</b>
                <span className="tiny faint">
                  Listed above for everyone else on this gitit — never back to you.
                </span>
              </div>
              <div className="itemlist">
                {yours.map((r) => <RepoCard key={r.id} repo={r} onTopic={setTopic} />)}
              </div>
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
