import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { ArrowLeft, Mic, Plus, Square, X } from 'lucide-react'
import { api } from '../../api/client'
import { ScheduleDispatchCard } from './ScheduleDispatchCard'

type Phase = 'idle' | 'permission' | 'recording' | 'processing' | 'result' | 'error'
type Capture = {
  controller: AbortController
  stream?: MediaStream
  recorder?: MediaRecorder
  started: number
  ended?: number
  stopTimer?: number
  frame?: number
  audioContext?: AudioContext
  chunks: Blob[]
  bytes: number
}

const HOLD_MS = 350
const CANCEL_DISTANCE = 72
const FLICK_DISTANCE = 36
const FLICK_SPEED = 0.65 // CSS pixels/ms, measured from the last movement
const MAX_BYTES = 8 * 1024 * 1024
const MIN_MS = 300
const MIME_TYPES = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/ogg;codecs=opus', 'audio/webm']
const emptyLevels = () => Array<number>(20).fill(0)

function releaseAudio(capture: Capture) {
  window.clearTimeout(capture.stopTimer)
  if (capture.frame !== undefined) window.cancelAnimationFrame(capture.frame)
  capture.stream?.getTracks().forEach(track => track.stop())
  if (capture.audioContext) void capture.audioContext.close().catch(() => undefined)
  capture.audioContext = undefined
}
function discard(capture: Capture) {
  capture.controller.abort()
  if (capture.recorder && capture.recorder.state !== 'inactive') {
    try { capture.recorder.stop() } catch { /* Already stopping. */ }
  }
  releaseAudio(capture)
  capture.chunks = []
}

