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


// Only the schedule command is normalized. Keep the displayed transcript,
// typed corrections and free-form Studio content untouched.
export function normalizeBookingVoice(text: string): string {
  return text.trim()
    .replace(/^(запиши|запишите|покажи|перенеси|book|schedule)(?:[ ,]+\1)+(?=\s)/i, '$1')
    .replace(/(^|[\s,])после\s+завтра(?=$|[\s,.!?])/gi, '$1послезавтра')
    .replace(/(^|\s)(в|на|at)\s+([01]?\d|2[0-3])\s*:\s*([0-5]\d)(?![\d:])/gi, '$1$2 $3:$4')
    .replace(/(^|[\s,])(?:phone(?:\s+number)?|mobile(?:\s+number)?|телефон|номер телефона)\s*[:=]?\s*(?:плюс|plus)\s+(?=\d)/gi, '$1Телефон: +')
}

// The dispatcher receives only a suffix, even when dictation is incomplete.
// Explicit repeat words carry evidence; a flattened "30" does not.
const repeatCounts: Record<string, number> = { two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, два: 2, две: 2, три: 3, четыре: 4, пять: 5, шесть: 6, семь: 7, восемь: 8, девять: 9 }
const repeatDigits: Record<string, string> = {
  zeros: '0', zeroes: '0', ones: '1', twos: '2', threes: '3', fours: '4', fives: '5', sixes: '6', sevens: '7', eights: '8', nines: '9',
  ноля: '0', нолей: '0', нуля: '0', нулей: '0', единицы: '1', единиц: '1', двойки: '2', двоек: '2',
  тройки: '3', троек: '3', четверки: '4', четверок: '4', пятерки: '5', пятерок: '5',
  шестерки: '6', шестерок: '6', семерки: '7', семерок: '7', восьмерки: '8', восьмерок: '8', девятки: '9', девяток: '9',
}
const repeatCount = '(?:[2-9]|' + Object.keys(repeatCounts).join('|') + ')'
const repeatDigit = '(?:' + Object.keys(repeatDigits).map(word => word.replace(/е/g, '[её]')).join('|') + ')'
const englishRepeat = '\\b(?:double|triple)\\s+(?:zero|one|two|three|four|five|six|seven|eight|nine)\\b'
const repeatToken = repeatCount + '\\s+' + repeatDigit
const repeatPattern = new RegExp('(' + repeatCount + ')\\s+(' + repeatDigit + ')(?![а-яёa-z])', 'gi')
// Do not consume a following clock time as part of a phone number.
const token = '(?:' + englishRepeat + '|' + repeatToken + '|\\d+(?![\\d:]))'
const sequence = token + '(?:[ \\t()-]+(?!\\d{1,2}:)' + token + ')*'
const labelledPhone = new RegExp('((?:^|[^а-яёa-z])(?:номер(?:\\s+телефона)?|телефон|(?:phone|mobile)(?:\\s+number)?)\\s*[:=]?\\s*)(\\+?' + sequence + ')(?![\\dа-яёa-z])', 'gi')
// A country/trunk prefix is strong evidence even without the word "phone".
const prefixedPhone = new RegExp('(?<![\\dа-яё+])(?:\\+375|\\+7|8)[ \\t()-]*' + sequence + '(?![\\dа-яё])', 'gi')
const onlyPhone = new RegExp('^\\s*(\\+?' + sequence + ')\\s*[.!?]?\\s*$', 'i')
const expandRepeats = (raw: string) => raw.replace(new RegExp(englishRepeat, 'gi'), phrase => {
  const [count, word] = phrase.toLowerCase().split(/\s+/)
  const digit = 'zero one two three four five six seven eight nine'.split(' ').indexOf(word)
  return digit.toString().repeat(count === 'double' ? 2 : 3)
}).replace(repeatPattern, (_, count: string, digit: string) => {
  const n = repeatCounts[count.toLowerCase()] ?? Number(count)
  return repeatDigits[digit.toLowerCase().replace(/ё/g, 'е')].repeat(n)
})

// A damaged prefix or missing "phone" can leave a long digit sequence behind.
// Stop locally instead of constructing a contact from uncertain fragments.
export function hasUnmaskedPhoneFragment(masked: string): boolean {
  const rest = masked
    .replace(/…\d{4}(?!\d)/g, ' ')
    .replace(/\b(?:20\d\d-\d\d-\d\d|\d\d[.-]\d\d[.-]20\d\d)\b/g, ' ')
    .replace(/\b(?:[01]?\d|2[0-3]):[0-5]\d\b/g, ' ')
  return /\d(?:[\s+().-]*\d){6}/.test(rest)
}

// This map belongs to one dispatch turn, not the conversation history.
// Never infer missing digits from the length of a phone number.
export function maskDictatedPhone(text: string, privateNumbers: Map<string, Set<string>>, fallback: PhoneCountry, inDraft = false): string {
  const capture = (raw: string) => {
    const expanded = expandRepeats(raw)
    const digits = expanded.replace(/\D/g, '')
    const hint = digits.length >= 4 ? digits.slice(-4) : ''
    const trunk = digits.startsWith('8') && (/^8[ \t()-]/.test(expanded) ||
      digits.length === 11 || digits.length === 10 && fallback === '+7')
    const normalized = expanded.startsWith('+') ? expanded.replace(/[^\d+]/g, '') :
      digits.length === 12 && digits.startsWith('375') ? '+' + digits :
      digits.length === 11 && digits.startsWith('7') ? '+' + digits :
      trunk ? '+7' + digits.slice(1) : fallback + digits
    const numbers = privateNumbers.get(hint) ?? new Set<string>()
    numbers.add(normalized)
    privateNumbers.set(hint, numbers)
    return '…' + hint
  }
  const enoughDigits = (raw: string) => expandRepeats(raw).replace(/\D/g, '').length >= 7
  // A standalone sequence in an open draft is a clarification, not a new
  // booking or a time. Short numbers must not be interpreted as phones.
  const standalone = inDraft ? text.match(onlyPhone) : null
  if (standalone && enoughDigits(standalone[1]) && !/^20\d{6}$/.test(standalone[1])) return 'Телефон: ' + capture(standalone[1])
  return text.replace(labelledPhone, (match, label: string, raw: string) => {
    if (!/телефон|phone|mobile/i.test(label) && !raw.startsWith('+') && !enoughDigits(raw)) return match
    return label + capture(raw)
  }).replace(prefixedPhone, raw => enoughDigits(raw) ? capture(raw) : raw)
}
