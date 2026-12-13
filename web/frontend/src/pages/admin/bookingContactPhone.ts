// Store only the administrator's choice of calling code, never a contact's number.
export type PhoneCountry = '+7' | '+375'
export const PHONE_COUNTRY_KEY = 'servgo.booking.phone-country.v1'

export function preferredPhoneCountry(): PhoneCountry {
  try { return localStorage.getItem(PHONE_COUNTRY_KEY) === '+375' ? '+375' : '+7' }
  catch { return '+7' }
}
export function rememberPhoneCountry(country: PhoneCountry) {
  try { localStorage.setItem(PHONE_COUNTRY_KEY, country) } catch { /* Private browsing. */ }
}
export function nationalLength(country: PhoneCountry) { return country === '+375' ? 9 : 10 }
export function phonePlaceholder(country: PhoneCountry) {
  return country === '+375' ? '29 123-45-67' : '900 123-45-67'
}
export function phoneParts(value: string, fallback: PhoneCountry): { country: PhoneCountry; digits: string } {
  const clean = value.trim().replace(/[ ()-]/g, '')
  if (clean.startsWith('+375')) return { country: '+375', digits: clean.slice(4).replace(/\D/g, '') }
  if (clean.startsWith('+7')) return { country: '+7', digits: clean.slice(2).replace(/\D/g, '') }
  // An explicitly pasted unsupported country is not silently converted.
  if (clean.startsWith('+')) return { country: fallback, digits: '' }
  if (/^8\d{10}$/.test(clean) && fallback === '+7') return { country: '+7', digits: clean.slice(1) }
  return { country: fallback, digits: clean.replace(/\D/g, '') }
}
export function fullPhone(country: PhoneCountry, digits: string): string | null {
  return /^\d+$/.test(digits) && digits.length === nationalLength(country) ? country + digits : null
}
export function formatNationalPhone(country: PhoneCountry, digits: string) {
  const first = country === '+375' ? 2 : 3
  return [digits.slice(0, first), digits.slice(first, first+3), digits.slice(first+3, first+5), digits.slice(first+5)]
    .filter(Boolean).map((part, i) => i === 0 ? part : (i === 1 ? ' ' : '-') + part).join('')
}
