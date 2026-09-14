import { ReactNode, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, ClaudeSession, ServerAgentState, SpendWindow } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../lib/session'
import { bytes, fullDate, timeAgo } from '../lib/format'
import { Alert, Icon, Loading, Spinner } from '../components/ui'

/** Your server account's Claude Code, read as that account: the plan and how
 *  much of it is used, what it is connected to, what it is allowed, and what
 *  its sessions have burned. Everything here is read-only — the buttons that
 *  change it live under Account, and the numbers come back from the account's
 *  side without its login ever crossing over. */
export function ServerAgentPage() {
  const { host } = useSession()
  const state = useAsync(() => api.get<ServerAgentState>('/api/claude/inspect'), [])
  const [busy, setBusy] = useState(false)
  const data = state.data

  async function refresh() {
    setBusy(true)
    try {
      state.setData(await api.get<ServerAgentState>('/api/claude/inspect?fresh=true'))
    } catch { /* the stale view stays up; the next click tries again */ } finally {
      setBusy(false)
    }
  }

  const insp = data?.inspected
  const account = data?.account
  const who = account ? `${account.name}@${host}` : host

  return (
    <div>
      <div className="section-head">
        <div>
          <h1 className="h1">Server agent</h1>
          <p className="muted tiny" style={{ margin: '4px 0 0', maxWidth: 620 }}>
            The Claude Code your runs spend: its subscription and how much of it is used,
            its connectors, plugins and tools, its global settings, and what your sessions
            have burned — read as <span className="mono">{who}</span>.
          </p>
        </div>
        <span className="grow" />
        {insp?.at && <span className="tiny faint" title={fullDate(insp.at)}>as of {timeAgo(insp.at)}</span>}
        <button className="btn" disabled={busy || state.loading} onClick={() => void refresh()}>
          {busy ? <><Spinner /> Reading</> : <><Icon name="history" size={13} /> Refresh</>}
        </button>
      </div>

      {state.loading && !data && <Loading label="Asking your Claude Code" />}
      {state.error && <Alert>{state.error}</Alert>}

      {data && !data.can_act && (
        <div className="panel">
          <div className="panel-body">
            <Alert kind="warn">{data.problem}</Alert>
            <p className="tiny muted" style={{ margin: '12px 0 0' }}>
              <Link to="/account">Account</Link> shows how this gatekeep account is linked to a server account.
            </p>
          </div>
        </div>
      )}

      {insp && !insp.ok && <Alert>{insp.problem}</Alert>}

      {data && insp?.ok && (
        <div className="stack">
          <Overview data={data} />
          <Usage data={data} />
          <Sessions data={data} />
          <Spend spend={data.spend} />
          <div className="sa-two">
            <Connectors data={data} />
            <Plugins data={data} />
          </div>
          <div className="sa-two">
            <Tools data={data} />
            <Settings data={data} />
          </div>
        </div>
      )}
    </div>
  )
}

/* ---------- overview ---------- */

function Overview({ data }: { data: ServerAgentState }) {
  const s = data.inspected!.status
  const plan = data.inspected!.usage?.plan
  const settings = data.inspected!.settings
  const planName = plan
    ? plan.has_max ? 'Max' : plan.has_pro ? 'Pro' : (plan.organization_type || 'Claude')
    : (s?.subscription ? cap(s.subscription) : '')
  const tier = plan?.rate_limit_tier.match(/(\d+)x/)?.[1]
  return (
    <div className="sa-tiles">
      <Tile icon="shield" label="Subscription"
        value={planName ? <>{planName}{tier && <span className="faint"> {tier}×</span>}</> : '—'}
        hint={plan ? `${cap(plan.subscription_status || 'unknown')} · ${plan.billing_type.replace(/_/g, ' ')}` : (s?.problem || 'plan not readable')}
        tone={plan?.subscription_status === 'active' || s?.ready ? 'ok' : 'warn'} />
      <Tile icon="person" label="Signed in as"
        value={s?.email || (s?.signed_in ? 'signed in' : 'not signed in')}
        hint={s?.organization || s?.auth_method || ''}
        tone={s?.ready ? 'ok' : 'warn'} />
      <Tile icon="agent" label="Claude Code"
        value={s?.installed ? <span className="mono">{s.version || 'installed'}</span> : 'not installed'}
        hint={settings?.install.method ? `${settings.install.method} install · auto-update ${settings.install.auto_updates ? 'on' : 'off'}` : ''}
        tone={s?.installed ? 'ok' : 'warn'} />
      <Tile icon="settings" label="Default model"
        value={<span className="mono">{settings?.model || 'CLI default'}</span>}
        hint={settings?.install.startups != null ? `${settings.install.startups} launches since ${settings.install.first_start ? new Date(settings.install.first_start).toLocaleDateString() : 'install'}` : ''} />
    </div>
  )
}

