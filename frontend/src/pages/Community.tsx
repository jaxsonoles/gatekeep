import { ReactNode, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { AgentRole, Automation, AutomationCatalog, api, Repo, SharedAgent, SharedSetup } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { timeAgo } from '../lib/format'
import { Alert, Avatar, Empty, Icon, Loading, ScopeBadge, Spinner } from '../components/ui'
import { RepoCard } from '../components/RepoCard'

/** What can be shared. Three different things, one catalog: a repo is handed
 *  over by cloning it, a role and an agent by copying them into your own
 *  library — which is why both of those arrive closed rather than as written. */
type Tab = 'repos' | 'roles' | 'agents' | 'setups' | 'automations'

const TABS: { id: Tab; label: string; icon: string }[] = [
  { id: 'repos', label: 'Repositories', icon: 'repo' },
  { id: 'roles', label: 'Roles', icon: 'role' },
  { id: 'agents', label: 'Agents', icon: 'agent' },
  { id: 'setups', label: 'Setups', icon: 'board' },
  { id: 'automations', label: 'Automations', icon: 'clock' },
]

interface Catalog<T> { topics: { name: string; count: number }[]; yours?: T[] }
interface RepoCatalog extends Catalog<Repo> { repos: Repo[] }
interface RoleCatalog extends Catalog<AgentRole> { roles: AgentRole[] }
interface AgentCatalog extends Catalog<SharedAgent> { agents: SharedAgent[] }
interface SetupCatalog extends Catalog<SharedSetup> { setups: SharedSetup[] }

export function CommunityPage() {
  const [params, setParams] = useSearchParams()
  const tab = (TABS.find((t) => t.id === params.get('tab'))?.id ?? 'repos') as Tab
  const q = params.get('q') ?? ''
  const topic = params.get('topic') ?? ''

  const setTopic = (t: string) => {
    const p = new URLSearchParams(params)
    if (t && t !== topic) p.set('topic', t); else p.delete('topic')
    setParams(p)
  }
  // Topics are counted per tab, so a filter carried across would land on a
  // chip that is not on the page.
  const tabHref = (t: Tab) => (t === 'repos' ? '/community' : `/community?tab=${t}`)

  return (
    <div>
      <div className="section-head">
        <div>
          <h1 className="h1">Community Tools</h1>
          <p className="lede-text">
            What other people on this gatekeep chose to share: the repositories they
            built, the roles they worked out, the agents they wired up, the
            setups they run them with, and the automations they set going.
            Everyone here has an account, so you know who made each one.
          </p>
        </div>
      </div>

      <nav className="rail" style={{ padding: 0, marginBottom: 16 }}>
        {TABS.map((t) => (
          <Link key={t.id} to={tabHref(t.id)} className={t.id === tab ? 'active' : ''}>
            <Icon name={t.icon} /> {t.label}
          </Link>
        ))}
      </nav>

      {tab === 'repos' && <Repos q={q} topic={topic} onTopic={setTopic} />}
      {tab === 'roles' && <Roles q={q} topic={topic} onTopic={setTopic} />}
      {tab === 'agents' && <Agents q={q} topic={topic} onTopic={setTopic} />}
      {tab === 'setups' && <Setups q={q} topic={topic} onTopic={setTopic} />}
      {tab === 'automations' && <Automations q={q} topic={topic} onTopic={setTopic} />}

      <p className="tiny faint" style={{ marginTop: 18 }}>
        <Icon name="shield" size={11} /> Shared means readable, not vetted. Read
        before you run: a start command runs as this server's user, and a role's
        instructions are what your agent will be told to do.
      </p>
    </div>
  )
}

/* ---------- the pieces every tab shares ---------- */

function Topics({ topics, topic, onTopic }: {
  topics: { name: string; count: number }[]
  topic: string
  onTopic: (t: string) => void
}) {
  if (topics.length === 0 && !topic) return null
  return (
    <div className="row wrap" style={{ gap: 6, marginBottom: 14 }}>
      <span className="tiny faint">Topics</span>
      {topic && !topics.some((t) => t.name === topic) && (
        <button className="badge violet linkish" onClick={() => onTopic('')}>{topic} ×</button>
      )}
      {topics.map((t) => (
        <button key={t.name} className={`badge linkish ${t.name === topic ? 'violet' : 'plain'}`}
          onClick={() => onTopic(t.name)}>
          {t.name} <span className="faint">{t.count}</span>
        </button>
      ))}
    </div>
  )
}

/** The panel under the catalog holding what *you* published. The catalog only
 *  ever shows other people's work, which reads as a failed publish on an
 *  instance where you are the only account. */
function Yours({ what, children }: { what: string; children: ReactNode }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="star" size={13} /> <b>Published by you</b>
        <span className="tiny faint">
          Listed above for everyone else on this gatekeep — never back to you.
        </span>
      </div>
      <div className="itemlist" aria-label={`Your published ${what}`}>{children}</div>
    </div>
  )
}

