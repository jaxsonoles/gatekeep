import { Link } from 'react-router-dom'
import { Repo } from '../lib/api'
import { timeAgo } from '../lib/format'
import { Avatar, Icon } from './ui'

export function RepoCard({ repo, onTopic }: { repo: Repo; onTopic?: (t: string) => void }) {
  return (
    <div className="card">
      <div className="row wrap">
        <Avatar name={repo.owner} />
        <Link to={`/${repo.owner}/${repo.name}`} className="mono"
          style={{ fontSize: 15, fontWeight: 600 }}>
          {repo.owner}<span className="faint">/</span>{repo.name}
        </Link>
        <span className="badge plain">
          {repo.is_private ? <><Icon name="lock" size={11} /> private</> : 'internal'}
        </span>
        {repo.published && <span className="badge violet">published</span>}
        {repo.agent_approval && <span className="badge amber"><Icon name="shield" size={11} /> gated</span>}
        <span className="grow" />
        <span className="tiny faint">{timeAgo(repo.updated_at)}</span>
      </div>

      {repo.description && <p className="muted tiny" style={{ margin: '8px 0 0' }}>{repo.description}</p>}

      {repo.topics.length > 0 && (
        <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
          {repo.topics.map((t) => onTopic
            ? <button key={t} className="badge plain linkish" onClick={() => onTopic(t)}>{t}</button>
            : <span key={t} className="badge plain">{t}</span>)}
        </div>
      )}

      <div className="row tiny faint" style={{ marginTop: 10, gap: 16 }}>
        <span><Icon name="star" size={12} /> {repo.stars}</span>
        <Link to={`/${repo.owner}/${repo.name}/issues`} className="faint">
          <Icon name="issue" size={12} /> {repo.open_issues} open
        </Link>
        <Link to={`/${repo.owner}/${repo.name}/pulls`} className="faint">
          <Icon name="pull" size={12} /> {repo.open_pulls} open
        </Link>
        {repo.last_commit && (
          <span className="truncate">
            <Icon name="commit" size={12} /> {repo.last_commit.subject}
          </span>
        )}
        {repo.empty && <span className="badge plain">empty</span>}
      </div>
    </div>
  )
}
