import { Navigate, Route, Routes } from 'react-router-dom'
import { useSession } from './lib/session'
import { Layout } from './components/Layout'
import { RepoLayout } from './components/RepoLayout'
import { Loading } from './components/ui'

import { LoginPage } from './pages/Login'
import { DashboardPage } from './pages/Dashboard'
import { NewRepoPage } from './pages/NewRepo'
import { AgentsPage } from './pages/Agents'
import { AgentDetailPage } from './pages/AgentDetail'
import { RolesPage } from './pages/Roles'
import { RoleDetailPage } from './pages/RoleDetail'
import { RunsPage } from './pages/Runs'
import { RunDetailPage } from './pages/RunDetail'
import { PeoplePage } from './pages/People'
import { CommunityPage } from './pages/Community'

import { AccountPage } from './pages/Account'

import { AskPage } from './pages/repo/Ask'
import { PlanPage } from './pages/repo/Plan'
import { BoardPage } from './pages/repo/Board'
import { CodePage } from './pages/repo/Code'
import { BlobPage } from './pages/repo/Blob'
import { CommitsPage } from './pages/repo/Commits'
import { CommitPage } from './pages/repo/Commit'
import { BranchesPage } from './pages/repo/Branches'
import { PreviewPage } from './pages/repo/Preview'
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

export function App() {
  const { user, loading } = useSession()

  if (loading) return <Loading label="Starting gitit" />
  if (!user) {
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="*" element={<Navigate to="/login" replace />} />
      </Routes>
    )
  }

  // A handed-over password is not yet the account's own: everything routes to
  // the change form until it is (signing out still works from the top bar).
  if (user.must_change_password) {
    return (
      <Routes>
        <Route element={<Layout />}>
          <Route path="/account" element={<AccountPage />} />
          <Route path="*" element={<Navigate to="/account" replace />} />
        </Route>
      </Routes>
    )
  }

  return (
    <Routes>
      <Route path="/login" element={<Navigate to="/" replace />} />

      <Route element={<Layout />}>
        <Route index element={<DashboardPage />} />
        <Route path="account" element={<AccountPage />} />
        <Route path="community" element={<CommunityPage />} />

        {user.is_admin && <Route path="people" element={<PeoplePage />} />}

        <Route path="new" element={<NewRepoPage />} />
        <Route path="agents" element={<AgentsPage />} />
        <Route path="agents/:agentId" element={<AgentDetailPage />} />
        <Route path="roles" element={<RolesPage />} />
        <Route path="roles/:roleId" element={<RoleDetailPage />} />
        <Route path="runs" element={<RunsPage />} />
        <Route path="runs/:runId" element={<RunDetailPage />} />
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