function emptyText(what: string, filtering: boolean, yours: number) {
  if (filtering) return { title: 'Nothing matches', hint: `A ${what} shows up here once its owner publishes it.` }
  if (yours > 0) {
    return {
      title: 'Only yours so far',
      hint: `You have published ${yours === 1 ? `a ${what}` : `${yours} ${what}s`}, and everyone else on this gatekeep sees ${yours === 1 ? 'it' : 'them'} here. The catalog only ever shows you other people's work, so it stays empty until another account publishes.`,
    }
  }
  return {
    title: 'Nothing shared yet',
    hint: `A ${what} shows up here once its owner publishes it. Yours are not listed to you — they are already in your own library.`,
  }
}

/* ---------- repositories ---------- */

function Repos({ q, topic, onTopic }: { q: string; topic: string; onTopic: (t: string) => void }) {
  const catalog = useAsync(() => {
    const p = new URLSearchParams({ scope: 'community' })
    if (q) p.set('q', q)
    if (topic) p.set('topic', topic)
    return api.get<RepoCatalog>(`/api/repos?${p}`)
  }, [q, topic])

  if (catalog.loading && !catalog.data) return <Loading />
  if (catalog.error) return <Alert>{catalog.error}</Alert>
  if (!catalog.data) return null
  const yours = catalog.data.yours ?? []
  const { title, hint } = emptyText('repo', Boolean(q || topic), yours.length)

  return (
    <>
      <Topics topics={catalog.data.topics} topic={topic} onTopic={onTopic} />
      <div className="panel">
        {catalog.data.repos.length === 0 ? <Empty title={title} hint={hint} /> : (
          <div className="itemlist">
            {catalog.data.repos.map((r) => <RepoCard key={r.id} repo={r} onTopic={onTopic} />)}
          </div>
        )}
      </div>
      {!q && !topic && yours.length > 0 && (
        <Yours what="repositories">
          {yours.map((r) => <RepoCard key={r.id} repo={r} onTopic={onTopic} />)}
        </Yours>
      )}
    </>
  )
}

/* ---------- roles ---------- */

function Roles({ q, topic, onTopic }: { q: string; topic: string; onTopic: (t: string) => void }) {
  const catalog = useAsync(() => {
    const p = new URLSearchParams({ scope: 'community' })
    if (q) p.set('q', q)
    if (topic) p.set('topic', topic)
    return api.get<RoleCatalog>(`/api/roles?${p}`)
  }, [q, topic])

  if (catalog.loading && !catalog.data) return <Loading />
  if (catalog.error) return <Alert>{catalog.error}</Alert>
  if (!catalog.data) return null
  const yours = catalog.data.yours ?? []
  const { title, hint } = emptyText('role', Boolean(q || topic), yours.length)

  return (
    <>
      <Topics topics={catalog.data.topics} topic={topic} onTopic={onTopic} />
      <div className="panel">
        {catalog.data.roles.length === 0 ? <Empty title={title} hint={hint} /> : (
          <div className="itemlist">
            {catalog.data.roles.map((r) => (
              <SharedRoleRow key={r.id} role={r} onTopic={onTopic} onAdopted={catalog.reload} />
            ))}
          </div>
        )}
      </div>
      {!q && !topic && yours.length > 0 && (
        <Yours what="roles">
          {yours.map((r) => <SharedRoleRow key={r.id} role={r} onTopic={onTopic} />)}
        </Yours>
      )}
    </>
  )
}

