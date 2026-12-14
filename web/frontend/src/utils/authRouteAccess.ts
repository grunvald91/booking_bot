/** A locally stored token must not unlock protected content while restoration is in flight. */
export type RouteAccess = 'allow' | 'wait' | 'login'

export function routeAccess(
  token: string | null,
  role: string | null,
  adminOnly: boolean,
  restorationPending: boolean,
  explicitlyLoggedOut: boolean,
): RouteAccess {
  if (explicitlyLoggedOut) return 'login'
  if (restorationPending) return 'wait'
  if (token && (!adminOnly || role === 'admin' || role === 'owner')) return 'allow'
  return 'login'
}

/** A public, anonymous catalog may load in parallel with cookie restoration.
 * Never mount account-dependent pages (including login callbacks) during it. */
export function showStartupShell(path: string, token: string | null, inTelegram: boolean,
  restorationPending: boolean, explicitlyLoggedOut: boolean): boolean {
  if (!restorationPending || explicitlyLoggedOut || path === '/logout') return false
  const anonymousCatalog = !token && !inTelegram && (path === '/' || path.startsWith('/business/'))
  return !anonymousCatalog
}
