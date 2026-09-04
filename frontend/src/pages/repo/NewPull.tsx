import { FormEvent, useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api, Commit, DiffFile, DiffStats, Pull } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { useRepo } from '../../components/RepoLayout'
import { DiffSummary } from '../../components/DiffView'
import { Alert, Icon, Spinner } from '../../components/ui'

export function NewPullPage() {
  const { repo } = useRepo()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const branches = repo.branches ?? []

  const [base, setBase] = useState(repo.default_branch)
  const [head, setHead] = useState(
    params.get('head') ?? branches.find((b) => !b.is_default)?.name ?? '')
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const compare = useAsync(
    () => head && base && head !== base
      ? api.get<{ files: DiffFile[]; stats: DiffStats; commits: Commit[] }>(
          `/api/repos/${repo.owner}/${repo.name}/compare` +
          `?base=${encodeURIComponent(base)}&head=${encodeURIComponent(head)}`)
      : Promise.resolve(null),
    [repo.id, base, head])

  // Seed the title from the branch's single commit, the way you'd type it anyway.
  useEffect(() => {
    if (!title && compare.data?.commits.length === 1) setTitle(compare.data.commits[0].subject)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compare.data])

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError(null)
    try {
      const pull = await api.post<Pull>(`/api/repos/${repo.owner}/${repo.name}/pulls`,
        { title, body, head_branch: head, base_branch: base })
      navigate(`/${repo.owner}/${repo.name}/pulls/${pull.number}`)
    } catch (err: any) {
      setError(err.message ?? 'Could not open the pull request')
      setBusy(false)
    }
  }

  return (
    <form className="panel" onSubmit={submit} style={{ maxWidth: 820 }}>
      <div className="panel-head"><b>Open a pull request</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}

        <div className="row wrap" style={{ marginBottom: 16 }}>
          <select className="select mono" style={{ width: 'auto' }}
            value={base} onChange={(e) => setBase(e.target.value)}>
            {branches.map((b) => <option key={b.name} value={b.name}>base: {b.name}</option>)}
          </select>
          <Icon name="chevron" size={14} />
          <select className="select mono" style={{ width: 'auto' }}
            value={head} onChange={(e) => setHead(e.target.value)}>
            <option value="">select a branch…</option>
            {branches.map((b) => <option key={b.name} value={b.name}>compare: {b.name}</option>)}
          </select>
          <span className="grow" />
          {compare.data && <DiffSummary stats={compare.data.stats} />}
        </div>

        {head === base && head && (
          <Alert kind="warn">Pick two different branches to compare.</Alert>
        )}
        {compare.data && compare.data.commits.length === 0 && (
          <Alert kind="warn">
            <span className="mono">{head}</span> has no commits that{' '}
            <span className="mono">{base}</span> is missing.
          </Alert>
        )}
        {compare.error && <Alert>{compare.error}</Alert>}

        <div className="field">
          <label htmlFor="t">Title</label>
          <input id="t" className="input" value={title}
            onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="b">Description</label>
          <textarea id="b" className="textarea" value={body} placeholder="Markdown is supported"
            onChange={(e) => setBody(e.target.value)} />
        </div>

        <button className="btn primary" disabled={busy || !title || !head || head === base}>
          {busy ? <Spinner /> : 'Create pull request'}
        </button>
      </div>
    </form>
  )
}
