/** Tiny fetch wrapper. Cookies carry the session, so every call is credentialed. */

/** Why a request that needed the PIN did not go through. The server says which;
 *  the page decides what to do: send you to set one, ask for it, show how many
 *  guesses are left, or send you to reset it with your password. */
export type PinProblem = 'unset' | 'required' | 'wrong' | 'locked'

export class ApiError extends Error {
  status: number
  pin?: PinProblem
  failuresLeft?: number
  constructor(status: number, message: string, pin?: PinProblem, failuresLeft?: number) {
    super(message)
    this.status = status
    this.pin = pin
    this.failuresLeft = failuresLeft
  }
}

/** Per-call extras. `pin` rides in a header so the URL and the body stay what
 *  they were; the server reads it only on the endpoints that ask. */
export interface ReqOpts { pin?: string }

async function request<T>(path: string, init: RequestInit = {}, opts: ReqOpts = {}): Promise<T> {
  const headers: Record<string, string> = {}
  if (init.body) headers['content-type'] = 'application/json'
  if (opts.pin) headers['X-Gatekeep-Pin'] = opts.pin
  const res = await fetch(path, { credentials: 'include', ...init, headers })
  if (!res.ok) {
    let detail = res.statusText
    let pin: PinProblem | undefined
    let failuresLeft: number | undefined
    try {
      const data = await res.json()
      if (typeof data.detail === 'string') detail = data.detail
      else if (Array.isArray(data.detail)) detail = data.detail.map((d: any) => d.msg).join(', ')
      else if (data.detail && typeof data.detail === 'object') {
        detail = data.detail.message ?? detail
        pin = data.detail.pin
        failuresLeft = data.detail.failures_left
      }
    } catch { /* non-JSON error body */ }
    throw new ApiError(res.status, detail, pin, failuresLeft)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export const api = {
  get: <T>(p: string) => request<T>(p),
  post: <T>(p: string, body?: unknown, opts?: ReqOpts) =>
    request<T>(p, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) }, opts),
  patch: <T>(p: string, body: unknown) =>
    request<T>(p, { method: 'PATCH', body: JSON.stringify(body) }),
  put: <T>(p: string, body?: unknown, opts?: ReqOpts) =>
    request<T>(p, { method: 'PUT', body: body === undefined ? undefined : JSON.stringify(body) }, opts),
  del: <T>(p: string, opts?: ReqOpts) => request<T>(p, { method: 'DELETE' }, opts),
}

/* ---------- the PIN and the worker switch ---------- */

export interface PinStatus {
  set: boolean
  /** Too many wrong guesses, on the web or the phone; only the password resets it. */
  locked: boolean
  failures_left: number
  /** Wrong guesses allowed before it locks (the server's setting). */
  max: number
}

export interface WorkerState {
  enabled: boolean
  /** 'setting' once an admin has flipped it in the app; 'env' while GATEKEEP_WORKER still decides. */
  source: 'setting' | 'env'
  env_default: boolean
  running_run_id: number | null
  running_run_ids?: number[]
  /** How many runs may execute at once, across every repository. */
  slots?: number
  /** How many of those may belong to one repository. */
  repo_slots?: number
  /** Whether a same-account run's CLI is boxed in with bubblewrap. 'refusing'
   *  is the setting on without a usable bwrap: runs fail rather than go open. */
  sandbox?: 'on' | 'off' | 'refusing'
  queued: number
  /** Check batches a push queued for open pulls; they take a slot like a run. */
  queued_checks?: number
}

export const qs = (params: Record<string, string | number | undefined>) => {
  const s = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== '') s.set(k, String(v))
  }
  const out = s.toString()
  return out ? `?${out}` : ''
}

/* ---------- shared types ---------- */

export interface User {
  id: number; username: string; email: string
  display_name: string; accent: string; is_admin: boolean
  disabled: boolean; must_change_password: boolean; created_at: string
  /** The account on this server this login is, under system auth. */
  os_user: string | null
}

export type AuthMode = 'system' | 'password'

export interface ClaudeJob {
  kind: 'install' | 'login'
  state: 'running' | 'done' | 'failed' | 'cancelled'
  url: string; exit_code: number | null; code_sent: boolean; output: string
}

export interface ClaudeStatus {
  installed: boolean; version: string; path: string
  signed_in: boolean; email: string; subscription: string; auth_method: string
  ready: boolean; problem: string
}

