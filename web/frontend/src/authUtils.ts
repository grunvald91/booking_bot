import { clearOfflineSnapshots } from './utils/offlineStore'
import { api, type AuthResponse } from './api/client'
import { invalidateServGoPush } from './utils/pwa'
import { withRequestDeadline } from './api/requestDeadline'

export function errorMessage(error: unknown) {
  const message = error instanceof Error ? error.message : 'Не удалось выполнить действие'
  try {
    const detail = JSON.parse(message).detail
    return typeof detail === 'string' ? detail : 'Проверьте введённые данные'
  } catch { return message }
}

export async function clearLogin() {
  // Persist the logout tombstone across tabs BEFORE removing the JWT or
  // awaiting a network request. A fresh tab must never restore a cookie login.
  localStorage.setItem('servgoExplicitLogout', '1')
  sessionStorage.setItem('servgoExplicitLogout', '1')
  const pushCleanup = invalidateServGoPush()
  localStorage.removeItem('servgoUserId')
  localStorage.removeItem('token')
  localStorage.removeItem('userRole')
  localStorage.removeItem('userName')
  localStorage.removeItem('adminBusinessId')
  sessionStorage.removeItem('servgoLoginNext')
  window.dispatchEvent(new Event('servgo-logout'))
  // The server endpoint deletes the HttpOnly shared-session cookie; local
  // logout still works offline, while the tombstone blocks silent re-login.
  // The canonical PWA also owns the Growth cookies under /studio.
  // Clear both server sessions before navigation; a failure never resurrects
  // the locally logged-out account.
  const completed = await Promise.allSettled([
    api.logout(),
    withRequestDeadline(60_000, true, undefined, async signal => {
      const response = await fetch('/studio/session/logout', { method: 'POST', credentials: 'same-origin', signal })
      if (!response.ok) throw new Error('Studio logout HTTP ' + response.status)
    }),
  ])
  for (const entry of completed) {
    if (entry.status === 'rejected') console.warn('Remote logout unavailable; local logout remains active', entry.reason)
  }
  // Finish clearing local/offline data even if remote logout failed.
  await clearOfflineSnapshots()
  // Network failure must not undo local sign-out. Local unsubscribe is attempted
  // even offline, and a failed revoke is reported rather than silently assumed.
  if (!await pushCleanup) console.warn('ServGo push revocation not confirmed; check device notification settings')
  // The ServGo identity cookie must be deleted. A failed platform logout may
  // leave both the central session and its bound Studio session alive.
  if (completed[0].status === 'rejected') {
    throw new Error('ServGo server logout did not complete')
  }
}

export function saveLogin(res: AuthResponse) {
  const previousToken = localStorage.getItem('token')
  const previousUser = localStorage.getItem('servgoUserId')
  if ((previousUser && previousUser !== String(res.user.id)) || (!previousUser && previousToken !== res.token)) {
    void invalidateServGoPush().then(ok => { if (!ok) console.warn('Previous push subscription revocation not confirmed') })
  }
  localStorage.setItem('servgoUserId', String(res.user.id))
  localStorage.setItem('userRole', res.role)
  localStorage.setItem('userName', res.user.full_name)
  sessionStorage.removeItem('servgoExplicitLogout')
  localStorage.removeItem('servgoExplicitLogout')
  localStorage.setItem('token', res.token)
  if (previousToken !== res.token || previousUser !== String(res.user.id)) window.dispatchEvent(new Event('servgo-account-changed'))
  window.dispatchEvent(new Event('servgo-login-saved'))
}
