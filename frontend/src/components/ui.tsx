import { ReactNode } from 'react'
import { initials } from '../lib/format'

export function Avatar({ name, size = 'md', agent = false }:
  { name: string; size?: 'sm' | 'md' | 'lg'; agent?: boolean }) {
  const cls = `avatar${size === 'lg' ? ' lg' : size === 'sm' ? ' sm' : ''}${agent ? ' agent' : ''}`
  return <span className={cls} title={name}>{initials(name)}</span>
}

export function Spinner() { return <span className="spinner" /> }

export function Loading({ label = 'Loading' }: { label?: string }) {
  return <div className="loading"><Spinner /> <span style={{ marginLeft: 8 }}>{label}…</span></div>
}

export function Empty({ title, hint, action }:
  { title: string; hint?: string; action?: ReactNode }) {
  return (
    <div className="empty">
      <div className="big">{title}</div>
      {hint && <div className="tiny">{hint}</div>}
      {action && <div style={{ marginTop: 16 }}>{action}</div>}
    </div>
  )
}

export function Alert({ kind = 'error', children }:
  { kind?: 'error' | 'ok' | 'warn'; children: ReactNode }) {
  return <div className={`alert${kind === 'ok' ? ' ok' : kind === 'warn' ? ' warn' : ''}`}>{children}</div>
}

const RUN_TONE: Record<string, string> = {
  awaiting_approval: 'amber', queued: 'plain', running: 'cyan',
  succeeded: 'green', failed: 'red', denied: 'red', cancelled: 'plain',
}

export function RunBadge({ status }: { status: string }) {
  return (
    <span className={`badge ${RUN_TONE[status] ?? 'plain'}`}>
      <span className="dot-ind" />
      {status.replace(/_/g, ' ')}
    </span>
  )
}

// 'skipped' says the repo has no check, which is worth seeing: it is the
// difference between "this passed" and "nobody looked".
const VERIFY_TONE: Record<string, string> = {
  passed: 'green', failed: 'red', timeout: 'red',
  skipped: 'plain', error: 'amber',
}
const VERIFY_LABEL: Record<string, string> = {
  passed: 'verified', failed: 'check failed', timeout: 'check timed out',
  // 'error' covers both a broken worker and a check that could not start, so
  // the label says what is known — that no verdict was reached, not whose fault.
  skipped: 'unchecked', error: 'check could not run',
}

export function VerifyBadge({ status }: { status: string | null | undefined }) {
  if (!status) return null
  return (
    <span className={`badge ${VERIFY_TONE[status] ?? 'plain'}`}>
      {VERIFY_LABEL[status] ?? status}
    </span>
  )
}

export function StateBadge({ state }: { state: string }) {
  const tone = state === 'open' ? 'green' : state === 'merged' ? 'merged' : 'plain'
  return <span className={`badge ${tone}`}><span className="dot-ind" />{state}</span>
}

export function CopyField({ value }: { value: string }) {
  return (
    <div className="clone-box">
      <input readOnly value={value} onFocus={(e) => e.currentTarget.select()} />
      <button
        title="Copy"
        onClick={() => navigator.clipboard?.writeText(value)}
      >
        <Icon name="copy" />
      </button>
    </div>
  )
}