export interface ClaudeState {
  auth: AuthMode
  account: { name: string; uid: number; home: string; self: boolean } | null
  can_act: boolean
  status: ClaudeStatus | null
  jobs: { install: ClaudeJob | null; login: ClaudeJob | null }
  problem: string
  install_command?: string
}

/* ---------- server agent ---------- */

export interface TokenCounts { input: number; cache_create: number; cache_read: number; output: number }

export interface UsageWindow { utilization: number | null; resets_at: string | null; locked_reason: string | null }

export interface ClaudeUsage {
  available: boolean
  error: string
  windows: { five_hour?: UsageWindow | null; seven_day?: UsageWindow | null }
  models: Record<string, UsageWindow>
  limits: { kind: string; group: string; percent: number | null; severity: string
            resets_at: string | null; is_active: boolean }[]
  extra: { is_enabled: boolean; monthly_limit: number | null; used_credits: number | null
           utilization: number | null; currency: string | null; decimal_places: number | null
           spend_limit_reached: boolean } | null
  plan: { display_name: string; has_max: boolean; has_pro: boolean; organization: string
          organization_type: string; rate_limit_tier: string; subscription_status: string
          billing_type: string; extra_usage_enabled: boolean; subscribed_at: string } | null
}

export interface McpServer {
  name: string; target: string; transport: string
  state: 'connected' | 'needs_auth' | 'failed'; detail: string
}

export interface ClaudePlugin {
  name: string; marketplace: string; key: string; version: string; scope: string
  enabled: boolean; installed_at: string; updated_at: string
}

export interface ClaudeSession {
  id: string; title: string; cwd: string; branch: string; model: string
  first_at: string; last_at: string; messages: number; tokens: TokenCounts; modified_at: string
}

export interface ClaudeInspection {
  ok: boolean
  problem: string
  at: string
  status: (ClaudeStatus & { api_provider: string; organization: string; config_dir: string }) | null
  usage: ClaudeUsage | null
  mcp: { servers: McpServer[]; error: string } | null
  plugins: { plugins: ClaudePlugin[]
             marketplaces: { name: string; source: string; updated_at: string }[] } | null
  settings: {
    model: string; theme: string
    permissions: { allow: string[]; deny: string[]; ask: string[]; default_mode: string }
    hooks: { event: string; matcher: string; type: string; command: string; timeout: number | null }[]
    env_names: string[]; status_line: boolean; auto_mode: boolean; other_keys: string[]
    install: { method: string; auto_updates: boolean | null; startups: number | null
               first_start: string; projects: number; user_mcp_servers: string[] }
  } | null
  files: {
    config_dir: string
    memory: { exists: boolean; bytes: number; modified_at: string }
    skills: string[]; agents: string[]; commands: string[]
  } | null
  sessions: {
    days_back: number; scanned_bytes: number; truncated: boolean; count: number
    total: TokenCounts; sessions: ClaudeSession[]
    projects: { cwd: string; sessions: number; messages: number; last_at: string; tokens: TokenCounts }[]
    days: { date: string; messages: number; sessions: number; tokens: TokenCounts }[]
    models: Record<string, TokenCounts>
  } | null
}

export interface SpendWindow {
  runs: number; run_cost: number; input_tokens: number; output_tokens: number
  succeeded: number; failed: number; conversations: number; conversation_cost: number
}

export interface ServerAgentState {
  auth: AuthMode
  account: { name: string; uid: number; home: string; self: boolean } | null
  can_act: boolean
  problem: string
  inspected: ClaudeInspection | null
  spend: { day: SpendWindow; week: SpendWindow; month: SpendWindow; all: SpendWindow }
}


/* ---------- connectors ---------- */

export type ConnectorKind = 'mail' | 'http' | 'repo'

/** A credential you lend gatekeep. The secret never comes back: `has_secret`
 *  and `secret_fields` (what the form asks for) are the whole story. */
export interface Connector {
  id: number
  kind: ConnectorKind
  name: string
  config: Record<string, any>
  has_secret: boolean
  secret_fields: string[]
  tools: string[]
  last_error: string
  tested_at: string | null
  /** A Microsoft sign-in has been started and not finished. */
  oauth_pending: boolean
  created_at: string
  updated_at: string
}

export interface ConnectorList {
  connectors: Connector[]
  kinds: { kind: ConnectorKind; label: string; tools: string[] }[]
}

export interface OAuthStart { user_code: string; verification_uri: string; expires_in: number; message: string }
export interface OAuthPoll { status: 'pending' | 'done' | 'error'; detail: string; connector: Connector }

/* ---------- notify ---------- */

