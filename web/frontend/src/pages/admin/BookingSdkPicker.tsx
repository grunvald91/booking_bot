import { useEffect, useRef } from 'react'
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
  const change = useRef(onChange)
  useEffect(() => { change.current = onChange }, [onChange])
  const serializedChoices = JSON.stringify(choices)
  useEffect(() => {
    const node = container.current
    if (!node) return
    const focused = node.contains(document.activeElement)
    const controller = mountBookingPicker(node, {
      id, label, choices: JSON.parse(serializedChoices) as BookingPickerChoice[],
      value, disabled, placeholderText: 'Выберите',
      onSelect: next => change.current(String(next)),
    })
    if (focused && !disabled) node.querySelector('select')?.focus()
    return () => controller.destroy()
  }, [id, label, serializedChoices, value, disabled])
  return <div ref={container} data-booking-sdk-picker={id} />
}
