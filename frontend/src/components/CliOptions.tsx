import { ReactNode } from 'react'
import { Icon } from './ui'

/** The `claude -p` options a role sets and an agent may override. The field
 *  keys are the role's columns; the backend's `roles.OPTIONS` checks each. */

export type OptionValue = string | number | boolean | undefined

type Kind = 'text' | 'mono' | 'number' | 'bool' | 'select' | 'textarea'

export interface OptionField {
  key: string
  label: string
  kind: Kind
  hint: ReactNode
  flag: string
  placeholder?: string
  step?: string
  choices?: { value: string; label: string }[]
}

export interface OptionGroup {
  id: string
  title: string
  icon: string
  /** Shut until opened. The groups most roles never touch start closed. */
  closed?: boolean
  intro?: ReactNode
  fields: OptionField[]
}

export const OPTION_GROUPS: OptionGroup[] = [
  {
    id: 'model', title: 'Model', icon: 'agent',
    fields: [
      { key: 'model', label: 'Model', kind: 'mono', flag: '--model', placeholder: 'sonnet',
        hint: 'An alias such as sonnet, opus, haiku or fable, or a full model ID. Empty uses the account default.' },
      { key: 'effort', label: 'Effort', kind: 'select', flag: '--effort',
        choices: ['', 'low', 'medium', 'high', 'xhigh', 'max', 'ultracode']
          .map((v) => ({ value: v, label: v || 'default' })),
        hint: 'Which levels exist depends on the model. Ultracode runs subagents, so it needs Allow subagents.' },
      { key: 'fallback_model', label: 'Fallback models', kind: 'mono', flag: '--fallback-model',
        placeholder: 'sonnet, haiku',
        hint: 'Tried in order when the main model is overloaded or unavailable. Up to five.' },
      { key: 'advisor', label: 'Advisor', kind: 'mono', flag: '--advisor', placeholder: 'fable',
        hint: 'Turns on the server-side advisor tool with this model. Empty leaves it off.' },
      { key: 'autocompact', label: 'Auto-compact window', kind: 'mono', flag: '--autocompact',
        placeholder: 'auto or 500k',
        hint: 'When the conversation is compacted. Empty keeps the CLI default.' },
    ],
  },
  {
    id: 'prompt', title: 'System prompt', icon: 'book',
    fields: [
      { key: 'system_prompt', label: 'Instructions', kind: 'textarea', flag: '--append-system-prompt-file',
        hint: 'Nothing from a card, issue or repository is ever added to this. Only what you write here.' },
      { key: 'prompt_mode', label: 'Instructions are', kind: 'select', flag: '--system-prompt-file',
        choices: [
          { value: 'append', label: 'Added to Claude Code\'s own prompt' },
          { value: 'replace', label: 'The whole system prompt' },
        ],
        hint: 'Replacing drops Claude Code\'s own guidance on using its tools. Keep Added unless you mean it.' },
      { key: 'exclude_dynamic_prompt', label: 'Same prompt on every machine', kind: 'bool',
        flag: '--exclude-dynamic-system-prompt-sections',
        hint: 'Moves the working directory and machine details into the first message, so repeated runs reuse the prompt cache. Ignored when the instructions replace the prompt.' },
    ],
  },
  {
    id: 'tools', title: 'Tools and permissions', icon: 'shield',
    fields: [
      { key: 'tools', label: 'Tools available', kind: 'mono', flag: '--tools',
        placeholder: 'Read, Glob, Grep, Write, Edit',
        hint: 'The whole toolset this role gets. Empty means the CLI default.' },
      { key: 'disallowed_tools', label: 'Tools denied', kind: 'mono', flag: '--disallowedTools',
        placeholder: 'Bash, WebFetch',
        hint: 'A bare name removes the tool. A rule such as Bash(rm *) keeps it and refuses matching calls. Task is added unless subagents are allowed.' },
      { key: 'allowed_tools', label: 'Pre-approved', kind: 'mono', flag: '--allowedTools',
        placeholder: 'Bash(git diff *)',
        hint: <>This <em>grants</em>. It skips the permission prompt for what it lists and never narrows anything.</> },
      { key: 'permission_mode', label: 'Permission mode', kind: 'select', flag: '--permission-mode',
        choices: [
          { value: '', label: 'Server default' },
          { value: 'acceptEdits', label: 'acceptEdits: edits files without asking' },
          { value: 'default', label: 'default: asks before edits too' },
          { value: 'dontAsk', label: 'dontAsk: refuses anything not pre-approved' },
          { value: 'plan', label: 'plan: reads only, edits nothing' },
        ],
        hint: 'The run gets whichever is narrower, this or the server\'s. Nothing wider than acceptEdits is offered.' },
      { key: 'permission_prompts', label: 'When a tool needs permission', kind: 'select',
        flag: '--permission-prompts',
        choices: [
          { value: '', label: 'Ask me through gatekeep' },
          { value: 'none', label: 'Deny it without asking' },
        ],
        hint: 'Deny suits a run nobody will be around to answer. The agent is told no one can approve it.' },
      { key: 'restricted', label: 'Restricted', kind: 'bool', flag: '--restricted',
        hint: 'Drops the command-running tools and confines file access to the worktree. Right for anything that only reads and writes prose.' },
    ],
  },
  {
    id: 'subagents', title: 'Subagents', icon: 'people', closed: true,
    intro: 'Off unless you turn it on. A subagent spends from the same budget, but its turns do not count toward the turn limit. A role copied from someone else always arrives with this off.',
    fields: [
      { key: 'allow_subagents', label: 'Allow subagents', kind: 'bool', flag: 'Task',
        hint: 'Lets the run use the Task tool, and takes Task off the denied list.' },
      { key: 'subagents', label: 'Subagent definitions', kind: 'textarea', flag: '--agents',
        placeholder: '{"scout": {"description": "Finds files", "prompt": "You find files."}}',
        hint: 'A JSON object. Each name needs a description and a prompt.' },
      { key: 'subagent_prompt', label: 'Added to every subagent\'s prompt', kind: 'textarea',
        flag: '--append-subagent-system-prompt',
        hint: 'Standing rules for anything the run spawns.' },
      { key: 'forward_subagent_text', label: 'Keep subagent text in the transcript', kind: 'bool',
        flag: '--forward-subagent-text',
        hint: 'Records what each subagent wrote and thought, not just its final answer.' },
    ],
  },
  {
    id: 'limits', title: 'Limits', icon: 'clock',
    fields: [
      { key: 'max_budget_usd', label: 'Budget (USD)', kind: 'number', step: '0.25',
        flag: '--max-budget-usd',
        hint: 'The CLI stops the run at this, subagents included. 0 uses the server default.' },
      { key: 'max_turns', label: 'Turn limit', kind: 'number', flag: 'turns',
        hint: 'gatekeep stops the run after this many turns. 0 means no limit. Prefer the budget.' },
      { key: 'timeout_seconds', label: 'Timeout (seconds)', kind: 'number', flag: 'timeout',
        hint: '0 uses the server default.' },
    ],
  },
  {
    id: 'output', title: 'Output and session', icon: 'file', closed: true,
    fields: [
      { key: 'json_schema', label: 'Answer as JSON', kind: 'textarea', flag: '--json-schema',
        placeholder: '{"type": "object", "properties": {"verdict": {"type": "string"}}}',
        hint: 'A JSON Schema. The run still works normally, then ends with an object matching it, shown in the run summary.' },
      { key: 'include_hook_events', label: 'Keep hook events', kind: 'bool', flag: '--include-hook-events',
        hint: 'Records the repository\'s own hooks in the transcript as they run.' },
      { key: 'no_session_persistence', label: 'Do not save the session', kind: 'bool',
        flag: '--no-session-persistence',
        hint: 'The CLI keeps no session file for this run. gatekeep\'s own transcript is unaffected.' },
    ],
  },
]