export type NotifyEvent = 'approval' | 'review' | 'failed' | 'prompt' | 'merged'

/** Your own phone link. The bot is the instance's (an admin set it); the link
 *  to a phone is yours, and so are the PIN and the choice of events. */
export interface NotifyState {
  /** An admin has connected a bot, so Connect is possible at all. */
  available: boolean
  /** GATEKEEP_NOTIFY is on: messages actually leave the server. */
  enabled: boolean
  bot_username: string
  linked: boolean
  telegram_name: string
  linked_at: string | null
  /** A t.me link with a live one-time code, while a Connect is in progress. */
  link_url: string | null
  events: Record<NotifyEvent, boolean>
  pin_set: boolean
  /** Too many wrong PINs on the phone; a new PIN here unlocks. */
  pin_locked: boolean
  /** Whether messages carry an "Open in gatekeep" link (the admin set an address). */
  has_link: boolean
}

export interface ServerNotify {
  telegram: {
    configured: boolean
    bot_username: string
    poll_error: string
    polled_at: string | null
    enabled: boolean
  }
  base_url: string
  linked_accounts: number
}

export interface Commit {
  sha: string; short_sha: string
  author: { name: string; email: string }
  authored_at: string
  committer: { name: string }
  committed_at: string
  subject: string; body: string
  parents?: string[]
  files?: DiffFile[]
  stats?: DiffStats
}

export interface DiffStats { files: number; additions: number; deletions: number }

export interface DiffLine { type: 'add' | 'del' | 'ctx'; old: number | null; new: number | null; text: string }
export interface DiffHunk { header: string; context: string; lines: DiffLine[] }
export interface DiffFile {
  path: string; old_path: string | null; new_path: string | null
  status: string; binary: boolean; hunks: DiffHunk[]
  additions: number; deletions: number
}

export interface Repo {
  id: number; name: string; owner: string; full_name: string
  description: string; default_branch: string
  is_private: boolean; agent_write: boolean; agent_approval: boolean
  /** Made by New app, from gatekeep's template. Draws the App tab. */
  is_app: boolean
  /** Answers an obviously-safe tool call without a person; unsafe still asks. */
  auto_approve: boolean
  /** Answers every tool call without a person. Wider than auto_approve, which
   * it subsumes while on. */
  auto_mode: boolean
  /** A failed implement or review runs again, and a review that asks for
   * changes goes back to the implementer, without a person, a capped number
   * of times per card. */
  auto_loop: boolean
  /** The merge gate may land a low-risk, fully ready pull here by itself,
   * once the instance gate is live too. Both are required. */
  auto_merge: boolean
  /** Listed under Community Tools. Owner-set, never while private. */
  published: boolean; topics: string[]
  /** Owner-only: absent for anyone else, since it can name local paths. */

  verify_cmd?: string
  /** Owner-only, same reason. How Quick start launches this repo. */
  preview_cmd?: string
  /** Owner-only. What every run against this repo is told, fenced as data. */
  agent_notes?: string
  /** Owner-only. Run in the worktree before the agent starts. */
  setup_cmd?: string
  /** Owner-only. What this repo's runs may cost in a calendar month; 0 = no cap. */
  budget_usd_month?: number
  spent_usd_month?: number
  /** Owner-only. Whether this repo's pipeline is listed as a Setup. */
  setup_published?: boolean
  setup_topics?: string[]
  /** Whether Quick start is worth offering to *this* viewer: the owner with a
   *  command set, or a visitor to a published repo on a host that can sandbox. */
  can_quick_start: boolean
  /** The default branch running on the tailnet, if the owner turned that on.
   *  Null in a light listing. */
  deploy?: Deploy | null

  created_at: string; updated_at: string
  stars: number; open_issues: number; open_pulls: number; card_count: number
  /** Null in a light listing (the catalog), which skips the git calls. */
  empty: boolean | null; last_commit: Commit | null

  starred?: boolean
  branches?: Branch[]; tags?: Tag[]
  commit_count?: number; size_bytes?: number
}

export interface Branch { name: string; sha: string; date: string; subject: string; is_default: boolean }
export interface Tag { name: string; sha: string; date: string }

export interface TreeEntry {
  name: string; path: string
  type: 'dir' | 'file' | 'submodule'
  mode: string; sha: string; size: number | null
}

export interface EntryMeta {
  sha: string; short_sha: string; subject: string
  committed_at: string; author: string
}

