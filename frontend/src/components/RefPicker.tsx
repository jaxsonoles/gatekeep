import { useState } from 'react'
import type { Repo } from '../lib/api'
import { Dropdown, Icon } from './ui'

/** Branch/tag switcher. Refs travel in ?ref= so slashes in names are safe. */
export function RefPicker({ repo, value, onChange }:
  { repo: Repo; value: string; onChange: (ref: string) => void }) {
  const [filter, setFilter] = useState('')

  const branches = (repo.branches ?? []).filter((b) => b.name.includes(filter))
  const tags = (repo.tags ?? []).filter((t) => t.name.includes(filter))

  return (
    <Dropdown width={300} scroll
      trigger={(toggle) => (
        <button className="btn" onClick={toggle}>
          <Icon name="branch" size={16} />
          <span className="mono truncate" style={{ maxWidth: 220 }}>{value}</span>
          <Icon name="caret" size={16} />
        </button>
      )}>
      {(close) => {
        const pick = (r: string) => { onChange(r); close() }
        return (
          <>
            <div className="menu-filter">
              <input className="input sm" placeholder="Find a branch or tag" autoFocus value={filter}
                onChange={(e) => setFilter(e.target.value)} />
            </div>
            <RefGroup label="Branches" items={branches.map((b) => b.name)} value={value} onPick={pick} />
            {tags.length > 0 && (
              <RefGroup label="Tags" items={tags.map((t) => t.name)} value={value} onPick={pick} />
            )}
          </>
        )
      }}
    </Dropdown>
  )
}

function RefGroup({ label, items, value, onPick }:
  { label: string; items: string[]; value: string; onPick: (r: string) => void }) {
  return (
    <>
      <div className="menu-heading">{label}</div>
      {items.length === 0 && <div className="menu-empty">None</div>}
      {items.map((name) => (
        <button key={name} onClick={() => onPick(name)}
          className={`menu-item mono${name === value ? ' on' : ''}`}>
          <span className="check">{name === value && <Icon name="check" size={14} />}</span>
          <span className="truncate">{name}</span>
        </button>
      ))}
    </>
  )
}
