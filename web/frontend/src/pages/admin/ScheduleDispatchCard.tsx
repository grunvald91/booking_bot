import { useEffect, useRef, useState } from 'react'
import { Check, ChevronRight, Loader2, Mic, Search } from 'lucide-react'
import { BookingSdkPicker } from './BookingSdkPicker'
import { BookingSdkConfirmation } from './BookingSdkConfirmation'
import { preferredPhoneCountry, rememberPhoneCountry, phoneParts, fullPhone, phonePlaceholder, formatNationalPhone, nationalLength, normalizeBookingVoice, maskDictatedPhone, hasUnmaskedPhoneFragment, type PhoneParts, type PhoneCountry } from './bookingContactPhone'
import { parsePreview, verifiedReceipt, type BookingCardPayload } from '../../../../booking_ui_sdk/src/card.js'
import { readPendingApproval, savePendingApproval, clearPendingApproval } from './bookingPendingApproval'
import { api, ApiError, type ScheduleDispatchBlock, type ScheduleDispatchChip, type ScheduleDispatchMessage, type ScheduleDispatchSurface } from '../../api/client'

type Confirm = Extract<ScheduleDispatchBlock, { type: 'confirm' }>
type Operation = 'messages' | 'confirm' | 'state'
const crmKey = /^[um]:[1-9][0-9]{0,17}$/
const newCrmKey = /^m:[1-9][0-9]{0,17}$/
const duplicateContact = (error: unknown) => error instanceof ApiError && error.status === 409 && error.message.includes('В CRM есть возможное совпадение')

// The server emits catalogue rows and their exact, ordered choice actions.
// Never infer an ID from a name, and keep the original chips on any mismatch.
function catalogueChoices(block: ScheduleDispatchBlock | undefined, next: ScheduleDispatchBlock | undefined): ScheduleDispatchChip[] | null {
  if (block?.type !== 'table' || next?.type !== 'chips' ||
      block.columns.length !== 3 ||
      block.columns[0] !== 'Услуга' || block.columns[1] !== 'Длительность' ||
      block.columns[2] !== 'Цена по каталогу' ||
      !block.rows.length || block.rows.length !== next.items.length) return null
  const ids = new Set<string>()
  const labels = new Set<string>()
  const capability = next.items[0].capability
  const replacement = next.items[0].params?.booking_id
  const valid = block.rows.every((row, i) => {
    const chip = next.items[i]
    const prefix = chip.capability === 'find_booking_options' ? 'Выбрать: ' :
      chip.capability === 'change_booking_service' ? 'Заменить на: ' : null
    const id = chip.params?.service_id
    if (!prefix || chip.capability !== capability || row.length !== 3 || !row[0] ||
        typeof id !== 'string' || !/^[1-9]\d*$/.test(id) || ids.has(id) ||
        labels.has(chip.label) ||
        (capability === 'change_booking_service' &&
          (typeof replacement !== 'string' || !/^[1-9]\d*$/.test(replacement) ||
           chip.params.booking_id !== replacement)) ||
        chip.label !== Array.from(prefix + row[0]).slice(0, 80).join('')) return false
    ids.add(id)
    labels.add(chip.label)
    return true
  })
  return valid ? next.items : null
}

type Draft = Extract<ScheduleDispatchBlock, { type: 'admin_booking_draft' }>

type PrivateContact = { name: string; phone: PhoneParts; showNew: boolean; ambiguous: boolean }
type ScopedContact = { messageId: string; contact: PrivateContact }
const emptyPhone = () => phoneParts('', preferredPhoneCountry())
const draftIn = (message?: ScheduleDispatchMessage) => message?.blocks.find((block): block is Draft => block.type === 'admin_booking_draft')

