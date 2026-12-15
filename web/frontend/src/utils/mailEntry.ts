import { withRequestDeadline } from '../api/requestDeadline'
import { isTrustedMailTicketUrl } from './mailTicketUrl'

export type MailEntryResult = { state: 'login' | 'denied' | 'error' } | { state: 'ready'; url: string }

/** Issue one ticket. A lost response never causes an automatic repeat POST. */
export function requestOwnerMailEntry(token: string, installed: boolean, caller: AbortSignal): Promise<MailEntryResult> {
  return withRequestDeadline<MailEntryResult>(60_000, true, caller, async signal => {
    const response = await fetch('/api/owner-mail/entry', {
      method: 'POST',
      cache: 'no-store',
      headers: { Authorization: 'Bearer ' + token },
      signal,
    })
    if (response.status === 401) return { state: 'login' }
    if (response.status === 403) return { state: 'denied' }
    if (!response.ok) return { state: 'error' }
    const data: unknown = await response.json()
    signal.throwIfAborted()
    const url = data && typeof data === 'object' && 'url' in data ? data.url : undefined
    if (typeof url !== 'string' || !isTrustedMailTicketUrl(url, installed)) return { state: 'error' }
    return { state: 'ready', url }
  })
}


/** Authorization is always a fresh server decision; never use offline snapshots. */
export function requestOwnerMailPermission(token: string, caller: AbortSignal): Promise<boolean> {
  return withRequestDeadline(15_000, false, caller, async signal => {
    const response = await fetch('/api/owner-mail/permission', {
      method: 'GET',
      cache: 'no-store',
      redirect: 'error',
      headers: { Authorization: 'Bearer ' + token },
      signal,
    })
    if (!response.ok) return false
    const data: unknown = await response.json()
    signal.throwIfAborted()
    return Boolean(data && typeof data === 'object' && 'allowed' in data && data.allowed === true)
  })
}
