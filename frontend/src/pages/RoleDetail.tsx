import { useEffect, useState } from 'react'
import { useParams, Link } from 'react-router-dom'
import { api, AgentRole, WriteScope } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { Alert, Icon, Loading, ScopeBadge, Spinner } from '../components/ui'

const SCOPES: { id: WriteScope; label: string; hint: string }[] = [
  { id: 'none', label: 'Nothing', hint: 'The run commits no files at all. Its report is the run summary.' },
  { id: 'docs', label: 'Docs only', hint: 'Markdown and docs/. Source changes are discarded before the commit.' },
  { id: 'code', label: 'Code', hint: 'Anything except secrets, local state and .claude/.' },
]

export function RoleDetailPage() {
  const { roleId } = useParams()
  const role = useAsync(() => api.get<AgentRole>(`/api/roles/${roleId}`), [roleId])
  return (
    <div style={{ maxWidth: 820, margin: '0 auto' }}>
      <Link to="/roles" className="muted tiny">← Roles</Link>
      {role.loading && !role.data && <Loading />}
      {role.error && <Alert>{role.error}</Alert>}
      {role.data && <RoleEditor role={role.data} onSaved={role.reload} />}
    </div>
  )
}

function RoleEditor({ role, onSaved }: { role: AgentRole; onSaved: () => void }) {
  const [draft, setDraft] = useState(role)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  useEffect(() => { setDraft(role); setSaved(false) }, [role])
  const set = <K extends keyof AgentRole>(k: K, v: AgentRole[K]) => {
    setDraft({ ...draft, [k]: v }); setSaved(false)
  }
  const dirty = JSON.stringify(draft) !== JSON.stringify(role)

  async function save() {
    setBusy(true); setError(null)
    try {
      await api.patch(`/api/roles/${role.id}`, {
        name: draft.name, description: draft.description,
        system_prompt: draft.system_prompt, model: draft.model, effort: draft.effort,
        tools: draft.tools, allowed_tools: draft.allowed_tools,
        disallowed_tools: draft.disallowed_tools,
        max_budget_usd: draft.max_budget_usd, max_turns: draft.max_turns,
        timeout_seconds: draft.timeout_seconds,
        restricted: !!draft.restricted, write_scope: draft.write_scope,
      })
      setSaved(true); onSaved()
    } catch (err: any) {
      setError(err.message ?? 'Could not save the role')
    }
    setBusy(false)
  }

  return (
    <>
      <div className="section-head">
        <div>
          <h1 className="h1"><Icon name="role" size={18} /> {role.name}</h1>
          <p className="muted tiny mono" style={{ margin: '4px 0 0' }}>{role.slug}</p>
        </div>
        <span className="grow" />
        <ScopeBadge scope={draft.write_scope} />
        <button className="btn primary" disabled={busy || !dirty} onClick={save}>
          {busy ? <Spinner /> : saved && !dirty ? 'Saved' : 'Save'}
        </button>
      </div>

      {error && <Alert>{error}</Alert>}
      {role.builtin === 1 && !role.edited && (
        <p className="muted tiny" style={{ marginTop: 0 }}>
          A shipped role. Editing it stops gitit from updating it on future upgrades.
        </p>
      )}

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
          <div className="field">
            <label htmlFor="rp">Instructions</label>
            <textarea id="rp" className="input mono" rows={16} value={draft.system_prompt}
              onChange={(e) => set('system_prompt', e.target.value)} />
            <span className="hint">
              Appended to the agent's system prompt. Nothing from a card, issue or
              repository is ever added to this — only what you write here.
            </span>
          </div>
          <div className="row" style={{ gap: 12 }}>
            <div className="field grow">
              <label htmlFor="rm">Model</label>
              <input id="rm" className="input mono" value={draft.model} placeholder="sonnet"
                onChange={(e) => set('model', e.target.value)} />
            </div>
            <div className="field grow">
              <label htmlFor="re">Effort</label>
              <select id="re" className="input" value={draft.effort}
                onChange={(e) => set('effort', e.target.value)}>
                {['', 'low', 'medium', 'high', 'xhigh', 'max'].map((v) => (
                  <option key={v} value={v}>{v || 'default'}</option>
                ))}
              </select>
            </div>
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-head"><b>Limits</b></div>
        <div className="panel-body">
          <div className="field">
            <label>What it may commit</label>
            {SCOPES.map((s) => (
              <label key={s.id} className="checkline">
                <input type="radio" name="scope" checked={draft.write_scope === s.id}
                  onChange={() => set('write_scope', s.id)} />
                <span><b>{s.label}</b> — <span className="muted">{s.hint}</span></span>
              </label>
            ))}
            <span className="hint">
              Enforced when gitit stages the commit, so it holds whether or not the
              agent cooperates.
            </span>
          </div>

          <div className="row" style={{ gap: 12 }}>
            <div className="field grow">
              <label htmlFor="rb">Budget (USD)</label>
              <input id="rb" className="input mono" type="number" step="0.25" min="0"
                value={draft.max_budget_usd}
                onChange={(e) => set('max_budget_usd', Number(e.target.value))} />
              <span className="hint">The CLI stops the run at this. 0 uses the server default.</span>
            </div>
            <div className="field grow">
              <label htmlFor="rt">Timeout (seconds)</label>
              <input id="rt" className="input mono" type="number" min="0"
                value={draft.timeout_seconds}
                onChange={(e) => set('timeout_seconds', Number(e.target.value))} />
            </div>
          </div>

          <div className="field">
            <label htmlFor="rtools">Tools available</label>
            <input id="rtools" className="input mono" value={draft.tools}
              placeholder="Read, Glob, Grep, Write, Edit"
              onChange={(e) => set('tools', e.target.value)} />
            <span className="hint">The whole toolset this role gets. Empty means the CLI default.</span>
          </div>
          <div className="field">
            <label htmlFor="rdeny">Tools denied</label>
            <input id="rdeny" className="input mono" value={draft.disallowed_tools}
              placeholder="Bash, Task, WebFetch"
              onChange={(e) => set('disallowed_tools', e.target.value)} />
            <span className="hint">Task is always denied — a subagent escapes this role's budget.</span>
          </div>
          <div className="field">
            <label htmlFor="rallow">Pre-approved</label>
            <input id="rallow" className="input mono" value={draft.allowed_tools}
              placeholder="Bash(git diff:*)"
              onChange={(e) => set('allowed_tools', e.target.value)} />
            <span className="hint">
              This <em>grants</em> — it skips the permission prompt for what it lists.
              It never narrows anything.
            </span>
          </div>

          <label className="checkline">
            <input type="checkbox" checked={!!draft.restricted}
              onChange={(e) => set('restricted', e.target.checked ? 1 : 0)} />
            <span>
              <b>Restricted</b> — <span className="muted">
                drops the command-running tools and confines file access to the
                worktree. Right for anything that only reads and writes prose.
              </span>
            </span>
          </label>
        </div>
      </div>
    </>
  )
}
