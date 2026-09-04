import { useMemo } from 'react'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import hljs from 'highlight.js/lib/common'

marked.setOptions({ gfm: true, breaks: false })

/** Rendered README / issue bodies. Sanitised — repo content is untrusted input. */
export function Markdown({ source }: { source: string }) {
  const html = useMemo(() => {
    const raw = marked.parse(source ?? '', { async: false }) as string
    return DOMPurify.sanitize(raw, { USE_PROFILES: { html: true } })
  }, [source])

  return (
    <div
      className="md"
      dangerouslySetInnerHTML={{ __html: html }}
      ref={(node) => {
        if (!node) return
        node.querySelectorAll('pre code').forEach((el) => {
          const block = el as HTMLElement
          if (block.dataset.hl) return
          block.dataset.hl = '1'
          try { hljs.highlightElement(block) } catch { /* unknown language */ }
        })
      }}
    />
  )
}
