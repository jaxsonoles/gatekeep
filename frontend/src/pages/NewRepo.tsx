import { FormEvent, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, Repo } from '../lib/api'
import { Alert, Spinner } from '../components/ui'

type Kind = 'app' | 'repo'

export function NewRepoPage() {
  const navigate = useNavigate()
  const [kind, setKind] = useState<Kind>('app')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [idea, setIdea] = useState('')
  const [isPrivate, setIsPrivate] = useState(false)
  const [appPrivate, setAppPrivate] = useState(true)
  const [initialize, setInitialize] = useState(true)
  const [plan, setPlan] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      if (kind === 'app') {
        const made = await api.post<{ repo: Repo }>('/api/apps', {
          name, idea, is_private: appPrivate,
        })
        navigate(`/${made.repo.owner}/${made.repo.name}/app`)
        return
      }
      const repo = await api.post<Repo>('/api/repos', {
        // A planned repo starts with no commits: the planner proposes the
        // README, and a seeded one would have to be overwritten to take it.
        name, description, is_private: isPrivate,
        initialize: plan ? false : initialize,
      })
      navigate(`/${repo.owner}/${repo.name}${plan ? '/plan' : ''}`)
    } catch (err: any) {
      setError(err.message ?? 'Could not create it')
      setBusy(false)
    }
  }

  return (
    <div className="page-narrow" style={{ margin: '0 auto' }}>
      <h1 className="h1">{kind === 'app' ? 'New app' : 'Create a repository'}</h1>
      <div className="segmented" style={{ marginTop: 10 }}>
        <button type="button" className={kind === 'app' ? 'on' : ''}
          onClick={() => setKind('app')}>App</button>
        <button type="button" className={kind === 'repo' ? 'on' : ''}
          onClick={() => setKind('repo')}>Repository</button>
      </div>
      <p className="muted tiny" style={{ marginTop: 10, marginBottom: 22 }}>
        {kind === 'app'
          ? 'Describe a small web tool in a sentence. An agent plans it and builds it, the check proves it starts, and you deploy it to your tailnet from the App tab.'
          : 'This creates a real bare git repo on disk. You can clone it, push to it, and give agents scoped access to it.'}
      </p>

      <form className="panel" onSubmit={submit}>
        <div className="panel-body">
          {error && <Alert>{error}</Alert>}

          <div className="field">
            <label htmlFor="n">{kind === 'app' ? 'App name' : 'Repository name'}</label>
            <input id="n" className="input mono" value={name} autoFocus
              placeholder={kind === 'app' ? 'weather' : 'my-project'}
              onChange={(e) => setName(e.target.value)} />
            <span className="hint">Letters, digits, and <code>. _ -</code></span>
          </div>

          {kind === 'app' ? (
            <>
              <div className="field">
                <label htmlFor="idea">What should it do?</label>
                <textarea id="idea" className="textarea" value={idea}
                  placeholder="Current conditions and a 5-day forecast for a city I pick, from OpenWeatherMap"
                  onChange={(e) => setIdea(e.target.value)} />
                <span className="hint">
                  One or two sentences. Name the service it uses, if any: the plan
                  lists the keys it needs, and you enter them on the App tab.
                </span>
              </div>

              <div className="checkline">
                <input id="apriv" type="checkbox" checked={appPrivate}
                  onChange={(e) => setAppPrivate(e.target.checked)} />
                <label htmlFor="apriv" className="body">
                  <b>Private</b>
                  <span>Only you can read its code. The deployed app is still open to every device on your tailnet.</span>
                </label>
              </div>

              <button className="btn primary" disabled={busy || !name || !idea.trim()}>
                {busy ? <Spinner /> : 'Create app'}
              </button>
            </>
          ) : (
            <>
              <div className="field">
                <label htmlFor="d">Description <span className="faint">(optional)</span></label>
                <input id="d" className="input" value={description}
                  placeholder="What is this for?"
                  onChange={(e) => setDescription(e.target.value)} />
              </div>

              <div className="checkline">
                <input id="priv" type="checkbox" checked={isPrivate}
                  onChange={(e) => setIsPrivate(e.target.checked)} />
                <label htmlFor="priv" className="body">
                  <b>Private</b>
                  <span>Only you and your tokens can read it. Otherwise every account on this gatekeep can read and clone it.</span>
                </label>
              </div>

              <div className="checkline">
                <input id="plan" type="checkbox" checked={plan}
                  onChange={(e) => setPlan(e.target.checked)} />
                <label htmlFor="plan" className="body">
                  <b>Plan it with an agent first</b>
                  <span>
                    Talks the project through with you — what it is, what is in the
                    first version, what it thinks of the idea — then proposes the
                    README, a decisions doc and your first cards. You approve before
                    anything is written.
                  </span>
                </label>
              </div>

              <div className="checkline">
                <input id="init" type="checkbox" checked={initialize} disabled={plan}
                  onChange={(e) => setInitialize(e.target.checked)} />
                <label htmlFor="init" className="body">
                  <b>Add a README</b>
                  <span>
                    {plan
                      ? 'The planner will propose one instead.'
                      : 'Creates an initial commit so the repo is clonable right away.'}
                  </span>
                </label>
              </div>

              <button className="btn primary" disabled={busy || !name}>
                {busy ? <Spinner /> : 'Create repository'}
              </button>
            </>
          )}
        </div>
      </form>
    </div>
  )
}
