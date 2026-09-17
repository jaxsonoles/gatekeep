import { useState } from 'react'
import { Deploy, Repo, api } from '../lib/api'
import { usePinGate } from '../lib/pin'
import { Icon, Spinner } from './ui'

/** The owner's switch, in the repository head. On asks for the PIN: it runs a
 *  command on this server and opens a port every device on the tailnet can
 *  reach without signing in. Off is one press. When the server says why it
 *  cannot be turned on, the switch is disabled with that sentence as its title
 *  rather than a button that 409s. */
export function DeploySwitch({ repo, onChange }: { repo: Repo; onChange: () => void }) {
  const { withPin } = usePinGate()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const state = repo.deploy
  if (!state) return null
  const path = `/api/repos/${repo.owner}/${repo.name}/deploy`
  const blocked = !state.enabled && !!state.reason

  async function flip(on: boolean) {
    setBusy(true); setError(null)
    try {
      if (on) {
        const next = await withPin(
          'Deploy this repository to the tailnet. Its default branch will run on this server, and every device on the tailnet can open it without signing in.',
          (pin) => api.put<Deploy>(path, { enabled: true }, { pin }))
        if (!next) return
      } else {
        await api.put<Deploy>(path, { enabled: false })
      }
      onChange()
    } catch (e: any) {
      setError(e.message ?? String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <span className="row" style={{ gap: 8 }}>
      <label className={`checkline${blocked ? ' faint' : ''}`}
        style={{ margin: 0, alignItems: 'center' }}
        title={blocked ? state.reason ?? undefined : state.enabled
          ? 'Turn off: stops the app and takes it off the tailnet'
          : 'Runs the default branch on this server for every device on the tailnet'}>
        <input type="checkbox" checked={state.enabled} disabled={busy || blocked}
          onChange={(e) => void flip(e.target.checked)} />
        <span className="body tiny">
          {busy ? <Spinner /> : <Icon name="globe" size={12} />} Deploy to tailnet
        </span>
      </label>
      {error && <span className="tiny" style={{ color: 'var(--attention)' }}>{error}</span>}
    </span>
  )
}