function SharedRoleRow({ role, onTopic, onAdopted }: {
  role: AgentRole
  onTopic: (t: string) => void
  onAdopted?: () => void
}) {
  return (
    <div className="itemrow">
      <span className="state-icon draft"><Icon name="role" /></span>
      <div className="grow" style={{ minWidth: 0 }}>
        <div className="row wrap" style={{ gap: 8 }}>
          <Link to={`/roles/${role.id}`} className="title">{role.name}</Link>
          <span className="mono faint tiny">{role.slug}</span>
          <ScopeBadge scope={role.write_scope} />
        </div>
        {role.description && <p className="muted" style={{ margin: '4px 0 0' }}>{role.description}</p>}
        {role.topics.length > 0 && (
          <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
            {role.topics.map((t) => (
              <button key={t} className="badge plain linkish" onClick={() => onTopic(t)}>{t}</button>
            ))}
          </div>
        )}
        <div className="meta row wrap" style={{ gap: 16, marginTop: 8 }}>
          {role.owner_name && (
            <span className="row" style={{ gap: 5 }}>
              <Avatar name={role.owner_name} /> {role.owner_name}
            </span>
          )}
          <span className="mono">{role.model || 'default model'}</span>
          {role.max_budget_usd > 0 && <span className="mono">${role.max_budget_usd.toFixed(2)} cap</span>}
          <span>Updated {timeAgo(role.updated_at)}</span>
        </div>
      </div>
      {onAdopted ? <AdoptRole role={role} onAdopted={onAdopted} />
        : <Link to={`/roles/${role.id}`} className="btn sm">Open</Link>}
    </div>
  )
}

