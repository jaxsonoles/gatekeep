import { createContext, FormEvent, ReactNode, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { ApiError, PinProblem } from './api'
import { useSession } from './session'
import { NEXT_PARAM } from './next'
import { Alert, Icon, Spinner } from '../components/ui'

/** The step-up. `withPin(what, run)` asks for the PIN and calls `run(pin)`;
 *  a wrong PIN keeps the prompt open with the count, Cancel gives back
 *  undefined, and an account with no PIN — or a locked one — is sent to the
 *  PIN page with the way back remembered, because nothing can go ahead until
 *  that is sorted. The PIN itself lives in the request for as long as it takes
 *  to send it and nowhere else. */
interface PinGate {
  withPin: <T>(what: string, run: (pin: string) => Promise<T>) => Promise<T | undefined>
}

const Ctx = createContext<PinGate>(null!)

interface Ask {
  what: string
  error: string | null
  resolve: (pin: string | null) => void
}

export function pinPageFor(reason: PinProblem, pathname: string, search: string): string {
  const params = new URLSearchParams({ reason })
  const wanted = `${pathname}${search}`
  if (!wanted.startsWith('/account/pin')) params.set(NEXT_PARAM, wanted)
  return `/account/pin?${params}`
}

export function PinGateProvider({ children }: { children: ReactNode }) {
  const { pin, refresh } = useSession()
  const navigate = useNavigate()
  const location = useLocation()
  const [ask, setAsk] = useState<Ask | null>(null)
  const [busy, setBusy] = useState(false)

  const sendToPinPage = useCallback((reason: PinProblem) => {
    navigate(pinPageFor(reason, location.pathname, location.search))
  }, [navigate, location.pathname, location.search])

  const withPin = useCallback(async <T,>(what: string, run: (pin: string) => Promise<T>) => {
    if (!pin.set) { sendToPinPage('unset'); return undefined }
    if (pin.locked) { sendToPinPage('locked'); return undefined }
    let error: string | null = null
    for (;;) {
      const entered = await new Promise<string | null>((resolve) => setAsk({ what, error, resolve }))
      if (entered === null) { setAsk(null); return undefined }
      setBusy(true)
      try {
        const out = await run(entered)
        setAsk(null)
        return out
      } catch (e) {
        if (e instanceof ApiError && e.pin === 'wrong') { error = e.message; continue }
        setAsk(null)
        if (e instanceof ApiError && (e.pin === 'locked' || e.pin === 'unset')) {
          await refresh()
          sendToPinPage(e.pin)
          return undefined
        }
        throw e
      } finally {
        setBusy(false)
      }
    }
  }, [pin.set, pin.locked, refresh, sendToPinPage])

  return (
    <Ctx.Provider value={{ withPin }}>
      {children}
      {ask && <PinPrompt what={ask.what} error={ask.error} busy={busy} onAnswer={ask.resolve} />}
    </Ctx.Provider>
  )
}

export const usePinGate = () => useContext(Ctx)

function PinPrompt({ what, error, busy, onAnswer }: {
  what: string; error: string | null; busy: boolean; onAnswer: (pin: string | null) => void
}) {
  const [pin, setPin] = useState('')
  const input = useRef<HTMLInputElement>(null)

  // A wrong guess clears the field: the digits shown are the ones that failed.
  useEffect(() => { setPin(''); input.current?.focus() }, [error])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onAnswer(null) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onAnswer])

  function submit(e: FormEvent) {
    e.preventDefault()
    if (pin.length >= 4) onAnswer(pin)
  }

  return (
    <div className="modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onAnswer(null) }}>
      <form className="modal" onSubmit={submit} role="dialog" aria-modal="true" aria-labelledby="pin-title">
        <div className="modal-head"><Icon name="lock" /> <b id="pin-title">Confirm with your PIN</b></div>
        <p className="modal-what">{what}</p>
        {error && <Alert>{error}</Alert>}
        <input ref={input} className="input mono pin-field" type="password" inputMode="numeric"
          autoComplete="one-time-code" placeholder="PIN" value={pin} disabled={busy}
          onChange={(e) => setPin(e.target.value.replace(/\D/g, '').slice(0, 8))} />
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="btn" disabled={busy} onClick={() => onAnswer(null)}>Cancel</button>
          <button className="btn primary" disabled={busy || pin.length < 4}>
            {busy ? <Spinner /> : 'Confirm'}
          </button>
        </div>
      </form>
    </div>
  )
}
