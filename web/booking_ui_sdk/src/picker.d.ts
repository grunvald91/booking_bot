export type BookingPickerChoice = { value: string | number; label: string }
export function mountBookingPicker(container: HTMLElement, options: {
  label: string
  choices: BookingPickerChoice[]
  value?: string | number
  disabled?: boolean
  id?: string
  placeholderText?: string
  onSelect: (value: string | number) => void
}): { destroy(): void }
