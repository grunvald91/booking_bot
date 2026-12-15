import { useCallback, useEffect, useRef } from 'react'
import { Link } from 'react-router-dom'
import { Sparkles } from 'lucide-react'
import { ClientShell } from '../../components/ClientShell'
import { api } from '../../api/client'
import { useStudioTicket } from '../../hooks/useStudioTicket'
import './studio-entry.css'

/** An account-level ticket opens Studio without selecting a booking business. */
export function StudioSignInPage() {
  const autoOpened = useRef(false)
  const { open: issue, error, busy } = useStudioTicket('account', 'Не удалось открыть Studio. Попробуйте ещё раз.')
  const open = useCallback(() => issue(signal => api.studioAccountTicket(signal)), [issue])
  useEffect(() => {
    let active = true
    // Do not issue a ticket from StrictMode's discarded first setup.
    void Promise.resolve().then(() => {
      if (!active || autoOpened.current) return
      autoOpened.current = true
      void open()
    })
    return () => { active = false }
  }, [open])

  return (
    <ClientShell backTo="/account" tabs={false}
      screenClassName="bf-screen--studio-entry" screenLabel="Студия ServGo">
      <div className="sg-studio-layout">
        <section className="sg-studio-businesses">
          <span className="sg-studio-eyebrow"><Sparkles size={18} aria-hidden="true" /> SERVGO STUDIO</span>
          <h1>Студия ServGo</h1>
          {error ? <>
            <p role="alert">{error}</p>
            <button className="bf-account-row" type="button" disabled={busy} onClick={open}>Повторить вход</button>
          </> : <p role="status">Открываем Studio…</p>}
          <Link to="/account" className="sg-studio-account-link">Мой аккаунт</Link>
        </section>
      </div>
    </ClientShell>
  )
}
