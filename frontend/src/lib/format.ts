export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return ''
  const then = new Date(iso).getTime()
  if (Number.isNaN(then)) return ''
  const secs = Math.floor((Date.now() - then) / 1000)
  if (secs < 45) return 'just now'
  const units: [number, string][] = [
    [60, 'minute'], [3600, 'hour'], [86400, 'day'],
    [604800, 'week'], [2592000, 'month'], [31536000, 'year'],
  ]
  let value = secs
  let label = 'second'
  for (let i = units.length - 1; i >= 0; i--) {
    const [size, name] = units[i]
    if (secs >= size) { value = Math.floor(secs / size); label = name; break }
  }
  return `${value} ${label}${value === 1 ? '' : 's'} ago`
}

export function fullDate(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString()
}

export function bytes(n: number | null | undefined): string {
  if (!n) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  let v = n
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
  return `${v < 10 && i > 0 ? v.toFixed(1) : Math.round(v)} ${units[i]}`
}

/** Deterministic accent per name — avatars stay stable without stored images. */
const PALETTE = ['#8b7cf6', '#3ddbd9', '#f4b942', '#4ade80', '#f87171',
                 '#a78bfa', '#60a5fa', '#fb923c', '#f472b6', '#34d399']

export function colorFor(name: string): string {
  let h = 0
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0
  return PALETTE[h % PALETTE.length]
}

export function initials(name: string): string {
  const clean = name.replace(/[^a-zA-Z0-9]+/g, ' ').trim()
  if (!clean) return '?'
  const parts = clean.split(/\s+/)
  return parts.length > 1
    ? (parts[0][0] + parts[1][0])
    : clean.slice(0, 2)
}
