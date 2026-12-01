// URL parameters select a view only; authorization always comes from the API.
export type PushView = { businessId: number | null; bookingId: number; date: string | null }
function id(value: string | null): number | null {
  if (!value || !/^[1-9]\d{0,15}$/.test(value)) return null
  const n = Number(value)
  return Number.isSafeInteger(n) ? n : null
}
export function readPushView(search: string, view: 'schedule' | 'payment' | 'master'): PushView | null {
  const keys = view === 'schedule' ? ['business_id','date','booking_id']
    : view === 'payment' ? ['business_id','booking_id'] : ['date','booking_id']
  const params = new URLSearchParams(search)
  if ([...params.keys()].length !== keys.length || keys.some(key => params.getAll(key).length !== 1)) return null
  const businessId = id(params.get('business_id')), bookingId = id(params.get('booking_id'))
  const date = params.get('date')
  if (!bookingId || (view !== 'master' && !businessId)) return null
  if (view !== 'payment') {
    if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date) || Number(date.slice(0,4)) < 1000) return null
    const parsed = new Date(date + 'T00:00:00Z')
    if (!Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0,10) !== date) return null
  }
  return { businessId, bookingId, date }
}
export function dateOffset(date: string, now = new Date()): number {
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())
  return Math.round((Date.parse(date + 'T00:00:00Z') - today) / 86400000)
}
