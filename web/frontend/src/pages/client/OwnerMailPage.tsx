import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ClientShell } from '../../components/ClientShell'
import { requestOwnerMailEntry } from '../../utils/mailEntry'

type State = 'checking' | 'login' | 'denied' | 'error'

/** Server-confirmed entry to ServGo mail. Never trust userRole/localStorage for privileges. */
export function OwnerMailPage() {
  const [state, setState] = useState<State>(() => (localStorage.getItem('token') ? 'checking' : 'login'))

  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const token = localStorage.getItem('token')
    if (!token || localStorage.getItem('servgoExplicitLogout') === '1') {
      setState('login')
      return
    }
    const controller = new AbortController()
    const current = () => !controller.signal.aborted
      && token === localStorage.getItem('token')
      && localStorage.getItem('servgoExplicitLogout') !== '1'
    const invalidate = () => {
      controller.abort()
      setState(localStorage.getItem('token') && localStorage.getItem('servgoExplicitLogout') !== '1' ? 'error' : 'login')
    }
    const stored = (event: StorageEvent) => {
      if (event.key === 'token' || event.key === 'servgoExplicitLogout' || event.key === null) {
        if (!current()) invalidate()
      }
    }
    window.addEventListener('servgo-logout', invalidate)
    window.addEventListener('servgo-account-changed', invalidate)
    window.addEventListener('storage', stored)
    setState('checking')
    // Defer until effect setup survives StrictMode's immediate cleanup.
    // Leaving the route or switching identity aborts the request and its body.
    void Promise.resolve().then(async () => {
      if (!current()) return
      const installed = document.documentElement.dataset.pwaMode === 'installed'
        || window.matchMedia('(display-mode: standalone)').matches
        || window.matchMedia('(display-mode: fullscreen)').matches
        || (navigator as Navigator & { standalone?: boolean }).standalone === true
      try {
        const result = await requestOwnerMailEntry(token, installed, controller.signal)
        if (!current()) return
        if (result.state === 'ready') window.location.assign(result.url)
        else setState(result.state)
      } catch {
        if (current()) setState('error')
      }
    })
    return () => {
      controller.abort()
      window.removeEventListener('servgo-logout', invalidate)
      window.removeEventListener('servgo-account-changed', invalidate)
      window.removeEventListener('storage', stored)
    }
  }, [attempt])

  return (
    <ClientShell title="Почта" backTo="/admin">
      <div className="ds-form-narrow" style={{ paddingTop: 20 }}>
        <div className="ds-card" style={{ padding: 16 }}>
          <h2 className="ds-h3">Почта ServGo</h2>
          {state === 'checking' && <p role="status">Открываем почту…</p>}
          {state === 'login' && (
            <>
              <p>Войдите в ServGo, чтобы открыть почтовый кабинет.</p>
              <Link to="/login?next=%2Fmail" className="ds-btn" style={{ display: 'inline-block', marginTop: 12 }}>Войти</Link>
            </>
          )}
          {state === 'denied' && <p>У этого аккаунта пока нет доступа к почте.</p>}
          {state === 'error' && (
            <>
              <p role="alert">Не удалось открыть почту. Попробуйте ещё раз.</p>
              <button type="button" className="ds-btn" onClick={() => { setState('checking'); setAttempt(value => value + 1) }}>Повторить</button>
            </>
          )}
        </div>
      </div>
    </ClientShell>
  )
}