function Tile({ icon, label, value, hint, tone }: {
  icon: string; label: string; value: ReactNode; hint?: string; tone?: 'ok' | 'warn'
}) {
  return (
    <div className={`card sa-tile${tone ? ` ${tone}` : ''}`}>
      <div className="row tiny muted"><Icon name={icon} size={13} /> {label}</div>
      <div className="sa-tile-value">{value}</div>
      {hint && <div className="tiny faint" style={{ overflowWrap: 'anywhere' }}>{hint}</div>}
    </div>
  )
}

/* ---------- usage ---------- */

/** One meter per window the plan reports. `limits` is the plan's own list and
 *  carries every window, including the model-scoped weekly one; the two named
 *  windows are the fallback for a response without it. `is_active` marks the
 *  window currently binding, not one that is spent — severity says that. */
interface MeterRow { key: string; label: string; pct: number; resets_at: string | null; note: string; bad: boolean }

const LIMIT_NAMES: Record<string, string> = {
  session: 'Session (5 hours)', weekly_all: 'Week (all models)', weekly_scoped: 'Week (scoped models)',
  five_hour: 'Session (5 hours)', seven_day: 'Week (all models)',
}

function meterRows(u: NonNullable<ServerAgentState['inspected']>['usage']): MeterRow[] {
  if (!u?.available) return []
  if (u.limits.length > 0) {
    return u.limits.map((l) => ({
      key: l.kind, label: LIMIT_NAMES[l.kind] ?? cap(l.kind.replace(/_/g, ' ')),
      pct: l.percent ?? 0, resets_at: l.resets_at,
      note: l.severity && l.severity !== 'normal' ? l.severity : (l.is_active ? 'binding now' : ''),
      bad: !!l.severity && l.severity !== 'normal',
    }))
  }
  const rows: MeterRow[] = []
  for (const [k, w] of Object.entries(u.windows)) {
    if (w) rows.push({ key: k, label: LIMIT_NAMES[k] ?? k, pct: w.utilization ?? 0, resets_at: w.resets_at,
                       note: w.locked_reason ?? '', bad: !!w.locked_reason })
  }
  for (const [m, w] of Object.entries(u.models)) {
    rows.push({ key: m, label: `Week (${cap(m)})`, pct: w.utilization ?? 0, resets_at: w.resets_at,
                note: w.locked_reason ?? '', bad: !!w.locked_reason })
  }
  return rows
}

function Usage({ data }: { data: ServerAgentState }) {
  const u = data.inspected!.usage
  const rows = meterRows(u)
  const worst = Math.max(0, ...rows.map((r) => r.pct))
  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="activity" /> <b>Usage</b>
        <span className="grow" />
        {u?.available
          ? <span className={`badge ${tone(worst)}`}>{Math.round(worst)}% used</span>
          : <span className="badge amber">Not readable</span>}
      </div>
      <div className="panel-body">
        {!u?.available && (
          <Alert kind="warn">
            {u?.error || 'No usage came back.'}{' '}
            {u?.error.includes('login') && <Link to="/account">Sign in under Account.</Link>}
          </Alert>
        )}
        {rows.length > 0 && (
          <div className="sa-meters">
            {rows.map((r) => <Meter key={r.key} row={r} />)}
          </div>
        )}
        {u?.available && (
          <div className="row wrap tiny faint" style={{ gap: 14, marginTop: 12 }}>
            {u.plan?.rate_limit_tier && <span className="mono">{u.plan.rate_limit_tier}</span>}
            <span>
              Extra usage {u.extra?.is_enabled
                ? <>on · {money(u.extra.used_credits, u.extra.decimal_places)} of {money(u.extra.monthly_limit, u.extra.decimal_places)} {u.extra.currency || ''}</>
                : 'off'}
            </span>
          </div>
        )}
      </div>
    </div>
  )
}

