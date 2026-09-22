import { NavLink, Outlet, useLocation, useNavigate, useOutletContext, useParams, useSearchParams } from 'react-router-dom'
import { Fragment, useEffect, useState } from 'react'
import { api, Repo } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { bytes } from '../lib/format'
import { useSession } from '../lib/session'
import { TopBar } from './Layout'
import { DeploySwitch } from './DeploySwitch'

import { Alert, Icon, Loading, Spinner } from './ui'

export interface RepoContext {
  repo: Repo
  /** Active ref. Refs live in ?ref= so branch names with slashes stay unambiguous. */
  ref: string
  setRef: (ref: string) => void
  reload: () => void
  /** Whether the signed-in user owns this repo. Cosmetic — the server is the
   *  gate — but it decides which controls are worth drawing for a visitor. */
  mine: boolean
}


export const useRepo = () => useOutletContext<RepoContext>()

interface Tab {
  slug: string
  icon: string
  label: string
  to: string
  count?: number
  divider?: boolean
}

export function RepoLayout() {
  const { owner, repo: name } = useParams()
  const { user } = useSession()
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  // What creating the repository could not do, said once: the New page hands
  // it over in the navigation state, and it is cleared so a refresh is quiet.
  const [note, setNote] = useState<string | null>(
    () => (location.state as { note?: string } | null)?.note ?? null)
  useEffect(() => {
    if ((location.state as { note?: string } | null)?.note) {
      navigate(location.pathname + location.search, { replace: true, state: null })
    }
  }, [location.state, location.pathname, location.search, navigate])

  const { data, error, loading, reload } =
    useAsync(() => api.get<Repo>(`/api/repos/${owner}/${name}`), [owner, name])

  // Only while a deployment is booting: the head should turn into an Open
  // button on its own, and a finished state is static.
  const deploying = data?.deploy?.enabled && data.deploy.status === 'starting'
  useEffect(() => {
    if (!deploying) return
    const t = setInterval(reload, 3000)
    return () => clearInterval(t)
  }, [deploying, reload])

  if (loading && !data) return <><TopBar /><Loading /></>
  if (error || !data) {
    return (
      <>
        <TopBar />
        <div className="page page-narrow"><Alert>{error ?? 'Repository not found'}</Alert></div>
      </>
    )
  }

  const ref = params.get('ref') || data.default_branch
  const setRef = (next: string) => {
    const p = new URLSearchParams(params)
    if (next === data.default_branch) p.delete('ref')
    else p.set('ref', next)
    setParams(p)
  }

  const mine = user?.username === data.owner
  const base = `/${data.owner}/${data.name}`

  const withRef = (path: string) =>
    ref === data.default_branch ? path : `${path}?ref=${encodeURIComponent(ref)}`

  // Past the repo's own contents, a divider sets off what the owner does with
  // agents, so the row still reads as two groups without a menu to hide one in.
  // Branches is not among them: it is reached from the count in the head, which
  // is what lets the whole row fit the grid.
  const tabs: Tab[] = [
    ...(mine && data.is_app
      ? [{ slug: 'app', icon: 'globe', label: 'App', to: `${base}/app` }]
      : []),
    ...(mine || data.can_quick_start
      ? [{ slug: 'preview', icon: 'preview', label: mine ? 'Preview' : 'Quick start',
           to: withRef(`${base}/preview`) }]
      : []),
    ...(mine
      ? [
          { slug: 'ask', icon: 'ask', label: 'Ask', to: `${base}/ask`, divider: true },
          // Only while the repo has no commits. Planning is a setup-time act,
          // and one with history has been set up already — by this or by hand.
          ...(data.empty
            ? [{ slug: 'plan', icon: 'board', label: 'Plan', to: `${base}/plan` }]
            : []),
          { slug: 'runs', icon: 'run', label: 'Runs', to: `${base}/runs` },
          { slug: 'agents', icon: 'agent', label: 'Agents', to: `${base}/agents` },
          { slug: 'audit', icon: 'shield', label: 'Audit', to: `${base}/audit` },
          { slug: 'settings', icon: 'settings', label: 'Settings', to: `${base}/settings` },
        ]
      : []),
  ]

  return (
    <div className="shell">
      <TopBar />

      <div className="repo-head">
        <div className="repo-head-inner">
          <div className="grow" style={{ minWidth: 0 }}>
            <div className="row wrap">
              <h1 className="repo-title">
                <Icon name={data.is_private ? 'lock' : 'repo'} />
                <span className="owner">{data.owner}</span>
                <span className="slash">/</span>
                <NavLink to={base}>{data.name}</NavLink>
              </h1>
              <span className="badge plain">{data.is_private ? 'Private' : 'Internal'}</span>
              {data.agent_approval && (
                <span className="badge amber" title="Agent runs against this repo wait for your approval">
                  <Icon name="shield" /> approval gate
                </span>
              )}
              {!data.agent_write && (
                <span className="badge plain" title="Agent tokens cannot push here">
                  agent writes off
                </span>
              )}
              {mine && !data.verify_cmd && (
                <NavLink to={`${base}/agents`} className="badge amber"
                  title="No verify command: a run reaches Review on the agent's word alone. Set one under Agents.">
                  <Icon name="x" /> no check
                </NavLink>
              )}
              {mine && data.deploy && <DeploySwitch repo={data} onChange={reload} />}
            </div>
            {data.description && <p className="repo-desc">{data.description}</p>}
          </div>
          <div className="repo-stats">
            {/* For anyone who can read the repo: the app itself, in a tab.
                Only while it is running — the server sends no URL otherwise. */}
            {data.deploy?.url && (
              <a className="btn primary sm" href={data.deploy.url} target="_blank" rel="noreferrer"
                title={`Open ${data.deploy.url}`}>
                <Icon name="globe" size={12} /> Open
              </a>
            )}
            {deploying && (
              <span className="tiny faint"><Spinner /> deploying</span>
            )}
            <NavLink to={withRef(`${base}/commits`)}>
              <Icon name="commit" size={14} /> {data.commit_count ?? 0} commits
            </NavLink>
            <NavLink to={`${base}/branches`}>
              <Icon name="branch" size={14} /> {data.branches?.length ?? 0} branches
            </NavLink>
            <span>{bytes(data.size_bytes)}</span>
          </div>
        </div>

        <nav className="rail">
          <NavLink to={base} end><Icon name="code" /> Code</NavLink>
          <NavLink to={withRef(`${base}/commits`)}><Icon name="history" /> Commits</NavLink>
          <NavLink to={`${base}/issues`}>
            <Icon name="issue-open" /> Issues
            <span className="count">{data.open_issues}</span>
          </NavLink>
          <NavLink to={`${base}/pulls`}>
            <Icon name="pull" /> Pull requests
            <span className="count">{data.open_pulls}</span>
          </NavLink>
          <NavLink to={`${base}/board`}>
            <Icon name="board" /> Board
            <span className="count">{data.card_count ?? 0}</span>
          </NavLink>
          {tabs.map((tab) => (
            <Fragment key={tab.slug}>
              {tab.divider && <span className="rail-divider" />}
              <NavLink to={tab.to}>
                <Icon name={tab.icon} /> {tab.label}
                {tab.count !== undefined && <span className="count">{tab.count}</span>}
              </NavLink>
            </Fragment>
          ))}
        </nav>
      </div>

      <div className="repo-layout">
        <main style={{ minWidth: 0 }}>
          {note && (
            <div className="row" style={{ marginBottom: 16, gap: 8, alignItems: 'flex-start' }}>
              <div className="grow"><Alert>{note}</Alert></div>
              <button className="btn sm" onClick={() => setNote(null)} title="Dismiss">
                <Icon name="x" size={12} />
              </button>
            </div>
          )}
          <Outlet context={{ repo: data, ref, setRef, reload, mine } satisfies RepoContext} />

        </main>
      </div>
    </div>
  )
}
