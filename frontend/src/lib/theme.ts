import { useEffect, useState } from 'react'

/** 'system' means no override: the CSS follows prefers-color-scheme. The same
 *  key is read by the inline script in index.html so the first paint is
 *  already right; keep the two in step. */
export type Theme = 'system' | 'light' | 'dark'

const KEY = 'gatekeep.theme'
const listeners = new Set<(t: Theme) => void>()

export function getTheme(): Theme {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'light' || v === 'dark' ? v : 'system'
  } catch {
    return 'system'
  }
}

export function applyTheme(t: Theme) {
  const el = document.documentElement
  if (t === 'system') el.removeAttribute('data-theme')
  else el.setAttribute('data-theme', t)
}

export function setTheme(t: Theme) {
  try {
    if (t === 'system') localStorage.removeItem(KEY)
    else localStorage.setItem(KEY, t)
  } catch { /* private mode: the choice lasts for this page only */ }
  applyTheme(t)
  listeners.forEach((l) => l(t))
}

export function useTheme(): [Theme, (t: Theme) => void] {
  const [theme, set] = useState<Theme>(getTheme)
  useEffect(() => {
    listeners.add(set)
    return () => { listeners.delete(set) }
  }, [])
  return [theme, setTheme]
}
