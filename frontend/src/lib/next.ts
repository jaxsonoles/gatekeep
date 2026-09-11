/** Where to go once signed in. A link in a phone message lands on the sign-in
 *  page first; the page it wanted rides along as `?next=` and is honoured only
 *  when it is one of gatekeep's own paths — never a scheme, a host, or `//`. */

export const NEXT_PARAM = 'next'

export function safeNext(search: string, fallback = '/'): string {
  const raw = new URLSearchParams(search).get(NEXT_PARAM) ?? ''
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return fallback
  if (raw === '/login' || raw.startsWith('/login?')) return fallback
  return raw
}

/** The sign-in URL that remembers `pathname + search`. */
export function loginFor(pathname: string, search: string): string {
  const wanted = `${pathname}${search}`
  if (wanted === '/' || wanted.startsWith('/login')) return '/login'
  return `/login?${NEXT_PARAM}=${encodeURIComponent(wanted)}`
}