// The parent keys this component by the selected company/date/master and
// connectivity. No recording or late result can survive a context switch.
export function ScheduleVoiceButton({ businessId, date, employeeId, online, onManual, onRefresh }: {
  businessId: number
  date: string | null
  employeeId: number | null
  online: boolean
  onManual: () => void
  onRefresh: () => void
}) {
  const [capability, setCapability] = useState<{ configured: boolean; max_duration_ms: number } | null>(null)
  const [phase, setPhase] = useState<Phase>('idle')
  const [text, setText] = useState('')
  const [epoch, setEpoch] = useState(0)
  const [elapsed, setElapsed] = useState(0)
  const [levels, setLevels] = useState(emptyLevels)
  const [held, setHeld] = useState(false)
  const capture = useRef<Capture | null>(null)
  const pointer = useRef<{ id: number; x: number; y: number; timer: number; lastX: number; lastTime: number; velocity: number; activated: boolean } | null>(null)
  const fab = useRef<HTMLButtonElement>(null)
  const sheet = useRef<HTMLElement>(null)
  const holdIcon = useRef<HTMLSpanElement>(null)
  const cancelHint = useRef<HTMLSpanElement>(null)
  const holdProgress = useRef<HTMLSpanElement>(null)
  const locked = useRef(false)
  const [confirmLocked, setConfirmLocked] = useState(false)
  const phaseRef = useRef<Phase>('idle')
  phaseRef.current = phase
  const suppressClick = useRef(false)
  const active = phase !== 'idle'
  const supported = typeof MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia
  const configured = online && supported && capability?.configured === true

  function clearPointer() {
    if (pointer.current) window.clearTimeout(pointer.current.timer)
    pointer.current = null
    if (holdProgress.current) {
      holdProgress.current.style.transition = 'transform 120ms ease-out'
      holdProgress.current.style.transform = 'scaleX(0)'
    }
    if (holdIcon.current) holdIcon.current.style.transform = ''
    if (cancelHint.current) { cancelHint.current.removeAttribute('data-armed'); cancelHint.current.style.opacity = '' }
  }
  function cancel(force = false) {
    if (locked.current && !force) return
    if (force) { locked.current = false; setConfirmLocked(false) }
    clearPointer()
    if (capture.current) discard(capture.current)
    capture.current = null
    setHeld(false)
    setPhase('idle')
    setText('')
    setEpoch(0)
    setElapsed(0)
    setLevels(emptyLevels())
  }
  useEffect(() => {
    const controller = new AbortController()
    if (online && supported) {
      void api.adminVoiceCapability(businessId, controller.signal).then(result => {
        if (!controller.signal.aborted) setCapability(result)
      }).catch(() => { /* Keep the normal manual booking available. */ })
    }
    const invalidate = () => cancel(true)
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') cancel() }
    const onVisibility = () => { if (document.visibilityState === 'hidden' && phaseRef.current !== 'result') cancel() }
    const onBlur = () => { if (pointer.current) { suppressClick.current = true; cancel() } }
    const onAdditionalPointer = (event: globalThis.PointerEvent) => {
      if (pointer.current && event.pointerId !== pointer.current.id) { event.preventDefault(); suppressClick.current = true; cancel() }
    }
    window.addEventListener('pointerdown', onAdditionalPointer)
    window.addEventListener('blur', onBlur)
    window.addEventListener('keydown', onKey)
    window.addEventListener('servgo-offline-context-reset', invalidate)
    window.addEventListener('pagehide', invalidate)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      controller.abort()
      clearPointer()
      if (capture.current) discard(capture.current)
      capture.current = null
      window.removeEventListener('pointerdown', onAdditionalPointer)
      window.removeEventListener('blur', onBlur)
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('servgo-offline-context-reset', invalidate)
      window.removeEventListener('pagehide', invalidate)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [businessId, online, supported])

  // The held recording is a bespoke pointer interaction; the review sheet
  // itself is keyboard-modal only after release, never steals pointer capture.
  useEffect(() => {
    if (!active || held || !sheet.current) return
    const node = sheet.current
    const previous = document.activeElement as HTMLElement | null
    node.focus({ preventScroll: true })
    const trap = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return
      const items = Array.from(node.querySelectorAll<HTMLElement>('button:not(:disabled), textarea:not(:disabled), input:not(:disabled), summary, [tabindex="0"]')).filter(el => el.getClientRects().length > 0)
      const first = items[0], last = items[items.length - 1]
      if (!first) { event.preventDefault(); node.focus(); return }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === node || !node.contains(document.activeElement))) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && (document.activeElement === last || !node.contains(document.activeElement))) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', trap)
    return () => { document.removeEventListener('keydown', trap); if (previous?.isConnected) previous.focus({ preventScroll: true }); else fab.current?.focus({ preventScroll: true }) }
  }, [active, held])

  function finish() {
    const current = capture.current
    if (!current) return
    if (!current.recorder || current.recorder.state !== 'recording') {
      cancel()
      return
    }
    window.clearTimeout(current.stopTimer)
    setHeld(false)
    setPhase('processing')
    current.ended = performance.now()
    current.recorder.stop()
    releaseAudio(current)
  }

  async function start(hold: boolean) {
    if (!configured || capture.current) return
    const current: Capture = { controller: new AbortController(), started: 0, chunks: [], bytes: 0 }
    capture.current = current
    setHeld(hold)
    setElapsed(0)
    setLevels(emptyLevels())
    setPhase('permission')
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (capture.current !== current || current.controller.signal.aborted) {
        stream.getTracks().forEach(track => track.stop())
        return
      }
      current.stream = stream
      const mimeType = MIME_TYPES.find(type => MediaRecorder.isTypeSupported(type))
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
      current.recorder = recorder
      recorder.ondataavailable = event => {
        if (capture.current !== current || !event.data.size) return
        current.bytes += event.data.size
        if (current.bytes > MAX_BYTES) {
          cancel()
          setText('Аудиозапись слишком большая. Попробуйте короткую команду.')
          setPhase('error')
          return
        }
        current.chunks.push(event.data)
      }
      recorder.onerror = () => {
        if (capture.current !== current) return
        cancel()
        setText('Не удалось записать звук. Проверьте микрофон.')
        setPhase('error')
      }
      recorder.onstop = async () => {
        releaseAudio(current)
        if (capture.current !== current || current.controller.signal.aborted) return
        const maxMs = Math.min(60_000, capability?.max_duration_ms ?? 60_000)
        const duration = Math.min(maxMs, Math.round((current.ended ?? performance.now()) - current.started))
        const audio = new Blob(current.chunks, { type: recorder.mimeType || current.chunks[0]?.type || 'audio/webm' })
        current.chunks = []
        if (duration < MIN_MS || !audio.size) {
          cancel()
          setText('Слишком короткая запись. Удерживайте кнопку до конца фразы.')
          setPhase('error')
          return
        }
        try {
          const result = await api.adminVoiceDictate(businessId, audio, duration, date, employeeId, current.controller.signal)
          if (capture.current !== current || current.controller.signal.aborted) return
          if (typeof result.text !== 'string' || result.empty || !result.text.trim()) {
            setText('Не удалось разобрать речь. Попробуйте ещё раз.')
            setPhase('error')
          } else {
            setText(result.text)
            setEpoch(value => value + 1)
            setPhase('result')
          }
        } catch {
          if (capture.current !== current || current.controller.signal.aborted) return
          setText('Не удалось получить распознанный текст. Попробуйте ещё раз или заполните запись вручную.')
          setPhase('error')
        } finally {
          if (capture.current === current) capture.current = null
        }
      }
      recorder.start(250)
      current.started = performance.now()
      setPhase('recording')
      const maxMs = Math.min(60_000, capability?.max_duration_ms ?? 60_000)
      current.stopTimer = window.setTimeout(finish, maxMs)

      // Meter reflects microphone input, not fabricated speech recognition.
      let analyser: AnalyserNode | undefined
      try {
        const ctx = new AudioContext()
        current.audioContext = ctx
        analyser = ctx.createAnalyser()
        analyser.fftSize = 256
        ctx.createMediaStreamSource(stream).connect(analyser)
        void ctx.resume().catch(() => undefined)
      } catch { /* Timer still works if AudioContext is unavailable. */ }
      const samples = new Uint8Array(256)
      let last = 0
      const tick = (now: number) => {
        if (capture.current !== current || recorder.state !== 'recording') return
        if (now - last >= 100) {
          last = now
          setElapsed(Math.floor((now - current.started) / 1000))
          if (analyser) {
            analyser.getByteTimeDomainData(samples)
            const rms = Math.sqrt(samples.reduce((sum, value) => sum + ((value - 128) / 128) ** 2, 0) / samples.length)
            setLevels(prev => [...prev.slice(1), Math.min(1, rms * 5)])
          }
        }
        current.frame = window.requestAnimationFrame(tick)
      }
      current.frame = window.requestAnimationFrame(tick)
    } catch {
      if (capture.current !== current || current.controller.signal.aborted) return
      cancel()
      setText('Нет доступа к микрофону или запись звука не поддерживается. Можно записать клиента вручную.')
      setPhase('error')
    }
  }

  function pointerDown(event: PointerEvent<HTMLButtonElement>) {
    if (!event.isPrimary || event.button !== 0 || active || pointer.current) return
    suppressClick.current = false
    if (!configured) return
    const { pointerId, clientX, clientY } = event
    event.currentTarget.setPointerCapture(pointerId)
    const progress = holdProgress.current
    if (progress) {
      progress.style.transition = 'none'
      progress.style.transform = 'scaleX(0)'
      // Flush only at press, not during pointer movement.
      void progress.offsetWidth
      progress.style.transition = 'transform 350ms linear'
      progress.style.transform = 'scaleX(1)'
    }
    pointer.current = { id: pointerId, x: clientX, y: clientY, lastX: clientX, lastTime: performance.now(), velocity: 0, activated: false, timer: window.setTimeout(() => {
      if (pointer.current?.id !== pointerId) return
      pointer.current.activated = true
      suppressClick.current = true
      void start(true)
    }, HOLD_MS) }
  }
  function pointerMove(event: PointerEvent<HTMLButtonElement>) {
    const current = pointer.current
    if (!current || event.pointerId !== current.id) return
    const dx = event.clientX - current.x
    if (!current.activated) {
      if (Math.hypot(dx, event.clientY - current.y) > 18) {
        suppressClick.current = true
        cancel()
      }
      return
    }
    const now = performance.now()
    const dt = now - current.lastTime
    if (dt > 0) current.velocity = (event.clientX - current.lastX) / dt
    current.lastX = event.clientX
    current.lastTime = now
    // Direct manipulation: no React render or easing in the tracking phase.
    const shift = dx > 0 ? dx * .2 : dx < -144 ? -144 + (dx + 144) * .2 : dx
    if (holdIcon.current) holdIcon.current.style.transform = `translateX(${shift}px)`
    if (cancelHint.current) {
      cancelHint.current.toggleAttribute('data-armed', dx <= -CANCEL_DISTANCE)
      cancelHint.current.style.opacity = String(.65 + .35 * Math.min(1, Math.max(0, -dx / CANCEL_DISTANCE)))
    }
  }
  function pointerUp(event: PointerEvent<HTMLButtonElement>) {
    const current = pointer.current
    if (!current || current.id !== event.pointerId) return
    const dx = event.clientX - current.x
    const dy = event.clientY - current.y
    const flick = dx <= -FLICK_DISTANCE && Math.abs(dx) > Math.abs(dy) &&
      performance.now() - current.lastTime < 100 && current.velocity <= -FLICK_SPEED
    const shouldCancel = current.activated && (dx <= -CANCEL_DISTANCE || flick)
    clearPointer()
    if (shouldCancel) { suppressClick.current = true; cancel(); return }
    if (current.activated) finish()
  }
  function pointerCancel(event: PointerEvent<HTMLButtonElement>) {
    if (pointer.current?.id !== event.pointerId) return
    suppressClick.current = true
    cancel()
  }
  const time = Math.floor(elapsed / 60) + ':' + String(elapsed % 60).padStart(2, '0')

  return <>
    {configured && !active && <button type="button" className="sched-voice-hint" onClick={() => void start(false)}>
      <Mic size={14} /> Удерживайте «+» — голос
    </button>}
    <button ref={fab} type="button" className="sched-fab" disabled={!online || active && !held}
      title={!online ? 'Изменения доступны только при подключении' : configured ? 'Нажмите для записи, удерживайте для голоса' : 'Записать клиента'}
      aria-label="Записать клиента" onPointerDown={pointerDown} onPointerMove={pointerMove} onPointerUp={pointerUp}
      onPointerCancel={pointerCancel} onLostPointerCapture={pointerCancel}
      onContextMenu={event => { if (configured) event.preventDefault() }}
      onClick={event => {
        if (event.detail !== 0 && suppressClick.current) { suppressClick.current = false; return }
        if (!active && !capture.current) onManual()
      }}>
      {held ? <Mic size={28} aria-hidden="true" /> : <Plus size={28} aria-hidden="true" />}
      <span ref={holdProgress} className="sched-hold-progress" aria-hidden="true" />
    </button>
    <div hidden={!active} aria-hidden={!active || undefined} className={'sched-voice-overlay' + (held ? ' is-held' : '')}>
      <section ref={sheet} className="sched-voice-sheet" role={held ? "region" : "dialog"} aria-modal={held ? undefined : true} aria-busy={confirmLocked} tabIndex={-1} aria-label="Голосовой ввод">
        <div className="sched-voice-heading">
          <strong role="status">{phase === 'permission' ? 'Подключаю микрофон…' : phase === 'recording' ? 'Слушаю…' : phase === 'processing' ? 'Распознаю…' : phase === 'result' ? 'Распознано' : 'Голосовой ввод'}</strong>
          {phase === 'recording' ? <span>{time}</span> : <button type="button" className="ds-icon-btn" onClick={() => cancel()} disabled={confirmLocked} aria-label="Закрыть"><X size={20} /></button>}
        </div>
        {phase === 'recording' && <>
          <div className="sched-voice-meter" aria-hidden="true">{levels.map((level, index) => <span key={index} style={{ height: 4 + 48 * level }} />)}</div>
          <p>Произнесите команду. Текст появится после завершения записи.</p>
        </>}
        {phase === 'permission' && <p>Разрешите доступ к микрофону. При удержании не отпускайте кнопку до конца фразы.</p>}
        {phase === 'processing' && <p>Отправляем звук в существующий голосовой модуль ServGo.</p>}
        {phase === 'result' && <details className="sched-transcript-details">
          <summary>Распознанная команда</summary>
          <label className="sched-voice-label" htmlFor="schedule-voice-text">Исправить текст</label>
          <textarea id="schedule-voice-text" className="ds-input sched-voice-transcript" value={text} disabled={confirmLocked} onChange={event => setText(event.target.value)} rows={3} maxLength={8000} />
        </details>}
        {epoch > 0 && <ScheduleDispatchCard businessId={businessId} date={date} employeeId={employeeId}
          transcript={text} epoch={epoch} visible={phase === 'result'} onVoice={() => void start(false)} onRefresh={onRefresh} onLock={value => { locked.current = value; setConfirmLocked(value) }} />}
        {phase === 'error' && <p role="alert">{text}</p>}
        <div className="sched-voice-actions">
          {held ? <><span ref={cancelHint} className="sched-cancel-hint"><ArrowLeft size={17} /><span className="sched-cancel-default">Сдвиньте влево — отмена</span><span className="sched-cancel-armed">Отпустите для отмены</span></span><span ref={holdIcon} className="sched-voice-held-icon"><Mic size={28} /></span></> :
            <>
              {phase === 'recording' && <button className="ds-btn ds-btn--primary" type="button" onClick={finish}><Square size={16} /> Завершить</button>}
              {(phase === 'result' || phase === 'error') && <button className="ds-btn ds-btn--ghost" type="button" disabled={confirmLocked} onClick={() => { if (!locked.current) { cancel(); onManual() } }}>Записать вручную</button>}
              {phase !== 'result' && <button className="ds-btn ds-btn--ghost" type="button" onClick={() => cancel()}>Отмена</button>}
            </>}
        </div>
      </section>
    </div>
  </>
}
