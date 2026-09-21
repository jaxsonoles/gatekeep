import { Link, NavLink, Outlet, useNavigate } from 'react-router-dom'
import { useState } from 'react'
import { useSession } from '../lib/session'
import { useTheme, Theme } from '../lib/theme'
import { Avatar, Dropdown, Icon, Mark } from './ui'

const THEMES: { id: Theme; label: string; icon: string }[] = [
  { id: 'system', label: 'System', icon: 'monitor' },
  { id: 'light', label: 'Light', icon: 'sun' },
  { id: 'dark', label: 'Dark', icon: 'moon' },
]

/** The global header, identical on every screen. gatekeep's own sections ride in
 *  the bar itself; a repo's tabs live in its head instead, so Community and
 *  Agents stay one click away from inside a repo. */
export function TopBar() {
  const { user, worker, logout } = useSession()
  const navigate = useNavigate()
  const [q, setQ] = useState('')
  const [theme, setTheme] = useTheme()

  return (
    <header className="topbar">
      <Link to="/" className="wordmark" title="Home">
        <Mark eyes={false} />gatekeep
      </Link>
      <GlobalTabs />
      <span className="spacer" />
      <form
        className="searchbox"
        onSubmit={(e) => { e.preventDefault(); navigate(`/?q=${encodeURIComponent(q)}`) }}
      >
        <Icon name="search" size={16} />
        <input placeholder="Search repositories" value={q}
          onChange={(e) => setQ(e.target.value)} />
      </form>
      {user && (
        <span className={`worker-state${worker ? ' on' : ''}`}
          title={worker
            ? 'The worker is running — a dispatched card starts straight away'
            : 'The worker is off — dispatched cards queue until it starts'}>
          <span className="lamp" />worker {worker ? 'on' : 'off'}
        </span>
      )}
      <Link to="/new" className="btn" title="New app or repository">
        <Icon name="plus" size={16} /> New
      </Link>
      {user && (
        <Dropdown align="right" width={260}
          trigger={(toggle) => (
            <button className="avatar-btn" onClick={toggle} title={`Signed in as ${user.username}`}>
              <Avatar name={user.username} size="lg" />
            </button>
          )}>
          {(close) => (
            <>
              <div className="menu-heading">Signed in as <b>{user.username}</b></div>
              <div className="menu-divider" />
              <Link to="/account" className="menu-item" onClick={close}>
                <Icon name="person" /> Your account
              </Link>
              {user.is_admin && (
                <Link to="/server" className="menu-item" onClick={close}>
                  <Icon name="settings" /> Server settings
                </Link>
              )}
              <Link to="/guide" className="menu-item" onClick={close}>
                <Icon name="book" /> Guide
              </Link>
              <div className="menu-divider" />
              <div className="menu-row">
                <span>Theme</span>
                <span className="segmented" role="radiogroup" aria-label="Theme">
                  {THEMES.map((t) => (
                    <button key={t.id} className={theme === t.id ? 'on' : ''} title={t.label}
                      role="radio" aria-checked={theme === t.id}
                      onClick={() => setTheme(t.id)}>
                      <Icon name={t.icon} size={14} />
                    </button>
                  ))}
                </span>
              </div>
              <div className="menu-divider" />
              <button className="menu-item" onClick={() => { close(); void logout() }}>
                <Icon name="logout" /> Sign out
              </button>
            </>
          )}
        </Dropdown>
      )}
    </header>
  )
}

function GlobalTabs() {
  const { user } = useSession()
  return (
    <nav className="rail inbar">
      <NavLink to="/" end><Icon name="repo" /> Repositories</NavLink>
      <NavLink to="/community"><Icon name="globe" /> Community</NavLink>
      <NavLink to="/agents"><Icon name="agent" /> Agents</NavLink>
      <NavLink to="/roles"><Icon name="role" /> Roles</NavLink>
      <NavLink to="/runs"><Icon name="run" /> Runs</NavLink>
      <NavLink to="/automations"><Icon name="clock" /> Automations</NavLink>
      <NavLink to="/server-agent"><Icon name="monitor" /> Server agent</NavLink>
      {user?.is_admin && <NavLink to="/people"><Icon name="people" /> People</NavLink>}
    </nav>
  )
}

export function Layout() {
  return (
    <div className="shell">
      <TopBar />
      <div className="page"><Outlet /></div>
    </div>
  )
}
