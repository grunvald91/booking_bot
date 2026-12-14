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
