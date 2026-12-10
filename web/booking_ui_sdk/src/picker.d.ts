export type BookingPickerChoice = { value: string | number; label: string }
export type BookingPickerOptions = {
  label: string
  choices: BookingPickerChoice[]
  value?: string | number
  disabled?: boolean
  id?: string
  placeholderText?: string
  onSelect: (value: string | number) => void
}
export function mountBookingPicker(container: HTMLElement, options: BookingPickerOptions): {
  update(options: BookingPickerOptions): void
  destroy(): void
}
