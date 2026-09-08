import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import { useState } from 'react'
import { useSession } from '../lib/session'
import { Avatar, Icon } from './ui'

export function TopBar() {
  const { user, worker, logout } = useSession()
  const navigate = useNavigate()
  const [q, setQ] = useState('')

  return (
    <header className="topbar">
      <NavLink to="/" className="wordmark">
        <span className="mark" />gitit
      </NavLink>
      <nav>
        <NavLink to="/" end>Repositories</NavLink>
        <NavLink to="/community">Community</NavLink>

        <NavLink to="/agents">Agents</NavLink>
        <NavLink to="/roles">Roles</NavLink>
        <NavLink to="/runs">Runs</NavLink>
        {user?.is_admin && <NavLink to="/people">People</NavLink>}
      </nav>

      <span className="spacer" />
      <form
        className="searchbox"
        onSubmit={(e) => { e.preventDefault(); navigate(`/?q=${encodeURIComponent(q)}`) }}
      >
        <Icon name="search" size={14} />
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
      <NavLink to="/new" className="btn primary">
        <Icon name="plus" size={14} /> New
      </NavLink>
      {user && (
        <>
          <NavLink to="/account" className="btn ghost" title={`Signed in as ${user.username}`}>
            <Avatar name={user.username} size="sm" />
          </NavLink>
          <button className="btn ghost" onClick={() => void logout()} title="Sign out">
            <Icon name="logout" size={14} />
          </button>
        </>
      )}

    </header>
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
