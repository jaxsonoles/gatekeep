import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useCallback, useState } from 'react'
import { useSession } from '../lib/session'
import { useTheme, Theme } from '../lib/theme'
import { Avatar, Dropdown, Icon, Mark, Sheet } from './ui'

const THEMES: { id: Theme; label: string; icon: string }[] = [
  { id: 'system', label: 'System', icon: 'monitor' },
  { id: 'light', label: 'Light', icon: 'sun' },
  { id: 'dark', label: 'Dark', icon: 'moon' },
]

interface Section { to: string; icon: string; label: string; short?: string; end?: boolean }

/** gatekeep's own sections, in the order the bar shows them. The first four
 *  are the phone's tab bar; everything after them is under More. */
function useSections(): Section[] {
  const { user } = useSession()
  return [
    { to: '/', icon: 'repo', label: 'Repositories', short: 'Repos', end: true },
    { to: '/runs', icon: 'run', label: 'Runs' },
    { to: '/agents', icon: 'agent', label: 'Agents' },
    { to: '/automations', icon: 'clock', label: 'Automations', short: 'Automate' },
    { to: '/community', icon: 'globe', label: 'Community' },
    { to: '/roles', icon: 'role', label: 'Roles' },
    { to: '/server-agent', icon: 'monitor', label: 'Server agent' },
    ...(user?.is_admin ? [{ to: '/people', icon: 'people', label: 'People' }] : []),
  ]
}
const TAB_BAR = 4

/** The global header, identical on every screen. gatekeep's own sections ride in
 *  the bar itself; a repo's tabs live in its head instead, so Community and
 *  Agents stay one click away from inside a repo. */
export function TopBar() {
  const { user, worker, logout } = useSession()
  const navigate = useNavigate()
  const [q, setQ] = useState('')
  const [theme, setTheme] = useTheme()

  return (
    <>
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
          <Icon name="plus" size={16} /> <span className="btn-label">New</span>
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
      {user && <TabBar />}
    </>
  )
}

// The desktop order predates the phone's, and people know where things are.
const BAR_ORDER = ['/', '/community', '/agents', '/roles', '/runs', '/automations', '/server-agent', '/people']

function GlobalTabs() {
  const sections = useSections()
  const ordered = BAR_ORDER.flatMap((to) => sections.filter((s) => s.to === to))
  return (
    <nav className="rail inbar">
      {ordered.map((s) => (
        <NavLink key={s.to} to={s.to} end={s.end}><Icon name={s.icon} /> {s.label}</NavLink>
      ))}
    </nav>
  )
}

/** A phone's way round gatekeep: four sections under the thumb, the rest and
 *  the account under More. Above the phone breakpoint it is not drawn, and
 *  the bar's own row of sections does this job. */
function TabBar() {
  const sections = useSections()
  const { pathname } = useLocation()
  const [more, setMore] = useState(false)
  const close = useCallback(() => setMore(false), [])
  const overflow = sections.slice(TAB_BAR)
  // More lights up for the section it is hiding, so the bar still says where
  // you are when that is Roles or Community.
  const under = (to: string) => pathname === to || pathname.startsWith(`${to}/`)
  const inMore = overflow.some((s) => under(s.to)) || ['/account', '/server', '/guide'].some(under)
  // Anything that is not a section of its own is a repository, or New.
  const inRepos = !inMore && !sections.slice(1).some((s) => under(s.to))

  return (
    <>
      <nav className="tabbar" aria-label="Sections">
        {sections.slice(0, TAB_BAR).map((s, i) => (
          <NavLink key={s.to} to={s.to} end={s.end}
            className={({ isActive }) => (isActive || (i === 0 && inRepos) ? 'active' : '')}>
            <Icon name={s.icon} size={22} /><span>{s.short ?? s.label}</span>
          </NavLink>
        ))}
        <button className={inMore || more ? 'active' : ''} onClick={() => setMore(true)}
          aria-haspopup="dialog" aria-expanded={more}>
          <Icon name="menu" size={22} /><span>More</span>
        </button>
      </nav>
      <Sheet open={more} onClose={close} title="gatekeep">
        <MoreMenu sections={overflow} />
      </Sheet>
    </>
  )
}

function MoreMenu({ sections }: { sections: Section[] }) {
  const { user, worker, logout } = useSession()
  const navigate = useNavigate()
  const [q, setQ] = useState('')
  const [theme, setTheme] = useTheme()
  return (
    <>
      <form className="searchbox sheet-search"
        onSubmit={(e) => { e.preventDefault(); navigate(`/?q=${encodeURIComponent(q)}`) }}>
        <Icon name="search" size={16} />
        <input placeholder="Search repositories" value={q} enterKeyHint="search"
          onChange={(e) => setQ(e.target.value)} />
      </form>
      <div className="sheet-grid">
        {sections.map((s) => (
          <NavLink key={s.to} to={s.to} end={s.end} className="sheet-tile">
            <Icon name={s.icon} size={20} /><span>{s.label}</span>
          </NavLink>
        ))}
      </div>
      <div className="sheet-list">
        <div className={`sheet-row worker-state${worker ? ' on' : ''}`}>
          <span className="lamp" />The worker is {worker ? 'on' : 'off'}
          <span className="faint">{worker ? 'dispatched cards start' : 'dispatched cards wait'}</span>
        </div>
        <Link to="/account" className="sheet-row"><Icon name="person" /> Your account
          <span className="faint">{user?.username}</span></Link>
        {user?.is_admin && (
          <Link to="/server" className="sheet-row"><Icon name="settings" /> Server settings</Link>
        )}
        <Link to="/guide" className="sheet-row"><Icon name="book" /> Guide</Link>
        <div className="sheet-row">
          <span>Theme</span>
          <span className="segmented" role="radiogroup" aria-label="Theme">
            {THEMES.map((t) => (
              <button key={t.id} className={theme === t.id ? 'on' : ''}
                role="radio" aria-checked={theme === t.id}
                onClick={() => setTheme(t.id)}>
                <Icon name={t.icon} size={14} /> {t.label}
              </button>
            ))}
          </span>
        </div>
        <button className="sheet-row" onClick={() => void logout()}>
          <Icon name="logout" /> Sign out
        </button>
      </div>
    </>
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
