export type BookingOperation = 'prepare_booking' | 'prepare_reschedule' | 'prepare_cancellation' | 'prepare_service_change'
export type BookingPreview = Record<string, unknown>
export type BookingCardPayload = { operation: BookingOperation; preview: BookingPreview }
export function parsePreview(operation: BookingOperation, raw: unknown, expectedBusiness: number): BookingPreview
export function verifiedReceipt(operation: BookingOperation, preview: BookingPreview, raw: unknown): boolean
export function mountBookingCard(container: HTMLElement, options: {
  operation: BookingOperation
  preview: BookingPreview
  businessId: number
  onConfirm(payload: BookingCardPayload): Promise<unknown>
  onReceipt(payload: BookingCardPayload): Promise<unknown>
  onEdit?(payload: BookingCardPayload): void
  initialState?: 'ready' | 'unknown' | 'declined'
  disabled?: boolean
  retainOnEdit?: boolean
}): {destroy(): void; setDisabled(value: boolean): void}
