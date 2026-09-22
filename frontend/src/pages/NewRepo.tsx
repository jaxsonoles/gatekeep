import { FormEvent, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, Repo } from '../lib/api'
import { usePinGate } from '../lib/pin'
import { useSession } from '../lib/session'
import { Alert, Spinner } from '../components/ui'

type Kind = 'app' | 'repo'

export function NewRepoPage() {
  const navigate = useNavigate()
  const { pin } = useSession()
  const { withPin } = usePinGate()
  const [kind, setKind] = useState<Kind>('app')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [idea, setIdea] = useState('')
  const [isPrivate, setIsPrivate] = useState(false)
  const [appPrivate, setAppPrivate] = useState(true)
  const [initialize, setInitialize] = useState(true)
  const [plan, setPlan] = useState(false)
  // A repository here is an internal tool with a page until you say otherwise:
  // it starts from the dashboard template and goes on the tailnet as it is
  // made. Deploying asks for the PIN, so with none set the box waits.
  const [template, setTemplate] = useState(true)
  const [deploy, setDeploy] = useState(true)
  const deployable = template && !plan && pin.set
  const deploying = deployable && deploy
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
      const body = {
        // A planned repo starts with no commits: the planner proposes the
        // README, and a seeded one would have to be overwritten to take it.
        // The template still lands, with the plan.
        name, description, is_private: isPrivate, template,
        initialize: plan ? false : (template || initialize),
        deploy: deploying,
      }
      const make = (entered?: string) =>
        api.post<Repo & { note: string }>('/api/repos', body, entered ? { pin: entered } : undefined)
      const repo = deploying
        ? await withPin(
            'Create this repository and deploy it to the tailnet. Its default branch will run on this server, and every device on the tailnet can open it without signing in.',
            make)
        : await make()
      if (!repo) { setBusy(false); return }
      navigate(`/${repo.owner}/${repo.name}${plan ? '/plan' : ''}`,
        repo.note ? { state: { note: repo.note } } : undefined)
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
          : 'A repository for an internal tool: it starts from the web dashboard template and is deployed to your tailnet as it is made. You plan it and file its issues yourself. Untick the template for a bare git repo.'}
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
                <input id="tmpl" type="checkbox" checked={template}
                  onChange={(e) => setTemplate(e.target.checked)} />
                <label htmlFor="tmpl" className="body">
                  <b>Start from the web dashboard template</b>
                  <span>
                    A small Python server with a plain HTML page and nothing to
                    install, with its start command and check already set.
                    {plan ? ' It lands with the plan.' : ''}
                  </span>
                </label>
              </div>

              {!template && (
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
              )}

              <div className="checkline">
                <input id="deploy" type="checkbox" checked={deploying} disabled={!deployable}
                  onChange={(e) => setDeploy(e.target.checked)} />
                <label htmlFor="deploy" className="body">
                  <b>Deploy to tailnet</b>
                  <span>
                    {!pin.set
                      ? 'Needs your PIN. Set one under Your account, then turn it on from the repository page.'
                      : plan
                        ? 'Turn it on from the repository page once the plan has landed.'
                        : !template
                          ? 'Needs a start command. Set one on the Preview tab, then turn it on from the repository page.'
                          : 'Asks for your PIN. The page is at an address of its own within a minute, and every merge redeploys it.'}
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