/** What a role cannot set, and why. Shown so a missing flag reads as a
 *  decision rather than an oversight. */
export const LOCKED: { flags: string; why: string }[] = [
  { flags: '--dangerously-skip-permissions, bypassPermissions, auto',
    why: 'Every call a run makes either passes the tool policy or reaches you. Auto would let a classifier answer for you.' },
  { flags: '--bare, --betas',
    why: 'Both need an API key. Runs use the account\'s Claude subscription only.' },
  { flags: '--plugin-dir, --plugin-url, skills, --disable-slash-commands',
    why: 'Skills and plugins belong to a person. A run follows its role and the repository\'s CLAUDE.md.' },
  { flags: '--mcp-config, --strict-mcp-config, --permission-prompt-tool',
    why: 'A run sees one MCP server, gatekeep\'s own, which is how its permission prompts reach you.' },
  { flags: '--setting-sources, --settings',
    why: 'Only the repository\'s project settings load, never this machine\'s user settings.' },
  { flags: '--add-dir, --worktree',
    why: 'gatekeep builds the worktree, and a run reaches nothing outside it.' },
  { flags: '--output-format, --verbose, --input-format, --include-partial-messages, --replay-user-messages, --prompt-suggestions',
    why: 'gatekeep reads the event stream to build the run log. It has to stay in the shape gatekeep reads.' },
  { flags: '--resume, --continue, --session-id, --fork-session, --name',
    why: 'Every run starts fresh in its own worktree. Earlier passes reach it through the issue thread.' },
  { flags: '--cloud, --environment, --bg, --chrome, --ide, --remote-control',
    why: 'A run executes on this server, headless, as its owner.' },
  { flags: '--init, --init-only, --maintenance',
    why: 'The repository\'s setup command runs before the agent does. Use that.' },
]