export interface Blob {
  path: string; name: string; size: number
  binary: boolean; truncated: boolean
  content: string | null; mime: string; ref: string
  last_commit: Commit | null
}

export interface Author { kind: string; name: string; id: number | null }

/** Where an issue's card is in the pipeline, as the Issues page shows it. */
export interface IssueCard {
  id: number; number: number; stage: Stage; branch: string
  /** Why the newest plan was not built on its own: '' | questions | done-when. */
  plan_gap?: string
  pull_number: number | null; pull_state: string | null
  run_id: number | null; run_status: string | null; verify_status: VerifyStatus | null
  agent_id: number | null; agent_name: string | null
  column_role: ColumnRole; column_name: string
  /** Every run this card has had, across stages, and what they cost together.
   *  null cost is "none reported", not zero. */
  card_runs: number; card_cost_usd: number | null
}

export interface Issue {
  id: number; repo_id: number; number: number
  title: string; body: string; state: string
  author: Author; created_at: string; updated_at: string; closed_at: string | null
  /** Set only on create, and only when the issue was put on the board. */
  card_number?: number | null
  /** Null when the issue has no card — filed by a visitor, or off the board. */
  card?: IssueCard | null
}

export interface Pull extends Issue {
  head_branch: string; base_branch: string; merged_at: string | null
  /** Set once merged: how it landed and the commit on the base that did. */
  merge_method: MergeMethod | ''; merge_sha: string
}

export type MergeMethod = 'merge' | 'squash' | 'rebase'

/** One check gatekeep ran, bound to the commit it judged. `output` is the
 *  owner's alone and comes back empty for anyone else. */
export interface Check {
  id: number; kind: string; name: string; batch: string
  head_sha: string; base_sha: string
  status: 'queued' | 'running' | 'passed' | 'failed' | 'timeout' | 'error'
  exit_code: number | null; run_id: number | null; pull_id: number | null
  output: string
  created_at: string; started_at: string | null; finished_at: string | null
}

/** What a pull's tip has been checked with, read off the refs as they are
 *  now. 'stale' is a branch or base that moved past the last check; 'none'
 *  is never checked. Neither counts as passed. */
export interface CheckState {
  status: 'passed' | 'failed' | 'timeout' | 'error' | 'running' | 'queued' | 'stale' | 'none'
  head_sha: string; base_sha: string; stale_base: boolean
  checks: Check[]
  checked_at: string | null; run_id: number | null
  /** The endpoint check's own verdict on this tip: passed, failed or none. */
  endpoints: 'passed' | 'failed' | 'none'
}

/** How much a change could break, decided once per (pull, head) from the
 *  paths it touches under the base branch's policy. Not readiness. */
export interface RiskDecision {
  id: number; level: 'low' | 'medium' | 'high' | 'unclassified'
  head_sha: string; base_sha: string; policy_version: string
  reasons: string[]; created_at: string
}

/** One finding a review wrote in its fixed shape. */
export interface Finding {
  id: number; run_id: number; lens: string; severity: 'block' | 'note'
  path: string; line: number | null; text: string; head_sha: string; created_at: string
}

/** Whether the evidence is in and green, each boolean false for a reason a
 *  person can read. Risk is deliberately not in here. */
export interface Readiness {
  head_sha: string; base_sha: string
  check_passed: boolean; no_blocking_findings: boolean
  up_to_date: boolean; mergeable: boolean; approved: boolean
  ready: boolean; reasons: string[]; findings: Finding[]
}

/** The merge gate's answer for a pull at one (head, base): merge, hold or
 *  human, with reasons, under the mode it was decided in. */
export interface GateDecision {
  id: number; decision: 'merge' | 'hold' | 'human'; mode: 'dry_run' | 'live'
  head_sha: string; base_sha: string; risk_level: string; policy_version: string
  readiness: Record<string, boolean>; reasons: string[]
  merge_sha: string; created_at: string; pull_id: number; repo_id: number
  /* Only in the Server listing. */
  pull_number?: number; pull_title?: string; repo?: string
}

export interface MergeGateState {
  mode: 'dry_run' | 'live'
  max_per_sweep: number
  decisions: GateDecision[]
}

/** A run's bundle: what it left, what checked it, what it cost, and what the
 *  plan said should prove it. Rows and refs, never the agent's impression. */
