import { useEffect, useRef, useState } from 'react'
import { Smartphone, RefreshCw } from 'lucide-react'

type PwaState = { eligible: boolean; mode: string; updateAvailable: boolean; canInstall: boolean; installed: boolean }
type PwaApi = {
  state(): PwaState
  enableInstallPrompt(): void
  openSettings(trigger?: HTMLElement): boolean
  install(): Promise<string>
}
const core = () => (window as Window & { ServGoPWA?: PwaApi }).ServGoPWA

function usePwaState() {
  const [state, setState] = useState(() => core()?.state())
  useEffect(() => {
    const sync = () => setState(core()?.state())
    window.addEventListener('servgo-pwa-state', sync)
    sync()
    return () => window.removeEventListener('servgo-pwa-state', sync)
  }, [])
  return state
}

export function PwaSettingsButton({ className, iconOnly = false }: { className: string; iconOnly?: boolean }) {
  const ref = useRef<HTMLButtonElement>(null)
  const state = usePwaState()
  const available = !!state?.eligible && state.mode !== 'telegram'
  useEffect(() => {
    if (available && ref.current?.getClientRects().length) core()?.enableInstallPrompt()
  }, [available])
  if (!available) return null
  const label = 'Установка и обновления' + (state?.updateAvailable ? ' — доступно обновление' : '')
  return <button ref={ref} type="button" className={className} aria-label={label}
    aria-haspopup="dialog" title={label} onClick={() => core()?.openSettings(ref.current || undefined)}
    style={{ minWidth: 44, minHeight: 44, touchAction: 'manipulation' }}>
    <Smartphone size={20} aria-hidden="true" />
    {!iconOnly && <span>{label}</span>}
  </button>
}

const INSTALL_KEY = 'servgo-pwa-install-snooze-until'
const SNOOZE_MS = 7 * 24 * 60 * 60 * 1000
let memorySnooze = 0
let updateDismissed = false
function installSnoozed() {
  try { return Math.max(memorySnooze, Number(localStorage.getItem(INSTALL_KEY)) || 0) > Date.now() }
  catch { return memorySnooze > Date.now() }
}
function snoozeInstall() {
  memorySnooze = Date.now() + SNOOZE_MS
  try { localStorage.setItem(INSTALL_KEY, String(memorySnooze)) } catch { /* storage disabled */ }
}

// Only mount on explicitly selected landing screens. No floating banners or modal on load.
export function PwaNotice() {
  const state = usePwaState()
  const [, redraw] = useState(0)
  const [busy, setBusy] = useState(false)
  const ref = useRef<HTMLButtonElement>(null)
  const mobile = window.matchMedia('(pointer: coarse)').matches
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  const eligible = !!state?.eligible && state.mode !== 'telegram'
  useEffect(() => {
    if (eligible && mobile && !installSnoozed()) core()?.enableInstallPrompt()
  }, [eligible, mobile])
  useEffect(() => {
    const sync = () => redraw(n => n + 1)
    window.addEventListener('storage', sync)
    return () => window.removeEventListener('storage', sync)
  }, [])
  if (!eligible || !state) return null
  const update = state.mode === 'installed' && state.updateAvailable && !updateDismissed
  const offer = mobile && state.mode === 'browser' && !state.installed &&
    (state.canInstall || ios) && !installSnoozed()
  if (!update && !offer) return null
  const dismiss = () => {
    if (update) updateDismissed = true
    else snoozeInstall()
    redraw(n => n + 1)
  }
  const action = async () => {
    const api = core()
    if (!api || busy) return
    if (update || !state.canInstall) { api.openSettings(ref.current || undefined); return }
    setBusy(true)
    try {
      const result = await api.install()
      if (result === 'dismissed') dismiss()
      else if (result === 'unavailable') api.openSettings(ref.current || undefined)
    } finally { setBusy(false) }
  }
  return <section className="sg-pwa-notice" aria-label={update ? 'Доступно обновление ServGo' : 'Установка ServGo'}>
    <div className="sg-pwa-notice-copy">
      {update ? <RefreshCw size={22} aria-hidden="true" /> : <Smartphone size={22} aria-hidden="true" />}
      <div><strong>{update ? 'Доступно обновление' : 'Установите ServGo'}</strong>
      <p>{update ? 'Новая версия готова. Обновитесь после завершения работы.' : 'Быстрый доступ с главного экрана телефона.'}</p></div>
    </div>
    <div className="sg-pwa-notice-actions">
      <button type="button" className="sg-pwa-entry" onClick={dismiss}>{update ? 'Позже' : 'Не сейчас'}</button>
      <button ref={ref} type="button" className="sg-pwa-entry sg-pwa-primary" disabled={busy}
        onClick={() => void action()}>{update ? 'Обновить' : 'Установить приложение'}</button>
    </div>
  </section>
}
