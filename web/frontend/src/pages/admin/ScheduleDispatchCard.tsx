import { useEffect, useRef, useState } from 'react'
import { Check, ChevronRight, Loader2, Mic, Search } from 'lucide-react'
import { BookingSdkPicker } from './BookingSdkPicker'
import { BookingSdkConfirmation } from './BookingSdkConfirmation'
import { verifiedReceipt, type BookingCardPayload } from '../../../../booking_ui_sdk/src/card.js'
import { readPendingApproval, savePendingApproval, clearPendingApproval } from './bookingPendingApproval'
import { api, type ScheduleDispatchBlock, type ScheduleDispatchChip, type ScheduleDispatchMessage, type ScheduleDispatchSurface } from '../../api/client'

type Confirm = Extract<ScheduleDispatchBlock, { type: 'confirm' }>
type Operation = 'messages' | 'confirm' | 'state'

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

// Keep the full contact number in the private booking form, not in model history.
function maskPhone(text: string, privateNumbers: Map<string, Set<string>>) {
  return text.replace(/(?<!\d)(?:\+7|8)[ ()-]*\d(?:[ ()-]*\d){9}(?!\d)/g, phone => {
    const digits = phone.replace(/\D/g, '')
    const hint = digits.slice(-4)
    const numbers = privateNumbers.get(hint) ?? new Set<string>()
    numbers.add('+7' + digits.slice(1))
    privateNumbers.set(hint, numbers)
    return '…' + hint
  })
}

type Draft = Extract<ScheduleDispatchBlock, { type: 'admin_booking_draft' }>

function BookingDraft({ block, busy, privatePhone, apply, createContact, onVoice, onDirty }: {
  block: Draft; busy: boolean; privatePhone: string; apply: (params: Record<string, string>) => void;
  createContact: (name: string, phone: string, params: Record<string, string>) => void; onVoice: () => void; onDirty: (dirty: boolean) => void
}) {
  const [values, setValues] = useState(block.params)
  const [phone, setPhone] = useState(privatePhone)
  const [name, setName] = useState(block.params.client_name ?? '')
  const [clientQuery, setClientQuery] = useState(block.params.client_name ?? '')
  const [showNewContact, setShowNewContact] = useState(!!block.params.client_name && !block.contacts.length)
  const needsClient = !values.contact_key
  const update = (key: string, value: string) => setValues(prev => {
    const next = { ...prev, [key]: value }
    if (key === 'service_id') delete next.service_query
    if (key === 'resource_id') delete next.resource_query
    return next
  })
  const cleaned = () => Object.fromEntries(Object.entries(values).filter(([, value]) => value.trim()))
  const dirty = JSON.stringify(values) !== JSON.stringify(block.params)
  useEffect(() => { onDirty(dirty) }, [dirty, onDirty])
  function searchClient() {
    if (busy || clientQuery.trim().length < 2) return
    const next: Record<string, string> = { ...cleaned(), client_name: clientQuery.trim() }
    delete next.contact_key
    delete next.phone_hint
    apply(next)
  }
  return <section className="sched-dispatch-card" aria-label="Черновик записи">
    <div className="sched-dispatch-head"><h3>Новая запись</h3><span className="sched-draft-status">Черновик</span></div>
    <div className="sched-dispatch-fields">
      <div className="sched-dispatch-field">
        {block.contacts.length > 0 ? <BookingSdkPicker id="draft-contact" label="Клиент" value={values.contact_key ?? ''} disabled={busy}
          choices={block.contacts.map(contact => ({ value: contact.key, label: [contact.name, contact.phone_hint].filter(Boolean).join(' ') }))}
          onChange={value => { const contact = block.contacts.find(item => item.key === value); setValues(prev => { const next: Record<string, string> = { ...prev, contact_key: value }; delete next.phone_hint; delete next.client_name; if (contact) next.client_name = contact.name; return next }) }} /> : <><small>Клиент</small><strong>{block.params.client_name || 'Не указан'}</strong></>}
      </div>
      {block.params.phone_hint && <div className="sched-dispatch-field"><small>Телефон</small><strong>•••• {block.params.phone_hint}</strong></div>}
      <div className="sched-dispatch-field"><BookingSdkPicker id="draft-service" label="Услуга" value={values.service_id ?? ''} disabled={busy}
        choices={block.services.map(item => ({ value: item.id, label: item.name }))}
        onChange={value => update('service_id', value)} /></div>
      <div className="sched-dispatch-field"><BookingSdkPicker id="draft-resource" label="Мастер" value={values.resource_id ?? ''} disabled={busy}
        choices={block.resources.map(item => ({ value: item.id, label: item.name }))}
        onChange={value => update('resource_id', value)} /></div>
      <div className="sched-dispatch-field"><label htmlFor="draft-day">Дата (Москва)</label><input id="draft-day" className="ds-input" type="date" disabled={busy}
        value={values.day ?? ''} onChange={event => update('day', event.target.value)} /></div>
      <div className="sched-dispatch-field"><label htmlFor="draft-time">Время (Москва)</label><input id="draft-time" className="ds-input" type="time" disabled={busy}
        value={values.time ?? ''} onChange={event => update('time', event.target.value)} /></div>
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
      <strong>Кого записать?</strong>
      <form className="sched-client-search" onSubmit={event => { event.preventDefault(); searchClient() }}>
        <input aria-label="Поиск клиента по имени" className="ds-input" value={clientQuery} maxLength={160} placeholder="Имя клиента" disabled={busy} onChange={event => setClientQuery(event.target.value)} />
        <button type="submit" className="ds-btn ds-btn--ghost" disabled={busy || clientQuery.trim().length < 2} aria-label="Найти клиента"><Search size={17}/></button>
      </form>
      <div className="sched-client-actions">
        <button type="button" className="ds-btn ds-btn--ghost" disabled={busy || dirty} onClick={onVoice}><Mic size={16}/> Назвать голосом</button>
        {!showNewContact && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={() => { setName(clientQuery.trim()); setShowNewContact(true) }}>Новый клиент</button>}
      </div>
    </div>}
    {showNewContact && needsClient && <div className="sched-dispatch-followup">
      <label htmlFor="draft-name">Новый клиент — имя и телефон</label>
      <input id="draft-name" aria-label="Имя нового клиента" className="ds-input" value={name} disabled={busy} onChange={event => setName(event.target.value)} />
      <input aria-label="Телефон нового клиента" type="tel" className="ds-input" value={phone} disabled={busy} onChange={event => setPhone(event.target.value)} />
      <button type="button" className="ds-btn ds-btn--ghost" disabled={busy || !name.trim() || phone.replace(/\D/g, '').length < 10}
        onClick={() => createContact(name.trim(), phone.trim(), cleaned())}>Добавить клиента</button>
    </div>}
    <div className="sched-dispatch-confirm">
      {dirty && <button type="button" className="ds-btn ds-btn--primary" disabled={busy} onClick={() => apply(cleaned())}>Применить изменения</button>}
      {!needsClient && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy || dirty} onClick={onVoice}><Mic size={16}/> Уточнить голосом</button>}
      {dirty && !block.missing.length && <p>Перед проверкой времени примените изменения.</p>}
    </div>
  </section>
}