export interface Evidence {
  run_id: number; status: string; stage: Stage; summary: string
  branch: string; commit_sha: string; head_sha: string; base_sha: string
  verify_status: VerifyStatus; verify_exit_code: number | null
  cost_usd: number | null; num_turns: number | null; duration_ms: number | null
  check: { status: CheckState['status']; checks: Check[]; endpoints: CheckState['endpoints'] }
  diff: { files: { path: string; additions: number; deletions: number; binary: boolean }[]
          stats: DiffStats } | null
  card: { number: number; title: string; auto_runs: number; passes: number
          spent_usd: number; runs: number; budget_usd: number } | null
  plan_checks: string[]; plan_done_when: string[]
  pull_number: number | null
}

/** What merging would meet, computed by git on every read of an open pull. */
export interface MergeStatus {
  mergeable: boolean
  conflicts: string[]
  ahead: number; behind: number
  fast_forward: boolean
  defaults: Record<MergeMethod, { title: string; message: string }>
}

export interface Agent {
  id: number; owner_id: number; name: string; description: string
  provider: string; model: string; status: string; created_at: string
  role_id: number | null
  /** Listed under Community Tools. Owner-set, and human-only to set. */
  published: boolean; topics: string[]
  runs?: number; pending?: number; tokens?: number
  /** Everything this agent's runs have reported spending. */
  spend?: number | null
  role_slug?: string | null; role_name?: string | null
  role_write_scope?: WriteScope | null
  /** The role's CLI options this agent sets differently. A key present
   *  overrides; a key absent inherits the role's value. */
  options: CliOptions
}

/** A published agent as the catalog shows it: the recipe, never the account.
 *  No tokens, no runs, no spend — those stay with the owner, and adopting one
 *  never hands over a credential. */
export interface SharedAgent {
  id: number; name: string; description: string
  provider: string; model: string; created_at: string
  topics: string[]; published: boolean; mine: boolean
  owner_name: string; owner_accent: string
  role_id: number | null; role_slug: string | null; role_name: string | null
  role_write_scope: WriteScope | null
  /** Whether adopting brings the role along. An unpublished role stays put. */
  role_published: boolean
  /** Only the overrides an adopter would receive. */
  options: CliOptions
}

/** A repository's pipeline as a recipe, listed under Community Tools. The
 *  commands never appear, only whether they are set. */
export interface SharedSetup {
  repo_id: number; name: string; owner: string; owner_accent: string; full_name: string
  description: string; topics: string[]; published: boolean; mine: boolean
  columns: { name: string; role: string; wip_limit: number }[]
  stages: Record<Stage, {
    agent_name: string; agent_model: string
    role: { id: number; slug: string; name: string; write_scope: WriteScope; model: string
            max_budget_usd: number; system_prompt?: string } | null
  } | null>
  has_setup_cmd: boolean; has_verify_cmd: boolean; has_preview_cmd: boolean
  agent_notes: string; budget_usd_month: number; updated_at: string
}

/** What an automation can fire into. Never 'review' — that hop is gatekeep's
 *  own, made once per implement run (rule 22). */
export type AutomationStage = 'spec' | 'implement'

/** What an automation does when it fires. 'task' runs the prompt on its own
 *  and leaves an answer; 'card' files an issue and sends a card to a stage. */
export type AutomationMode = 'task' | 'card'

/** What a 'task' run may do with the repository it names. A ceiling on the
 *  role's write scope, never a grant. */
export type AutomationAccess = 'none' | 'read' | 'write'

/** How an automation decides when to fire: a clock, an event in its own
 *  repository, or nothing but Run now. */
export type TriggerKind = 'daily' | 'event' | 'manual'

/** The closed list an 'event' trigger may watch for. */
export type TriggerEvent = 'push' | 'issue_open' | 'pull_open' | ''

/** A standing instruction, fired on a trigger its owner chose. A catalog
 *  listing (`mine: false`) carries the recipe only: no repository, no agent,
 *  no access, and nothing about whether it is on or when it last ran. */
export interface Automation {
  id: number
  repo_id: number | null; repo_name?: string | null
  agent_id: number | null; agent_name?: string | null
  name: string; task: string
  mode: AutomationMode; access: AutomationAccess
  stage: AutomationStage
  trigger_kind: TriggerKind; trigger_event: TriggerEvent
  run_time: string
  enabled: boolean; published: boolean; topics: string[]
  origin_id: number | null
  last_run_at: string | null; last_run_id: number | null
  next_run_at: string | null
  /** One sentence naming what this still needs before it can fire, or ''. */
  blocker: string
  owner_name?: string; owner_accent?: string
  mine: boolean
  created_at: string; updated_at: string
}

/** `GET /api/automations?scope=community`: published automations, their
 *  topics, and what this account has published itself. */