function BookingDraft({ block, busy, privateContact, onPrivateChange, apply, createContact, book, onVoice, onDirty }: {
  block: Draft; busy: boolean; privateContact?: PrivateContact; onPrivateChange: (contact: PrivateContact) => void; apply: (params: Record<string, string>) => void;
  createContact: (name: string, phone: string, params: Record<string, string>) => void;
  book: (params: Record<string, string>, contact: { name: string; phone: string } | null, original: Draft) => void;
  onVoice: (params?: Record<string, string>) => void; onDirty: (dirty: boolean) => void
}) {
  const [values, setValues] = useState(block.params)
  const [phone, setPhone] = useState(() => privateContact?.phone ?? emptyPhone())
  const [ambiguous, setAmbiguous] = useState(privateContact?.ambiguous ?? false)
  const number = phone.invalid || ambiguous ? null : fullPhone(phone.country, phone.digits)
  const missingDigits = nationalLength(phone.country) - phone.digits.length
  const phoneError = ambiguous ? 'Номер не удалось однозначно определить. Уточните его полностью.' : phone.invalid ? 'Введите номер с кодом +7 или +375.' : phone.digits && !number
    ? (missingDigits > 0 ? `Не хватает цифр: ${missingDigits}. Уточните номер.` : 'В номере лишние цифры. Уточните номер.') : ''
  const [name, setName] = useState(privateContact?.name ?? block.params.client_name ?? '')
  const [clientQuery, setClientQuery] = useState(block.params.client_name ?? '')
  const [showNewContact, setShowNewContact] = useState(privateContact?.showNew ?? (!!block.params.client_name && !block.contacts.length))
  const [showSearch, setShowSearch] = useState(false)
  const needsClient = !values.contact_key
  const update = (key: string, value: string) => setValues(prev => {
    const next = { ...prev, [key]: value }
    if (key === 'service_id') delete next.service_query
    if (key === 'resource_id') delete next.resource_query
    return next
  })
  const cleaned = () => Object.fromEntries(Object.entries(values).filter(([, value]) => value.trim()))
  const dirty = JSON.stringify(values) !== JSON.stringify(block.params)
  const service = block.services.find(item => String(item.id) === values.service_id)
  const slotChecked = block.availability === 'available' && ['service_id', 'resource_id', 'day', 'time'].every(key => !!values[key] && values[key] === block.params[key])
  const validNew = showNewContact && !!name.trim() && number !== null
  const selectedCustomer = block.contacts.some(item => item.key === values.contact_key && crmKey.test(item.key))
  const canBook = slotChecked && !!service && (selectedCustomer || needsClient && validNew)
  useEffect(() => { onDirty(dirty) }, [dirty, onDirty])
  useEffect(() => { onPrivateChange({ name, phone, showNew: showNewContact, ambiguous }) }, [name, phone, showNewContact, ambiguous, onPrivateChange])
  function searchClient() {
    if (busy || clientQuery.trim().length < 2 || clientQuery.trim().length > 100) return
    const next: Record<string, string> = { ...cleaned(), client_name: clientQuery.trim() }
    delete next.contact_key
    delete next.phone_hint
    apply(next)
  }
  return <section className="sched-dispatch-card" aria-label="Черновик записи">
    <div className="sched-dispatch-head"><h3>Новая запись</h3><span className="sched-draft-status">Черновик</span></div>
    <div className="sched-dispatch-fields">
      {(block.contacts.length > 0 || !showNewContact || !needsClient) && <div className="sched-dispatch-field">
        {block.contacts.length > 0 ? <BookingSdkPicker id="draft-contact" label="Клиент" value={values.contact_key ?? ''} disabled={busy}
          choices={block.contacts.map(contact => ({ value: contact.key, label: [contact.name, contact.phone_hint].filter(Boolean).join(' ') }))}
          onChange={value => { const contact = block.contacts.find(item => item.key === value); setValues(prev => { const next: Record<string, string> = { ...prev, contact_key: value }; delete next.phone_hint; delete next.client_name; if (contact) next.client_name = contact.name; return next }) }} /> : <><small>Клиент</small><strong>{block.params.client_name || 'Не указан'}</strong></>}
      </div>}
      {service && (service.price_estimate != null || service.duration_minutes != null) && <div className="sched-draft-summary">{service.duration_minutes != null && <span>{service.duration_minutes} мин</span>}{service.price_estimate != null && <span>{service.price_estimate} ₽ по каталогу</span>}</div>}
      {block.params.phone_hint && !(needsClient && showNewContact) && <div className="sched-dispatch-field"><small>Телефон</small><strong>•••• {block.params.phone_hint}</strong></div>}
      <div className="sched-dispatch-field"><BookingSdkPicker id="draft-service" label="Услуга" value={values.service_id ?? ''} disabled={busy}
        choices={block.services.map(item => ({ value: item.id, label: item.name }))}
        onChange={value => update('service_id', value)} />
        {!values.service_id && <small role="status">Какую услугу выбрать?</small>}</div>
      <div className="sched-dispatch-field"><BookingSdkPicker id="draft-resource" label="Мастер" value={values.resource_id ?? ''} disabled={busy}
        choices={block.resources.map(item => ({ value: item.id, label: item.name }))}
        onChange={value => update('resource_id', value)} />
        {!values.resource_id && <small role="status">Уточните мастера или выберите его в карточке.</small>}</div>
      <div className="sched-dispatch-field"><label htmlFor="draft-day">Дата (Москва)</label><input id="draft-day" className="ds-input" type="date" disabled={busy}
        value={values.day ?? ''} onChange={event => update('day', event.target.value)} />
        {!values.day && <small role="status">На какой день?</small>}</div>
      <div className="sched-dispatch-field"><label htmlFor="draft-time">Время (Москва)</label><input id="draft-time" className="ds-input" type="time" disabled={busy}
        value={values.time ?? ''} onChange={event => update('time', event.target.value)} />
        {!values.time && <small role="status">Во сколько? Уточните время в 24-часовом формате.</small>}</div>
    </div>
    {!dirty && block.availability === 'available' && <p className="sched-dispatch-slot" role="status"><Check size={14}/> Время свободно по текущему расписанию</p>}
    {!dirty && block.availability === 'unavailable' && <p role="status">Выбранное время занято или недоступно.</p>}
    {!dirty && block.availability === 'unknown' && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy}
      onClick={() => apply(cleaned())}>Повторить проверку времени</button>}
    {!dirty && (block.availability === 'unavailable' || block.availability === 'choose_time') && <div>
      {(block.suggested_times?.length ?? 0) > 0 ? <><small>Свободные варианты</small>
        <div className="sched-dispatch-chips">{block.suggested_times?.map(time =>
          <button type="button" className="ds-btn ds-btn--ghost" key={time} disabled={busy}
            onClick={() => apply({ ...cleaned(), time })}>{time}</button>)}</div></>
        : <p>Нет свободных вариантов. Выберите другую дату или мастера.</p>}
    </div>}
    {needsClient && <div className="sched-client-request">
      {!showNewContact && <strong>Кого записать?</strong>}
      {(!showNewContact || showSearch) && <form className="sched-client-search" onSubmit={event => { event.preventDefault(); searchClient() }}>
        <input aria-label="Поиск клиента по имени" className="ds-input" value={clientQuery} maxLength={100} placeholder="Имя клиента" disabled={busy} onChange={event => setClientQuery(event.target.value)} />
        <button type="submit" className="ds-btn ds-btn--ghost" disabled={busy || clientQuery.trim().length < 2} aria-label="Найти клиента"><Search size={17}/></button>
      </form>}
      <div className="sched-client-actions">
        <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={() => onVoice(dirty ? cleaned() : undefined)}><Mic size={16}/> {showNewContact ? 'Уточнить голосом' : 'Назвать голосом'}</button>
        {!showNewContact && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={() => { setName(clientQuery.trim()); setShowNewContact(true) }}>Новый клиент</button>}
        {showNewContact && !showSearch && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={() => { setClientQuery(name); setShowSearch(true) }}>Найти в CRM</button>}
      </div>
    </div>}
    {showNewContact && needsClient && <div className="sched-dispatch-followup">
      <label htmlFor="draft-name">Клиент</label>
      <input id="draft-name" aria-label="Имя нового клиента" className="ds-input" placeholder="Имя клиента" value={name} maxLength={160} disabled={busy} onChange={event => setName(event.target.value)} />
      <label htmlFor="draft-phone">Телефон</label>
      <div className="sched-phone-input">
        <select aria-label="Код страны" className="ds-input" value={phone.country} disabled={busy} onChange={event => {
          const country = event.target.value as PhoneCountry
          rememberPhoneCountry(country)
          setAmbiguous(false)
          setPhone(prev => ({ country, digits: prev.digits, invalid: prev.invalid }))
        }}><option value="+7">+7</option><option value="+375">+375</option></select>
        <input id="draft-phone" aria-label="Телефон нового клиента" type="tel" inputMode="tel" autoComplete="off" className="ds-input"
          placeholder={phonePlaceholder(phone.country)} value={formatNationalPhone(phone.country, phone.digits)}
          maxLength={32} disabled={busy} onChange={event => { setAmbiguous(false); setPhone(phoneParts(event.target.value, phone.country)) }} aria-invalid={ambiguous || phone.invalid || phone.digits.length > 0 && !number || undefined} aria-describedby={phoneError ? 'draft-phone-error' : undefined} />
      </div>
      {phoneError && <small id="draft-phone-error" role="alert">{phoneError}</small>}
      {!slotChecked && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy || !validNew}
        onClick={() => { if (number) createContact(name.trim(), number, cleaned()) }}>Добавить клиента</button>}
    </div>}
    <div className="sched-dispatch-confirm">
      {slotChecked && service && (!needsClient || showNewContact) && <button type="button" className="ds-btn ds-btn--primary sched-book-submit" disabled={busy || !canBook}
        onClick={event => { if (event.nativeEvent.isTrusted && canBook) book(cleaned(), needsClient && number ? { name: name.trim(), phone: number } : null, block) }}>Записать</button>}
      {dirty && !slotChecked && <button type="button" className="ds-btn ds-btn--primary" disabled={busy} onClick={() => apply(cleaned())}>Применить изменения</button>}
      {!needsClient && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={() => onVoice(dirty ? cleaned() : undefined)}><Mic size={16}/> Уточнить голосом</button>}
      {dirty && !slotChecked && !block.missing.length && <p>Перед записью проверьте изменённые параметры.</p>}
    </div>
  </section>
}

