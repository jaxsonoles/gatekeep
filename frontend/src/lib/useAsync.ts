import { DependencyList, useCallback, useEffect, useState } from 'react'

/** Small data-loading hook: no cache, no client, just enough for this app. */
export function useAsync<T>(fn: () => Promise<T>, deps: DependencyList) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [nonce, setNonce] = useState(0)

  const reload = useCallback(() => setNonce((n) => n + 1), [])

  useEffect(() => {
    let live = true
    setLoading(true)
    setError(null)
    fn()
      .then((d) => { if (live) setData(d) })
      .catch((e) => { if (live) setError(e.message ?? String(e)) })
      .finally(() => { if (live) setLoading(false) })
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce])

  return { data, error, loading, reload, setData }
}