export interface AutomationCatalog {
  automations: Automation[]
  topics: { name: string; count: number }[]
  yours: Automation[]
}

/** What a run may leave behind. Enforced by the worker when it stages the
 *  commit, not by the CLI — so it holds even when the agent ignores it. */
export type WriteScope = 'none' | 'docs' | 'code'

export interface AgentRole {
  id: number; slug: string; name: string; description: string
  /** Absent from a catalog listing, which trims the biggest column on the row
   *  — the detail page carries it, and reading it before adopting is the point. */
  system_prompt?: string
  model: string; effort: string
  /** The hard allowlist of tools that exist for this role. */
  tools: string
  /** GRANTS auto-approval — it widens, it does not restrict. */
  allowed_tools: string
  /** The deny list. This is the one that narrows. */
  disallowed_tools: string
  max_budget_usd: number; max_turns: number; timeout_seconds: number
  restricted: number; write_scope: WriteScope
  fallback_model: string; advisor: string; autocompact: string
  prompt_mode: 'append' | 'replace'; exclude_dynamic_prompt: number
  /** Only modes no wider than acceptEdits. '' uses the server's. */
  permission_mode: string; permission_prompts: '' | 'none'
  /** Lifts the Task denial. Cleared on import and adopt. */
  allow_subagents: number; subagents: string; subagent_prompt: string
  forward_subagent_text: number
  json_schema: string; include_hook_events: number; no_session_persistence: number
  builtin: number
  /** A shipped role a human has edited, so re-seeding leaves it alone. */
  edited: boolean
  /** Listed under Community Tools. Human-only to set, and refused while the
   *  role is still the shipped text — every account here already has that. */
  published: boolean; topics: string[]
  /** False for a role you are only reading because its owner shared it. */
  mine: boolean
  owner_name?: string; owner_accent?: string
  created_at: string; updated_at: string
  agent_count?: number
}

/** Overrides an agent sets on its role, keyed by role field. */
export type CliOptions = Partial<Record<string, string | number | boolean>>

export interface AgentToken {
  id: number; name: string; prefix: string; scopes: string
  repo_id: number | null; repo_name: string | null
  created_at: string; last_used_at: string | null; revoked: number
}

export interface Run {
  id: number; agent_id: number; repo_id: number | null
  task: string; status: string; branch: string
  created_at: string; started_at: string | null; finished_at: string | null
  summary: string; approved_by: number | null; approved_at: string | null
  agent_name?: string; repo_name?: string | null; repo_owner?: string | null
  verify_status: VerifyStatus
  verify_exit_code: number | null
  role_id: number | null
  /** The card's stage when this run was opened; '' for a run with none. */
  stage?: Stage
  /** The policy this run was executed under, snapshotted as JSON at dispatch. */
  run_policy: string
  /** What the run cost, as the CLI reported it. null is "not reported" — an
   *  older run, or one that died before the result event — which is not zero. */
  cost_usd: number | null
  num_turns: number | null
  input_tokens: number | null
  output_tokens: number | null
  duration_ms: number | null
  /** The cache halves of input_tokens, which stays the total. */
  cache_read_tokens: number | null
  cache_write_tokens: number | null
  /** The commit the run landed on its branch; '' when it left none. */
  commit_sha: string
  /** Why a failed run failed and what to try, one sentence each. gatekeep's
   *  words, from what the worker recorded; '' unless the run failed. */
  fail_reason: string
  fail_fix: string
  /** The raw stream, kept on the server; '' for a run from before, or one
   *  whose transcript could not be written. */
  transcript_path: string
  card_id: number | null
  /** Queue order among queued runs: highest first, then oldest. */
  priority?: number
  /** Open tool prompts waiting for a person; only on list rows. */
  pending_prompts?: number
}

/** A running agent asking whether one tool call may go ahead. `input` is the
 *  call's input as JSON text; the answer is one call's, never the policy's. */
export interface RunPrompt {
  id: number; run_id: number; tool_name: string; input: string
  decision: '' | 'allow' | 'deny'; message: string; created_at: string
  via: '' | 'web' | 'telegram' | 'auto'
}

/** One step of a transcript: what the agent said, or a tool call paired with
 *  what it got back. `result` is null when the stream ended before it came. */
export interface TranscriptEntry {
  kind: 'system' | 'text' | 'tool' | 'result'
  model?: string; tools?: string[]
  text?: string
  name?: string; input?: string; result?: string | null; is_error?: boolean
  cost_usd?: number | null; num_turns?: number | null
}
export interface Transcript {
  entries: TranscriptEntry[]; total: number; offset: number
  truncated: boolean; tool_calls: number
}