function isConfirmation(block: ScheduleDispatchBlock): block is Confirm {
  return block.type === 'confirm'
}

// Render the existing dispatcher block contract in BookingBot's React layout.
// No client-side slot matching, booking executor or model-generated HTML.
export function ScheduleDispatchCard({ businessId, date, employeeId, transcript, epoch, visible, onVoice, onRefresh, onLock, onManual }: {
  businessId: number
  date: string | null
  employeeId: number | null
  transcript: string
  epoch: number
  visible: boolean
  onVoice: () => void
  onRefresh: () => void
  onLock: (locked: boolean) => void
  onManual: () => void
}) {
  const sessionId = useRef<string | null>(null)
  if (sessionId.current === null) sessionId.current = crypto.randomUUID()
  const [messages, setMessages] = useState<ScheduleDispatchMessage[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [followup, setFollowup] = useState('')
  const [showFollowup, setShowFollowup] = useState(false)
  const followupInput = useRef<HTMLInputElement>(null)
  const [sentTranscript, setSentTranscript] = useState('')
  const blockedConfirm = useRef<string | null>(null)
  const [uncertain, setUncertain] = useState(false)
  const [structuredUnknown, setStructuredUnknown] = useState(false)
  const request = useRef<AbortController | null>(null)
  const privateDraft = useRef<ScopedContact | null>(null)
  const [draftDirty, setDraftDirty] = useState(false)
  const [bookedId, setBookedId] = useState<number | null>(null)
  const [directRecovery, setDirectRecovery] = useState(false)
  const savedContact = useRef<{ name: string; phone: string; key: string } | null>(null)
  const voiceTurn = useRef<{ epoch: number; key: string } | null>(null)
  const surface: ScheduleDispatchSurface = { session_id: sessionId.current, selected_date: date, employee_id: employeeId }

  // Every mutation of a booking still goes through a separate explicit
  // confirmation request. An ambiguous confirm response is never retried.
  async function send(operation: Operation, values: Record<string, unknown>, recover = false) {
    if (request.current || ((uncertain || readPendingApproval(businessId)) && operation === 'messages')) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setBookedId(null)
    setError('')
    onLock(true)
    if (operation === 'confirm') { blockedConfirm.current = String(values.confirmation_id); setUncertain(true) }
    try {
      const previousMessage = messages[messages.length - 1]
      const previousDraft = draftIn(previousMessage)
      const previousPrivate = privateDraft.current?.messageId === previousMessage?.id ? privateDraft.current?.contact : undefined
      const numbers = new Map<string, Set<string>>()
      const source = operation === 'messages' && typeof values.text === 'string' ? values.text : null
      const text = source !== null && values.mode === 'voice' ? normalizeBookingVoice(source) : source
      const newBooking = text !== null && /^\s*(?:нов(?:ая|ую) запись|(?:ещ[её]|также)\s+(?:запиши|записать)|запиши\s+(?:другого|другую))/i.test(text)
      const masked = text === null ? null : maskDictatedPhone(text, numbers, previousPrivate?.phone.country ?? preferredPhoneCountry(), !!previousDraft && !previousDraft.params.contact_key && !newBooking)
      if (masked !== null && hasUnmaskedPhoneFragment(masked)) {
        setError('Команда осталась на устройстве. Проверьте цифры и укажите «Телефон» перед номером.')
        return
      }
      let payload = masked === null ? values : { ...values, text: masked }
      // A standalone phone correction has exact semantics. Use the existing
      // read-only draft preparation, rather than asking a model to infer which field changed.
      const phoneOnly = masked?.match(/^\s*(?:(?:номер(?:\s+телефона)?|телефон|(?:phone|mobile)(?:\s+number)?)\s*[:=]?\s*)?…(\d{4})[.!?]?\s*$/i)
      if (previousDraft && !newBooking && phoneOnly && numbers.size === 1 && numbers.get(phoneOnly[1])?.size === 1) {
        const params: Record<string, string> = { ...previousDraft.params, phone_hint: phoneOnly[1] }
        if (previousPrivate?.name.trim()) params.client_name = previousPrivate.name.trim()
        delete params.contact_key
        const { text: _text, ...rest } = values
        payload = { ...rest, chip: { label: 'Уточнить телефон', capability: 'prepare_admin_booking_draft', params } }
      }
      const result = await api.adminScheduleDispatch(businessId, operation, surface, payload, controller.signal)
      if (controller.signal.aborted) return
      if (!Array.isArray(result.messages)) throw new Error('Invalid dispatcher response')
      const replies = result.messages.filter(m => m.role === 'assistant' && Array.isArray(m.blocks))
      // For a state read, retain the last confirmation/receipt and its
      // authoritative reply. Do not revive older pending cards.
      const last = replies[replies.length - 1]
      const prev = replies[replies.length - 2]
      if (!replies.length) throw new Error('Empty dispatcher response')
      const nextDraft = draftIn(last)
      if (nextDraft && !nextDraft.params.contact_key) {
        const sameName = !newBooking && !!previousDraft && (previousDraft.params.client_name ?? '').trim().toLowerCase() === (nextDraft.params.client_name ?? '').trim().toLowerCase()
        const sameHint = !!previousDraft && (previousDraft.params.phone_hint ?? '') === (nextDraft.params.phone_hint ?? '')
        const carried = sameName && sameHint && !previousDraft?.params.contact_key ? previousPrivate : undefined
        const candidates = numbers.get(nextDraft.params.phone_hint ?? '')
        const candidateCount = [...numbers.values()].reduce((count, items) => count + items.size, 0)
        const recognized = candidateCount === 1 && candidates?.size === 1 && !!nextDraft.params.phone_hint ? [...candidates][0] : undefined
        const ambiguous = candidateCount > 0 ? !recognized : carried?.ambiguous ?? false
        const phone = recognized ? phoneParts(recognized, previousPrivate?.phone.country ?? preferredPhoneCountry()) : candidateCount ? emptyPhone() : carried?.phone ?? emptyPhone()
        privateDraft.current = { messageId: last.id, contact: {
          name: sameName ? previousPrivate?.name ?? nextDraft.params.client_name ?? '' : nextDraft.params.client_name ?? '',
          phone, ambiguous,
          showNew: !!recognized || ambiguous || !!carried?.showNew || (!!nextDraft.params.client_name && !nextDraft.contacts.length),
        } }
      } else privateDraft.current = null
      setMessages(operation === 'state' ? [prev, last].filter((m): m is ScheduleDispatchMessage => !!m) : replies)
      if (operation === 'confirm' || recover) {
        // A state read is not proof of an executed booking. Keep approval disabled
        // after an ambiguous commit; use the authoritative receipt or manual review.
        setUncertain(false)
        onLock(false)
        onRefresh()
      }
      setDraftDirty(false)
      setFollowup('')
      setShowFollowup(false)
      return last
    } catch {
      if (controller.signal.aborted) return
      setError(operation === 'confirm' || recover
        ? 'Результат не подтверждён. Не повторяйте запись, сначала проверьте состояние и расписание.'
        : 'Не получилось подготовить запись. Повторите команду или заполните карточку.')
      if (operation === 'confirm' || recover) {
        setUncertain(true)
        onLock(false)
        onRefresh()
      }
    } finally {
      if (request.current === controller) {
        request.current = null
        setBusy(false)
        onLock(false)
      }
    }
  }

  useEffect(() => {
    return () => { request.current?.abort(); request.current = null }
  }, [])

  useEffect(() => {
    if (!transcript.trim() || epoch < 1 || uncertain) return
    if (voiceTurn.current?.epoch !== epoch) voiceTurn.current = { epoch, key: crypto.randomUUID() }
    // Same epoch and key on development StrictMode re-entry.
    setSentTranscript(transcript.trim())
    void send('messages', { text: transcript.trim(), mode: 'voice', client_key: voiceTurn.current.key })
    // Only a newly completed recording triggers an automatic interpretation;
    // editing the transcript does not submit it until the user presses a button.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [epoch])

  const sendText = (text: string) => {
    if (!text.trim() || uncertain || busy) return
    void send('messages', { text: text.trim(), mode: 'text', client_key: crypto.randomUUID() })
  }
  const sendChip = (chip: ScheduleDispatchChip) => {
    if (busy || uncertain) return
    void send('messages', { chip, mode: 'text', client_key: crypto.randomUUID() })
  }
  const latest = messages[messages.length - 1]
  function applyDraft(params: Record<string, string>) {
    sendChip({ label: 'Уточнить карточку записи', capability: 'prepare_admin_booking_draft', params })
  }
  async function clarifyDraft(params?: Record<string, string>) {
    if (request.current || uncertain) return
    if (params) {
      const reply = await send('messages', { chip: { label: 'Уточнить карточку записи', capability: 'prepare_admin_booking_draft', params }, mode: 'text', client_key: crypto.randomUUID() })
      const verified = draftIn(reply)
      if (!verified || !['service_id', 'resource_id', 'day', 'time', 'contact_key'].every(key => (verified.params[key] ?? '') === (params[key] ?? ''))) {
        setError('Проверьте изменённые параметры перед голосовым уточнением.')
        return
      }
    }
    onVoice()
  }
  async function createContact(name: string, phone: string, params: Record<string, string>) {
    if (request.current || uncertain) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true); setError(''); onLock(true)
    let selected: string | undefined
    try {
      const result = await api.adminScheduleContact(businessId, name, phone, controller.signal)
      if (controller.signal.aborted) return
      if (result.business_id !== businessId || !newCrmKey.test(result.contact_key)) throw new Error('Invalid contact')
      selected = result.contact_key
    } catch (error) {
      if (!controller.signal.aborted) setError(duplicateContact(error)
        ? 'Такой телефон уже есть в CRM. Найдите и выберите существующего клиента.'
        : 'Контакт не подтверждён. Проверьте CRM перед повтором.')
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); onLock(false) }
    }
    if (selected && !controller.signal.aborted) {
      const next: Record<string, string> = { ...params, contact_key: selected, client_name: name }
      delete next.phone_hint
      void send('messages', { chip: { label: 'Клиент выбран', capability: 'prepare_admin_booking_draft', params: next }, mode: 'text', client_key: crypto.randomUUID() })
    }
  }
  // An explicit click on Записать authorizes only the exact displayed draft.
  // Read-only preparation, signed preview and durable receipt recovery remain mandatory.
  async function bookDraft(params: Record<string, string>, contact: { name: string; phone: string } | null, original: Draft) {
    if (request.current || uncertain || readPendingApproval(businessId) || !visible) return
    const service = original.services.find(item => String(item.id) === params.service_id)
    const resource = original.resources.find(item => String(item.id) === params.resource_id)
    const originalContact = original.contacts.find(item => item.key === params.contact_key)
    if (!service || !resource || original.availability !== 'available' ||
        !['service_id','resource_id','day','time'].every(key => params[key] && params[key] === original.params[key]) ||
        (!contact && (!originalContact || !crmKey.test(params.contact_key ?? '')))) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true); setError(''); onLock(true)
    let confirmationId: string | null = null
    let candidateId: string | null = null
    let createdContact = false
    const assertLive = () => { if (controller.signal.aborted) throw new Error('Cancelled') }
    const next = { ...params }
    const receive = async (chip: ScheduleDispatchChip) => {
      const result = await api.adminScheduleDispatch(businessId, 'messages', surface,
        { chip, mode: 'text', client_key: crypto.randomUUID() }, controller.signal)
      assertLive()
      const replies = result.messages.filter(m => m.role === 'assistant' && Array.isArray(m.blocks))
      if (!replies.length) throw new Error('Empty booking response')
      return replies
    }
    try {
      if (contact) {
        let key = savedContact.current?.name === contact.name && savedContact.current.phone === contact.phone ? savedContact.current.key : null
        if (!key) {
          const result = await api.adminScheduleContact(businessId, contact.name, contact.phone, controller.signal)
          assertLive()
          if (result.business_id !== businessId || !newCrmKey.test(result.contact_key) || result.phone_hint !== '•••• ' + contact.phone.slice(-4)) throw new Error('Invalid contact')
          key = result.contact_key
          savedContact.current = { ...contact, key }
        }
        createdContact = true
        next.contact_key = key
        next.client_name = contact.name
        delete next.phone_hint
      }
      if (!crmKey.test(next.contact_key ?? '')) throw new Error('No verified contact')
      const exact = Object.fromEntries(['contact_key','service_id','resource_id','day','time'].map(key => [key, next[key]]))
      if (Object.values(exact).some(value => !value)) throw new Error('Incomplete booking')
      const draftReplies = await receive({ label: 'Уточнить карточку записи', capability: 'prepare_admin_booking_draft', params: next })
      const last = draftReplies[draftReplies.length - 1]
      const draft = last.blocks.find((block): block is Draft => block.type === 'admin_booking_draft')
      const same = (values: Record<string, string>) => Object.entries(exact).every(([key, value]) => values[key] === value)
      const chip = last.blocks.flatMap(block => block.type === 'chips' ? block.items : []).find(item =>
        item.capability === 'create_booking' && same(item.params) && Object.keys(item.params).length === 5)
      if (!draft || draft.missing.length || draft.availability !== 'available' || !same(draft.params) || !chip) {
        if (draft) { setMessages(draftReplies); setDraftDirty(false) }
        setError(createdContact ? 'Клиент сохранён. Проверьте доступность и параметры записи.' : 'Параметры изменились. Проверьте карточку.')
        return
      }
      setMessages(draftReplies); setDraftDirty(false)
      const previewReplies = await receive(chip)
      const previewBlock = previewReplies[previewReplies.length - 1].blocks.find(isConfirmation)
      if (!previewBlock) {
        setMessages(previewReplies[previewReplies.length - 1].blocks.some(block => block.type === 'admin_booking_draft') ? previewReplies : draftReplies)
        setError(createdContact ? 'Клиент сохранён. Не удалось подготовить запись. Проверьте время.' : 'Не удалось подготовить запись. Проверьте время.')
        return
      }
      if (previewBlock.booking_operation !== 'prepare_booking' || previewBlock.state !== 'pending' || previewBlock.paid || !previewBlock.booking_preview ||
          !/^[0-9a-f]{32}$/.test(previewBlock.confirmation_id) || !Number.isSafeInteger(previewBlock.revision) || previewBlock.revision < 0) throw new Error('Invalid confirmation')
      const preview = parsePreview('prepare_booking', previewBlock.booking_preview, businessId)
      const selectedContact = draft.contacts.find(item => item.key === exact.contact_key)
      // A different target is not an approval candidate, even if signed.
      if (preview.contact_key !== exact.contact_key || String(preview.service_id) !== exact.service_id ||
          String(preview.resource_id) !== exact.resource_id || preview.day !== exact.day || preview.time !== exact.time ||
          !selectedContact || typeof preview.expires_at !== 'number' || preview.expires_at * 1000 <= Date.now()) {
        setError('Параметры записи не совпали с выбранными. Проверьте черновик.')
        return
      }
      setMessages(previewReplies)
      // If the server changed a displayed field, or price/duration were not
      // displayed, show the normal signed SDK confirmation instead of writing.
      if (preview.client_name !== (contact?.name ?? originalContact?.name) || preview.client_name !== selectedContact.name ||
          preview.phone_hint !== selectedContact.phone_hint ||
          (contact ? preview.phone_hint !== '•••• ' + contact.phone.slice(-4) : preview.phone_hint !== originalContact?.phone_hint) ||
          preview.service_name !== service.name || preview.resource_name !== resource.name ||
          preview.price !== service.price_estimate || preview.duration_minutes !== service.duration_minutes) {
        setError('Проверьте итоговые параметры перед записью.'); return
      }
      candidateId = previewBlock.confirmation_id
      savePendingApproval(businessId, { surface, confirmationId: candidateId, operation: 'prepare_booking' })
      confirmationId = previewBlock.confirmation_id
      setDirectRecovery(true)
      blockedConfirm.current = confirmationId
      setUncertain(true); setStructuredUnknown(true)
      const result = await api.adminScheduleDispatch(businessId, 'confirm', surface,
        { confirmation_id: confirmationId, revision: previewBlock.revision, accept: true, booking_display: preview }, controller.signal)
      assertLive()
      if (!verifiedReceipt('prepare_booking', preview, result.booking_receipt)) throw new Error('Missing receipt')
      clearPendingApproval(businessId, confirmationId)
      setBookedId((result.booking_receipt as { booking_id: number }).booking_id)
      setMessages([]); savedContact.current = null
      setDirectRecovery(false); setUncertain(false); setStructuredUnknown(false); onRefresh()
    } catch (error) {
      if (!controller.signal.aborted) {
        const saved = readPendingApproval(businessId)
        if (confirmationId || saved?.confirmationId === candidateId && candidateId !== null) {
          setDirectRecovery(true); setUncertain(true); setStructuredUnknown(true)
          setError('Результат не подтверждён. Сначала проверьте квитанцию, не повторяйте запись.')
        } else if (saved) {
          setUncertain(true); setStructuredUnknown(true)
          setError('Есть другая незавершённая запись. Закройте карточку и проверьте её результат.')
        } else if (!createdContact && duplicateContact(error)) {
          setError('Такой телефон уже есть в CRM. Найдите и выберите существующего клиента.')
        } else setError(createdContact ? 'Клиент сохранён. Запись не подтверждена, проверьте карточку.' : 'Не удалось сохранить клиента или подготовить запись. Проверьте данные.')
      }
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); onLock(false) }
    }
  }
  // The shared dispatcher returns an edited card followed by its acknowledgement.
  // Show that exact revision, not an arbitrary older pending card.
  const revised = latest?.intent === 'edit_card' && messages.length >= 2
    ? messages[messages.length - 2].blocks.find(isConfirmation) : undefined
  const currentCard = latest?.blocks.find(isConfirmation) ?? revised ?? (latest?.blocks.some(b => b.type === 'admin_booking_draft') ? undefined : [...messages].reverse().flatMap(m => m.blocks.filter(isConfirmation)).find(b => b.state !== 'pending'))
  // A state fetch after an unacknowledged commit must not permit clicking a
  // previously pending card. The server state is the source of truth.
  const blocks = latest?.blocks ?? []
  const hasDraft = blocks.some(block => block.type === 'admin_booking_draft')
  const pending = currentCard?.state === 'pending' && !uncertain && currentCard.confirmation_id !== blockedConfirm.current
  const editableFields = /^(Услуга|Мастер|Дата и время \(Москва\)|Дата и время|Новая услуга|Новое время)$/
  const edit = (field: string) => {
    setFollowup(field.includes('Дата') || field.includes('время') ? 'Измени дату и время на ' :
      field.includes('слугу') ? 'Измени услугу на ' : 'Измени мастера на ')
    setShowFollowup(true)
    requestAnimationFrame(() => followupInput.current?.focus())
  }
  async function structuredAction(payload: BookingCardPayload, action: 'confirm' | 'result') {
    if (!currentCard || request.current || !visible || currentCard.paid ||
      currentCard.booking_operation !== payload.operation || !currentCard.booking_preview ||
      currentCard.booking_preview.operation_ref !== payload.preview.operation_ref) return null
    const id = currentCard.confirmation_id
    const existing = readPendingApproval(businessId)
    if (action === 'confirm' && (!pending || existing)) return null
    if (action === 'result' && existing?.confirmationId !== id) return null
    const controller = new AbortController()
    request.current = controller
    setBusy(true); setError(''); onLock(true)
    try {
      if (action === 'confirm') {
        const old = payload.preview.old as { booking_id?: number } | undefined
        try {
          savePendingApproval(businessId, { surface, confirmationId: id, operation: payload.operation,
            ...(old ? { bookingId: old.booking_id } : {}) })
        } catch {
          // No confirmation HTTP request has been issued. Keep the card
          // usable only when there is no persisted operation to recover.
          if (!readPendingApproval(businessId)) {
            setError('Не удалось сохранить данные для восстановления. Запрос не отправлен.')
            return { not_sent: true }
          }
          throw new Error('Pending recovery storage requires review')
        }
        blockedConfirm.current = id
      }
      setUncertain(true); setStructuredUnknown(true)
      const result = action === 'confirm'
        ? await api.adminScheduleDispatch(businessId, 'confirm', surface,
            { confirmation_id: id, revision: currentCard.revision, accept: true, booking_display: payload.preview }, controller.signal)
        : await api.adminScheduleReceipt(businessId, existing!.surface, id, controller.signal)
      if (controller.signal.aborted) return null
      const receipt = result.booking_receipt
      if (!verifiedReceipt(payload.operation, payload.preview, receipt)) return null
      clearPendingApproval(businessId, id)
      if (directRecovery) {
        setBookedId((receipt as { booking_id: number }).booking_id)
        setMessages([]); savedContact.current = null; setDirectRecovery(false)
      }
      setUncertain(false); setStructuredUnknown(false); onRefresh()
      return receipt
    } catch {
      if (!controller.signal.aborted) {
        setError(readPendingApproval(businessId) ? 'Результат не подтверждён. Проверьте квитанцию.' : 'Не удалось сохранить данные для восстановления. Запрос не отправлен.')
        setUncertain(true); setStructuredUnknown(true)
      }
      return null
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); onLock(false) }
    }
  }
  const confirm = (accept: boolean) => {
    if (!currentCard || !pending || busy || (accept && currentCard.booking_preview)) return
    void send('confirm', { confirmation_id: currentCard.confirmation_id, revision: currentCard.revision, accept })
  }

  if (bookedId !== null) return <div className="sched-dispatch" hidden={!visible}><p className="sched-dispatch-slot" role="status"><Check size={18}/> Запись №{bookedId} создана</p></div>
  return <div className="sched-dispatch" hidden={!visible}>
    {busy && <p className="sched-dispatch-progress" role="status"><Loader2 size={17} className="animate-spin" /> Проверяю данные…</p>}
    {error && <p role="alert">{error}</p>}
    {uncertain && !structuredUnknown && <button className="ds-btn ds-btn--ghost" disabled={busy}
      onClick={() => void send('state', {}, true)}>Проверить состояние записи</button>}
    {blocks.filter(b => b.type === 'text').map((block, index) =>
      <p key={index} role={latest?.intent === 'failed' ? 'alert' : undefined}>{block.type === 'text' ? (block.text.includes('Не удалось получить рабочий ответ ИИ-диспетчера') ? 'Диспетчер не смог обработать команду. Запись не создана.' : block.text) : ''}</p>)}
    {latest?.intent === 'failed' && !busy && !uncertain && <div className="sched-client-actions">
      <button type="button" className="ds-btn ds-btn--ghost" onClick={() => sendText(transcript)}>Повторить команду</button>
      <button type="button" className="ds-btn ds-btn--ghost" onClick={onVoice}><Mic size={16}/> Уточнить голосом</button>
    </div>}
    {currentCard?.booking_preview && currentCard.booking_operation ? <BookingSdkConfirmation
      key={currentCard.confirmation_id + ':' + currentCard.revision + (directRecovery ? ':recovery' : '')}
      operation={currentCard.booking_operation} preview={currentCard.booking_preview} businessId={businessId}
      disabled={busy || !visible || currentCard.paid} state={directRecovery ? 'confirmed' : currentCard.state}
      onConfirm={payload => structuredAction(payload, 'confirm')} onReceipt={payload => structuredAction(payload, 'result')}
      onEdit={pending ? () => { if (!request.current && !uncertain) onVoice() } : undefined} /> : currentCard && !currentCard.booking_preview && !currentCard.booking_operation && <div className="sched-dispatch-card" aria-label="Карточка записи">
      <div className="sched-dispatch-head">
        <h3>{currentCard.confirm_label === 'Записать клиента' ? 'Новая запись' : currentCard.title}</h3>
        {currentCard.confirm_label === 'Записать клиента' && pending && <span className="sched-dispatch-slot"><Check size={13} /> Слот проверен</span>}
      </div>
      <div className="sched-dispatch-fields">
        {currentCard.details.map((line, index) => {
          const colon = line.indexOf(': ')
          const label = colon > 0 ? line.slice(0, colon) : ''
          const value = colon > 0 ? line.slice(colon + 2) : line
          if (!label) return <p className="sched-dispatch-note" key={index}>{line}</p>
          return <div className="sched-dispatch-field" key={index}>
            <div><small>{label}</small><strong>{value}</strong></div>
            {pending && !busy && editableFields.test(label) &&
              <button type="button" className="ds-icon-btn" aria-label={'Изменить: ' + label} onClick={() => edit(label)}><ChevronRight size={18} /></button>}
          </div>
        })}
      </div>
      {pending ? <div className="sched-dispatch-confirm">
        <button type="button" className="ds-btn ds-btn--primary" disabled={busy || currentCard.paid}
          onClick={() => confirm(true)}>{currentCard.confirm_label === 'Записать клиента' ? 'Записать' : currentCard.confirm_label}</button>
        <div>
          <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={onVoice}><Mic size={16} /> Исправить голосом</button>
          <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={() => confirm(false)}>Отмена</button>
        </div>
      </div> : <p>{currentCard.state === 'declined' ? 'Действие отменено.' : currentCard.state === 'confirmed' ?
        'Подтверждение принято. Результат указан в ответе диспетчера или квитанции.' : 'Состояние карточки требует проверки.'}</p>}
    </div>}
    {blocks.map((block, index) => {
      if (block.type === 'admin_booking_draft') {
        const local = privateDraft.current?.messageId === latest?.id ? privateDraft.current?.contact : undefined
        return <BookingDraft key={(latest?.id ?? '') + ':' + index} block={block} busy={busy || uncertain}
          privateContact={local} onPrivateChange={contact => { if (latest) privateDraft.current = { messageId: latest.id, contact } }}
          apply={applyDraft} createContact={(name, phone, params) => void createContact(name, phone, params)} book={(params, contact, original) => void bookDraft(params, contact, original)} onVoice={params => void clarifyDraft(params)} onDirty={setDraftDirty} />
      }
      if (block.type === 'chips' && catalogueChoices(blocks[index - 1], block)) return null
      if (block.type === 'chips') return <div key={index} className="sched-dispatch-chips">
        {block.items.filter(chip => !(hasDraft && chip.capability === 'create_booking')).map((chip, i) => <button key={i} type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain || draftDirty}
          onClick={() => sendChip(chip)}>{chip.label}</button>)}
      </div>
      if (block.type === 'clarification') return <div key={index} className="sched-dispatch-chips">
        {block.options.map(option => <button key={option} type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain}
          onClick={() => sendText(option)}>{option}</button>)}
      </div>
      if (block.type === 'table') {
        const choices = catalogueChoices(block, blocks[index + 1])
        if (choices) return <div key={index} className="sched-catalogue" role="group" aria-label="Выбор услуги">
          {block.rows.map((row, i) => <button key={choices[i].params.service_id} type="button" className="sched-catalogue-row"
            disabled={busy || uncertain || draftDirty} onClick={() => sendChip(choices[i])}>
            <span className="sched-catalogue-name">{row[0]}<small>{row[1]}</small></span>
            <span className="sched-catalogue-price">{row[2]}</span><ChevronRight size={16} aria-hidden="true"/>
          </button>)}
        </div>
        return <div key={index} className="sched-dispatch-table" tabIndex={0} role="region" aria-label="Варианты записи"><table>
        <thead><tr>{block.columns.map((column, i) => <th key={i}>{column}</th>)}</tr></thead>
        <tbody>{block.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody>
      </table></div>
      }
      if (block.type === 'new_booking_contact') return <p key={index}>Новый клиент. Заполните карточку записи.</p>
      return null
    })}
    {currentCard?.state === 'confirmed' && messages.length > 1 && messages[messages.length - 2].blocks
      .filter(b => b.type === 'chips').map((block, index) => block.type === 'chips' && <div className="sched-dispatch-chips" key={index}>
        {block.items.map((chip, i) => <button key={i} type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain} onClick={() => sendChip(chip)}>{chip.label}</button>)}
      </div>)}
    {!hasDraft && !currentCard && !busy && !uncertain && <button type="button" className="ds-btn ds-btn--ghost" onClick={onManual}>Записать вручную</button>}
    {pending && !showFollowup && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={() => { setShowFollowup(true); requestAnimationFrame(() => followupInput.current?.focus()) }}>Уточнить текстом</button>}
    {(!hasDraft && (!pending || showFollowup)) && <form className="sched-dispatch-followup" onSubmit={event => { event.preventDefault(); sendText(followup) }}>
      <label htmlFor="schedule-dispatch-followup">Уточнить или изменить</label>
      <input ref={followupInput} id="schedule-dispatch-followup" className="ds-input" value={followup} maxLength={8000}
        disabled={busy || uncertain} onChange={event => setFollowup(event.target.value)} />
      <button type="submit" className="ds-btn ds-btn--ghost" disabled={busy || uncertain || !followup.trim()}>Отправить</button>
    </form>}
    {transcript.trim() !== sentTranscript && transcript.trim() && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain}
      onClick={() => { setSentTranscript(transcript.trim()); sendText(transcript) }}>Отправить исправленный текст</button>}
  </div>
}
