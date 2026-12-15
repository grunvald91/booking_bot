import { useLayoutEffect, useState } from 'react'
import { requestOwnerMailPermission } from '../utils/mailEntry'

/** Fail closed until the platform server confirms the current identity. */
export function useOwnerMailPermission(enabled: boolean): boolean {
  const token = localStorage.getItem('token')
  const [epoch, setEpoch] = useState(0)
  const [grant, setGrant] = useState<{ token: string; epoch: number } | null>(null)

  useLayoutEffect(() => {
    const controller = new AbortController()
    const current = () => enabled && Boolean(token)
      && !controller.signal.aborted
      && token === localStorage.getItem('token')
      && localStorage.getItem('servgoExplicitLogout') !== '1'
    const invalidate = () => {
      controller.abort()
      setGrant(null)
      setEpoch(value => value + 1)
    }
    const stored = (event: StorageEvent) => {
      if (event.key === 'token' || event.key === 'servgoExplicitLogout' || event.key === null) invalidate()
    }
    setGrant(null)
    window.addEventListener('servgo-logout', invalidate)
    window.addEventListener('servgo-account-changed', invalidate)
    window.addEventListener('storage', stored)
    if (token && current()) {
      // Avoid duplicate reads from the discarded StrictMode setup.
      void Promise.resolve().then(async () => {
        if (!current()) return
        try {
          const allowed = await requestOwnerMailPermission(token, controller.signal)
          if (current() && allowed) setGrant({ token, epoch })
        } catch { /* Deny access on transport error, invalid response or cancellation. */ }
      })
    }
    return () => {
      controller.abort()
      window.removeEventListener('servgo-logout', invalidate)
      window.removeEventListener('servgo-account-changed', invalidate)
      window.removeEventListener('storage', stored)
    }
  }, [enabled, token, epoch])

  return enabled && Boolean(token) && localStorage.getItem('servgoExplicitLogout') !== '1'
    && grant !== null && grant.token === token && grant.epoch === epoch
}
