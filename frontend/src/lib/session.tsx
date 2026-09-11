import { createContext, ReactNode, useCallback, useContext, useEffect, useState } from 'react'
import { api, AuthMode, User } from './api'

interface SessionValue {
  user: User | null
  /** Whether this server will execute a dispatched run, or only queue it. */
  worker: boolean
  /** system: you sign in with your account on `host`. password: gatekeep's own. */
  auth: AuthMode
  host: string
  loading: boolean
  login: (username: string, password: string) => Promise<void>
  logout: () => Promise<void>
  refresh: () => Promise<void>
}

const Ctx = createContext<SessionValue>(null!)

interface MeResponse { user: User | null; worker?: boolean; auth?: AuthMode; host?: string }

export function SessionProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [worker, setWorker] = useState(false)
  const [auth, setAuth] = useState<AuthMode>('password')
  const [host, setHost] = useState('')
  const [loading, setLoading] = useState(true)

  const refresh = useCallback(async () => {
    try {
      const data = await api.get<MeResponse>('/api/me')
      setUser(data.user)
      setWorker(!!data.worker)
      setAuth(data.auth ?? 'password')
      setHost(data.host ?? '')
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
    try {
      Object.keys(sessionStorage).filter((k) => k.startsWith('gatekeep.setup.'))
        .forEach((k) => sessionStorage.removeItem(k))
    } catch { /* private mode */ }
    setUser(null)
    setWorker(false)
  }, [])

  return (
    <Ctx.Provider value={{ user, worker, auth, host, loading, login, logout, refresh }}>
      {children}
    </Ctx.Provider>
  )
}

export const useSession = () => useContext(Ctx)
