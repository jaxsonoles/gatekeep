import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import { useState } from 'react'
import { useSession } from '../lib/session'
import { Avatar, Icon } from './ui'

export function TopBar() {
  const { user, logout } = useSession()
  const navigate = useNavigate()
  const [q, setQ] = useState('')

  return (
    <header className="topbar">
      <NavLink to="/" className="wordmark">
        git<span className="dot">·</span>it
      </NavLink>
      <nav>
        <NavLink to="/" end>Repositories</NavLink>
        <NavLink to="/agents">Agents</NavLink>
        <NavLink to="/roles">Roles</NavLink>
        <NavLink to="/runs">Runs</NavLink>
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
      <NavLink to="/new" className="btn primary">
        <Icon name="plus" size={14} /> New
      </NavLink>
      {user && (
        <button className="btn ghost" onClick={() => void logout()} title={`Sign out ${user.username}`}>
          <Avatar name={user.username} size="sm" />
        </button>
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
