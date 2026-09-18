import { useEffect, useState } from 'react'
import { useNavigate, useParams, Link } from 'react-router-dom'
import { api, AgentRole, WriteScope } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { Alert, Avatar, Icon, Loading, ScopeBadge, Spinner } from '../components/ui'
import {
  LockedPanel, OPTION_GROUPS, OptionPanel, OptionRow, OptionValue, optionField,
} from '../components/CliOptions'

const SCOPES: { id: WriteScope; label: string; hint: string }[] = [
  { id: 'none', label: 'Nothing', hint: 'The run commits no files at all. Its report is the run summary.' },
  { id: 'docs', label: 'Docs only', hint: 'Markdown and docs/. Source changes are discarded before the commit.' },
  { id: 'code', label: 'Code', hint: 'Anything except secrets, local state and .claude/.' },
]

export function RoleDetailPage() {
  const { roleId } = useParams()
  const role = useAsync(() => api.get<AgentRole>(`/api/roles/${roleId}`), [roleId])
  const mine = role.data?.mine !== false
  return (
    <div>
      <Link to={mine ? '/roles' : '/community?tab=roles'} className="muted tiny">
        ← {mine ? 'Roles' : 'Community Tools'}
      </Link>
      {role.loading && !role.data && <Loading />}
      {role.error && <Alert>{role.error}</Alert>}
      {role.data && (mine
        ? <RoleEditor role={role.data} onSaved={role.reload} />
        : <SharedRole role={role.data} />)}
    </div>
  )
}

/** Somebody else's role, shared. Read it, then take a copy — the copy is what
 *  you edit, because editing theirs is not a thing that can happen. */
function SharedRole({ role }: { role: AgentRole }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const navigate = useNavigate()

  async function adopt() {
    setBusy(true); setError(null)
    try {
      const copy = await api.post<AgentRole>(`/api/roles/${role.id}/adopt`)
      navigate(`/roles/${copy.id}`)
    } catch (e: any) { setError(e.message ?? 'Could not copy it'); setBusy(false) }
  }

  return (
    <>
      <div className="section-head">
        <div>
          <h1 className="h1"><Icon name="role" size={18} /> {role.name}</h1>
          <p className="muted tiny" style={{ margin: '4px 0 0' }}>
            <span className="mono">{role.slug}</span>
            {role.owner_name && <> · shared by <Avatar name={role.owner_name} /> {role.owner_name}</>}
          </p>
        </div>
        <span className="grow" />
        <ScopeBadge scope={role.write_scope} />
        <a className="btn" href={`/api/roles/${role.id}/export`} download={`${role.slug}.md`}
          title="The role as a file, in the format Import reads">
          <Icon name="copy" size={13} /> Download
        </a>
        <button className="btn primary" onClick={adopt} disabled={busy}>
          {busy ? <Spinner /> : <><Icon name="copy" size={13} /> Copy to my roles</>}
        </button>
      </div>

      {error && <Alert>{error}</Alert>}
      <p className="muted tiny" style={{ marginTop: 0 }}>
        Your copy arrives able to commit nothing and pre-approving nothing,
        whatever this one is set to — {role.owner_name || 'its author'} does not
        get to decide what your runs may leave behind. Widen it yourself once you
        have read it.
      </p>

      <div className="panel">
        <div className="panel-head"><b>What it is for</b></div>
        <div className="panel-body">
          <p className="muted" style={{ marginTop: 0 }}>{role.description || 'No description.'}</p>
          <div className="row wrap tiny faint" style={{ gap: 14 }}>
            <span className="mono">{role.model || 'default model'}</span>
            {role.effort && <span className="mono">{role.effort} effort
              {role.effort === 'ultracode' && ' (your copy uses the default)'}</span>}
            {role.max_budget_usd > 0 && <span className="mono">${role.max_budget_usd.toFixed(2)} cap</span>}
            {role.timeout_seconds > 0 && <span className="mono">{role.timeout_seconds}s timeout</span>}
            {!!role.restricted && <span>restricted</span>}
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><b>Instructions</b></div>
        <div className="panel-body">
          <pre className="codeblock">{role.system_prompt}</pre>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><b>Tools it asks for</b></div>
        <div className="panel-body">
          <p className="tiny muted" style={{ marginTop: 0 }}>
            Available: <span className="mono">{role.tools || 'the CLI default'}</span><br />
            Denied: <span className="mono">{role.disallowed_tools || 'nothing beyond Task'}</span><br />
            Pre-approved: <span className="mono">{role.allowed_tools || 'nothing'}</span>
            {role.allowed_tools && (
              <> — <b>dropped from your copy.</b> Pre-approval grants, it never narrows.</>
            )}
          </p>
        </div>
      </div>

      <SharedOptions role={role} />
    </>
  )
}