function isConfirmation(block: ScheduleDispatchBlock): block is Confirm {
  return block.type === 'confirm'
}

// Render the existing dispatcher block contract in BookingBot's React layout.
// No client-side slot matching, booking executor or model-generated HTML.
export function ScheduleDispatchCard({ businessId, date, employeeId, transcript, epoch, visible, onVoice, onRefresh, onLock }: {
  businessId: number
  date: string | null
  employeeId: number | null
  transcript: string
  epoch: number
  visible: boolean
  onVoice: () => void
  onRefresh: () => void
  onLock: (locked: boolean) => void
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
  const privateNumbers = useRef(new Map<string, Set<string>>())
  const [draftDirty, setDraftDirty] = useState(false)
  const voiceTurn = useRef<{ epoch: number; key: string } | null>(null)
  const surface: ScheduleDispatchSurface = { session_id: sessionId.current, selected_date: date, employee_id: employeeId }

  // Every mutation of a booking still goes through a separate explicit
  // confirmation request. An ambiguous confirm response is never retried.
  async function send(operation: Operation, values: Record<string, unknown>, recover = false) {
    if (request.current || ((uncertain || readPendingApproval(businessId)) && operation === 'messages')) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    onLock(true)
    if (operation === 'confirm') { blockedConfirm.current = String(values.confirmation_id); setUncertain(true) }
    try {
      const payload = operation === 'messages' && typeof values.text === 'string' ? { ...values, text: maskPhone(values.text, privateNumbers.current) } : values
      const result = await api.adminScheduleDispatch(businessId, operation, surface, payload, controller.signal)
      if (controller.signal.aborted) return
      if (!Array.isArray(result.messages)) throw new Error('Invalid dispatcher response')
      const replies = result.messages.filter(m => m.role === 'assistant' && Array.isArray(m.blocks))
      // For a state read, retain the last confirmation/receipt and its
      // authoritative reply. Do not revive older pending cards.
      const last = replies[replies.length - 1]
      const prev = replies[replies.length - 2]
      if (!replies.length) throw new Error('Empty dispatcher response')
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
  async function createContact(name: string, phone: string, params: Record<string, string>) {
    if (request.current || uncertain) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true); setError(''); onLock(true)
    let selected: string | undefined
    try {
      const result = await api.adminScheduleContact(businessId, name, phone, controller.signal)
      if (controller.signal.aborted) return
      if (result.business_id !== businessId || !/^m:[1-9]\d*$/.test(result.contact_key)) throw new Error('Invalid contact')
      selected = result.contact_key
    } catch {
      if (!controller.signal.aborted) setError('Контакт не подтверждён. Проверьте CRM перед повтором.')
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); onLock(false) }
    }
    if (selected && !controller.signal.aborted) {
      const next: Record<string, string> = { ...params, contact_key: selected, client_name: name }
      delete next.phone_hint
      void send('messages', { chip: { label: 'Клиент выбран', capability: 'prepare_admin_booking_draft', params: next }, mode: 'text', client_key: crypto.randomUUID() })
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
      key={currentCard.confirmation_id + ':' + currentCard.revision}
      operation={currentCard.booking_operation} preview={currentCard.booking_preview} businessId={businessId}
      disabled={busy || !visible || currentCard.paid} state={currentCard.state}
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
        const numbers = privateNumbers.current.get(block.params.phone_hint ?? '')
        return <BookingDraft key={(latest?.id ?? '') + ':' + index} block={block} busy={busy || uncertain}
          privatePhone={numbers?.size === 1 ? [...numbers][0] : ''} apply={applyDraft} createContact={(name, phone, params) => void createContact(name, phone, params)} onVoice={() => { if (!request.current && !uncertain) onVoice() }} onDirty={setDraftDirty} />
      }
      if (block.type === 'chips' && catalogueChoices(blocks[index - 1], block)) return null
      if (block.type === 'chips') return <div key={index} className="sched-dispatch-chips">
        {block.items.map((chip, i) => <button key={i} type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain || draftDirty}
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
