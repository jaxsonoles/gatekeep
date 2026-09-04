import { Fragment, useState } from 'react'
import type { DiffFile } from '../lib/api'
import { Icon } from './ui'

const STATUS_TONE: Record<string, string> = {
  added: 'green', deleted: 'red', renamed: 'cyan', modified: 'plain',
}

export function DiffView({ files }: { files: DiffFile[] }) {
  if (!files.length) {
    return <div className="empty"><div className="big">No changes</div></div>
  }
  return <>{files.map((f) => <DiffFileView key={f.path + f.status} file={f} />)}</>
}

function DiffFileView({ file }: { file: DiffFile }) {
  const [open, setOpen] = useState(true)
  const renamed = file.status === 'renamed' && file.old_path && file.old_path !== file.new_path

  return (
    <div className="panel difffile">
      <div className="panel-head">
        <div className="row" style={{ minWidth: 0 }}>
          <button className="btn ghost sm" onClick={() => setOpen(!open)}
            aria-label={open ? 'Collapse' : 'Expand'}
            style={{ transform: open ? 'rotate(90deg)' : 'none', padding: 2 }}>
            <Icon name="chevron" size={13} />
          </button>
          <span className={`badge ${STATUS_TONE[file.status] ?? 'plain'}`}>{file.status}</span>
          <span className="diffpath truncate">
            {renamed ? <><span className="faint">{file.old_path} → </span>{file.new_path}</> : file.path}
          </span>
        </div>
        <span className="diffstat">
          <span className="add">+{file.additions}</span>{' '}
          <span className="del">−{file.deletions}</span>
        </span>
      </div>
      {open && (file.binary ? (
        <div className="panel-body faint tiny">Binary file not shown</div>
      ) : (
        <table className="difftable">
          <tbody>
            {file.hunks.map((hunk, hi) => (
              <Fragment key={`h${hi}`}>
                <tr className="hunk">
                  <td colSpan={3}>{hunk.header}</td>
                </tr>
                {hunk.lines.map((line, li) => (
                  <tr className={line.type} key={`h${hi}l${li}`}>
                    <td className="n">{line.old ?? ''}</td>
                    <td className="n">{line.new ?? ''}</td>
                    <td>{line.type === 'add' ? '+' : line.type === 'del' ? '−' : ' '}{line.text}</td>
                  </tr>
                ))}
              </Fragment>
            ))}
          </tbody>
        </table>
      ))}
    </div>
  )
}

export function DiffSummary({ stats }: { stats: { files: number; additions: number; deletions: number } }) {
  return (
    <span className="diffstat tiny">
      <span className="muted">{stats.files} file{stats.files === 1 ? '' : 's'} changed</span>{' '}
      <span className="add">+{stats.additions}</span>{' '}
      <span className="del">−{stats.deletions}</span>
    </span>
  )
}
