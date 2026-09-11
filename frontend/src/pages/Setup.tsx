import { useCallback, useState } from 'react'
import { ClaudeState } from '../lib/api'
import { useSession } from '../lib/session'
import { ClaudeConnect } from '../components/ClaudeConnect'
import { Mark } from '../components/ui'

/** Straight after signing in, while this account's Claude Code is not ready.
 *  Skipping is allowed — you can still plan on the board — but a run dispatched
 *  from an account that is not connected fails at once and says why. */
export function SetupPage({ onDone }: { onDone: () => void }) {
  const { user, host, logout } = useSession()
  const [ready, setReady] = useState(false)
  const seen = useCallback((s: ClaudeState) => setReady(!!s.status?.ready), [])

  return (
    <div className="signin setup">
      <span className="wordmark"><Mark /></span>
      <h1>Connect your agent</h1>
      <p className="setup-lede">
        Signed in as <b>{user?.os_user ?? user?.username}</b> on <b>{host}</b>.
        Agents you run from gatekeep use this account's own Claude Code, so it needs
        to be installed and signed in here.
      </p>
      <div className="setup-body">
        <ClaudeConnect onState={seen} />
      </div>
      <div className="setup-actions">
        <button className="btn" onClick={() => void logout()}>Sign out</button>
        <span className="grow" />
        {ready
          ? <button className="btn primary" onClick={onDone}>Continue to gatekeep</button>
          : <button className="btn" onClick={onDone}>Skip for now</button>}
      </div>
    </div>
  )
}
