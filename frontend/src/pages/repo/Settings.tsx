import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../../lib/api'
import { usePinGate } from '../../lib/pin'
import { useRepo } from '../../components/RepoLayout'
import { Alert, CopyField, Icon, Spinner } from '../../components/ui'

export function RepoSettingsPage() {
  const { repo, reload } = useRepo()
  const navigate = useNavigate()
  const { withPin } = usePinGate()
  const [description, setDescription] = useState(repo.description)
  const [isPrivate, setIsPrivate] = useState(repo.is_private)
  const [defaultBranch, setDefaultBranch] = useState(repo.default_branch)
  const [published, setPublished] = useState(repo.published)
  const [topics, setTopics] = useState(repo.topics.join(', '))
  const [pubBusy, setPubBusy] = useState(false)
  const [pubSaved, setPubSaved] = useState(false)
  const [setupPublished, setSetupPublished] = useState(repo.setup_published ?? false)
  const [setupTopics, setSetupTopics] = useState((repo.setup_topics ?? []).join(', '))
  const [setupBusy, setSetupBusy] = useState(false)
  const [setupSaved, setSetupSaved] = useState(false)

  // Its own publish, like the repo's: this one shows the stage roles'
  // instructions to every account here and lets them copy the pipeline.
  async function saveSetupPublish() {
    setSetupBusy(true); setError(null); setSetupSaved(false)
    try {
      await api.put(`/api/setups/${repo.owner}/${repo.name}/publish`, {
        published: setupPublished,
        topics: setupTopics.split(',').map((t) => t.trim()).filter(Boolean),
      })
      setSetupSaved(true)
      reload()
    } catch (e: any) {
      setError(e.message)
    } finally {
      setSetupBusy(false)
    }
  }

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

  async function savePublish() {
    setPubBusy(true); setError(null); setPubSaved(false)
    try {
      const got = await api.put<typeof repo>(`/api/repos/${repo.owner}/${repo.name}/publish`, {
        published, topics: topics.split(',').map((t) => t.trim()).filter(Boolean),
      })
      setTopics(got.topics.join(', '))
      setPubSaved(true)
      reload()
    } catch (e: any) {
      setError(e.message)
    } finally {
      setPubBusy(false)
    }
  }

  async function destroy() {

    const typed = prompt(`This deletes the repository and its git data permanently.\n\nType "${repo.name}" to confirm.`)
    if (typed !== repo.name) return
    try {
      // Typing the name says you mean it; the PIN says it is you.
      const done = await withPin(`Delete ${repo.owner}/${repo.name} and its git data for good.`,
        (pin) => api.del(`/api/repos/${repo.owner}/${repo.name}`, { pin }).then(() => true))
      if (done) navigate('/')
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
              <span>Only you and your tokens can read it. Otherwise every account on this gatekeep can.</span>
            </label>
          </div>

          <button className="btn primary" onClick={save} disabled={busy}>
            {busy ? <Spinner /> : 'Save changes'}
          </button>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><Icon name="star" size={13} /> <b>Community Tools</b></div>
        <div className="panel-body">
          {pubSaved && (
            <Alert kind="ok">
              {published
                ? 'Published. It is listed in Community Tools for the other accounts on this gatekeep — your own repos are never listed back to you there, so the catalog looks unchanged from here.'
                : 'Unlisted. It is out of Community Tools; every account on this gatekeep can still read it.'}
            </Alert>
          )}
          <div className="checkline">
            <input id="pub" type="checkbox" checked={published} disabled={repo.is_private}
              onChange={(e) => { setPublished(e.target.checked); setPubSaved(false) }} />
            <label htmlFor="pub" className="body">
              <b>Publish to Community Tools</b>
              <span>
                {repo.is_private
                  ? 'A private repository cannot be published — make it internal first.'
                  : 'Lists it for everyone on this gatekeep as a tool worth trying. Every account can already read it; this says you meant them to.'}
              </span>
            </label>
          </div>
          <div className="field">
            <label htmlFor="tp">Topics</label>
            <input id="tp" className="input mono" value={topics} placeholder="cli, telegram, home-server"
              onChange={(e) => { setTopics(e.target.value); setPubSaved(false) }} />
            <span className="hint">
              Comma-separated, up to eight. Lowercase letters, digits and dashes — anything else is dropped.
            </span>
          </div>
          <button className="btn primary" onClick={savePublish} disabled={pubBusy}>
            {pubBusy ? <Spinner /> : 'Save'}
          </button>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><Icon name="board" size={13} /> <b>Share the setup</b></div>
        <div className="panel-body">
          {setupSaved && (
            <Alert kind="ok">
              {setupPublished
                ? 'Listed under Setups in Community Tools. Others can read the roles on your stages and copy the pipeline onto a repository of theirs.'
                : 'Unlisted. Your pipeline is yours again.'}
            </Alert>
          )}
          <div className="checkline">
            <input id="setup-pub" type="checkbox" checked={setupPublished} disabled={repo.is_private}
              onChange={(e) => { setSetupPublished(e.target.checked); setSetupSaved(false) }} />
            <label htmlFor="setup-pub" className="body">
              <b>Publish the pipeline as a Setup</b>
              <span>
                {repo.is_private
                  ? 'A private repository’s setup cannot be published — make it internal first.'
                  : 'Shares the board’s columns, the roles behind each stage with their instructions, the notes for agents and the monthly budget. Never the setup, verify or start commands. What others take is a copy, with the roles closed.'}
              </span>
            </label>
          </div>
          <div className="field">
            <label htmlFor="setup-tp">Topics</label>
            <input id="setup-tp" className="input mono" value={setupTopics} placeholder="python, fastapi, tdd"
              onChange={(e) => { setSetupTopics(e.target.value); setSetupSaved(false) }} />
          </div>
          <button className="btn primary" onClick={saveSetupPublish} disabled={setupBusy}>
            {setupBusy ? <Spinner /> : 'Save'}
          </button>
        </div>
      </div>

      <div className="panel danger-zone">
        <div className="panel-head">
          <Icon name="alert" /> <b>Danger zone</b>
        </div>

        <div className="panel-body row wrap">
          <div className="grow">
            <b>Delete this repository</b>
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
