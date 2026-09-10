import { NavLink, Outlet, useLocation, useOutletContext, useParams, useSearchParams } from 'react-router-dom'
import { Fragment } from 'react'
import { api, Repo } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { bytes } from '../lib/format'
import { useSession } from '../lib/session'
import { TopBar } from './Layout'

import { Alert, Dropdown, Icon, Loading } from './ui'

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

interface MoreTab {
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
  const { pathname } = useLocation()
  const [params, setParams] = useSearchParams()

  const { data, error, loading, reload } =
    useAsync(() => api.get<Repo>(`/api/repos/${owner}/${name}`), [owner, name])

  // Before the repo loads there are no tabs to draw, so the bar says which repo
  // is on its way instead.
  const crumb = <><span>{owner}</span><span className="sep">/</span><b>{name}</b></>

  if (loading) return <><TopBar context={crumb} /><Loading /></>
  if (error || !data) {
    return (
      <>
        <TopBar context={crumb} />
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

  // The rail is capped by the width of the bar, so the tabs a visitor reads —
  // the repo's own contents — stay in it and the rest lives one click away.
  // The trigger wears the active section's own icon while you are inside it,
  // which is how a page behind the menu still says where you are.
  const more: MoreTab[] = [
    { slug: 'branches', icon: 'branch', label: 'Branches', to: `${base}/branches`,
      count: data.branches?.length ?? 0 },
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
  const here = more.find((tab) => pathname.startsWith(`${base}/${tab.slug}`))

  return (
    <div className="shell">
      <TopBar tabs={
        <div className="rail-wrap">
          <nav className="rail inbar">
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
          </nav>
          <Dropdown align="right"
            trigger={(toggle, open) => (
              <button className={`more${open || here ? ' active' : ''}`} onClick={toggle}
                aria-expanded={open} aria-label={here?.label ?? 'More'} title={here?.label ?? 'More'}>
                <Icon name={here?.icon ?? 'kebab'} />
              </button>
            )}>
            {(close) => more.map((tab) => (
              <Fragment key={tab.slug}>
                {tab.divider && <div className="menu-divider" />}
                <NavLink to={tab.to} className="menu-item" onClick={close}>
                  <Icon name={tab.icon} /> {tab.label}
                  {tab.count !== undefined && <span className="count">{tab.count}</span>}
                </NavLink>
              </Fragment>
            ))}
          </Dropdown>
        </div>
      } />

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
            </div>
            {data.description && <p className="repo-desc">{data.description}</p>}
          </div>
          <div className="repo-stats">
            <span><Icon name="commit" size={14} /> {data.commit_count ?? 0} commits</span>
            <span><Icon name="branch" size={14} /> {data.branches?.length ?? 0} branches</span>
            <span>{bytes(data.size_bytes)}</span>
          </div>
        </div>

      </div>

      <div className="repo-layout">
        <main style={{ minWidth: 0 }}>
          <Outlet context={{ repo: data, ref, setRef, reload, mine } satisfies RepoContext} />

        </main>
      </div>
    </div>
  )
}
