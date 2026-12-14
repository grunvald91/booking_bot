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
export type PhoneParts = { country: PhoneCountry; digits: string; invalid?: boolean }

export function phoneParts(value: string, fallback: PhoneCountry): PhoneParts {
  const clean = value.trim().replace(/[\s()-]/g, '')
  if (!/^\+?\d*$/.test(clean)) return { country: fallback, digits: '', invalid: true }
  if (clean.startsWith('+375')) return { country: '+375', digits: clean.slice(4) }
  if (clean.startsWith('+7')) return { country: '+7', digits: clean.slice(2) }
  // Do not turn an unsupported international number into a different contact.
  if (clean.startsWith('+')) return { country: fallback, digits: '', invalid: true }
  if (/^8\d{10}$/.test(clean) && fallback === '+7') return { country: '+7', digits: clean.slice(1) }
  return { country: fallback, digits: clean }
}
export function fullPhone(country: PhoneCountry, digits: string): string | null {
  return /^\d+$/.test(digits) && digits.length === nationalLength(country) ? country + digits : null
}
export function formatNationalPhone(country: PhoneCountry, digits: string) {
  const first = country === '+375' ? 2 : 3
  return [digits.slice(0, first), digits.slice(first, first+3), digits.slice(first+3, first+5), digits.slice(first+5)]
    .filter(Boolean).map((part, i) => i === 0 ? part : (i === 1 ? ' ' : '-') + part).join('')
}


// The dispatcher receives only a suffix, even when dictation is incomplete.
// Explicit repeat words carry evidence; a flattened "30" does not.
const repeatCounts: Record<string, number> = { два: 2, две: 2, три: 3, четыре: 4, пять: 5, шесть: 6, семь: 7, восемь: 8, девять: 9 }
const repeatDigits: Record<string, string> = {
  нуля: '0', нулей: '0', единицы: '1', единиц: '1', двойки: '2', двоек: '2',
  тройки: '3', троек: '3', четверки: '4', четверок: '4', пятерки: '5', пятерок: '5',
  шестерки: '6', шестерок: '6', семерки: '7', семерок: '7', восьмерки: '8', восьмерок: '8', девятки: '9', девяток: '9',
}
const repeatCount = '(?:[2-9]|' + Object.keys(repeatCounts).join('|') + ')'
const repeatDigit = '(?:' + Object.keys(repeatDigits).map(word => word.replace(/е/g, '[её]')).join('|') + ')'
const repeatToken = repeatCount + '\\s+' + repeatDigit
const repeatPattern = new RegExp('(' + repeatCount + ')\\s+(' + repeatDigit + ')(?![а-яё])', 'gi')
// Only treat incomplete sequences as phones after an explicit phone label.
// A bare time, price or date must not become a phone candidate.
const labelledPhone = new RegExp('((?:^|[^а-яё])(?:номер(?:\\s+телефона)?|телефон)\\s*[:=]?\\s*)(\\+?(?:' + repeatToken + '|\\d+)(?:[ \\t()-]+(?:' + repeatToken + '|\\d+))*)(?![\\dа-яё])', 'gi')
const completePhone = /(?<!\d)(?:\+375[ ()-]*\d(?:[ ()-]*\d){8}|(?:\+7|8)[ ()-]*\d(?:[ ()-]*\d){9})(?![ ()-]*\d)/g

export function maskDictatedPhone(text: string, privateNumbers: Map<string, Set<string>>, fallback: PhoneCountry): string {
  const turn = new Map<string, Set<string>>()
  const capture = (raw: string, labelled: boolean) => {
    const expanded = raw.replace(repeatPattern, (_, count: string, digit: string) => {
      const n = repeatCounts[count.toLowerCase()] ?? Number(count)
      return repeatDigits[digit.toLowerCase().replace(/ё/g, 'е')].repeat(n)
    })
    const digits = expanded.replace(/\D/g, '')
    if (digits.length < 4) return '…'
    const hint = digits.slice(-4)
    // An explicitly dictated Russian trunk prefix is not a national digit.
    // In particular, 8 + nine digits must stay incomplete, not become +7 + ten.
    const normalized = expanded.startsWith('+') ? expanded.replace(/[^\d+]/g, '') :
      digits.startsWith('8') && (digits.length === 11 || labelled && digits.length === 10)
        ? '+7' + digits.slice(1) : fallback + digits
    const numbers = turn.get(hint) ?? new Set<string>()
    numbers.add(normalized)
    turn.set(hint, numbers)
    return '…' + hint
  }
  const masked = text.replace(labelledPhone, (match, label: string, raw: string) => {
    // Bare «номер» also means a booking/order number; do not mask short IDs.
    if (!/телефон/i.test(label) && !raw.startsWith('+') && raw.replace(/\D/g, '').length < 7 && !raw.match(new RegExp(repeatToken, 'i'))) return match
    return label + capture(raw, true)
  })
    .replace(completePhone, raw => capture(raw, false))
  for (const [hint, numbers] of turn) {
    const previous = privateNumbers.get(hint)
    // A complete explicit correction can supersede an incomplete candidate,
    // but different complete numbers with the same suffix stay ambiguous.
    const all = new Set([...(previous ?? []), ...numbers])
    const complete = [...all].filter(value => {
      const p = phoneParts(value, fallback)
      return !p.invalid && fullPhone(p.country, p.digits) !== null
    })
    // Only the new turn may establish a complete correction. Never replace
    // newly dictated incomplete digits with a previously valid number.
    const newComplete = [...numbers].every(value => complete.includes(value))
    privateNumbers.set(hint, newComplete && complete.length === 1 ? new Set(complete) : all)
  }
  return masked
}
