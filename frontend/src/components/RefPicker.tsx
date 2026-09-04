import { useEffect, useRef, useState } from 'react'
import type { Repo } from '../lib/api'
import { Icon } from './ui'

/** Branch/tag switcher. Refs travel in ?ref= so slashes in names are safe. */
export function RefPicker({ repo, value, onChange }:
  { repo: Repo; value: string; onChange: (ref: string) => void }) {
  const [open, setOpen] = useState(false)
  const [filter, setFilter] = useState('')
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', away)
    return () => document.removeEventListener('mousedown', away)
  }, [open])

  const branches = (repo.branches ?? []).filter((b) => b.name.includes(filter))
  const tags = (repo.tags ?? []).filter((t) => t.name.includes(filter))

  return (
    <div style={{ position: 'relative' }} ref={box}>
      <button className="btn" onClick={() => setOpen(!open)}>
        <Icon name="branch" size={13} />
        <span className="mono">{value}</span>
        <Icon name="chevron" size={12} />
      </button>
      {open && (
        <div className="panel" style={{
          position: 'absolute', top: '100%', left: 0, marginTop: 5,
          width: 260, zIndex: 20, maxHeight: 330, overflowY: 'auto',
          boxShadow: '0 12px 32px rgba(0,0,0,.5)',
        }}>
          <div className="panel-head">
            <input className="input" placeholder="Filter refs" autoFocus value={filter}
              style={{ padding: '4px 8px', fontSize: 13 }}
              onChange={(e) => setFilter(e.target.value)} />
          </div>
          <RefGroup label="Branches" items={branches.map((b) => b.name)}
            value={value} onPick={(r) => { onChange(r); setOpen(false) }} />
          {tags.length > 0 && (
            <RefGroup label="Tags" items={tags.map((t) => t.name)}
              value={value} onPick={(r) => { onChange(r); setOpen(false) }} />
          )}
        </div>
      )}
    </div>
  )
}

function RefGroup({ label, items, value, onPick }:
  { label: string; items: string[]; value: string; onPick: (r: string) => void }) {
  return (
    <>
      <div className="rail-label" style={{ padding: '9px 12px 3px' }}>{label}</div>
      {items.length === 0 && <div className="faint tiny" style={{ padding: '4px 12px 10px' }}>None</div>}
      {items.map((name) => (
        <button key={name} onClick={() => onPick(name)}
          style={{
            display: 'flex', width: '100%', gap: 8, alignItems: 'center',
            background: name === value ? 'var(--surface-2)' : 'none',
            border: 0, cursor: 'pointer', padding: '6px 12px',
            fontFamily: 'var(--mono)', fontSize: 12.5, textAlign: 'left',
            color: name === value ? 'var(--text)' : 'var(--text-dim)',
          }}>
          {name === value ? <Icon name="check" size={12} /> : <span style={{ width: 12 }} />}
          <span className="truncate">{name}</span>
        </button>
      ))}
    </>
  )
}