/* Inline icon set — no icon dependency, and they inherit currentColor. */
const PATHS: Record<string, ReactNode> = {
  dir: <path d="M1.5 3.5h4l1.5 2h7.5v8h-13z" />,
  file: <><path d="M3.5 1.5h6l3 3v11h-9z" /><path d="M9.5 1.5v3h3" /></>,
  code: <><path d="M5.5 5 2 8l3.5 3" /><path d="M10.5 5 14 8l-3.5 3" /></>,
  issue: <><circle cx="8" cy="8" r="6" /><path d="M8 5v3.5M8 11h.01" /></>,
  pull: <><circle cx="4.5" cy="4" r="1.8" /><circle cx="4.5" cy="12" r="1.8" /><circle cx="11.5" cy="12" r="1.8" /><path d="M4.5 5.8v4.4M11.5 10.2V7a2 2 0 0 0-2-2H7" /></>,
  agent: <><rect x="2.5" y="5.5" width="11" height="8" rx="2.5" /><path d="M8 2.5v3M5.5 9.5h.01M10.5 9.5h.01" /></>,
  run: <path d="M4.5 3 13 8l-8.5 5z" />,
  preview: <><rect x="1.8" y="3" width="12.4" height="10" rx="1.6" /><path d="M1.8 6.2h12.4M3.9 4.6h.01M5.9 4.6h.01" /></>,
  board: <><rect x="2" y="3" width="3.6" height="10" rx="1" /><rect x="6.2" y="3" width="3.6" height="7" rx="1" /><rect x="10.4" y="3" width="3.6" height="5" rx="1" /></>,
  settings: <><circle cx="8" cy="8" r="2.2" /><path d="M8 1.6v1.8M8 12.6v1.8M14.4 8h-1.8M3.4 8H1.6M12.5 3.5l-1.3 1.3M4.8 11.2l-1.3 1.3M12.5 12.5l-1.3-1.3M4.8 4.8 3.5 3.5" /></>,
  branch: <><circle cx="4.5" cy="3.5" r="1.8" /><circle cx="4.5" cy="12.5" r="1.8" /><circle cx="11.5" cy="6" r="1.8" /><path d="M4.5 5.3v5.4M11.5 7.8c0 2.4-2 2.9-4.2 3.2" /></>,
  commit: <><circle cx="8" cy="8" r="2.6" /><path d="M1.5 8h3.9M10.6 8h3.9" /></>,
  star: <path d="M8 1.8l1.9 3.9 4.3.6-3.1 3 .7 4.3L8 11.6l-3.8 2 .7-4.3-3.1-3 4.3-.6z" />,
  copy: <><rect x="5.5" y="5.5" width="8" height="8" rx="1.5" /><path d="M10.5 5.5v-2a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h2" /></>,
  search: <><circle cx="7" cy="7" r="4.5" /><path d="m10.5 10.5 3 3" /></>,
  plus: <path d="M8 3v10M3 8h10" />,
  lock: <><rect x="3.5" y="7" width="9" height="7" rx="1.5" /><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" /></>,
  book: <><path d="M2.5 3.5a1 1 0 0 1 1-1H7A1.5 1.5 0 0 1 8.5 4v9A1.2 1.2 0 0 0 7.4 12H2.5z" /><path d="M13.5 3.5a1 1 0 0 0-1-1H9A1.5 1.5 0 0 0 7.5 4v9A1.2 1.2 0 0 1 8.6 12h4.9z" /></>,
  shield: <path d="M8 1.8 13 3.6v4.2c0 3.2-2.1 5.6-5 6.4-2.9-.8-5-3.2-5-6.4V3.6z" />,
  activity: <path d="M1.5 8h3l2-4.5L9.5 12l2-4h3" />,
  check: <path d="m3 8.5 3.2 3.2L13 5" />,
  x: <path d="m4 4 8 8M12 4l-8 8" />,
  chevron: <path d="m6 4 4 4-4 4" />,
  role: <><path d="M8 1.8 13 3.6v4.2c0 3.2-2.1 5.6-5 6.4-2.9-.8-5-3.2-5-6.4V3.6z" /><path d="M6 8h4M8 6v4" /></>,
}

export function Icon({ name, size = 16 }: { name: keyof typeof PATHS | string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none"
      stroke="currentColor" strokeWidth="1.4"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {PATHS[name] ?? null}
    </svg>
  )
}


/** What a role's runs may leave behind. Weight tracks reach, not preference:
 *  grey writes nothing, washed accent writes prose, filled accent writes source. */
export function ScopeBadge({ scope }: { scope: 'none' | 'docs' | 'code' }) {
  const label = scope === 'none' ? 'writes nothing'
    : scope === 'docs' ? 'docs only' : 'writes code'
  return <span className={`badge scope-${scope}`}>{label}</span>
}
