import { Link } from 'react-router-dom'
import { Repo } from '../lib/api'
import { timeAgo } from '../lib/format'
import { Icon } from './ui'

/** One row in a repository list. Sits inside a `.panel > .itemlist`. */
export function RepoCard({ repo, onTopic }: { repo: Repo; onTopic?: (t: string) => void }) {
  return (
    <div className="itemrow">
      <span className="state-icon draft"><Icon name={repo.is_private ? 'lock' : 'repo'} /></span>
      <div className="grow">
        <div className="row wrap" style={{ gap: 8 }}>
          <Link to={`/${repo.owner}/${repo.name}`} className="title">
            {repo.owner}<span className="faint" style={{ fontWeight: 400 }}>/</span>{repo.name}
          </Link>
          <span className="badge plain">{repo.is_private ? 'Private' : 'Internal'}</span>
          {repo.published && <span className="badge violet">published</span>}
          {repo.agent_approval && <span className="badge amber"><Icon name="shield" /> gated</span>}
          {repo.empty && <span className="badge plain">empty</span>}
        </div>

        {repo.description && <p className="muted" style={{ margin: '4px 0 0' }}>{repo.description}</p>}

        {repo.topics.length > 0 && (
          <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
            {repo.topics.map((t) => onTopic
              ? <button key={t} className="badge plain linkish" onClick={() => onTopic(t)}>{t}</button>
              : <span key={t} className="badge plain">{t}</span>)}
          </div>
        )}

        <div className="meta row wrap" style={{ gap: 16, marginTop: 8 }}>
          <span className="row" style={{ gap: 4 }}><Icon name="star" size={14} /> {repo.stars}</span>
          <Link to={`/${repo.owner}/${repo.name}/issues`} className="row" style={{ gap: 4 }}>
            <Icon name="issue-open" size={14} /> {repo.open_issues} open
          </Link>
          <Link to={`/${repo.owner}/${repo.name}/pulls`} className="row" style={{ gap: 4 }}>
            <Icon name="pull" size={14} /> {repo.open_pulls} open
          </Link>
          <span>Updated {timeAgo(repo.updated_at)}</span>
          {repo.last_commit && (
            <span className="truncate" style={{ maxWidth: 360 }}>
              <Icon name="commit" size={14} /> {repo.last_commit.subject}
            </span>
          )}
        </div>
      </div>
    </div>
  )
}
