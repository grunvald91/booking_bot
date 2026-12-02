import { useEffect, useRef, useState } from 'react'
import { Check, ChevronRight, Loader2, Mic } from 'lucide-react'
import { api, type ScheduleDispatchBlock, type ScheduleDispatchChip, type ScheduleDispatchMessage, type ScheduleDispatchSurface } from '../../api/client'

type Confirm = Extract<ScheduleDispatchBlock, { type: 'confirm' }>
type Operation = 'messages' | 'confirm' | 'state'

// Keep the full contact number in the private booking form, not in model history.
function maskPhone(text: string) {
  return text.replace(/(?<!\d)(?:\+7|8)[ ()-]*\d(?:[ ()-]*\d){9}(?!\d)/g, phone => '…' + phone.replace(/\D/g, '').slice(-4))
}

function isConfirmation(block: ScheduleDispatchBlock): block is Confirm {
  return block.type === 'confirm'
}

// Render the existing dispatcher block contract in BookingBot's React layout.
// No client-side slot matching, booking executor or model-generated HTML.
export function ScheduleDispatchCard({ businessId, date, employeeId, transcript, epoch, visible, onVoice, onRefresh, onLock, onDraft }: {
  businessId: number
  date: string | null
  employeeId: number | null
  transcript: string
  epoch: number
  visible: boolean
  onVoice: () => void
  onRefresh: () => void
  onLock: (locked: boolean) => void
  onDraft: (transcript: string) => boolean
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
  const request = useRef<AbortController | null>(null)
  const voiceTurn = useRef<{ epoch: number; key: string } | null>(null)
  const surface: ScheduleDispatchSurface = { session_id: sessionId.current, selected_date: date, employee_id: employeeId }

  // Every mutation of a booking still goes through a separate explicit
  // confirmation request. An ambiguous confirm response is never retried.
  async function send(operation: Operation, values: Record<string, unknown>, recover = false) {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    if (operation === 'confirm') { blockedConfirm.current = String(values.confirmation_id); onLock(true); setUncertain(true) }
    try {
      const payload = operation === 'messages' && typeof values.text === 'string' ? { ...values, text: maskPhone(values.text) } : values
      const result = await api.adminScheduleDispatch(businessId, operation, surface, payload, controller.signal)
      if (controller.signal.aborted) return
      if (!Array.isArray(result.messages)) throw new Error('Invalid dispatcher response')
      const replies = result.messages.filter(m => m.role === 'assistant' && Array.isArray(m.blocks))
      // For a state read, retain the last confirmation/receipt and its
      // authoritative reply. Do not revive older pending cards.
      const last = replies[replies.length - 1]
      const prev = replies[replies.length - 2]
      // No write has been requested yet. When interpretation fails or needs a
      // private new-contact form, preserve an explicit initial voice command.
      const failed = last?.intent === 'failed' || last?.blocks.some(b => b.type === 'text' && b.text.includes('Не удалось получить рабочий ответ ИИ-диспетчера'))
      const newContact = last?.blocks.some(b => b.type === 'new_booking_contact')
      if (operation === 'messages' && values.mode === 'voice' && !messages.length && (failed || newContact || !replies.length) && onDraft(String(values.text ?? ''))) return
      setMessages(operation === 'state' ? [prev, last].filter((m): m is ScheduleDispatchMessage => !!m) : replies)
      if (operation === 'confirm' || recover) {
        // A state read is not proof of an executed booking. Keep approval disabled
        // after an ambiguous commit; use the authoritative receipt or manual review.
        setUncertain(false)
        onLock(false)
        onRefresh()
      }
      setFollowup('')
      setShowFollowup(false)
      if (!replies.length) setError('Диспетчер не вернул ответ. Уточните команду.')
    } catch {
      if (controller.signal.aborted) return
      if (operation === 'messages' && values.mode === 'voice' && !messages.length && onDraft(String(values.text ?? ''))) return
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
      }
    }
  }

  useEffect(() => {
    return () => { request.current?.abort(); request.current = null }
  }, [])

  useEffect(() => {
    if (!transcript.trim() || epoch < 1) return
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
  const currentCard = [...messages].reverse().flatMap(m => m.blocks.filter(isConfirmation))[0]
  // A state fetch after an unacknowledged commit must not permit clicking a
  // previously pending card. The server state is the source of truth.
  const blocks = latest?.blocks ?? []
  const pending = currentCard?.state === 'pending' && !uncertain && currentCard.confirmation_id !== blockedConfirm.current
  const editableFields = /^(Услуга|Мастер|Дата и время \(Москва\)|Дата и время|Новая услуга|Новое время)$/
  const edit = (field: string) => {
    setFollowup(field.includes('Дата') || field.includes('время') ? 'Измени дату и время на ' :
      field.includes('слугу') ? 'Измени услугу на ' : 'Измени мастера на ')
    setShowFollowup(true)
    requestAnimationFrame(() => followupInput.current?.focus())
  }
  const confirm = (accept: boolean) => {
    if (!currentCard || !pending || busy) return
    void send('confirm', { confirmation_id: currentCard.confirmation_id, revision: currentCard.revision, accept })
  }

  return <div className="sched-dispatch" hidden={!visible}>
    {busy && <p className="sched-dispatch-progress" role="status"><Loader2 size={17} className="animate-spin" /> Проверяю данные…</p>}
    {error && <p role="alert">{error}</p>}
    {uncertain && <button className="ds-btn ds-btn--ghost" disabled={busy}
      onClick={() => void send('state', {}, true)}>Проверить состояние записи</button>}
    {latest?.intent === 'failed' && !busy && !uncertain && <button type="button" className="ds-btn ds-btn--ghost" onClick={() => sendText(transcript)}>Повторить команду</button>}
    {blocks.filter(b => b.type === 'text').map((block, index) =>
      <p key={index}>{block.type === 'text' ? (block.text.includes('Не удалось получить рабочий ответ ИИ-диспетчера') ? 'Не получилось подготовить запись. Попробуйте ещё раз.' : block.text) : ''}</p>)}
    {currentCard && <div className="sched-dispatch-card" aria-label="Карточка записи">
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
      if (block.type === 'chips') return <div key={index} className="sched-dispatch-chips">
        {block.items.map((chip, i) => <button key={i} type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain}
          onClick={() => sendChip(chip)}>{chip.label}</button>)}
      </div>
      if (block.type === 'clarification') return <div key={index} className="sched-dispatch-chips">
        {block.options.map(option => <button key={option} type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain}
          onClick={() => sendText(option)}>{option}</button>)}
      </div>
      if (block.type === 'table') return <div key={index} className="sched-dispatch-table" tabIndex={0} role="region" aria-label="Варианты записи"><table>
        <thead><tr>{block.columns.map((column, i) => <th key={i}>{column}</th>)}</tr></thead>
        <tbody>{block.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody>
      </table></div>
      if (block.type === 'new_booking_contact') return <p key={index}>Новый клиент. Заполните карточку записи.</p>
      return null
    })}
    {currentCard?.state === 'confirmed' && messages.length > 1 && messages[messages.length - 2].blocks
      .filter(b => b.type === 'chips').map((block, index) => block.type === 'chips' && <div className="sched-dispatch-chips" key={index}>
        {block.items.map((chip, i) => <button key={i} type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain} onClick={() => sendChip(chip)}>{chip.label}</button>)}
      </div>)}
    {pending && !showFollowup && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy} onClick={() => { setShowFollowup(true); requestAnimationFrame(() => followupInput.current?.focus()) }}>Уточнить текстом</button>}
    {(!pending || showFollowup) && <form className="sched-dispatch-followup" onSubmit={event => { event.preventDefault(); sendText(followup) }}>
      <label htmlFor="schedule-dispatch-followup">Уточнить или изменить</label>
      <input ref={followupInput} id="schedule-dispatch-followup" className="ds-input" value={followup} maxLength={8000}
        disabled={busy || uncertain} onChange={event => setFollowup(event.target.value)} />
      <button type="submit" className="ds-btn ds-btn--ghost" disabled={busy || uncertain || !followup.trim()}>Отправить</button>
    </form>}
    {transcript.trim() !== sentTranscript && transcript.trim() && <button type="button" className="ds-btn ds-btn--ghost" disabled={busy || uncertain}
      onClick={() => { setSentTranscript(transcript.trim()); sendText(transcript) }}>Отправить исправленный текст</button>}
  </div>
}
