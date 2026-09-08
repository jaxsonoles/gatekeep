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
  const [addToBoard, setAddToBoard] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const issue = await api.post<Issue>(
        `/api/repos/${repo.owner}/${repo.name}/issues`,
        { title, body, add_to_board: addToBoard })
      // Land on the board when that is where the work was just queued up.
      navigate(issue.card_number
        ? `/${repo.owner}/${repo.name}/board`
        : `/${repo.owner}/${repo.name}/issues/${issue.number}`)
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
            onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="b">Description</label>
          <textarea id="b" className="textarea" value={body} placeholder="Markdown is supported"
            onChange={(e) => setBody(e.target.value)} />
        </div>
        {mine && (
          <div className="checkline">
            <input id="board" type="checkbox" checked={addToBoard}
              onChange={(e) => setAddToBoard(e.target.checked)} />
            <label htmlFor="board" className="body">
              <b>Add to the board</b>
              <span>Drops a linked card in Backlog so you can plan it without
                retyping it. Move it to Ready to hand it to an agent.</span>
            </label>
          </div>
        )}


        <button className="btn primary" disabled={busy || !title}>
          {busy ? <Spinner /> : addToBoard ? 'Open issue and add to board' : 'Open issue'}
        </button>
      </div>
    </form>
  )
}
