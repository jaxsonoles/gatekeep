import { FormEvent, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, Issue } from '../../lib/api'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Spinner } from '../../components/ui'

export function NewIssuePage() {
  const { repo, mine } = useRepo()
  const navigate = useNavigate()
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const issue = await api.post<Issue>(
        `/api/repos/${repo.owner}/${repo.name}/issues`, { title, body })
      navigate(`/${repo.owner}/${repo.name}/issues/${issue.number}`)
    } catch (err: any) {
      setError(err.message ?? 'Could not open the issue')
      setBusy(false)
    }
  }

  return (
    <form className="panel" onSubmit={submit} style={{ maxWidth: 760 }}>
      <div className="panel-head"><b>New issue</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        <div className="field">
          <label htmlFor="t">Title</label>
          <input id="t" className="input" value={title} autoFocus
            placeholder="An imperative: Add an export button"
            onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="b">Description</label>
          <textarea id="b" className="textarea" value={body}
            placeholder="What done looks like, and anything the agent should know. Markdown is supported."
            onChange={(e) => setBody(e.target.value)} />
        </div>
        <p className="hint tiny">
          {mine
            ? 'It lands in Backlog on the board. From its page you can send it to a spec agent, or straight to implement.'
            : 'The owner can put it on their board and send it to an agent from there.'}
        </p>
        <button className="btn primary" disabled={busy || !title}>
          {busy ? <Spinner /> : 'Open issue'}
        </button>
      </div>
    </form>
  )
}
