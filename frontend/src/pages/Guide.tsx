import { useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { Markdown } from '../components/Markdown'
import { Icon } from '../components/ui'
import { GUIDE, GuideSection } from '../guide'

/** The in-app guide: how gatekeep works and how to work it, on one page, read
 *  here rather than in the repository's docs. The text lives in
 *  frontend/src/guide/*.md and changes with every feature (CLAUDE.md, "The
 *  guide"); this component only lays it out. */
export function GuidePage() {
  const { hash } = useLocation()
  const [current, setCurrent] = useState<string>(GUIDE[0].id)

  // Open on the section a link asked for. The browser handles a hash it saw at
  // load time, but not one arriving through the router on an in-app click.
  useEffect(() => {
    const id = hash.replace(/^#/, '')
    if (!id) return
    document.getElementById(id)?.scrollIntoView()
  }, [hash])

  // The nav follows the reader: the topmost section on screen is the current one.
  useEffect(() => {
    const seen = new Map<string, boolean>()
    const obs = new IntersectionObserver((entries) => {
      for (const e of entries) seen.set((e.target as HTMLElement).id, e.isIntersecting)
      const first = GUIDE.find((s) => seen.get(s.id))
      if (first) setCurrent(first.id)
    }, { rootMargin: '-64px 0px -70% 0px' })
    for (const s of GUIDE) {
      const el = document.getElementById(s.id)
      if (el) obs.observe(el)
    }
    return () => obs.disconnect()
  }, [])

  return (
    <div className="guide-layout">
      <nav className="guide-nav" aria-label="Guide sections">
        <div className="rail-label">Guide</div>
        {GUIDE.map((s) => (
          <a key={s.id} href={`#${s.id}`} className={s.id === current ? 'active' : ''}>
            {s.title}
          </a>
        ))}
      </nav>
      <div className="guide-body">
        <div className="section-head">
          <div>
            <h1 className="h1"><Icon name="book" /> Guide</h1>
            <p className="lede-text">
              What gatekeep is, how each part works, and how to get the most out
              of it. Written for the person using it and kept current with the code.
            </p>
          </div>
        </div>
        {GUIDE.map((s, i) => <Section key={s.id} section={s} next={GUIDE[i + 1]} />)}
      </div>
    </div>
  )
}

function Section({ section, next }: { section: GuideSection; next?: GuideSection }) {
  return (
    <section id={section.id} className="guide-section">
      <h2 className="guide-title">
        <a href={`#${section.id}`}>{section.title}</a>
      </h2>
      <Markdown source={section.body} />
      {next && (
        <p className="guide-next tiny">
          Next: <a href={`#${next.id}`}>{next.title}</a>
        </p>
      )}
    </section>
  )
}
