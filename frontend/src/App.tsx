import { useEffect, useState } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { api, ClaudeState } from './lib/api'
import { useSession } from './lib/session'
import { loginFor, safeNext } from './lib/next'
import { Layout } from './components/Layout'
import { RepoLayout } from './components/RepoLayout'
import { Loading } from './components/ui'

import { LoginPage } from './pages/Login'
import { SetupPage } from './pages/Setup'
import { DashboardPage } from './pages/Dashboard'
import { NewRepoPage } from './pages/NewRepo'
import { AgentsPage } from './pages/Agents'
import { AgentDetailPage } from './pages/AgentDetail'
import { RolesPage } from './pages/Roles'
import { RoleDetailPage } from './pages/RoleDetail'
import { RunsPage } from './pages/Runs'
import { RunDetailPage } from './pages/RunDetail'
import { AutomationsPage } from './pages/Automations'
import { PeoplePage } from './pages/People'
import { ServerPage } from './pages/Server'
import { ServerAgentPage } from './pages/ServerAgent'
import { CommunityPage } from './pages/Community'
import { GuidePage } from './pages/Guide'

import { AccountPage } from './pages/Account'
import { PinPage } from './pages/Pin'

import { AskPage } from './pages/repo/Ask'
import { PlanPage } from './pages/repo/Plan'
import { BoardPage } from './pages/repo/Board'
import { CodePage } from './pages/repo/Code'
import { BlobPage } from './pages/repo/Blob'
import { CommitsPage } from './pages/repo/Commits'
import { CommitPage } from './pages/repo/Commit'
import { BranchesPage } from './pages/repo/Branches'
import { PreviewPage } from './pages/repo/Preview'
import { AppPage } from './pages/repo/App'
import { IssuesPage } from './pages/repo/Issues'
import { IssueDetailPage } from './pages/repo/IssueDetail'
import { NewIssuePage } from './pages/repo/NewIssue'
import { PullsPage } from './pages/repo/Pulls'
import { PullDetailPage } from './pages/repo/PullDetail'
import { NewPullPage } from './pages/repo/NewPull'
import { RepoAgentsPage } from './pages/repo/RepoAgents'
import { RepoRunsPage } from './pages/repo/RepoRuns'
import { AuditPage } from './pages/repo/Audit'
import { RepoSettingsPage } from './pages/repo/Settings'

const setupKey = (id: number) => `gatekeep.setup.${id}`

function settled(id: number) {
  try { return sessionStorage.getItem(setupKey(id)) === '1' } catch { return false }
}

/** Under system auth, whether to stop at "connect your agent" before the app.
 *  Asked once per browser session: continuing or skipping is remembered until
 *  you sign out, so the check is a welcome, not a toll on every page load. */
function useSetupGate() {
  const { user, auth } = useSession()
  const [gate, setGate] = useState<{ user: number; needed: boolean } | null>(null)

  useEffect(() => {
    if (!user || auth !== 'system') return
    if (settled(user.id)) { setGate({ user: user.id, needed: false }); return }
    let live = true
    api.get<ClaudeState>('/api/claude')
      .then((s) => { if (live) setGate({ user: user.id, needed: !s.status?.ready }) })
      .catch(() => { if (live) setGate({ user: user.id, needed: false }) })
    return () => { live = false }
  }, [user, auth])

  const pending = !!user && auth === 'system' && gate?.user !== user.id
  const needed = !!user && auth === 'system' && gate?.user === user.id && gate.needed
  const finish = () => {
    if (!user) return
    try { sessionStorage.setItem(setupKey(user.id), '1') } catch { /* private mode */ }
    setGate({ user: user.id, needed: false })
  }
  return { pending, needed, finish }
}

export function App() {
  const { user, loading } = useSession()
  const setup = useSetupGate()
  const location = useLocation()

  if (loading) return <Loading label="Starting gatekeep" />
  if (!user) {
    // The page that was asked for survives the sign-in: a link tapped in a
    // phone message should open that run, not the front page.
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="*" element={<Navigate to={loginFor(location.pathname, location.search)} replace />} />
      </Routes>
    )
  }

  if (setup.pending) return <Loading label="Checking your Claude Code" />
  if (setup.needed) return <SetupPage onDone={setup.finish} />

  // A handed-over password is not yet the account's own: everything routes to
  // the change form until it is (signing out still works from the top bar).
  if (user.must_change_password) {
    return (
      <Routes>
        <Route element={<Layout />}>
          <Route path="/account" element={<AccountPage />} />
          <Route path="*" element={<Navigate to={{ pathname: '/account', search: location.search }} replace />} />
        </Route>
      </Routes>
    )
  }

  return (
    <Routes>
      <Route path="/login" element={<Navigate to={safeNext(location.search)} replace />} />

      <Route element={<Layout />}>
        <Route index element={<DashboardPage />} />
        <Route path="account" element={<AccountPage />} />
        <Route path="account/pin" element={<PinPage />} />
        <Route path="community" element={<CommunityPage />} />
        <Route path="guide" element={<GuidePage />} />

        {user.is_admin && <Route path="people" element={<PeoplePage />} />}
        {user.is_admin && <Route path="server" element={<ServerPage />} />}

        <Route path="new" element={<NewRepoPage />} />
        <Route path="agents" element={<AgentsPage />} />
        <Route path="agents/:agentId" element={<AgentDetailPage />} />
        <Route path="roles" element={<RolesPage />} />
        <Route path="roles/:roleId" element={<RoleDetailPage />} />
        <Route path="runs" element={<RunsPage />} />
        <Route path="runs/:runId" element={<RunDetailPage />} />
        <Route path="automations" element={<AutomationsPage />} />
        <Route path="server-agent" element={<ServerAgentPage />} />
      </Route>

      <Route path="/:owner/:repo" element={<RepoLayout />}>
        <Route index element={<CodePage />} />
        <Route path="tree/*" element={<CodePage />} />
        <Route path="blob/*" element={<BlobPage />} />
        <Route path="commits" element={<CommitsPage />} />
        <Route path="commits/*" element={<CommitsPage />} />
        <Route path="commit/:sha" element={<CommitPage />} />
        <Route path="branches" element={<BranchesPage />} />
        <Route path="preview" element={<PreviewPage />} />
        <Route path="app" element={<AppPage />} />
        <Route path="board" element={<BoardPage />} />
        <Route path="ask" element={<AskPage />} />
        <Route path="plan" element={<PlanPage />} />
        <Route path="issues" element={<IssuesPage />} />
        <Route path="issues/new" element={<NewIssuePage />} />
        <Route path="issues/:number" element={<IssueDetailPage />} />
        <Route path="pulls" element={<PullsPage />} />
        <Route path="pulls/new" element={<NewPullPage />} />
        <Route path="pulls/:number" element={<PullDetailPage />} />
        <Route path="runs" element={<RepoRunsPage />} />
        <Route path="agents" element={<RepoAgentsPage />} />
        <Route path="audit" element={<AuditPage />} />
        <Route path="settings" element={<RepoSettingsPage />} />
      </Route>

      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}