function Meter({ row }: { row: MeterRow }) {
  const pct = Math.max(0, Math.min(100, row.pct))
  return (
    <div className="sa-meter">
      <div className="row">
        <b>{row.label}</b>
        {row.note && <span className={`badge tiny ${row.bad ? 'red' : 'plain'}`}>{row.note}</span>}
        <span className="grow" />
        <span className="mono">{Math.round(pct)}%</span>
      </div>
      <div className="sa-bar"><div className={`sa-fill ${tone(pct)}`} style={{ width: `${pct}%` }} /></div>
      <div className="tiny faint">
        {row.resets_at ? <>resets {resetsIn(row.resets_at)} · {fullDate(row.resets_at)}</> : 'no reset scheduled'}
      </div>
    </div>
  )
}

/* ---------- sessions ---------- */

function Sessions({ data }: { data: ServerAgentState }) {
  const s = data.inspected!.sessions
  const [showAll, setShowAll] = useState(false)
  if (!s) return null
  const days = s.days.slice(0, 14)
  const peak = Math.max(1, ...days.map((d) => d.tokens.output))
  const list = showAll ? s.sessions : s.sessions.slice(0, 8)
  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="history" /> <b>Sessions</b>
        <span className="tiny faint">last {s.days_back} days</span>
        <span className="grow" />
        <span className="badge plain">{s.count} session{s.count === 1 ? '' : 's'}</span>
      </div>
      <div className="panel-body">
        <div className="sa-tokens">
          <Stat label="Output" value={tokens(s.total.output)} hint="what the model wrote" />
          <Stat label="Input" value={tokens(s.total.input)} hint="fresh, uncached" />
          <Stat label="Cache written" value={tokens(s.total.cache_create)} hint="context stored" />
          <Stat label="Cache read" value={tokens(s.total.cache_read)} hint="context replayed" />
        </div>
        {s.truncated && (
          <p className="tiny muted" style={{ margin: '8px 0 0' }}>
            Stopped after {bytes(s.scanned_bytes)} of transcripts; older sessions are not counted.
          </p>
        )}
        {Object.keys(s.models).length > 0 && (
          <div className="row wrap tiny faint" style={{ gap: 12, marginTop: 10 }}>
            {Object.entries(s.models).sort((a, b) => b[1].output - a[1].output).map(([m, t]) => (
              <span key={m}><span className="mono">{m}</span> · {tokens(t.output)} out</span>
            ))}
          </div>
        )}
      </div>

      {days.length > 0 && (
        <div className="panel-body">
          <div className="tiny muted" style={{ marginBottom: 8 }}>Output tokens by day</div>
          <div className="sa-days">
            {days.slice().reverse().map((d) => (
              <div key={d.date} className="sa-day" title={`${d.date}: ${d.sessions} session${d.sessions === 1 ? '' : 's'}, ${d.messages} replies, ${tokens(d.tokens.output)} out, ${tokens(d.tokens.cache_read)} cache read`}>
                <div className="sa-day-col"><div className="sa-day-fill" style={{ height: `${Math.max(3, (d.tokens.output / peak) * 100)}%` }} /></div>
                <div className="tiny faint mono">{d.date.slice(5)}</div>
              </div>
            ))}
          </div>
        </div>
      )}

      {s.projects.length > 0 && (
        <div className="panel-body">
          <div className="tiny muted" style={{ marginBottom: 8 }}>By project</div>
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th>Directory</th><th>Sessions</th><th>Replies</th><th>Output</th><th>Cache read</th><th>Last active</th></tr></thead>
              <tbody>
                {s.projects.slice(0, 12).map((p) => (
                  <tr key={p.cwd}>
                    <td className="mono">{p.cwd || '(unknown)'}</td>
                    <td>{p.sessions}</td><td>{p.messages}</td>
                    <td>{tokens(p.tokens.output)}</td><td>{tokens(p.tokens.cache_read)}</td>
                    <td className="faint" title={fullDate(p.last_at)}>{timeAgo(p.last_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {s.sessions.length > 0 && (
        <div className="panel-body">
          <div className="tiny muted" style={{ marginBottom: 8 }}>Recent sessions</div>
          <div className="sa-sessions">
            {list.map((x) => <SessionRow key={x.id} s={x} />)}
          </div>
          {s.sessions.length > 8 && (
            <button className="btn sm" style={{ marginTop: 10 }} onClick={() => setShowAll(!showAll)}>
              {showAll ? 'Show fewer' : `Show all ${s.sessions.length}`}
            </button>
          )}
        </div>
      )}
    </div>
  )
}

function SessionRow({ s }: { s: ClaudeSession }) {
  return (
    <div className="sa-session">
      <div className="grow" style={{ minWidth: 0 }}>
        <div style={{ overflowWrap: 'anywhere' }}>{s.title || <span className="faint">untitled</span>}</div>
        <div className="row wrap tiny faint" style={{ gap: 10 }}>
          <span className="mono">{s.cwd}</span>
          {s.branch && <span><Icon name="branch" size={11} /> {s.branch}</span>}
          {s.model && <span className="mono">{s.model}</span>}
        </div>
      </div>
      <div className="sa-session-nums tiny">
        <span>{s.messages} repl{s.messages === 1 ? 'y' : 'ies'}</span>
        <span className="mono">{tokens(s.tokens.output)} out</span>
        <span className="faint" title={fullDate(s.last_at)}>{timeAgo(s.last_at)}</span>
      </div>
    </div>
  )
}

/* ---------- gatekeep spend ---------- */

function Spend({ spend }: { spend: ServerAgentState['spend'] }) {
  const rows: [string, SpendWindow][] = [['Last 24 hours', spend.day], ['Last 7 days', spend.week], ['Last 30 days', spend.month], ['All time', spend.all]]
  const nothing = spend.all.runs === 0 && spend.all.conversations === 0
  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="run" /> <b>Spent through gatekeep</b>
        <span className="tiny faint">your agents' runs and conversations, as the CLI reported</span>
      </div>
      <div className="panel-body">
        {nothing ? <p className="tiny muted" style={{ margin: 0 }}>Nothing has run under your agents yet. <Link to="/runs">Runs</Link> is where they will show.</p> : (
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead><tr><th></th><th>Runs</th><th>Succeeded</th><th>Failed</th><th>Run cost</th><th>Tokens in / out</th><th>Conversations</th><th>Chat cost</th></tr></thead>
              <tbody>
                {rows.map(([label, w]) => (
                  <tr key={label}>
                    <td>{label}</td>
                    <td>{w.runs}</td><td>{w.succeeded}</td><td>{w.failed}</td>
                    <td className="mono">${w.run_cost.toFixed(2)}</td>
                    <td className="mono">{tokens(w.input_tokens)} / {tokens(w.output_tokens)}</td>
                    <td>{w.conversations}</td>
                    <td className="mono">${w.conversation_cost.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}

/* ---------- connectors ---------- */

function Connectors({ data }: { data: ServerAgentState }) {
  const m = data.inspected!.mcp
  const servers = m?.servers ?? []
  const up = servers.filter((s) => s.state === 'connected').length
  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="globe" /> <b>Connectors</b>
        <span className="tiny faint">MCP servers</span>
        <span className="grow" />
        {servers.length > 0 && <span className={`badge ${up === servers.length ? 'green' : 'amber'}`}>{up} of {servers.length} connected</span>}
      </div>
      <div className="panel-body">
        {m?.error && <Alert kind="warn">{m.error}</Alert>}
        {!m?.error && servers.length === 0 && <p className="tiny muted" style={{ margin: 0 }}>No MCP servers are configured for this account.</p>}
        <div className="sa-list">
          {servers.map((s) => (
            <div key={s.name} className="sa-item">
              <Icon name={s.state === 'connected' ? 'check-circle' : s.state === 'needs_auth' ? 'alert' : 'x-circle'} />
              <div className="grow" style={{ minWidth: 0 }}>
                <div>{s.name} <span className="badge plain tiny">{s.transport}</span></div>
                <div className="tiny faint mono" style={{ overflowWrap: 'anywhere' }}>{s.target}</div>
              </div>
              <span className={`badge tiny ${s.state === 'connected' ? 'green' : s.state === 'needs_auth' ? 'amber' : 'red'}`}>{s.detail || s.state}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

/* ---------- plugins ---------- */

function Plugins({ data }: { data: ServerAgentState }) {
  const p = data.inspected!.plugins
  const plugins = p?.plugins ?? []
  const on = plugins.filter((x) => x.enabled).length
  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="book" /> <b>Plugins</b>
        <span className="grow" />
        {plugins.length > 0 && <span className="badge plain">{on} enabled</span>}
      </div>
      <div className="panel-body">
        {plugins.length === 0 && <p className="tiny muted" style={{ margin: 0 }}>No plugins installed.</p>}
        <div className="sa-list">
          {plugins.map((x) => (
            <div key={x.key} className="sa-item">
              <Icon name={x.enabled ? 'check-circle' : 'x-circle'} />
              <div className="grow" style={{ minWidth: 0 }}>
                <div>{x.name} {x.version && <span className="mono faint tiny">v{x.version}</span>}</div>
                <div className="tiny faint">{x.marketplace}{x.scope && ` · ${x.scope}`}{x.updated_at && ` · updated ${timeAgo(x.updated_at)}`}</div>
              </div>
              {!x.enabled && <span className="badge plain tiny">off</span>}
              {x.enabled && !x.version && <span className="badge amber tiny">not installed</span>}
            </div>
          ))}
        </div>
        {p && p.marketplaces.length > 0 && (
          <div className="tiny faint" style={{ marginTop: 10 }}>
            Marketplaces: {p.marketplaces.map((m) => <span key={m.name} className="mono" style={{ marginRight: 8 }}>{m.name}{m.source && ` (${m.source})`}</span>)}
          </div>
        )}
      </div>
    </div>
  )
}

/* ---------- tools ---------- */

function Tools({ data }: { data: ServerAgentState }) {
  const f = data.inspected!.files
  const st = data.inspected!.settings
  const [open, setOpen] = useState<string | null>(null)
  return (
    <div className="panel">
      <div className="panel-head"><Icon name="role" /> <b>Tools and rules</b></div>
      <div className="panel-body">
        <dl className="kv">
          <dt>Skills</dt>
          <dd><Chips items={f?.skills ?? []} open={open === 'skills'} toggle={() => setOpen(open === 'skills' ? null : 'skills')} /></dd>
          <dt>Subagents</dt>
          <dd><Chips items={f?.agents ?? []} open={open === 'agents'} toggle={() => setOpen(open === 'agents' ? null : 'agents')} /></dd>
          <dt>Commands</dt>
          <dd><Chips items={f?.commands ?? []} open={open === 'commands'} toggle={() => setOpen(open === 'commands' ? null : 'commands')} /></dd>
          <dt>Hooks</dt>
          <dd>
            {st && st.hooks.length > 0 ? st.hooks.map((h, i) => (
              <div key={i} className="tiny" style={{ overflowWrap: 'anywhere' }}>
                <span className="badge plain tiny">{h.event}{h.matcher && `:${h.matcher}`}</span>{' '}
                <span className="mono">{h.command}</span>{h.timeout != null && <span className="faint"> · {h.timeout}s</span>}
              </div>
            )) : <span className="faint">none</span>}
          </dd>
          <dt>Allowed</dt>
          <dd><Rules items={st?.permissions.allow ?? []} /></dd>
          <dt>Denied</dt>
          <dd><Rules items={st?.permissions.deny ?? []} /></dd>
          {st && st.permissions.ask.length > 0 && <><dt>Asks</dt><dd><Rules items={st.permissions.ask} /></dd></>}
          <dt>Permission mode</dt>
          <dd>{st?.permissions.default_mode || <span className="faint">default</span>}{st?.auto_mode && <span className="badge plain tiny" style={{ marginLeft: 6 }}>auto mode configured</span>}</dd>
        </dl>
      </div>
    </div>
  )
}

function Chips({ items, open, toggle }: { items: string[]; open: boolean; toggle: () => void }) {
  if (items.length === 0) return <span className="faint">none</span>
  const shown = open ? items : items.slice(0, 6)
  return (
    <div className="row wrap" style={{ gap: 4 }}>
      {shown.map((x) => <span key={x} className="badge plain tiny mono">{x}</span>)}
      {items.length > 6 && (
        <button className="btn sm" style={{ height: 18, padding: '0 6px', fontSize: 11 }} onClick={toggle}>
          {open ? 'fewer' : `+${items.length - 6} more`}
        </button>
      )}
    </div>
  )
}

function Rules({ items }: { items: string[] }) {
  if (items.length === 0) return <span className="faint">none</span>
  return <div className="tiny">{items.map((r) => <div key={r} className="mono" style={{ overflowWrap: 'anywhere' }}>{r}</div>)}</div>
}

/* ---------- settings ---------- */

function Settings({ data }: { data: ServerAgentState }) {
  const st = data.inspected!.settings
  const f = data.inspected!.files
  const s = data.inspected!.status
  return (
    <div className="panel">
      <div className="panel-head"><Icon name="settings" /> <b>Global settings</b></div>
      <div className="panel-body">
        <dl className="kv">
          <dt>Model</dt><dd className="mono">{st?.model || <span className="faint">CLI default</span>}</dd>
          <dt>Theme</dt><dd>{st?.theme || <span className="faint">default</span>}</dd>
          <dt>Status line</dt><dd>{st?.status_line ? 'configured' : <span className="faint">none</span>}</dd>
          <dt>Environment</dt>
          <dd>{st && st.env_names.length > 0
            ? <span className="tiny">{st.env_names.map((n) => <span key={n} className="badge plain tiny mono" style={{ marginRight: 4 }}>{n}</span>)} <span className="faint">values are not shown</span></span>
            : <span className="faint">none set</span>}</dd>
          <dt>Install</dt>
          <dd>{s?.path ? <span className="mono tiny" style={{ overflowWrap: 'anywhere' }}>{s.path}</span> : <span className="faint">not installed</span>}
            {st?.install.method && <div className="tiny faint">{st.install.method} · auto-updates {st.install.auto_updates === false ? 'off' : 'on'}</div>}</dd>
          <dt>Config dir</dt><dd className="mono tiny" style={{ overflowWrap: 'anywhere' }}>{f?.config_dir || s?.config_dir || ''}</dd>
          <dt>Global memory</dt>
          <dd>{f?.memory.exists
            ? <>CLAUDE.md · {bytes(f.memory.bytes)} <span className="faint">· edited {timeAgo(f.memory.modified_at)}</span></>
            : <span className="faint">no ~/.claude/CLAUDE.md</span>}</dd>
          <dt>Projects known</dt><dd>{st?.install.projects ?? 0}</dd>
          {st && st.install.user_mcp_servers.length > 0 && (
            <><dt>User MCP</dt><dd className="mono tiny">{st.install.user_mcp_servers.join(', ')}</dd></>
          )}
          {st && st.other_keys.length > 0 && (
            <><dt>Also set</dt><dd className="tiny faint mono" style={{ overflowWrap: 'anywhere' }}>{st.other_keys.join(', ')}</dd></>
          )}
        </dl>
      </div>
    </div>
  )
}

/* ---------- small helpers ---------- */

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="sa-stat">
      <div className="tiny muted">{label}</div>
      <div className="sa-stat-value mono">{value}</div>
      {hint && <div className="tiny faint">{hint}</div>}
    </div>
  )
}

function tone(pct: number) {
  return pct >= 90 ? 'red' : pct >= 70 ? 'amber' : 'green'
}

function cap(s: string) {
  return s ? s[0].toUpperCase() + s.slice(1) : s
}

export function tokens(n: number | null | undefined): string {
  if (n == null) return '—'
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)}B`
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  if (n >= 1e3) return `${(n / 1e3).toFixed(n >= 1e5 ? 0 : 1)}k`
  return String(n)
}

function money(n: number | null, places: number | null) {
  if (n == null) return '—'
  const p = places ?? 2
  return (n / Math.pow(10, p)).toFixed(p)
}

function resetsIn(iso: string) {
  const ms = new Date(iso).getTime() - Date.now()
  if (Number.isNaN(ms)) return ''
  if (ms <= 0) return 'now'
  const mins = Math.round(ms / 60000)
  if (mins < 60) return `in ${mins} min`
  const hours = Math.floor(mins / 60)
  if (hours < 48) return `in ${hours}h ${mins % 60}m`
  return `in ${Math.round(hours / 24)} days`
}