/** What a copy would not keep. Mirrors `roles.close_role`. */
const DROPPED_ON_COPY = new Set(['allow_subagents', 'subagents', 'subagent_prompt',
  'forward_subagent_text', 'prompt_mode'])
const SHOWN_ELSEWHERE = new Set(['system_prompt', 'model', 'effort', 'tools',
  'allowed_tools', 'disallowed_tools', 'max_budget_usd', 'timeout_seconds', 'restricted'])

/** The rest of the role's CLI options, only the ones it actually sets. */
function SharedOptions({ role }: { role: AgentRole }) {
  const row = role as unknown as Record<string, OptionValue>
  const set = OPTION_GROUPS.flatMap((g) => g.fields)
    .filter((f) => !SHOWN_ELSEWHERE.has(f.key))
    .filter((f) => row[f.key] && !(f.key === 'prompt_mode' && row[f.key] === 'append'))
  if (set.length === 0) return null
  return (
    <div className="panel">
      <div className="panel-head"><b>Other CLI options</b></div>
      <div className="panel-body">
        <table className="options-locked">
          <tbody>
            {set.map((f) => (
              <tr key={f.key}>
                <td className="tiny">{f.label}</td>
                <td className="mono tiny">
                  {f.kind === 'bool' ? 'on' : String(row[f.key])}
                  {DROPPED_ON_COPY.has(f.key) && <b className="muted"> (dropped from your copy)</b>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/** The role fields the editor saves. Everything a role owns except its
 *  identity and the catalog columns, which have their own endpoint. */
const EDITABLE = ['name', 'description', 'write_scope',
  ...OPTION_GROUPS.flatMap((g) => g.fields.map((f) => f.key))] as const

function RoleEditor({ role, onSaved }: { role: AgentRole; onSaved: () => void }) {
  const [draft, setDraft] = useState(role)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  useEffect(() => { setDraft(role); setSaved(false) }, [role])
  const set = (k: string, v: unknown) => {
    setDraft({ ...draft, [k]: v }); setSaved(false)
  }
  const dirty = JSON.stringify(draft) !== JSON.stringify(role)
  const value = (k: string) => (draft as unknown as Record<string, OptionValue>)[k]

  async function save() {
    setBusy(true); setError(null)
    try {
      const body: Record<string, unknown> = {}
      for (const k of EDITABLE) {
        const field = optionField(k)
        // The API takes switches as booleans; the row stores them as 0/1.
        body[k] = field?.kind === 'bool' ? !!value(k) : value(k) ?? ''
      }
      await api.patch(`/api/roles/${role.id}`, body)
      setSaved(true); onSaved()
    } catch (err: any) {
      setError(err.message ?? 'Could not save the role')
    }
    setBusy(false)
  }

  const prompt = OPTION_GROUPS.find((g) => g.id === 'prompt')!

  return (
    <>
      <div className="section-head">
        <div>
          <h1 className="h1"><Icon name="role" size={18} /> {role.name}</h1>
          <p className="muted tiny mono" style={{ margin: '4px 0 0' }}>{role.slug}</p>
        </div>
        <span className="grow" />
        <ScopeBadge scope={draft.write_scope} />
        <a className="btn" href={`/api/roles/${role.id}/export`} download={`${role.slug}.md`}
          title="The role as a file, in the format Import reads">
          <Icon name="copy" size={13} /> Download
        </a>
        <button className="btn primary" disabled={busy || !dirty} onClick={save}>
          {busy ? <Spinner /> : saved && !dirty ? 'Saved' : 'Save'}
        </button>
      </div>

      {error && <Alert>{error}</Alert>}
      {role.builtin === 1 && !role.edited && (
        <p className="muted tiny" style={{ marginTop: 0 }}>
          A shipped role. Editing it stops gatekeep from updating it on future upgrades.
        </p>
      )}

      {/* What it is told on one side, what it may leave on the other: a wide
          window gets two columns of form instead of one stretched one. */}
      <div className="review-grid">
        <div className="panel">
          <div className="panel-head"><b>Behaviour</b></div>
          <div className="panel-body">
            <div className="field">
              <label htmlFor="rn">Name</label>
              <input id="rn" className="input" value={draft.name}
                onChange={(e) => set('name', e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="rd">What it is for</label>
              <input id="rd" className="input" value={draft.description}
                onChange={(e) => set('description', e.target.value)} />
            </div>
            {prompt.fields.map((f) => (
              <OptionRow key={f.key} field={f} value={value(f.key)} idPrefix="role"
                onChange={(v) => set(f.key, v)} />
            ))}
          </div>
        </div>

        <div>
          <div className="panel">
            <div className="panel-head"><b>What it may commit</b></div>
            <div className="panel-body">
              <div className="field">
                {SCOPES.map((s) => (
                  <label key={s.id} className="checkline">
                    <input type="radio" name="scope" checked={draft.write_scope === s.id}
                      onChange={() => set('write_scope', s.id)} />
                    <span><b>{s.label}</b> — <span className="muted">{s.hint}</span></span>
                  </label>
                ))}
                <span className="hint">
                  Enforced when gatekeep stages the commit, so it holds whether or not the
                  agent cooperates.
                </span>
              </div>
            </div>
          </div>

          <SharePanel role={role} onSaved={onSaved} />
        </div>
      </div>

      <div className="options-grid">
        {OPTION_GROUPS.filter((g) => g.id !== 'prompt').map((g) => (
          <OptionPanel key={g.id} group={g}>
            {g.fields.map((f) => (
              <OptionRow key={f.key} field={f} value={value(f.key)} idPrefix="role"
                onChange={(v) => set(f.key, v)} />
            ))}
          </OptionPanel>
        ))}
        <LockedPanel />
      </div>
    </>
  )
}

/** Listing a role hands every other account on this gatekeep the instructions and
 *  the tool policy their runs would work under. Its own panel and its own save,
 *  the way a repo's is, so it is never a checkbox somebody flips on the way past. */
function SharePanel({ role, onSaved }: { role: AgentRole; onSaved: () => void }) {
  const [published, setPublished] = useState(role.published)
  const [topics, setTopics] = useState(role.topics.join(', '))
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const shipped = role.builtin === 1 && !role.edited

  useEffect(() => {
    setPublished(role.published); setTopics(role.topics.join(', ')); setSaved(false)
  }, [role])

  async function save() {
    setBusy(true); setError(null); setSaved(false)
    try {
      const got = await api.put<AgentRole>(`/api/roles/${role.id}/publish`, {
        published, topics: topics.split(',').map((t) => t.trim()).filter(Boolean),
      })
      setTopics(got.topics.join(', '))
      setSaved(true)
      onSaved()
    } catch (e: any) {
      setError(e.message ?? 'Could not save')
    } finally { setBusy(false) }
  }

  return (
    <div className="panel">
      <div className="panel-head"><Icon name="globe" size={13} /> <b>Community Tools</b></div>
      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        {saved && (
          <Alert kind="ok">
            {published
              ? 'Shared. Everyone else on this gatekeep can read it and take a copy — your own roles are never listed back to you there.'
              : 'Unlisted. Copies people already took are theirs and stay as they are.'}
          </Alert>
        )}
        <div className="checkline">
          <input id="rpub" type="checkbox" checked={published} disabled={shipped}
            onChange={(e) => { setPublished(e.target.checked); setSaved(false) }} />
          <label htmlFor="rpub" className="body">
            <b>Share this role</b>
            <span>
              {shipped
                ? 'A shipped role — every account here already has it. Edit it first, and your version becomes shareable.'
                : 'Lists it for everyone on this gatekeep. They can read the instructions and copy it; what they get commits nothing until they widen it themselves.'}
            </span>
          </label>
        </div>
        <div className="field">
          <label htmlFor="rtop">Topics</label>
          <input id="rtop" className="input mono" value={topics} placeholder="spec, review, docs"
            onChange={(e) => { setTopics(e.target.value); setSaved(false) }} />
          <span className="hint">
            Comma-separated, up to eight. Lowercase letters, digits and dashes — anything else is dropped.
          </span>
        </div>
        <button className="btn primary" onClick={save} disabled={busy || shipped}>
          {busy ? <Spinner /> : 'Save'}
        </button>
      </div>
    </div>
  )
}