export function optionField(key: string): OptionField | undefined {
  for (const g of OPTION_GROUPS) {
    const f = g.fields.find((x) => x.key === key)
    if (f) return f
  }
  return undefined
}

/** One option's input. `value` is the stored form: 0/1 for a switch. */
export function OptionInput({ field, value, onChange, disabled, id }: {
  field: OptionField
  value: OptionValue
  onChange: (v: string | number) => void
  disabled?: boolean
  id: string
}) {
  switch (field.kind) {
    case 'bool':
      return (
        <input id={id} type="checkbox" checked={!!value} disabled={disabled}
          onChange={(e) => onChange(e.target.checked ? 1 : 0)} />
      )
    case 'number':
      return (
        <input id={id} className="input mono" type="number" min="0" step={field.step ?? '1'}
          value={Number(value ?? 0)} disabled={disabled}
          onChange={(e) => onChange(Number(e.target.value))} />
      )
    case 'select':
      return (
        <select id={id} className="input" value={String(value ?? '')} disabled={disabled}
          onChange={(e) => onChange(e.target.value)}>
          {field.choices!.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
        </select>
      )
    case 'textarea':
      return (
        <textarea id={id} className="input mono" disabled={disabled}
          rows={field.key === 'system_prompt' ? 16 : 5}
          value={String(value ?? '')} placeholder={field.placeholder}
          onChange={(e) => onChange(e.target.value)} />
      )
    default:
      return (
        <input id={id} className={field.kind === 'mono' ? 'input mono' : 'input'}
          value={String(value ?? '')} placeholder={field.placeholder} disabled={disabled}
          onChange={(e) => onChange(e.target.value)} />
      )
  }
}

/** The flag an option becomes, beside its label, for anyone reading the
 *  CLI reference alongside this form. */
export function FlagName({ field }: { field: OptionField }) {
  return field.flag.startsWith('--')
    ? <span className="mono options-flag">{field.flag}</span>
    : null
}

/** A labelled field, laid out the way the rest of the forms here are. */
export function OptionRow({ field, value, onChange, idPrefix, disabled }: {
  field: OptionField
  value: OptionValue
  onChange: (v: string | number) => void
  idPrefix: string
  disabled?: boolean
}) {
  const id = `${idPrefix}-${field.key}`
  if (field.kind === 'bool') {
    return (
      <div className="checkline">
        <OptionInput field={field} value={value} onChange={onChange} id={id} disabled={disabled} />
        <label htmlFor={id} className="body">
          <b>{field.label}<FlagName field={field} /></b>
          <span>{field.hint}</span>
        </label>
      </div>
    )
  }
  return (
    <div className="field">
      <label htmlFor={id}>{field.label}<FlagName field={field} /></label>
      <OptionInput field={field} value={value} onChange={onChange} id={id} disabled={disabled} />
      <span className="hint">{field.hint}</span>
    </div>
  )
}

/** A group as a panel that opens and shuts. */
export function OptionPanel({ group, children }: { group: OptionGroup; children: ReactNode }) {
  return (
    <details className="panel options-panel" open={!group.closed}>
      <summary className="panel-head">
        <Icon name="chevron" size={12} /> <Icon name={group.icon} size={13} /> <b>{group.title}</b>
      </summary>
      <div className="panel-body">
        {group.intro && <p className="muted tiny" style={{ marginTop: 0 }}>{group.intro}</p>}
        {children}
      </div>
    </details>
  )
}

export function LockedPanel() {
  return (
    <details className="panel options-panel">
      <summary className="panel-head">
        <Icon name="chevron" size={12} /> <Icon name="lock" size={13} /> <b>Set by gatekeep</b>
      </summary>
      <div className="panel-body">
        <p className="muted tiny" style={{ marginTop: 0 }}>
          These <span className="mono">claude -p</span> options are fixed for every run.
        </p>
        <table className="options-locked">
          <tbody>
            {LOCKED.map((l) => (
              <tr key={l.flags}>
                <td className="mono tiny">{l.flags}</td>
                <td className="tiny muted">{l.why}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  )
}
