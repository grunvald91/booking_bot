import { useLayoutEffect, useRef } from 'react'
import { mountBookingPicker, type BookingPickerChoice } from '../../../../booking_ui_sdk/src/picker.js'
import '../../../../booking_ui_sdk/src/booking.css'

type Props = {
  id: string
  label: string
  choices: BookingPickerChoice[]
  value: string
  disabled: boolean
  onChange: (value: string) => void
}

// Shared SDK owns the picker DOM; React retains the authoritative draft state.
// Only IDs offered by the dispatcher can be selected. No writes in this adapter.
export function BookingSdkPicker({ id, label, choices, value, disabled, onChange }: Props) {
  const container = useRef<HTMLDivElement>(null)
  const controller = useRef<ReturnType<typeof mountBookingPicker> | null>(null)
  useLayoutEffect(() => {
    return () => { controller.current?.destroy(); controller.current = null }
  }, [])
  useLayoutEffect(() => {
    const node = container.current
    if (!node) return
    const options = { id, label, choices, value, disabled, placeholderText: 'Выберите',
      onSelect: (next: string | number) => onChange(String(next)) }
    if (controller.current) controller.current.update(options)
    else controller.current = mountBookingPicker(node, options)
  }, [id, label, choices, value, disabled, onChange])
  return <div ref={container} data-booking-sdk-picker={id} />
}
