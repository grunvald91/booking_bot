import { api } from '../api/client'
import { readPushView } from './pushView'

export const STUDIO_ENTRY = '/workspace/studio-entry'
const NEXT_KEY = 'servgoLoginNext'
const NEXT_TTL_MS = 10 * 60 * 1000

/** Only exact internal screens and validated view parameters survive login. */
export function validatedLoginDestination(raw: string | null): string | null {
  if (!raw || raw.length > 256 || !raw.startsWith('/') || raw.startsWith('//') ||
      /[\\#\s]/.test(raw)) return null
  const [path, search, extra] = raw.split('?')
  if (extra !== undefined) return null
  if ([STUDIO_ENTRY,'/my','/mail','/master','/admin/schedule','/admin/prepayments'].includes(path) && search === undefined) return path
  const view = path === '/master' ? 'master' : path === '/admin/schedule' ? 'schedule' : path === '/admin/prepayments' ? 'payment' : null
  if (!view || !search) return null
  const data = readPushView(search,view)
  if (!data) return null
  const params = new URLSearchParams()
  if (data.businessId) params.set('business_id',String(data.businessId))
  if (data.date) params.set('date',data.date)
  params.set('booking_id',String(data.bookingId))
  return path+'?'+params.toString()
}
export function rememberLoginDestination(next: string | null): void {
  if (next === null) return
  const path = validatedLoginDestination(next)
  if (path) sessionStorage.setItem(NEXT_KEY,JSON.stringify({path,until:Date.now()+NEXT_TTL_MS}))
  else sessionStorage.removeItem(NEXT_KEY)
}
export function pendingLoginDestination(): string | null {
  try {
    const raw = sessionStorage.getItem(NEXT_KEY)
    if (!raw) return null
    const data = JSON.parse(raw) as {path?:unknown;until?:unknown}
    if (typeof data.path === 'string' && typeof data.until === 'number' &&
        data.until > Date.now() && data.until <= Date.now()+NEXT_TTL_MS) {
      const valid = validatedLoginDestination(data.path)
      if (valid) return valid
    }
  } catch { /* Corrupted or forged storage is ignored. */ }
  sessionStorage.removeItem(NEXT_KEY)
  return null
}
export function consumeLoginDestination(): string | null {
  const result = pendingLoginDestination()
  sessionStorage.removeItem(NEXT_KEY)
  return result
}
export function loginPathFor(path: string, search: string): string {
  const target = validatedLoginDestination(path+search)
  return target ? '/login?next='+encodeURIComponent(target) : '/login'
}
export function roleAllowsDestination(path: string, role: string | null): boolean {
  return !path.startsWith('/admin/') || role === 'admin' || role === 'owner'
}
export async function postLoginPath(role: string): Promise<string> {
  const requested = consumeLoginDestination()
  if (requested && roleAllowsDestination(requested,role)) {
    if (!requested.startsWith('/master')) return requested
    try {
      if ((await api.masterMe()).employees.length > 0) return requested
    } catch { /* Personal schedule still requires server permission. */ }
  }
  if (role !== 'client') return '/admin'
  try {
    if ((await api.masterMe()).employees.length > 0) return '/master'
  } catch { /* Normal client login fallback. */ }
  return '/my'
}