function AdoptRole({ role, onAdopted }: { role: AgentRole; onAdopted: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const navigate = useNavigate()

  async function adopt() {
    setBusy(true); setError(null)
    try {
      const copy = await api.post<AgentRole>(`/api/roles/${role.id}/adopt`)
      onAdopted()
      navigate(`/roles/${copy.id}`)
    } catch (e: any) { setError(e.message ?? 'Could not copy it'); setBusy(false) }
  }

  return (
    <div className="row" style={{ gap: 8 }}>
      {error && <span className="tiny" style={{ color: 'var(--danger)' }}>{error}</span>}
      <button className="btn sm" onClick={adopt} disabled={busy}
        title="Copy it into your own library. It arrives able to commit nothing.">
        {busy ? <Spinner /> : <><Icon name="copy" size={13} /> Copy to my roles</>}
      </button>
    </div>
  )
}

/* ---------- agents ---------- */

function Agents({ q, topic, onTopic }: { q: string; topic: string; onTopic: (t: string) => void }) {
  const catalog = useAsync(() => {
    const p = new URLSearchParams({ scope: 'community' })
    if (q) p.set('q', q)
    if (topic) p.set('topic', topic)
    return api.get<AgentCatalog>(`/api/agents?${p}`)
  }, [q, topic])

  if (catalog.loading && !catalog.data) return <Loading />
  if (catalog.error) return <Alert>{catalog.error}</Alert>
  if (!catalog.data) return null
  const yours = catalog.data.yours ?? []
  const { title, hint } = emptyText('agent', Boolean(q || topic), yours.length)

  return (
    <>
      <Topics topics={catalog.data.topics} topic={topic} onTopic={onTopic} />
      <div className="panel">
        {catalog.data.agents.length === 0 ? <Empty title={title} hint={hint} /> : (
          <div className="itemlist">
            {catalog.data.agents.map((a) => (
              <SharedAgentRow key={a.id} agent={a} onTopic={onTopic} onAdopted={catalog.reload} />
            ))}
          </div>
        )}
      </div>
      {!q && !topic && yours.length > 0 && (
        <Yours what="agents">
          {yours.map((a) => <SharedAgentRow key={a.id} agent={a} onTopic={onTopic} />)}
        </Yours>
      )}
    </>
  )
}

function SharedAgentRow({ agent, onTopic, onAdopted }: {
  agent: SharedAgent
  onTopic: (t: string) => void
  onAdopted?: () => void
}) {
  return (
    <div className="itemrow">
      <Avatar name={agent.name} size="lg" agent />
      <div className="grow" style={{ minWidth: 0 }}>
        <div className="row wrap" style={{ gap: 8 }}>
          <span className="title mono">{agent.name}</span>
          <span className="badge plain">{agent.provider}</span>
          {agent.model && <span className="badge violet mono">{agent.model}</span>}
        </div>
        {agent.description && <p className="muted" style={{ margin: '4px 0 0' }}>{agent.description}</p>}
        {agent.topics.length > 0 && (
          <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
            {agent.topics.map((t) => (
              <button key={t} className="badge plain linkish" onClick={() => onTopic(t)}>{t}</button>
            ))}
          </div>
        )}
        <div className="meta row wrap" style={{ gap: 16, marginTop: 8 }}>
          <span className="row" style={{ gap: 5 }}>
            <Avatar name={agent.owner_name} /> {agent.owner_name}
          </span>
          {agent.role_name
            ? (
              <span className="row" style={{ gap: 6 }}>
                <Icon name="role" size={13} /> {agent.role_name}
                {!agent.role_published && <span className="faint">(not shared)</span>}
              </span>
            )
            : <span className="faint">no role</span>}
          {Object.keys(agent.options ?? {}).length > 0 && (
            <span className="mono tiny" title="Overrides a copy keeps. Anything that could widen the role stays behind.">
              {Object.entries(agent.options).map(([k, v]) => `${k}=${v}`).join(' ')}
            </span>
          )}
          <span>Created {timeAgo(agent.created_at)}</span>
        </div>
      </div>
      {onAdopted && <AdoptAgent agent={agent} onAdopted={onAdopted} />}
    </div>
  )
}

function AdoptAgent({ agent, onAdopted }: { agent: SharedAgent; onAdopted: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const navigate = useNavigate()

  async function adopt() {
    setBusy(true); setError(null)
    try {
      const copy = await api.post<{ id: number }>(`/api/agents/${agent.id}/adopt`)
      onAdopted()
      navigate(`/agents/${copy.id}`)
    } catch (e: any) { setError(e.message ?? 'Could not copy it'); setBusy(false) }
  }

  return (
    <div className="row" style={{ gap: 8 }}>
      {error && <span className="tiny" style={{ color: 'var(--danger)' }}>{error}</span>}
      <button className="btn sm" onClick={adopt} disabled={busy}
        title={agent.role_published
          ? 'Copy the configuration and its role into your account. No token comes with it.'
          : 'Copy the configuration into your account. Its role is not shared, so the copy arrives with none.'}>
        {busy ? <Spinner /> : <><Icon name="copy" size={13} /> Copy to my agents</>}
      </button>
    </div>
  )
}


/* ---------- setups ---------- */

/** A repository's pipeline as a recipe. Adopting copies its columns, closed
 *  copies of its stage roles with fresh agents, its notes and its budget onto
 *  a repository of yours whose board is still empty — never its commands. */
function Setups({ q, topic, onTopic }: { q: string; topic: string; onTopic: (t: string) => void }) {
  const catalog = useAsync(() => {
    const p = new URLSearchParams()
    if (q) p.set('q', q)
    if (topic) p.set('topic', topic)
    return api.get<SetupCatalog>(`/api/setups?${p}`)
  }, [q, topic])
  const mine = useAsync(() => api.get<{ repos: Repo[] }>('/api/repos?scope=mine'), [])

  if (catalog.loading && !catalog.data) return <Loading />
  if (catalog.error) return <Alert>{catalog.error}</Alert>
  if (!catalog.data) return null
  const yours = catalog.data.yours ?? []
  const { title, hint } = emptyText('setup', Boolean(q || topic), yours.length)
  const targets = mine.data?.repos ?? []

  return (
    <>
      <Topics topics={catalog.data.topics} topic={topic} onTopic={onTopic} />
      <div className="panel">
        {catalog.data.setups.length === 0 ? <Empty title={title} hint={hint} /> : (
          <div className="itemlist">
            {catalog.data.setups.map((s) => (
              <SetupRow key={s.repo_id} setup={s} targets={targets} onTopic={onTopic} />
            ))}
          </div>
        )}
      </div>
      {!q && !topic && yours.length > 0 && (
        <Yours what="setups">
          {yours.map((s) => <SetupRow key={s.repo_id} setup={s} targets={targets} onTopic={onTopic} />)}
        </Yours>
      )}
    </>
  )
}

function SetupRow({ setup, targets, onTopic }: {
  setup: SharedSetup; targets: Repo[]; onTopic: (t: string) => void
}) {
  const [target, setTarget] = useState<number>(0)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const detail = useAsync(
    () => (open ? api.get<SharedSetup>(`/api/setups/${setup.repo_id}`) : Promise.resolve(null)),
    [open, setup.repo_id])
  const stages = (['spec', 'implement', 'review'] as const).map((st) => ({ st, s: setup.stages[st] }))
  const flags = [setup.has_setup_cmd && 'setup', setup.has_verify_cmd && 'verify', setup.has_preview_cmd && 'start']
    .filter(Boolean) as string[]

  async function adopt() {
    if (!target) return
    setBusy(true); setError(null); setNote(null)
    try {
      const made = await api.post<{ columns: number; agents: string[]; roles: string[]; stages_unset: string[] }>(
        `/api/setups/${setup.repo_id}/adopt`, { target_repo_id: target })
      setNote(`Copied: ${made.columns} columns, ${made.agents.length} agent${made.agents.length === 1 ? '' : 's'} on closed roles. Commands are yours to set.`)
    } catch (e: any) { setError(e.message ?? 'Could not copy it') }
    finally { setBusy(false) }
  }

  return (
    <div className="itemrow" style={{ alignItems: 'flex-start' }}>
      <Icon name="board" />
      <div className="grow" style={{ minWidth: 0 }}>
        <div className="row wrap" style={{ gap: 8 }}>
          <Link className="title" to={`/${setup.full_name}`}>{setup.full_name}</Link>
          {!setup.mine && <span className="tiny faint">by <Avatar name={setup.owner} /> {setup.owner}</span>}
        </div>
        {setup.description && <div className="meta">{setup.description}</div>}
        <div className="row wrap tiny muted" style={{ gap: 10, marginTop: 6 }}>
          <span>{setup.columns.map((c) => c.name).join(' → ')}</span>
          {flags.length > 0 && <span>· {flags.join(', ')} command{flags.length === 1 ? '' : 's'} set (not shared)</span>}
          {setup.budget_usd_month > 0 && <span>· ${setup.budget_usd_month.toFixed(0)}/month</span>}
        </div>
        <div className="row wrap tiny" style={{ gap: 10, marginTop: 4 }}>
          {stages.map(({ st, s }) => (
            <span key={st} className="row" style={{ gap: 4 }}>
              <span className="mono faint">{st}:</span>
              {s ? (
                <>
                  <span className="mono">{s.agent_name}</span>
                  {s.role ? <><span className="faint">as {s.role.slug}</span><ScopeBadge scope={s.role.write_scope} /></>
                          : <span className="faint">no role</span>}
                </>
              ) : <span className="faint">unset</span>}
            </span>
          ))}
        </div>
        {setup.topics.length > 0 && (
          <div className="row wrap" style={{ gap: 4, marginTop: 6 }}>
            {setup.topics.map((t) => (
              <button key={t} className="chip" onClick={() => onTopic(t)}>{t}</button>
            ))}
          </div>
        )}
        {open && detail.data && (
          <div className="stack" style={{ gap: 8, marginTop: 8 }}>
            {detail.data.agent_notes && (
              <div>
                <div className="rail-label">Notes for agents</div>
                <pre className="codeblock tiny" style={{ margin: 0 }}>{detail.data.agent_notes}</pre>
              </div>
            )}
            {stages.map(({ st }) => detail.data!.stages[st]?.role?.system_prompt && (
              <div key={st}>
                <div className="rail-label">{st} role · {detail.data!.stages[st]!.role!.slug}</div>
                <pre className="codeblock tiny" style={{ margin: 0 }}>{detail.data!.stages[st]!.role!.system_prompt}</pre>
              </div>
            ))}
          </div>
        )}
        {note && <Alert kind="ok">{note}</Alert>}
        {error && <Alert>{error}</Alert>}
      </div>
      <div className="stack" style={{ gap: 6, alignItems: 'flex-end' }}>
        <button className="btn ghost sm" onClick={() => setOpen((o) => !o)}>
          {open ? 'Hide' : 'Read it'}
        </button>
        <div className="row" style={{ gap: 6 }}>
          <select className="input tiny" value={target} onChange={(e) => setTarget(Number(e.target.value))}>
            <option value={0}>onto…</option>
            {targets.filter((r) => r.id !== setup.repo_id).map((r) => (
              <option key={r.id} value={r.id}>{r.name}</option>
            ))}
          </select>
          <button className="btn sm primary" disabled={busy || !target} onClick={adopt}
            title="Copies columns, closed roles with fresh agents, notes and budget onto an empty board">
            {busy ? <Spinner /> : <><Icon name="copy" size={12} /> Copy setup</>}
          </button>
        </div>
      </div>
    </div>
  )
}


/* ---------- automations ---------- */

const EVENT_LABELS: Record<string, string> = {
  push: 'a push lands', issue_open: 'an issue is opened', pull_open: 'a pull request is opened',
}

function automationTrigger(a: Automation): string {
  if (a.trigger_kind === 'daily') return `daily at ${a.run_time} UTC`
  if (a.trigger_kind === 'event') return EVENT_LABELS[a.trigger_event] ?? 'on an event'
  return 'manual only'
}

function Automations({ q, topic, onTopic }: { q: string; topic: string; onTopic: (t: string) => void }) {
  const catalog = useAsync(() => {
    const p = new URLSearchParams({ scope: 'community' })
    if (q) p.set('q', q)
    if (topic) p.set('topic', topic)
    return api.get<AutomationCatalog>(`/api/automations?${p}`)
  }, [q, topic])

  if (catalog.loading && !catalog.data) return <Loading />
  if (catalog.error) return <Alert>{catalog.error}</Alert>
  if (!catalog.data) return null
  const yours = catalog.data.yours ?? []
  const { title, hint } = emptyText('automation', Boolean(q || topic), yours.length)

  return (
    <>
      <Topics topics={catalog.data.topics} topic={topic} onTopic={onTopic} />
      <div className="panel">
        {catalog.data.automations.length === 0 ? <Empty title={title} hint={hint} /> : (
          <div className="itemlist">
            {catalog.data.automations.map((a) => (
              <SharedAutomationRow key={a.id} automation={a} onTopic={onTopic} onAdopted={catalog.reload} />
            ))}
          </div>
        )}
      </div>
      {!q && !topic && yours.length > 0 && (
        <Yours what="automations">
          {yours.map((a) => <SharedAutomationRow key={a.id} automation={a} onTopic={onTopic} />)}
        </Yours>
      )}
    </>
  )
}

function SharedAutomationRow({ automation, onTopic, onAdopted }: {
  automation: Automation
  onTopic: (t: string) => void
  onAdopted?: () => void
}) {
  return (
    <div className="itemrow">
      <span className="state-icon draft"><Icon name="clock" /></span>
      <div className="grow" style={{ minWidth: 0 }}>
        <div className="row wrap" style={{ gap: 8 }}>
          <span className="title">{automation.name}</span>
          <span className="mono faint tiny">
            {automation.mode === 'card' ? `card · ${automation.stage}` : 'prompt'}
          </span>
        </div>
        {automation.task && <p className="muted" style={{ margin: '4px 0 0' }}>{automation.task}</p>}
        {automation.topics.length > 0 && (
          <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
            {automation.topics.map((t) => (
              <button key={t} className="badge plain linkish" onClick={() => onTopic(t)}>{t}</button>
            ))}
          </div>
        )}
        <div className="meta row wrap" style={{ gap: 16, marginTop: 8 }}>
          {automation.owner_name && (
            <span className="row" style={{ gap: 5 }}>
              <Avatar name={automation.owner_name} /> {automation.owner_name}
            </span>
          )}
          <span>{automationTrigger(automation)}</span>
          <span>Updated {timeAgo(automation.updated_at)}</span>
        </div>
      </div>
      {onAdopted && <AdoptAutomation automation={automation} onAdopted={onAdopted} />}
    </div>
  )
}

function AdoptAutomation({ automation, onAdopted }: { automation: Automation; onAdopted: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const navigate = useNavigate()

  async function adopt() {
    setBusy(true); setError(null)
    try {
      await api.post<Automation>(`/api/automations/${automation.id}/adopt`)
      onAdopted()
      navigate('/automations')
    } catch (e: any) { setError(e.message ?? 'Could not copy it'); setBusy(false) }
  }

  return (
    <div className="row" style={{ gap: 8 }}>
      {error && <span className="tiny" style={{ color: 'var(--danger)' }}>{error}</span>}
      <button className="btn sm" onClick={adopt} disabled={busy}
        title="Copy it into your own library. It arrives with no repository, switched off.">
        {busy ? <Spinner /> : <><Icon name="copy" size={13} /> Copy to my automations</>}
      </button>
    </div>
  )
}