/** What a list of runs cost together: `priced` is how many of `runs` reported
 *  a cost at all, so a low number there is why the sum looks small. */
export interface RunSpend { runs: number; cost_usd: number | null; priced: number }

/** '' means verify was never reached: an old run, one still going, or a CLI
 *  that failed before there was anything to check. 'error' means the worker
 *  itself broke — distinct from 'failed', which is the repo's own verdict. */
export type VerifyStatus =
  '' | 'skipped' | 'passed' | 'failed' | 'timeout' | 'error'

export interface RunEvent { id: number; run_id: number; ts: string; kind: string; message: string }

export interface AuditEvent {
  id: number; ts: string; actor_kind: string; actor_id: number | null
  actor_name: string; repo_id: number | null; repo_name: string | null
  action: string; detail: string
}

/* ---------- preview ---------- */

/** 'starting' is not yet reachable; only 'running' proxies. 'exited' means the
 *  start command stopped by itself, which is a different story from 'failed'
 *  (it never came up) and from 'stopped' (somebody pressed the button). */
export type PreviewStatus = 'starting' | 'running' | 'stopped' | 'failed' | 'exited'

/** Decided by watching the command, not by asking. 'cli' covers everything that
 *  never opens a port — a build, a test run, a one-shot script — which is a
 *  perfectly good thing to run against a ref and is not a broken web server. */
export type PreviewKind = 'pending' | 'web' | 'cli'

export interface Preview {
  id: number; repo_id: number
  ref: string; sha: string; port: number
  status: PreviewStatus
  kind: PreviewKind
  /** Why it is in that state, when there is anything to say. */
  detail: string
  /** Where to point a tab or a frame. Proxied, so it is on gatekeep's own host. */
  url: string
  started_by: string
  created_at: string; ready_at: string | null
  last_seen: string; stopped_at: string | null
  exit_code: number | null
  /** Ran under bwrap: no repo store, no home, no other previews. */
  sandboxed: boolean
  started_by_id: number | null

}

export interface PreviewList {
  previews: Preview[]
  /** Whether the repo has a start command at all. */
  configured: boolean
  max: number
  idle_seconds: number
  /** Whether the viewer owns the repo. A visitor sees only their own previews. */
  mine: boolean
  /** Whether a preview the viewer starts now would be sandboxed. */
  sandboxed: boolean
}


export const LIVE_PREVIEW: PreviewStatus[] = ['starting', 'running']

/** A start command gatekeep worked out from the ref, with what gave it away.
 *  Always built from gatekeep's own templates — never assembled out of repo text,
 *  because saving one is a click away from host execution. */
export interface PreviewSuggestion { command: string; why: string }

export interface PreviewSuggestions {
  ref: string
  suggestions: PreviewSuggestion[]
  /** The port a preview started right now would land on. Nothing is reserved. */
  next_port: number | null
  free_ports: number
  preview_host: string
}

/* ---------- deploy ---------- */

/** 'off' is the switch off (or never touched). 'failed' only when nothing is
 *  serving: a push that did not boot leaves the last good commit up and says
 *  so in `detail` while the status stays 'running'. */
export type DeployStatus = 'off' | 'starting' | 'running' | 'failed'

/** The App tab: what the app asks for, what is waiting, and whether it is live.
 *  Secrets come back as names and set-or-not, never as values. */
export interface AppState {
  is_app: boolean
  needs: { name: string; description: string; set: boolean; unused?: boolean }[]
  /** The newest open pull, and its Build's check. */
  pull: { number: number; title: string; head_branch: string; check: string | null } | null
  card: { number: number; stage: string; column_role: string; run_status: string | null;
          run_id: number | null } | null
  deploy: Deploy
  /** Why Deploy would be refused right now; null when it can go. */
  refusal: string | null
  merged?: number | null
}

export interface Deploy {
  enabled: boolean
  status: DeployStatus
  /** The commit the live process was built from. */
  sha: string
  /** Where to open it. Only while it is running, so a button is never a dead link. */
  url: string | null
  /* Owner-only from here on. */
  /** Why the switch cannot be turned on right now; null when it can. */
  reason?: string | null
  detail?: string
  /** The HTTPS port on the node, fixed while the switch stays on. */
  tsport?: number | null
  /** The address whatever the state, so the owner can see what it will be. */
  address?: string | null
  generation?: number
  attempts?: number
  ready_at?: string | null
  updated_at?: string | null
}

