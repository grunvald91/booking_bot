import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { ArrowLeft, Mic, Pencil, Plus, Square, X } from 'lucide-react'
import { createPortal, flushSync } from 'react-dom'
import { api } from '../../api/client'
import { ScheduleDispatchCard } from './ScheduleDispatchCard'
import { readPendingApproval, clearPendingApproval, validPendingReceipt } from './bookingPendingApproval'
import { createVoiceGlow, type VoiceGlowController } from './scheduleVoiceGlow.js'

import '../../voice/tinyasr-client.js'

const localVoice = window.ServGoTinyASR
localVoice.usePackagedAssets()

type Phase = 'idle' | 'permission' | 'recording' | 'processing' | 'result' | 'error'
type Capture = {
  controller: AbortController
  stream?: MediaStream
  recorder?: MediaRecorder
  started: number
  ended?: number
  stopTimer?: number
  frame?: number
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

function releaseAudio(capture: Capture) {
  window.clearTimeout(capture.stopTimer)
  if (capture.frame !== undefined) window.cancelAnimationFrame(capture.frame)
  capture.stream?.getTracks().forEach(track => track.stop())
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
export function ScheduleVoiceButton({ businessId, date, employeeId, online, recoverySlot, onManual, onRefresh }: {
  businessId: number
  date: string | null
  employeeId: number | null
  online: boolean
  recoverySlot: HTMLDivElement | null
  onManual: () => void
  onRefresh: () => void
}) {
  const [pendingApproval, setPendingApproval] = useState(() => readPendingApproval(businessId))
  const [recoveryBusy, setRecoveryBusy] = useState(false)
  const [recoveryText, setRecoveryText] = useState('')
  const [canAbandon, setCanAbandon] = useState(false)
  const recoveryRequest = useRef<AbortController | null>(null)
  useEffect(() => {
    const refresh = () => setPendingApproval(readPendingApproval(businessId))
    const invalidate = () => { recoveryRequest.current?.abort(); recoveryRequest.current = null; setRecoveryBusy(false); setRecoveryText(''); setCanAbandon(false); refresh() }
    window.addEventListener('servgo-booking-pending-changed', refresh)
    window.addEventListener('storage', refresh)
    window.addEventListener('servgo-account-changed', invalidate)
    window.addEventListener('servgo-logout', invalidate)
    refresh()
    return () => {
      recoveryRequest.current?.abort(); recoveryRequest.current = null
      window.removeEventListener('servgo-booking-pending-changed', refresh)
      window.removeEventListener('storage', refresh)
      window.removeEventListener('servgo-account-changed', invalidate)
      window.removeEventListener('servgo-logout', invalidate)
    }
  }, [businessId])
  async function recoverApproval(abandon = false) {
    const pending = readPendingApproval(businessId)
    if (!pending || recoveryRequest.current || !online) return
    const controller = new AbortController()
    recoveryRequest.current = controller
    setRecoveryBusy(true); setRecoveryText(''); setCanAbandon(false)
    try {
      const result = await api.adminScheduleReceipt(businessId, pending.surface, pending.confirmationId, controller.signal, abandon)
      if (controller.signal.aborted) return
      if (!result.ok && result.booking_receipt === null && result.recovery_state === 'declined') {
        clearPendingApproval(businessId, pending.confirmationId)
        setRecoveryText('Неподтверждённая операция отменена. Можно создать новую запись.')
        return
      }
      if (!result.ok && result.booking_receipt === null && result.recovery_state === 'not_accepted') {
        setCanAbandon(true)
        setRecoveryText('Подтверждение не принято. Можно отменить неподтверждённую операцию.')
        return
      }
      if (!result.ok || !validPendingReceipt(businessId, pending, result.booking_receipt)) throw new Error('Unverified receipt')
      clearPendingApproval(businessId, pending.confirmationId)
      setRecoveryText('Операция подтверждена. Расписание обновлено.'); onRefresh()
    } catch { if (!controller.signal.aborted) setRecoveryText('Квитанция пока не подтверждена. Сверьте расписание перед новой записью.') }
    finally { if (recoveryRequest.current === controller) { recoveryRequest.current = null; setRecoveryBusy(false) } }
  }
  const [capability, setCapability] = useState<{ configured: boolean; max_duration_ms: number } | null>(null)
  const [language, setLanguage] = useState(() => localVoice.getLanguage())
  const [loadingModel, setLoadingModel] = useState(false)
  const [phase, setPhase] = useState<Phase>('idle')
  const [text, setText] = useState('')
  const [editingTranscript, setEditingTranscript] = useState(false)
  const [voiceError, setVoiceError] = useState('')
  const [epoch, setEpoch] = useState(0)
  // Browser event listeners live longer than any one render. Read the current
  // conversation revision, not the epoch captured when they were installed.
  const epochRef = useRef(0)
  const [elapsed, setElapsed] = useState(0)
  const [held, setHeld] = useState(false)
  const capture = useRef<Capture | null>(null)
  const pointer = useRef<{ id: number; x: number; y: number; timer: number; lastX: number; lastTime: number; velocity: number; activated: boolean } | null>(null)
  const fab = useRef<HTMLButtonElement>(null)
  const sheet = useRef<HTMLElement>(null)
  const overlay = useRef<HTMLDivElement>(null)
  const [expanded, setExpanded] = useState(false)
  const sheetDrag = useRef<{ id: number; y: number; lastY: number; lastAt: number; velocity: number; offset: number; travel: number; start: number } | null>(null)
  const sheetSettle = useRef<number | undefined>(undefined)
  const sheetClick = useRef(false)
  const glowRoot = useRef<HTMLDivElement>(null)
  const glowLabel = useRef<HTMLDivElement>(null)
  const glowCanvas = useRef<HTMLCanvasElement>(null)
  const glowKnob = useRef<HTMLDivElement>(null)
  const glow = useRef<VoiceGlowController | null>(null)
  const cancelHint = useRef<HTMLSpanElement>(null)
  const holdProgress = useRef<HTMLSpanElement>(null)
  const locked = useRef(false)
  const [confirmLocked, setConfirmLocked] = useState(false)
  const phaseRef = useRef<Phase>('idle')
  phaseRef.current = phase
  const suppressClick = useRef(false)
  const active = phase !== 'idle'
  const transient = phase === 'permission' || phase === 'recording' || phase === 'processing'
  useEffect(() => {
    if (!glowRoot.current || !glowLabel.current || !glowCanvas.current || !glowKnob.current) return
    const controller = createVoiceGlow(glowRoot.current, glowLabel.current, glowCanvas.current, glowKnob.current)
    glow.current = controller
    return () => { controller?.destroy(); glow.current = null }
  }, [])
  const supported = localVoice.supported() && typeof MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia
  const configured = online && supported && capability?.configured === true

  // Suppress Android's native long-press selection before it can cancel the
  // pointer stream. Touch short taps are handled explicitly in pointerUp.
  useEffect(() => {
    const node = fab.current
    if (!node || !configured) return
    const preventNativeTouch = (event: TouchEvent) => {
      if (event.touches.length === 1 && (pointer.current || phaseRef.current === 'idle')) event.preventDefault()
    }
    const preventNativeMenu = (event: Event) => {
      if (pointer.current || phaseRef.current === 'permission' || phaseRef.current === 'recording') event.preventDefault()
    }
    node.addEventListener('touchstart', preventNativeTouch, { passive: false })
    document.addEventListener('contextmenu', preventNativeMenu, true)
    document.addEventListener('selectstart', preventNativeMenu, true)
    return () => {
      node.removeEventListener('touchstart', preventNativeTouch)
      document.removeEventListener('contextmenu', preventNativeMenu, true)
      document.removeEventListener('selectstart', preventNativeMenu, true)
    }
  }, [configured])

  function clearPointer() {
    if (pointer.current) window.clearTimeout(pointer.current.timer)
    pointer.current = null
    if (holdProgress.current) {
      holdProgress.current.style.transition = 'transform 120ms ease-out'
      holdProgress.current.style.transform = 'scaleX(0)'
    }
    if (cancelHint.current) { cancelHint.current.removeAttribute('data-armed'); cancelHint.current.style.opacity = '' }
  }
  function cancel(force = false) {
    if (locked.current && !force) return
    if (force) { locked.current = false; setConfirmLocked(false) }
    clearPointer()
    resetSheet()
    setExpanded(false)
    const current = capture.current
    capture.current = null
    if (current) discard(current)
    setHeld(false)
    phaseRef.current = 'idle'
    setPhase('idle')
    setText('')
    setEditingTranscript(false)
    setVoiceError('')
    epochRef.current = 0
    setEpoch(0)
    setElapsed(0)
    glow.current?.hide()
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
    const onVisibility = () => {
      if (document.visibilityState !== 'hidden') return
      // Preserve the review/error and an existing conversation on returning
      // to the app; only abandon an active capture or an unactivated hold.
      if (capture.current) failCapture('Запись прервана: приложение потеряло активность.')
      else if (pointer.current) cancel()
    }
    const onBlur = () => {
      if (!pointer.current) return
      // Android microphone permission can momentarily move focus to the OS.
      if (phaseRef.current === 'permission' && document.visibilityState !== 'hidden') return
      suppressClick.current = true
      if (pointer.current.activated) failCapture('Запись прервана. Нажмите и удерживайте «+» или повторите голосом.')
      else cancel()
    }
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
      const current = capture.current
      capture.current = null
      if (current) discard(current)
      resetSheet()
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
      const items = Array.from(node.querySelectorAll<HTMLElement>('button:not(:disabled), textarea:not(:disabled), input:not(:disabled), select:not(:disabled), summary, [tabindex="0"]')).filter(el => el.getClientRects().length > 0)
      const first = items[0], last = items[items.length - 1]
      if (!first) { event.preventDefault(); node.focus(); return }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === node || !node.contains(document.activeElement))) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && (document.activeElement === last || !node.contains(document.activeElement))) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', trap)
    return () => { document.removeEventListener('keydown', trap); if (previous?.isConnected) previous.focus({ preventScroll: true }); else fab.current?.focus({ preventScroll: true }) }
  }, [active, held])

  // This sheet is also the persistent host for the bespoke held microphone
  // overlay and dispatcher. Restrict its independent drag to the handle.
  // Track via direct transforms; never rerender on pointermove.
  function resetSheet() {
    window.clearTimeout(sheetSettle.current)
    sheetSettle.current = undefined
    sheetDrag.current = null
    if (sheet.current) {
      sheet.current.style.removeProperty('transition')
      sheet.current.style.removeProperty('transform')
    }
    overlay.current?.style.removeProperty('background-color')
    overlay.current?.style.removeProperty('transition')
  }

  function sheetMotion(offset: number, travel: number) {
    if (sheet.current) sheet.current.style.transform = 'translateY(' + offset + 'px)'
    if (overlay.current) overlay.current.style.backgroundColor = 'rgba(5,9,16,' + (.74 * (1 - Math.min(1, Math.max(0, offset) / travel))) + ')'
  }

  function sheetDown(event: PointerEvent<HTMLButtonElement>) {
    if (locked.current || !event.isPrimary || event.button !== 0 || !sheet.current ||
        !window.matchMedia('(max-width: 819px)').matches) return
    window.clearTimeout(sheetSettle.current)
    sheetSettle.current = undefined
    const node = sheet.current
    const transform = getComputedStyle(node).transform
    const offset = transform === 'none' ? 0 : new DOMMatrixReadOnly(transform).m42
    node.style.transition = 'none'
    if (overlay.current) overlay.current.style.transition = 'none'
    const travel = Math.max(1, node.getBoundingClientRect().height)
    sheetMotion(offset, travel)
    try { event.currentTarget.setPointerCapture(event.pointerId) } catch { resetSheet(); return }
    sheetClick.current = false
    sheetDrag.current = { id: event.pointerId, y: event.clientY, lastY: event.clientY, lastAt: performance.now(), velocity: 0, offset, travel, start: offset }
  }

  function sheetMove(event: PointerEvent<HTMLButtonElement>) {
    const drag = sheetDrag.current
    if (!drag || drag.id !== event.pointerId) return
    const now = performance.now()
    const delta = event.clientY - drag.y
    if (Math.abs(delta) > 5) sheetClick.current = true
    if (now > drag.lastAt) drag.velocity = (event.clientY - drag.lastY) / (now - drag.lastAt)
    drag.lastY = event.clientY
    drag.lastAt = now
    const raw = drag.start + delta
    const upper = expanded ? 0 : -Math.max(0, (overlay.current?.clientHeight ?? window.innerHeight) * .9 - drag.travel)
    drag.offset = raw < upper ? upper + (raw - upper) * .2 : raw > drag.travel ? drag.travel + (raw - drag.travel) * .2 : raw
    sheetMotion(drag.offset, drag.travel)
  }

  function sheetEnd(event: PointerEvent<HTMLButtonElement>, interrupted = false) {
    const drag = sheetDrag.current
    if (!drag || drag.id !== event.pointerId) return
    sheetDrag.current = null
    if (locked.current || interrupted) {
      sheetClick.current = true
      resetSheet()
      return
    }
    const distance = event.clientY - drag.y
    const velocity = performance.now() - drag.lastAt < 100 ? drag.velocity : 0
    const moved = sheetClick.current
    const down = moved && (drag.offset > drag.travel * .45 || (distance > 16 && velocity > .5))
    const up = moved && (distance < -40 || (distance < -12 && velocity < -.5))
    const collapse = expanded && moved && !down && distance > 40
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const ms = reduced ? 80 : down ? Math.max(160, Math.min(500, (drag.travel - drag.offset) / Math.max(.65, velocity))) : 220
    const transition = ms + 'ms cubic-bezier(.32,.72,0,1)'
    if (!down && (up && !expanded || collapse) && sheet.current) {
      // Resize the scrollable sheet once at release, retaining its exact
      // current visual top (FLIP) so the snap does not jump.
      const visualTop = sheet.current.getBoundingClientRect().top
      flushSync(() => setExpanded(up))
      sheet.current.style.transform = 'none'
      const newTop = sheet.current.getBoundingClientRect().top
      sheetMotion(visualTop - newTop, drag.travel)
      void sheet.current.offsetWidth
    }
    if (sheet.current) sheet.current.style.transition = 'transform ' + transition
    if (overlay.current) overlay.current.style.transition = 'background-color ' + transition
    if (down) {
      sheetMotion(drag.travel + 16, drag.travel)
      sheetSettle.current = window.setTimeout(() => {
        if (locked.current) { resetSheet(); return }
        cancel()
      }, ms)
    } else {
      sheetMotion(0, drag.travel)
      sheetSettle.current = window.setTimeout(() => {
        resetSheet()
      }, ms)
    }
  }

  function finish() {
    const current = capture.current
    // Release and the duration timer can arrive in either order. Once stop
    // has started, later pointer or timer callbacks must not abort the upload.
    if (!current || current.ended !== undefined) return
    if (!current.recorder || current.recorder.state !== 'recording') {
      failCapture('Микрофон ещё не был готов. Разрешите доступ и повторите запись.')
      return
    }
    if (pointer.current) suppressClick.current = true
    clearPointer()
    window.clearTimeout(current.stopTimer)
    current.ended = performance.now()
    setHeld(false)
    glow.current?.recognize()
    phaseRef.current = 'processing'
    setPhase('processing')
    try {
      current.recorder.stop()
      releaseAudio(current)
    } catch {
      failCapture('Не удалось завершить запись. Попробуйте ещё раз.')
    }
  }

  function failCapture(message: string) {
    const current = capture.current
    capture.current = null
    if (current) discard(current)
    clearPointer()
    setHeld(false)
    glow.current?.hide()
    setVoiceError(message)
    // Keep the existing dispatcher component, session and private fields.
    const next = epochRef.current > 0 ? 'result' : 'error'
    phaseRef.current = next
    setPhase(next)
  }

  async function start(hold: boolean) {
    if (!configured || capture.current || locked.current || readPendingApproval(businessId)) return
    // A follow-up started while the sheet was settling owns the surface.
    // Cancel a pending dismissal so it cannot destroy the new recording.
    resetSheet()
    const current: Capture = { controller: new AbortController(), started: 0, chunks: [], bytes: 0 }
    capture.current = current
    setVoiceError('')
    setHeld(hold)
    setElapsed(0)
    glow.current?.connecting()
    if (pointer.current) glow.current?.setKnobX(pointer.current.lastX)
    phaseRef.current = 'permission'
    setPhase('permission')
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (capture.current !== current || current.controller.signal.aborted) {
        stream.getTracks().forEach(track => track.stop())
        return
      }
      current.stream = stream
      for (const track of stream.getAudioTracks()) track.addEventListener('ended', () => {
        if (capture.current === current && current.ended === undefined && !current.controller.signal.aborted)
          failCapture('Микрофон отключился. Попробуйте ещё раз.')
      }, { once: true })
      const mimeType = MIME_TYPES.find(type => MediaRecorder.isTypeSupported(type))
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
      current.recorder = recorder
      recorder.ondataavailable = event => {
        if (capture.current !== current || !event.data.size) return
        current.bytes += event.data.size
        if (current.bytes > MAX_BYTES) {
          failCapture('Аудиозапись слишком большая. Попробуйте короткую команду.')
          return
        }
        current.chunks.push(event.data)
      }
      recorder.onerror = () => {
        if (capture.current !== current) return
        failCapture('Не удалось записать звук. Проверьте микрофон.')
      }
      recorder.onstop = async () => {
        releaseAudio(current)
        if (capture.current !== current || current.controller.signal.aborted) return
        const maxMs = Math.min(60_000, capability?.max_duration_ms ?? 60_000)
        const duration = Math.min(maxMs, Math.round((current.ended ?? performance.now()) - current.started))
        const audio = new Blob(current.chunks, { type: recorder.mimeType || current.chunks[0]?.type || 'audio/webm' })
        current.chunks = []
        if (duration < MIN_MS || !audio.size) {
          failCapture('Слишком короткая запись. Попробуйте ещё раз.')
          return
        }
        try {
          const result = await localVoice.transcribe(audio, current.controller.signal, duration)
          if (capture.current !== current || current.controller.signal.aborted) return
          if (typeof result.text !== 'string' || result.empty || !result.text.trim()) {
            failCapture('Не удалось разобрать речь. Попробуйте ещё раз.')
          } else {
            glow.current?.hide()
            setText(result.text)
            setEditingTranscript(false)
            epochRef.current += 1
            setEpoch(epochRef.current)
            phaseRef.current = 'result'
            setPhase('result')
          }
        } catch (error) {
          if (capture.current !== current || current.controller.signal.aborted) return
          failCapture(error instanceof Error ? error.message : 'Не удалось распознать речь на устройстве. Аудио не отправлено.')
        } finally {
          if (capture.current === current) { glow.current?.hide(); capture.current = null }
        }
      }
      setLoadingModel(true)
      const prepared = () => { if (capture.current === current) setLoadingModel(false) }
      void localVoice.prepare().then(prepared, prepared)
      recorder.start(250)
      current.started = performance.now()
      glow.current?.start(stream)
      phaseRef.current = 'recording'
      setPhase('recording')
      const maxMs = Math.min(60_000, capability?.max_duration_ms ?? 60_000)
      current.stopTimer = window.setTimeout(finish, maxMs)

      // VoiceGlow measures actual RMS from the same MediaStream. This loop only updates the timer.
      let last = 0
      const tick = (now: number) => {
        if (capture.current !== current || recorder.state !== 'recording') return
        if (now - last >= 250) {
          last = now
          setElapsed(Math.floor((now - current.started) / 1000))
        }
        current.frame = window.requestAnimationFrame(tick)
      }
      current.frame = window.requestAnimationFrame(tick)
    } catch {
      if (capture.current !== current || current.controller.signal.aborted) return
      failCapture('Нет доступа к микрофону или запись звука не поддерживается.')
    }
  }

  function pointerDown(event: PointerEvent<HTMLButtonElement>) {
    if (!event.isPrimary || event.button !== 0 || active || pointer.current) return
    suppressClick.current = false
    if (!configured) return
    const { pointerId, clientX, clientY } = event
    if (event.pointerType === 'touch') event.preventDefault()
    try { event.currentTarget.setPointerCapture(pointerId) } catch { return }
    glow.current?.arm()
    glow.current?.setKnobX(clientX)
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
    glow.current?.setKnobX(event.clientX)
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
    else {
      glow.current?.hide()
      if (event.pointerType === 'touch') {
        suppressClick.current = true
        if (!capture.current && !readPendingApproval(businessId)) onManual()
      }
    }
  }
  function pointerCancel(event: PointerEvent<HTMLButtonElement>) {
    if (pointer.current?.id !== event.pointerId) return
    suppressClick.current = true
    if (pointer.current.activated) failCapture('Запись прервана системой. Попробуйте ещё раз.')
    else cancel()
  }
  const time = Math.floor(elapsed / 60) + ':' + String(elapsed % 60).padStart(2, '0')

  return <>
    {recoverySlot && !active && (pendingApproval || recoveryText) && createPortal(
      <div className="sched-recovery-panel">
        {pendingApproval && <button type="button" className="ds-btn ds-btn--ghost" disabled={!online || recoveryBusy} onClick={() => void recoverApproval()}>{recoveryBusy ? 'Проверяем…' : 'Проверить незавершённую запись'}</button>}
        {pendingApproval && canAbandon && <button type="button" className="ds-btn ds-btn--ghost" disabled={!online || recoveryBusy} onClick={() => void recoverApproval(true)}>Отменить неподтверждённую операцию</button>}
        {recoveryText && <p className="sched-booking-recovery" role="status">{recoveryText}</p>}
      </div>, recoverySlot)}

    {configured && !active && !pendingApproval && <div className="sched-voice-hint">
      <button type="button" className="sched-voice-language" aria-label={language === 'ru' ? 'Язык диктовки: Русский. Переключить на английский' : 'Язык диктовки: English. Переключить на русский'}
        title="Язык диктовки на устройстве" onClick={() => setLanguage(localVoice.setLanguage(language === 'ru' ? 'en' : 'ru'))}>
        {language.toUpperCase()}
      </button>
      <button type="button" onClick={() => void start(false)}><Mic size={14} /> Удерживайте «+» — голос</button>
    </div>}
    <button ref={fab} type="button" className="sched-fab" disabled={!online || !!pendingApproval || active && !held}
      title={!online ? 'Изменения доступны только при подключении' : configured ? 'Нажмите для записи, удерживайте для голоса' : 'Записать клиента'}
      aria-label="Записать клиента" onPointerDown={pointerDown} onPointerMove={pointerMove} onPointerUp={pointerUp}
      onPointerCancel={pointerCancel} onLostPointerCapture={pointerCancel}
      onContextMenu={event => { if (configured) event.preventDefault() }}
      onClick={event => {
        if (event.detail !== 0 && suppressClick.current) { suppressClick.current = false; return }
        if (!active && !capture.current && !readPendingApproval(businessId)) onManual()
      }}>
      {held ? <Mic size={28} aria-hidden="true" /> : <Plus size={28} aria-hidden="true" />}
      <span ref={holdProgress} className="sched-hold-progress" aria-hidden="true" />
    </button>
    <div ref={overlay} hidden={!active} aria-hidden={!active || undefined} className={'sched-voice-overlay' + (held ? ' is-held' : '') + (transient ? ' is-transient' : '')}>
      <div ref={glowRoot} className="sched-glow vg" aria-hidden="true"><div className="vg__glow" /><div ref={glowLabel} className="vg__label" /><canvas ref={glowCanvas} className="vg__bars" /><div ref={glowKnob} className="vg__knob" /></div>
      <section ref={sheet} className={'sched-voice-sheet' + (expanded && !transient ? ' is-expanded' : '')} role={held ? "region" : "dialog"} aria-modal={held ? undefined : true} aria-busy={confirmLocked} tabIndex={-1} aria-label="Голосовой ввод">
        {!transient && <button type="button" className="sched-voice-handle" aria-label={expanded ? 'Свернуть карточку' : 'Развернуть карточку'}
          aria-expanded={expanded} disabled={confirmLocked} onPointerDown={sheetDown} onPointerMove={sheetMove}
          onPointerUp={event => sheetEnd(event)} onPointerCancel={event => sheetEnd(event, true)}
          onLostPointerCapture={event => sheetEnd(event, true)}
          onClick={event => {
            if (locked.current) return
            if (sheetClick.current && event.detail !== 0) { sheetClick.current = false; return }
            sheetClick.current = false
            resetSheet()
            setExpanded(value => !value)
          }}>
          <span aria-hidden="true" />
        </button>}
        <div className="sched-voice-heading">
          <strong role="status">{phase === 'permission' ? 'Подключаю микрофон…' : phase === 'recording' ? 'Слушаю…' : phase === 'processing' ? (loadingModel ? 'Загружаю модель · 37 МБ…' : 'Распознаю на устройстве…') : phase === 'result' ? 'Голосовая запись' : 'Голосовой ввод'}</strong>
          {phase === 'recording' ? <span>{time}</span> : <button type="button" className="ds-icon-btn" onClick={() => cancel()} disabled={confirmLocked} aria-label="Закрыть"><X size={20} /></button>}
        </div>
        {phase === 'permission' && !held && <p>Разрешите доступ к микрофону.</p>}
        {phase === 'result' && <div className="sched-command" aria-label="Распознанная команда">
          <div className="sched-command-head"><span><Mic size={14} aria-hidden="true"/> Голосовая команда</span>
            <button type="button" className="ds-icon-btn" disabled={confirmLocked} aria-label="Исправить текст" aria-expanded={editingTranscript} onClick={() => setEditingTranscript(value => !value)}><Pencil size={16}/></button>
          </div>
          {editingTranscript ? <textarea id="schedule-voice-text" aria-label="Исправить распознанную команду" className="ds-input sched-voice-transcript" value={text} disabled={confirmLocked} onChange={event => setText(event.target.value)} rows={2} maxLength={8000} /> : <p className="sched-command-text">{text}</p>}
        </div>}
        {epoch > 0 && <ScheduleDispatchCard businessId={businessId} date={date} employeeId={employeeId}
          transcript={text} epoch={epoch} visible={phase === 'result'} onVoice={() => void start(false)} onRefresh={onRefresh} onLock={value => { locked.current = value; setConfirmLocked(value) }}
          onManual={() => { if (!locked.current && !readPendingApproval(businessId)) { cancel(); onManual() } }} />}
        {voiceError && !transient && <p role="alert">{voiceError}</p>}
        <div className="sched-voice-actions">
          {held ? <><span ref={cancelHint} className="sched-cancel-hint"><ArrowLeft size={17} /><span className="sched-cancel-default">Сдвиньте влево — отмена</span><span className="sched-cancel-armed">Отпустите для отмены</span></span><span aria-hidden="true" /></> :
            <>
              {phase === 'recording' && <button className="ds-btn ds-btn--primary" type="button" onClick={finish}><Square size={16} /> Завершить</button>}
              {phase === 'error' && <button className="ds-btn ds-btn--ghost" type="button" disabled={confirmLocked || !!pendingApproval} onClick={() => { if (!locked.current && !readPendingApproval(businessId)) { cancel(); onManual() } }}>Записать вручную</button>}
              {phase === 'error' && configured && <button className="ds-btn ds-btn--primary" type="button" onClick={() => void start(false)}>Повторить голосом</button>}
              {phase !== 'result' && <button className="ds-btn ds-btn--ghost" type="button" onClick={() => { if (epoch > 0 && transient) failCapture('Уточнение отменено.') ; else cancel() }}>Отмена</button>}
            </>}
        </div>
      </section>
    </div>
  </>
}
