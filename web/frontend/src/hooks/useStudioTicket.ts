import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { isTrustedStudioTicketUrl } from '../utils/studioTicketUrl'

type Scope = string | number | null | undefined
type Ticket = (signal: AbortSignal) => Promise<{ url: string }>

/** One navigation attempt, scoped to the mounted screen, account and company. */
export function useStudioTicket(scope: Scope, failureMessage: string) {
  const live = useRef(false)
  // Distinguish A→B→A: equal company IDs do not authorize a callback from the old mount scope.
  const scopeStamp = useMemo(() => ({ scope }), [scope])
  const currentScope = useRef(scopeStamp)
  const pending = useRef<AbortController | null>(null)
  const identity = useRef(0)
  const [identityVersion, setIdentityVersion] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useLayoutEffect(() => {
    live.current = true
    currentScope.current = scopeStamp
    setBusy(false)
    setError('')
    const invalidate = () => {
      identity.current += 1
      setIdentityVersion(identity.current)
      pending.current?.abort()
      pending.current = null
      setBusy(false)
      setError('Сеанс доступа изменился. Повторите вход.')
    }
    const stored = (event: StorageEvent) => {
      if (event.key === 'token' || event.key === 'servgoExplicitLogout' || event.key === null) invalidate()
    }
    window.addEventListener('servgo-logout', invalidate)
    window.addEventListener('servgo-account-changed', invalidate)
    window.addEventListener('storage', stored)
    return () => {
      live.current = false
      pending.current?.abort()
      pending.current = null
      window.removeEventListener('servgo-logout', invalidate)
      window.removeEventListener('servgo-account-changed', invalidate)
      window.removeEventListener('storage', stored)
    }
  }, [scopeStamp])

  const open = useCallback(async (issue: Ticket) => {
    if (!live.current || currentScope.current !== scopeStamp || identity.current !== identityVersion || pending.current) return
    const token = localStorage.getItem('token')
    if (!token || localStorage.getItem('servgoExplicitLogout') === '1') {
      setError('Войдите в ServGo, чтобы открыть Studio.')
      return
    }
    const controller = new AbortController()
    pending.current = controller
    const current = () => live.current && pending.current === controller
      && !controller.signal.aborted && currentScope.current === scopeStamp
      && identity.current === identityVersion && token === localStorage.getItem('token')
      && localStorage.getItem('servgoExplicitLogout') !== '1'
    setBusy(true)
    setError('')
    let navigated = false
    try {
      const { url } = await issue(controller.signal)
      if (!current()) return
      if (!isTrustedStudioTicketUrl(url)) throw new Error('Untrusted Studio SSO destination')
      window.location.assign(url)
      navigated = true
    } catch {
      if (current()) setError(failureMessage)
    } finally {
      if (!navigated && pending.current === controller) {
        pending.current = null
        if (live.current) setBusy(false)
      }
    }
  }, [scopeStamp, identityVersion, failureMessage])

  return { open, busy, error, setError, identityVersion }
}
