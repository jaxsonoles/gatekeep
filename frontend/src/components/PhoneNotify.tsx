import { FormEvent, useEffect, useState } from 'react'
import { api, NotifyEvent, NotifyState } from '../lib/api'
import { useAsync } from '../lib/useAsync'
import { timeAgo } from '../lib/format'
import { Alert, Icon, Loading, Spinner } from './ui'

const EVENTS: { id: NotifyEvent; label: string; hint: string }[] = [
  { id: 'approval', label: 'A run needs approval',
    hint: 'An agent queued a run on a guarded repo. Nothing happens until you decide.' },
  { id: 'review', label: 'Work is ready for review',
    hint: 'A card landed in review, or an agent opened a pull request.' },
  { id: 'failed', label: 'A run failed',
    hint: 'It stopped, timed out, or the repository’s check rejected it.' },
]

/** Your phone. One bot per instance, one phone per account: Connect hands you
 *  a one-time link, the bot redeems it, and from then on only that Telegram
 *  account is you. Approve from the phone asks for the PIN set here. */
export function PhoneNotify() {
  const state = useAsync(() => api.get<NotifyState>('/api/notify'), [])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const data = state.data
  const linking = !!data?.link_url && !data.linked

  // While a Connect link is out, watch for the bot to redeem it.
  useEffect(() => {
    if (!linking) return
    const t = setInterval(() => {
      api.get<NotifyState>('/api/notify').then(state.setData).catch(() => {})
    }, 2000)
    return () => clearInterval(t)
  }, [linking, state.setData])

  async function act(label: string, fn: () => Promise<unknown>, done?: string) {
    setBusy(label); setError(null); setNote(null)
    try {
      await fn()
      state.setData(await api.get<NotifyState>('/api/notify'))
      if (done) setNote(done)
    } catch (e: any) {
      setError(e.message ?? String(e))
    } finally {
      setBusy(null)
    }
  }

  if (state.loading && !data) return <div className="panel"><Loading label="Checking your phone" /></div>
  if (state.error) return <Alert>{state.error}</Alert>
  if (!data) return null

  return (
    <div className="panel">
      <div className="panel-head">
        <Icon name="activity" /> <b>Phone notifications</b>
        <span className="grow" />
        {data.linked
          ? <span className="badge green"><Icon name="check" /> Telegram linked</span>
          : <span className="badge plain">Not linked</span>}
      </div>

      <div className="panel-body">
        {error && <Alert>{error}</Alert>}
        {note && <Alert kind="ok">{note}</Alert>}
        {!data.enabled && (
          <Alert kind="warn">Sending is switched off on this server (<code>GATEKEEP_NOTIFY=0</code>).
            Messages queue until it is turned on.</Alert>
        )}

        {!data.available ? (
          <p className="muted" style={{ margin: 0 }}>
            An admin has not connected a Telegram bot yet. Once they have, you can
            link your phone here and hear about runs that need you.
          </p>
        ) : !data.linked ? (
          <>
            <p style={{ margin: '0 0 12px' }}>
              Get a message when a run needs approval, lands in review, or fails —
              and deny or approve from the phone. Only the repository, the card, the
              agent and the outcome are sent; never code, logs, or the agent's words.
            </p>
            {linking ? (
              <div className="claude-login">
                <ol>
                  <li>
                    <span>Open the bot on your phone and press <b>Start</b>.</span>
                    <a className="btn sm primary" href={data.link_url!} target="_blank" rel="noreferrer noopener">
                      Open @{data.bot_username} in Telegram <Icon name="globe" size={13} />
                    </a>
                  </li>
                  <li><span><Spinner /> Waiting for Telegram — this page updates by itself.</span></li>
                </ol>
                <span className="hint">The link works for 15 minutes and for one phone.</span>
              </div>
            ) : (
              <button className="btn primary" disabled={!!busy}
                onClick={() => void act('link', () => api.post('/api/notify/telegram/link'))}>
                {busy === 'link' ? <Spinner /> : <><Icon name="activity" size={13} /> Connect Telegram</>}
              </button>
            )}
          </>
        ) : (
          <>
            <div className="claude-checks">
              <Row ok label="Phone" detail={<>
                {data.telegram_name || 'linked'}
                {data.linked_at && <span className="faint"> · linked {timeAgo(data.linked_at)}</span>}
              </>} action={
                <button className="btn sm" disabled={!!busy} onClick={() => {
                  if (confirm('Unlink this phone? It stops getting messages and its buttons stop working.'))
                    void act('unlink', () => api.del('/api/notify/telegram'))
                }}>Unlink</button>
              } />
              <Row ok={data.pin_set && !data.pin_locked} label="Approve PIN"
                detail={data.pin_locked
                  ? <span style={{ color: 'var(--danger)' }}>Locked after too many wrong PINs — set a new one to unlock.</span>
                  : data.pin_set ? 'Set. Approve from the phone asks for it.'
                  : 'Not set — messages offer Deny only. Approving spends money, so it needs a PIN.'}
                action={data.pin_set && !data.pin_locked && (
                  <button className="btn sm" disabled={!!busy}
                    onClick={() => void act('pin-clear', () => api.del('/api/notify/pin'), 'PIN removed.')}>
                    Remove
                  </button>
                )} />
              <Row ok={data.has_link} label="Open in gatekeep"
                detail={data.has_link
                  ? 'Messages link to the run.'
                  : 'No link — an admin has not set this server’s address under Server.'} />
            </div>

            <PinForm locked={data.pin_locked} set={data.pin_set} busy={!!busy}
              onSave={(pin) => act('pin', () => api.put('/api/notify/pin', { pin }),
                data.pin_locked ? 'New PIN set — phone approvals are unlocked.' : 'PIN set.')} />

            <div className="field" style={{ marginTop: 16 }}>
              <label>Send me a message when</label>
              {EVENTS.map((ev) => (
                <label className="checkline" key={ev.id} style={{ marginBottom: 8 }}>
                  <input type="checkbox" checked={data.events[ev.id]} disabled={!!busy}
                    onChange={(e) => void act(ev.id, () =>
                      api.patch('/api/notify', { events: { [ev.id]: e.target.checked } }))} />
                  <span className="body"><b>{ev.label}</b><span>{ev.hint}</span></span>
                </label>
              ))}
            </div>

            <div className="row">
              <button className="btn sm" disabled={!!busy}
                onClick={() => void act('test', () => api.post('/api/notify/test'), 'Test message queued — it should arrive in a few seconds.')}>
                {busy === 'test' ? <Spinner /> : 'Send a test message'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function Row({ ok, label, detail, action }: {
  ok: boolean; label: string; detail: React.ReactNode; action?: React.ReactNode
}) {
  return (
    <div className={`claude-check${ok ? ' ok' : ''}`}>
      <Icon name={ok ? 'check-circle' : 'x-circle'} />
      <b>{label}</b>
      <span className="grow detail">{detail}</span>
      {action || null}
    </div>
  )
}

function PinForm({ locked, set, busy, onSave }: {
  locked: boolean; set: boolean; busy: boolean; onSave: (pin: string) => Promise<unknown>
}) {
  const [open, setOpen] = useState(locked || !set)
  const [pin, setPin] = useState('')
  const [again, setAgain] = useState('')
  const [mismatch, setMismatch] = useState(false)
  useEffect(() => { if (locked || !set) setOpen(true) }, [locked, set])

  if (!open) {
    return (
      <div className="row" style={{ marginTop: 12 }}>
        <button className="btn sm" disabled={busy} onClick={() => setOpen(true)}>Change PIN</button>
      </div>
    )
  }

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (pin !== again) { setMismatch(true); return }
    setMismatch(false)
    await onSave(pin)
    setPin(''); setAgain('')
    setOpen(false)
  }

  return (
    <form onSubmit={submit} style={{ marginTop: 12 }}>
      {mismatch && <Alert>The two PINs do not match.</Alert>}
      <div className="row wrap" style={{ alignItems: 'flex-end', gap: 12 }}>
        <div className="field grow" style={{ marginBottom: 0 }}>
          <label htmlFor="pin">{set ? 'New PIN' : 'Approve PIN'}</label>
          <input id="pin" className="input mono" type="password" inputMode="numeric" value={pin}
            autoComplete="off" placeholder="4 to 8 digits" pattern="[0-9]{4,8}"
            onChange={(e) => setPin(e.target.value.replace(/\D/g, '').slice(0, 8))} />
        </div>
        <div className="field grow" style={{ marginBottom: 0 }}>
          <label htmlFor="pin2">Repeat it</label>
          <input id="pin2" className="input mono" type="password" inputMode="numeric" value={again}
            autoComplete="off" onChange={(e) => setAgain(e.target.value.replace(/\D/g, '').slice(0, 8))} />
        </div>
        <button className="btn sm primary" disabled={busy || pin.length < 4}>
          {busy ? <Spinner /> : 'Save PIN'}
        </button>
        {set && !locked && (
          <button type="button" className="btn sm" disabled={busy} onClick={() => setOpen(false)}>Cancel</button>
        )}
      </div>
      <span className="hint">Digits only. Five wrong PINs on the phone lock approvals until you set a new one here.</span>
    </form>
  )
}
