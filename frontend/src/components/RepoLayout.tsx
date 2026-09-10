import { NavLink, Outlet, useOutletContext, useParams, useSearchParams } from 'react-router-dom'
import { api, Repo } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { bytes } from '../lib/format'
import { useSession } from '../lib/session'
import { TopBar } from './Layout'

import { Alert, Icon, Loading } from './ui'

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

export function RepoLayout() {
  const { owner, repo: name } = useParams()
  const { user } = useSession()
  const [params, setParams] = useSearchParams()

  const { data, error, loading, reload } =
    useAsync(() => api.get<Repo>(`/api/repos/${owner}/${name}`), [owner, name])

  if (loading) return <><TopBar /><Loading /></>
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

  return (
    <div className="shell">
      <TopBar context={
        <>
          <span>{data.owner}</span>
          <span className="sep">/</span>
          <NavLink to={base}><b>{data.name}</b></NavLink>
        </>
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

        <nav className="rail">
          <NavLink to={base} end><Icon name="code" /> Code</NavLink>
          <NavLink to={withRef(`${base}/commits`)}><Icon name="history" /> Commits</NavLink>
          <NavLink to={`${base}/branches`}>
            <Icon name="branch" /> Branches
            <span className="count">{data.branches?.length ?? 0}</span>
          </NavLink>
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
          {!mine && data.can_quick_start && (
            <NavLink to={withRef(`${base}/preview`)}><Icon name="preview" /> Quick start</NavLink>
          )}
          <NavLink to={`${base}/ask`}><Icon name="ask" /> Ask</NavLink>
          {mine && data.empty && (
            <NavLink to={`${base}/plan`}><Icon name="board" /> Plan</NavLink>
          )}
          {mine && <>
            <NavLink to={withRef(`${base}/preview`)}><Icon name="preview" /> Preview</NavLink>

            <NavLink to={`${base}/runs`}><Icon name="run" /> Runs</NavLink>
            <NavLink to={`${base}/agents`}><Icon name="agent" /> Agents</NavLink>
            <NavLink to={`${base}/audit`}><Icon name="shield" /> Audit</NavLink>
            <NavLink to={`${base}/settings`}><Icon name="settings" /> Settings</NavLink>
          </>}
        </nav>

      </div>

      <div className="repo-layout">
        <main style={{ minWidth: 0 }}>
          <Outlet context={{ repo: data, ref, setRef, reload, mine } satisfies RepoContext} />

        </main>
      </div>
    </div>
  )
}
