import { useMemo } from 'react'
import hljs from 'highlight.js/lib/common'

const EXT_LANG: Record<string, string> = {
  ts: 'typescript', tsx: 'typescript', js: 'javascript', jsx: 'javascript',
  py: 'python', rb: 'ruby', go: 'go', rs: 'rust', java: 'java', kt: 'kotlin',
  c: 'c', h: 'c', cpp: 'cpp', hpp: 'cpp', cs: 'csharp', php: 'php',
  sh: 'bash', bash: 'bash', zsh: 'bash', json: 'json', yml: 'yaml',
  yaml: 'yaml', toml: 'ini', ini: 'ini', sql: 'sql', css: 'css',
  scss: 'scss', html: 'xml', xml: 'xml', md: 'markdown', swift: 'swift',
}

/** Line-numbered source with syntax highlighting applied per line. */
export function CodeView({ content, filename }: { content: string; filename: string }) {
  const lines = useMemo(() => {
    const ext = filename.split('.').pop()?.toLowerCase() ?? ''
    const lang = EXT_LANG[ext]
    const body = content.replace(/\n$/, '')
    let highlighted: string
    try {
      highlighted = lang && hljs.getLanguage(lang)
        ? hljs.highlight(body, { language: lang }).value
        : escapeHtml(body)
    } catch {
      highlighted = escapeHtml(body)
    }
    // Re-open any span that a newline split across lines.
    return splitHighlighted(highlighted)
  }, [content, filename])

  return (
    <div className="codeblock">
      <table>
        <tbody>
          {lines.map((line, i) => (
            <tr key={i} id={`L${i + 1}`}>
              <td className="ln">{i + 1}</td>
              <td className="src hljs" dangerouslySetInnerHTML={{ __html: line || '&nbsp;' }} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function escapeHtml(s: string): string {
  return s.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c] as string))
}

/** highlight.js emits spans that can straddle newlines; close and reopen them. */
function splitHighlighted(html: string): string[] {
  const out: string[] = []
  const open: string[] = []
  for (const raw of html.split('\n')) {
    let line = open.map((t) => t).join('') + raw
    const tags = raw.match(/<\/?span[^>]*>/g) ?? []
    for (const tag of tags) {
      if (tag.startsWith('</')) open.pop()
      else open.push(tag)
    }
    line += '</span>'.repeat(open.length)
    out.push(line)
  }
  return out
}
