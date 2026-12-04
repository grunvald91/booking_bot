import { useLayoutEffect, useRef, useState } from 'react'
import { mountBookingCard, type BookingCardPayload, type BookingOperation } from '../../../../booking_ui_sdk/src/card.js'
import '../../../../booking_ui_sdk/src/booking.css'

type Props = {
  operation: BookingOperation
  preview: Record<string, unknown>
  businessId: number
  disabled: boolean
  state: 'pending' | 'confirmed' | 'declined'
  onConfirm(payload: BookingCardPayload): Promise<unknown>
  onReceipt(payload: BookingCardPayload): Promise<unknown>
  onEdit?: () => void
}

export function BookingSdkConfirmation(props: Props) {
  const { operation, preview, businessId, state } = props
  const root = useRef<HTMLDivElement>(null)
  const controller = useRef<ReturnType<typeof mountBookingCard> | null>(null)
  const latest = useRef(props)
  const [invalid, setInvalid] = useState(false)
  useLayoutEffect(() => { latest.current = props; controller.current?.setDisabled(props.disabled) }, [props])
  useLayoutEffect(() => {
    if (!root.current) return
    try {
      const instance = mountBookingCard(root.current, {
        operation, preview, businessId, disabled: latest.current.disabled,
        initialState: state === 'confirmed' ? 'unknown' : state === 'declined' ? 'declined' : 'ready',
        onConfirm: p => latest.current.onConfirm(p), onReceipt: p => latest.current.onReceipt(p),
        onEdit: latest.current.onEdit ? () => latest.current.onEdit?.() : undefined,
        retainOnEdit: true,
      })
      controller.current = instance
      setInvalid(false)
      return () => { instance.destroy(); controller.current = null }
    } catch { setInvalid(true) }
  // The host keys this component by confirmation ID and revision. State changes
  // after a click are handled inside SDK, not by remounting an active request.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [operation, preview, businessId])
  return <div data-booking-sdk-confirmation="">
    <div ref={root} />
    {invalid && <p role="alert">Карточка записи не прошла проверку. Подготовьте её заново.</p>}
  </div>
}
