import { ReactNode, useEffect, useId, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { initials } from '../lib/format'

export function Avatar({ name, size = 'md', agent = false }:
  { name: string; size?: 'sm' | 'md' | 'lg' | 'xl'; agent?: boolean }) {
  const cls = `avatar${size === 'md' ? '' : ` ${size}`}${agent ? ' agent' : ''}`
  return <span className={cls} title={name}>{initials(name)}</span>
}

// Eight arms, 45° apart: one arm drawn once and rotated, rather than eight
// hand-placed copies that drift apart the first time anyone tunes the shape.
const ARMS = [0, 45, 90, 135, 180, 225, 270, 315]

/** The gatekeep mark: mark 11 from the Owl & Octopus exploration — radial, eight
 *  arms as a hub. The geometry is the handoff SVG's, unchanged.
 *
 *  One `currentColor` silhouette, so light and dark need no separate variant.
 *
 *  `eyes` is the handoff's own rule rather than a preference: the cutouts are
 *  legible down to about 40px and close up below it, at which point a solid
 *  head reads better than two grey smudges. The header is 32px in a 56px bar
 *  and cannot grow, so it passes `false`; the sign-in mark has the room. The
 *  favicon drops them too, for the same reason.
 */
export function Mark({ eyes = true }: { eyes?: boolean } = {}) {
  // The header and the sign-in page both render a Mark, and two elements
  // sharing a mask id would make one of them reference the other's.
  const maskId = useId()
  const body = (
    <>
      {ARMS.map((deg) => (
        <g key={deg} transform={`rotate(${deg} 50 50)`}>
          <rect x="47.5" y="16" width="5" height="22" rx="2.5" />
          <circle cx="50" cy="12" r="4.5" />
        </g>
      ))}
      <circle cx="50" cy="50" r="16" />
    </>
  )
  return (
    <span className="mark" aria-hidden="true">
      <svg viewBox="0 0 100 100" fill="currentColor">
        {eyes && (
          <mask id={maskId}>
            <rect width="100" height="100" fill="#fff" />
            <circle cx="45" cy="49" r="3" fill="#000" />
            <circle cx="55" cy="49" r="3" fill="#000" />
          </mask>
        )}
        {eyes ? <g mask={`url(#${maskId})`}>{body}</g> : body}
      </svg>
    </span>
  )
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
      {hint && <div>{hint}</div>}
      {action && <div style={{ marginTop: 16 }}>{action}</div>}
    </div>
  )
}

const ALERT_ICON = { error: 'x-circle', ok: 'check-circle', warn: 'alert' } as const

export function Alert({ kind = 'error', children }:
  { kind?: 'error' | 'ok' | 'warn'; children: ReactNode }) {
  return (
    <div className={`alert${kind === 'ok' ? ' ok' : kind === 'warn' ? ' warn' : ''}`}>
      <Icon name={ALERT_ICON[kind]} />
      <div className="grow">{children}</div>
    </div>
  )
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

/** Which icon and hue an issue or pull carries for a given state. A closed
 *  issue is done (purple); a closed pull was rejected (red); merged is done. */
function stateLook(kind: 'issue' | 'pull', state: string): { icon: string; cls: string } {
  if (kind === 'issue') {
    return state === 'open' ? { icon: 'issue-open', cls: 'open' } : { icon: 'issue-closed', cls: 'closed' }
  }
  if (state === 'open') return { icon: 'pull', cls: 'open' }
  if (state === 'merged') return { icon: 'merge', cls: 'merged' }
  return { icon: 'pull-closed', cls: 'rejected' }
}

export function StateIcon({ kind, state, size = 16 }:
  { kind: 'issue' | 'pull'; state: string; size?: number }) {
  const look = stateLook(kind, state)
  return <span className={`state-icon ${look.cls}`}><Icon name={look.icon} size={size} /></span>
}

const STATE_TONE: Record<string, string> = { open: 'green', merged: 'merged', rejected: 'red', closed: 'violet' }

export function StateBadge({ state, kind = 'issue' }: { state: string; kind?: 'issue' | 'pull' }) {
  const look = stateLook(kind, state)
  return (
    <span className={`state ${STATE_TONE[look.cls] ?? ''}`}>
      <Icon name={look.icon} size={16} />{state}
    </span>
  )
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

/** A popover anchored under its trigger. Closes on outside click and Escape.
 *  The trigger renders itself so it can be a button, an avatar, or a chip. */
export function Dropdown({ trigger, align = 'left', scroll = false, width, children }: {
  trigger: (toggle: () => void, open: boolean) => ReactNode
  align?: 'left' | 'right'
  scroll?: boolean
  width?: number
  children: ReactNode | ((close: () => void) => ReactNode)
}) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false)
    }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', away)
    document.addEventListener('keydown', esc)
    return () => {
      document.removeEventListener('mousedown', away)
      document.removeEventListener('keydown', esc)
    }
  }, [open])

  const close = () => setOpen(false)
  return (
    <div className="dropdown-host" ref={box}>
      {trigger(() => setOpen((v) => !v), open)}
      {open && (
        <div className={`dropdown ${align}${scroll ? ' scroll' : ''}`} style={width ? { width } : undefined}>
          {typeof children === 'function' ? children(close) : children}
        </div>
      )}
    </div>
  )
}

