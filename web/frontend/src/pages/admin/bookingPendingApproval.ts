import type { BookingOperation } from '../../../../booking_ui_sdk/src/card.js'
import type { ScheduleDispatchSurface } from '../../api/client'

export type PendingApproval = { surface: ScheduleDispatchSurface; confirmationId: string; operation: BookingOperation; bookingId?: number }
const operations = new Set(['prepare_booking','prepare_reschedule','prepare_cancellation','prepare_service_change'])
// The decoded subject is ONLY a browser storage namespace. The server
// independently authenticates the token and checks ownership of the card.
function storageKey(businessId: number) {
  try {
    const raw = localStorage.getItem('token')?.split('.')[1]
    if (!raw) return null
    const base64 = raw.replace(/-/g, '+').replace(/_/g, '/')
    const payload = JSON.parse(atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, '=')))
    const subject = String(payload.sub ?? '')
    if (!/^[1-9]\d{0,17}$/.test(subject)) return null
    return 'servgo.booking.pending.v1:' + subject + ':' + businessId
  } catch { return null }
}
export function readPendingApproval(businessId: number): PendingApproval | null {
  const key = storageKey(businessId)
  if (!key) return null
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? 'null') as PendingApproval | null
    if (!saved || !/^[0-9a-f]{32}$/.test(saved.confirmationId) ||
      !operations.has(saved.operation) || !/^[0-9a-f-]{36}$/i.test(saved.surface?.session_id ?? '') ||
      (saved.bookingId !== undefined && (!Number.isSafeInteger(saved.bookingId) || saved.bookingId <= 0))) return null
    return saved
  } catch { return null }
}
export function savePendingApproval(businessId: number, pending: PendingApproval) {
  const key = storageKey(businessId)
  if (!key) throw new Error('Cannot save approval recovery')
  const existing = readPendingApproval(businessId)
  if (existing && existing.confirmationId !== pending.confirmationId) throw new Error('Another booking is unresolved')
  localStorage.setItem(key, JSON.stringify(pending))
  if (readPendingApproval(businessId)?.confirmationId !== pending.confirmationId) throw new Error('Recovery storage failed')
  window.dispatchEvent(new Event('servgo-booking-pending-changed'))
}
export function clearPendingApproval(businessId: number, confirmationId: string) {
  const key = storageKey(businessId)
  if (key && readPendingApproval(businessId)?.confirmationId === confirmationId) {
    localStorage.removeItem(key)
    window.dispatchEvent(new Event('servgo-booking-pending-changed'))
  }
}
export function validPendingReceipt(businessId: number, pending: PendingApproval, raw: unknown) {
  if (!raw || typeof raw !== 'object') return false
  const receipt = raw as Record<string, unknown>
  const flag = {prepare_booking:'created',prepare_reschedule:'moved',prepare_cancellation:'cancelled',prepare_service_change:'service_changed'}[pending.operation]
  return Object.keys(receipt).length === 4 && receipt.business_id === businessId &&
    typeof receipt.booking_id === 'number' && Number.isSafeInteger(receipt.booking_id) && receipt.booking_id > 0 &&
    (pending.bookingId === undefined || pending.bookingId === receipt.booking_id) &&
    typeof receipt.request_id === 'string' && /^[0-9a-f]{32}$/.test(receipt.request_id) && receipt[flag] === true
}
