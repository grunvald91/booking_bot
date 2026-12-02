// A deliberately narrow, non-mutating fallback for explicit booking dictation.
// Never guesses service IDs, ambiguous employees or missing dates/times.
// The existing manual booking form remains editable and is the only writer.
export type VoiceBookingDraft = { clientName: string; clientPhone: string; employeeId: number; date: string; time: string }
type NamedEmployee = { id: number; name: string }

function moscowDay(offset: number, now: Date) {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/Moscow', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(now)
  const part = (type: string) => Number(parts.find(p => p.type === type)?.value)
  return new Date(Date.UTC(part('year'), part('month') - 1, part('day') + offset)).toISOString().slice(0, 10)
}

function aliases(name: string) {
  const n = name.toLocaleLowerCase('ru').replaceAll('ё', 'е')
  const result = [n]
  if (n.endsWith('й')) result.push(n.slice(0, -1) + 'ю')
  else if (n.endsWith('ь')) result.push(n.slice(0, -1) + 'ю')
  else if (n.endsWith('а')) result.push(n.slice(0, -1) + 'е')
  else if (n.endsWith('я')) result.push(n.slice(0, -1) + 'е')
  else result.push(n + 'у')
  return result
}
export function parseVoiceBookingDraft(text: string, employees: NamedEmployee[], now = new Date()): VoiceBookingDraft | null {
  // Restrict to a single, positive, explicitly addressed create command.
  const match = text.trim().match(/^(?:пожалуйста[, ]+)?запиш(?:и|ите)\s+([а-яё-]{2,40})\s+к\s+([а-яё-]{2,40})\s+(?:на\s+)?(сегодня|завтра|послезавтра)\s+(?:на|в)\s+(\d{1,2})(?::(\d{2})|\s+(?:час(?:а|ов)?))?\s*[.,;]?\s*(?:номер(?:\s+телефона)?|телефон)\s*[:\-]?\s*([+\d][\d ()-]{8,24})[.!]?$/iu)
  if (!match) return null
  const [, spokenName, master, relative, hh, mm, phone] = match
  const digits = phone.replace(/\D/g, '')
  if (digits.length !== 11 || !/^[78]/.test(digits)) return null
  const hour = Number(hh), minute = Number(mm ?? '0')
  if (hour > 23 || minute > 59) return null
  const normalizedMaster = master.toLocaleLowerCase('ru').replaceAll('ё', 'е')
  const found = employees.filter(e => aliases(e.name.split(/\s+/)[0]).includes(normalizedMaster))
  if (found.length !== 1) return null
  const offsets: Record<string, number> = { сегодня: 0, завтра: 1, послезавтра: 2 }
  // Common accusative first-name endings; still editable before the user confirms.
  const clientName = spokenName.replace(/([а-яё]{2,}(?:ин|ан|ен|л|р|т|д|н|м))у$/iu, '$1а')
  return { clientName, clientPhone: '+7' + digits.slice(1), employeeId: found[0].id,
    date: moscowDay(offsets[relative.toLocaleLowerCase('ru')], now),
    time: String(hour).padStart(2, '0') + ':' + String(minute).padStart(2, '0') }
}