export interface DeployServerState {
  enabled: boolean
  source: 'setting' | 'env'
  env_default: boolean
  /** Deployments currently on, and how many the instance allows. */
  count: number
  max: number
  tailnet: {
    ok: boolean
    /** The node's MagicDNS name every deployment is served under. */
    dns_name: string
    /** What stands in the way, with the command that fixes it. */
    error: string | null
  }
  tsport_min: number
  tsport_max: number
}

/* ---------- kanban ---------- */

/** What a card can be sent to. Spec and implement are a person's choice;
 *  review is the hop gatekeep makes on its own after an implement, and
 *  endpoints the one after a review approves on a repository with a start
 *  command. '' is a run with no stage. */
export type Stage = '' | 'spec' | 'implement' | 'review' | 'endpoints'
export const STAGES: Exclude<Stage, ''>[] = ['spec', 'implement', 'review', 'endpoints']
/** The stages a person may press; endpoints is gatekeep's alone. */
export const SENDABLE: Exclude<Stage, ''>[] = ['spec', 'implement', 'review']

/** How big the newest plan said a card's build is. Written by gatekeep when a
 *  spec lands; small and large pick the board's sized builders. */
export type Size = '' | 'small' | 'medium' | 'large'
export const SIZED: Exclude<Size, '' | 'medium'>[] = ['small', 'large']

export interface Board {
  id: number; repo_id: number; name: string; created_at: string
  /** The pipeline: which agent each stage runs. Human-set. */
  spec_agent_id: number | null
  implement_agent_id: number | null
  review_agent_id: number | null
  /** The builders a plan's size picks instead of implement; null falls back. */
  implement_small_agent_id: number | null
  implement_large_agent_id: number | null
  /** Boots the head and calls its routes after a review approves; null skips it. */
  endpoints_agent_id: number | null
}

export type ColumnRole = 'backlog' | 'ready' | 'doing' | 'review' | 'done' | 'plain'

export interface BoardColumn {
  id: number; board_id: number; name: string
  position: number; role: ColumnRole; wip_limit: number; created_at: string
}

export interface Card {
  id: number; board_id: number; column_id: number; number: number
  title: string; body: string; position: number
  agent_id: number | null; issue_id: number | null; run_id: number | null
  pull_number: number | null; branch: string
  /** The last stage this card was sent to. Written by gatekeep, never by hand. */
  stage: Stage
  size: Size
  /** Why the newest plan was not built on its own: '' | questions | done-when. */
  plan_gap?: string
  /** What this card's runs may cost together; 0 is no cap. A person's to set. */
  budget_usd?: number
  author: Author; created_at: string; updated_at: string
  agent_name: string | null
  run_status: string | null
  verify_status: VerifyStatus | null
  issue_number: number | null
  issue_state: string | null
  pull_state: string | null
  /** Another card on this board this one waits for; dispatch is refused until
   *  the blocker's column has the done role. */
  blocked_by?: number | null
  blocked_by_number?: number | null
  blocker_role?: string | null
}

export interface BoardData {
  board: Board
  columns: BoardColumn[]
  cards: Card[]
}

/* ---------- conversations ---------- */

export interface PlanProposal {
  summary: string
  /** path -> contents. Only documentation paths survive validation. */
  files: Record<string, string>
  cards: { title: string; body: string }[]
  /** Non-empty means it cannot be applied, and says why. */
  errors: string[]
}

export interface ConversationMessage {
  id: number
  seq: number
  author: { kind: string; name: string; id: number | null }
  body: string
  /** pending while a thread is answering it, then done or failed. */
  state: string
  detail: string
  cost_usd: number | null
  num_turns: number | null
  duration_ms: number | null
  /** '' none | open | applied | superseded. Only an open one can be applied. */
  proposal_state: string
  proposal: PlanProposal | null
  created_at: string
}

export interface PlanApplied {
  branch: string
  sha: string
  pull_number: number | null
  cards: number[]
  files: string[]
  conversation: Conversation
}

export interface Conversation {
  id: number
  number: number
  /** ask (a question about the repo) | plan (setting a new one up) */
  kind: string
  title: string
  status: string
  cost_usd: number
  /** What is left of the per-conversation ceiling. At zero, sending is refused. */
  budget_left: number
  budget_total: number
  message_count: number
  created_at: string
  updated_at: string
  messages?: ConversationMessage[]
}
