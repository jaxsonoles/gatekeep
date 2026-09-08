import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../../lib/api'
import { useRepo } from '../../components/RepoLayout'
import { Alert, CopyField, Icon, Spinner } from '../../components/ui'

export function RepoSettingsPage() {
  const { repo, reload } = useRepo()
  const navigate = useNavigate()
  const [description, setDescription] = useState(repo.description)
  const [isPrivate, setIsPrivate] = useState(repo.is_private)
  const [defaultBranch, setDefaultBranch] = useState(repo.default_branch)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  const cloneUrl = `${window.location.origin}/git/${repo.owner}/${repo.name}.git`

  async function save() {
    setBusy(true); setError(null); setSaved(false)
    try {
      await api.patch(`/api/repos/${repo.owner}/${repo.name}`, {
        description, is_private: isPrivate, default_branch: defaultBranch,
      })
      setSaved(true)
      reload()
    } catch (e: any) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  async function destroy() {
    const typed = prompt(`This deletes the repository and its git data permanently.\n\nType "${repo.name}" to confirm.`)
    if (typed !== repo.name) return
    try {
      await api.del(`/api/repos/${repo.owner}/${repo.name}`)
      navigate('/')
    } catch (e: any) { setError(e.message) }
  }

  return (
    <div className="stack" style={{ maxWidth: 720 }}>
      <div className="panel">
        <div className="panel-head"><b>Clone this repository</b></div>
        <div className="panel-body">
          <CopyField value={cloneUrl} />
          <p className="hint" style={{ marginTop: 8, marginBottom: 0 }}>
            Push with your username and password, or with an agent token as the password.
          </p>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><b>General</b></div>
        <div className="panel-body">
          {error && <Alert>{error}</Alert>}
          {saved && <Alert kind="ok">Saved.</Alert>}

          <div className="field">
            <label htmlFor="d">Description</label>
            <input id="d" className="input" value={description}
              onChange={(e) => { setDescription(e.target.value); setSaved(false) }} />
          </div>

          <div className="field">
            <label htmlFor="db">Default branch</label>
            <select id="db" className="select mono" value={defaultBranch}
              onChange={(e) => { setDefaultBranch(e.target.value); setSaved(false) }}>
              {(repo.branches ?? []).map((b) => <option key={b.name} value={b.name}>{b.name}</option>)}
            </select>
            <span className="hint">Moves HEAD in the bare repo, so fresh clones check this out.</span>
          </div>

          <div className="checkline">
            <input id="pv" type="checkbox" checked={isPrivate}
              onChange={(e) => { setIsPrivate(e.target.checked); setSaved(false) }} />
            <label htmlFor="pv" className="body">
              <b>Private</b>
              <span>Only you and your tokens can read it. Otherwise every account on this gitit can.</span>
            </label>
          </div>

          <button className="btn primary" onClick={save} disabled={busy}>
            {busy ? <Spinner /> : 'Save changes'}
          </button>
        </div>
      </div>

      <div className="panel" style={{ borderColor: 'rgba(248,113,113,.35)' }}>
        <div className="panel-head" style={{ color: 'var(--red)' }}>
          <Icon name="x" size={13} /> <b>Danger zone</b>
        </div>
        <div className="panel-body row wrap">
          <div className="grow">
            <b className="tiny">Delete this repository</b>
            <div className="hint">
              Removes the database record and the bare repo on disk. There is no undo.
            </div>
          </div>
          <button className="btn danger" onClick={destroy}>Delete repository</button>
        </div>
      </div>
    </div>
  )
}
