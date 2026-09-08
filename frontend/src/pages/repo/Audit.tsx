import { useState } from 'react'
import { api, AuditEvent } from '../../lib/api'
import { useAsync } from '../../lib/useAsync'
import { fullDate, timeAgo } from '../../lib/format'
import { useRepo } from '../../components/RepoLayout'
import { Alert, Avatar, Empty, Loading } from '../../components/ui'

const COLS = '150px 210px 1.3fr 1fr'
const FILTERS = [
  { key: '', label: 'All actors' },
  { key: 'user', label: 'Humans' },
  { key: 'agent', label: 'Agents' },
] as const

export function AuditPage() {
  const { repo } = useRepo()
  const [kind, setKind] = useState<string>('')

  const data = useAsync(
    () => api.get<{ events: AuditEvent[] }>(
      `/api/repos/${repo.owner}/${repo.name}/activity?limit=200`),
    [repo.id])

  const events = (data.data?.events ?? []).filter((e) => !kind || e.actor_kind === kind)

  return (
    <div className="stack">
      <div className="section-head">
        <h1 className="h1">Audit</h1>
        <span className="muted tiny">
          What has been touched, by whom. Every write goes through here.
        </span>
        <span className="grow" />
        <div className="filterbar" style={{ borderBottom: 0 }}>
          {FILTERS.map((f) => (
            <button key={f.key} className={kind === f.key ? 'on' : ''}
              onClick={() => setKind(f.key)}>{f.label}</button>
          ))}
        </div>
      </div>

      {data.loading && !data.data && <Loading />}
      {data.error && <Alert>{data.error}</Alert>}

      {data.data && (events.length === 0 ? (
        <Empty title={kind ? `Nothing from ${kind === 'agent' ? 'agents' : 'humans'} yet` : 'Nothing has happened yet'}
          hint="Every write path records who did it and under which account." />
      ) : (
        <div className="dtable">
          <div className="thead" style={{ gridTemplateColumns: COLS }}>
            <span>When</span><span>Actor</span><span>Action</span><span>Detail</span>
          </div>
          {events.map((e) => (
            <div className="trow" key={e.id} style={{ gridTemplateColumns: COLS }}>
              <span className="mono tiny faint" title={fullDate(e.ts)}>
                {timeAgo(e.ts).replace(' ago', '')}
              </span>
              <span className="row" style={{ gap: 7 }}>
                <Avatar name={e.actor_name || '?'} size="sm" agent={e.actor_kind === 'agent'} />
                <span className="truncate">{e.actor_name || 'anonymous'}</span>
                {e.actor_kind === 'agent' && <span className="badge violet">agent</span>}
              </span>
              <span className="action truncate">{e.action}</span>
              <span className="muted truncate" title={e.detail}>{e.detail}</span>
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}
