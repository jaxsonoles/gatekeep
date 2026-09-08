import { createContext, ReactNode, useCallback, useContext, useEffect, useState } from 'react'
import { api, User } from './api'

interface SessionValue {
  user: User | null
  /** Whether this server will execute a dispatched run, or only queue it. */
  worker: boolean
  loading: boolean
  login: (username: string, password: string) => Promise<void>
  logout: () => Promise<void>
  refresh: () => Promise<void>
}

const Ctx = createContext<SessionValue>(null!)

export function SessionProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [worker, setWorker] = useState(false)
  const [loading, setLoading] = useState(true)

  const refresh = useCallback(async () => {
    try {
      const data = await api.get<{ user: User | null; worker?: boolean }>('/api/me')
      setUser(data.user)
      setWorker(!!data.worker)
    } catch {
      setUser(null)
      setWorker(false)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void refresh() }, [refresh])

  const login = useCallback(async (username: string, password: string) => {
    const data = await api.post<{ user: User }>('/api/login', { username, password })
    setUser(data.user)
    void refresh()
  }, [refresh])

  const logout = useCallback(async () => {
    await api.post('/api/logout')
    setUser(null)
    setWorker(false)
  }, [])

  return (
    <Ctx.Provider value={{ user, worker, loading, login, logout, refresh }}>
      {children}
    </Ctx.Provider>
  )
}

export const useSession = () => useContext(Ctx)