/** A menu that rises from the bottom of a phone screen: where a dropdown would
 *  hang off a control too small to aim at, and a sideways strip would hide
 *  most of its entries off the edge. It closes on the backdrop, on Escape, and
 *  whenever the route changes, so a link inside it needs no handler. */
export function Sheet({ open, onClose, title, children }: {
  open: boolean
  onClose: () => void
  title?: ReactNode
  children: ReactNode
}) {
  const location = useLocation()
  const shown = useRef(location.key)
  useEffect(() => {
    if (open && shown.current !== location.key) onClose()
    shown.current = location.key
  }, [location.key, open, onClose])

  useEffect(() => {
    if (!open) return
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', esc)
    // The page under a sheet must not scroll with the finger that is
    // scrolling the sheet.
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', esc)
      document.body.style.overflow = prev
    }
  }, [open, onClose])

  if (!open) return null
  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div className="sheet" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-grip" aria-hidden="true" />
        {title && (
          <div className="sheet-head">
            <b>{title}</b>
            <button className="icon-btn" onClick={onClose} aria-label="Close"><Icon name="x" /></button>
          </div>
        )}
        <div className="sheet-body">{children}</div>
      </div>
    </div>
  )
}

/* Inline icon set — no icon dependency, and they inherit currentColor. */
const PATHS: Record<string, ReactNode> = {
  dir: <path d="M1.5 3.5h4l1.5 2h7.5v8h-13z" />,
  file: <><path d="M3.5 1.5h6l3 3v11h-9z" /><path d="M9.5 1.5v3h3" /></>,
  code: <><path d="M5.5 5 2 8l3.5 3" /><path d="M10.5 5 14 8l-3.5 3" /></>,
  repo: <><path d="M3 2.5A1.5 1.5 0 0 1 4.5 1h8v11.5h-8A1.5 1.5 0 0 0 3 14z" /><path d="M3 12.5A1.5 1.5 0 0 1 4.5 11h8" /><path d="M6 14v-3" /></>,
  issue: <><circle cx="8" cy="8" r="6" /><path d="M8 5v3.5M8 11h.01" /></>,
  'issue-open': <><circle cx="8" cy="8" r="6" /><circle cx="8" cy="8" r="1.6" fill="currentColor" stroke="none" /></>,
  'issue-closed': <><circle cx="8" cy="8" r="6" /><path d="m5.3 8.2 1.9 1.9 3.6-3.8" /></>,
  pull: <><circle cx="4.5" cy="4" r="1.8" /><circle cx="4.5" cy="12" r="1.8" /><circle cx="11.5" cy="12" r="1.8" /><path d="M4.5 5.8v4.4M11.5 10.2V7a2 2 0 0 0-2-2H7" /></>,
  merge: <><circle cx="4.5" cy="4" r="1.8" /><circle cx="4.5" cy="12" r="1.8" /><circle cx="11.5" cy="9" r="1.8" /><path d="M4.5 5.8v4.4M4.5 6.5c0 1.6 1.6 2.5 5.2 2.5" /></>,
  'pull-closed': <><circle cx="4.5" cy="4" r="1.8" /><circle cx="4.5" cy="12" r="1.8" /><path d="M4.5 5.8v4.4M9.5 3.5l3.5 3.5M13 3.5 9.5 7M11.3 9v1.2" /><circle cx="11.3" cy="12" r="1.8" /></>,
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
  'check-circle': <><circle cx="8" cy="8" r="6" /><path d="m5.3 8.2 1.9 1.9 3.6-3.8" /></>,
  x: <path d="m4 4 8 8M12 4l-8 8" />,
  'x-circle': <><circle cx="8" cy="8" r="6" /><path d="m5.8 5.8 4.4 4.4M10.2 5.8l-4.4 4.4" /></>,
  alert: <><path d="M8 2.2 14.3 13H1.7z" /><path d="M8 6.5v3M8 11.5h.01" /></>,
  info: <><circle cx="8" cy="8" r="6" /><path d="M8 7.5v3.5M8 5h.01" /></>,
  clock: <><circle cx="8" cy="8" r="6" /><path d="M8 4.5V8l2.3 1.5" /></>,
  chevron: <path d="m6 4 4 4-4 4" />,
  caret: <path d="m4.5 6.5 3.5 3.5 3.5-3.5" fill="currentColor" stroke="none" />,
  role: <><path d="M8 1.8 13 3.6v4.2c0 3.2-2.1 5.6-5 6.4-2.9-.8-5-3.2-5-6.4V3.6z" /><path d="M6 8h4M8 6v4" /></>,
  person: <><circle cx="8" cy="5.5" r="2.8" /><path d="M2.8 14c.6-2.8 2.6-4.2 5.2-4.2s4.6 1.4 5.2 4.2" /></>,
  people: <><circle cx="6" cy="5.5" r="2.4" /><path d="M1.8 13.5c.5-2.5 2-3.8 4.2-3.8s3.7 1.3 4.2 3.8" /><path d="M10.5 3.6a2.2 2.2 0 0 1 0 4M12.2 10.2c1.3.5 2 1.5 2.3 3.3" /></>,
  globe: <><circle cx="8" cy="8" r="6" /><path d="M2 8h12M8 2c2 2.2 2 9.8 0 12M8 2c-2 2.2-2 9.8 0 12" /></>,
  logout: <><path d="M6 2.5H3.5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1H6" /><path d="M10 5l3 3-3 3M13 8H6" /></>,
  sun: <><circle cx="8" cy="8" r="3" /><path d="M8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1 1M11.6 11.6l1 1M3.4 12.6l1-1M11.6 4.4l1-1" /></>,
  moon: <path d="M13.5 9.5A5.5 5.5 0 0 1 6.5 2.5a5.5 5.5 0 1 0 7 7z" />,
  monitor: <><rect x="1.8" y="3" width="12.4" height="8.5" rx="1.5" /><path d="M5.5 14h5M8 11.5V14" /></>,
  history: <><path d="M2.5 8a5.5 5.5 0 1 0 1.6-3.9" /><path d="M2.2 2.5v2.4h2.4M8 5v3.2l2.2 1.4" /></>,
  ask: <><path d="M2.5 3.5h11v8h-6l-3 2.5V11.5h-2z" /><path d="M6 7h4M6 9h2.5" /></>,
  menu: <path d="M2.5 4h11M2.5 8h11M2.5 12h11" />,
  grid: <><rect x="2" y="2" width="5" height="5" rx="1" /><rect x="9" y="2" width="5" height="5" rx="1" /><rect x="2" y="9" width="5" height="5" rx="1" /><rect x="9" y="9" width="5" height="5" rx="1" /></>,
  kebab: <><circle cx="8" cy="3" r="1.2" fill="currentColor" stroke="none" /><circle cx="8" cy="8" r="1.2" fill="currentColor" stroke="none" /><circle cx="8" cy="13" r="1.2" fill="currentColor" stroke="none" /></>,
}

export function Icon({ name, size = 16 }: { name: keyof typeof PATHS | string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none"
      stroke="currentColor" strokeWidth="1.5"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {PATHS[name] ?? null}
    </svg>
  )
}


/** What a role's runs may leave behind. Weight tracks reach, not preference:
 *  grey writes nothing, accent writes prose, done writes source. */
export function ScopeBadge({ scope }: { scope: 'none' | 'docs' | 'code' }) {
  const label = scope === 'none' ? 'writes nothing'
    : scope === 'docs' ? 'docs only' : 'writes code'
  return <span className={`badge scope-${scope}`}>{label}</span>
}
