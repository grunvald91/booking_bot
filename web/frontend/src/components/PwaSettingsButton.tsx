import { useEffect, useRef, useState } from 'react'
import { Smartphone } from 'lucide-react'

type PwaApi = {
  state(): { eligible: boolean; mode: string; updateAvailable: boolean }
  enableInstallPrompt(): void
  openSettings(trigger?: HTMLElement): boolean
}
const core = () => (window as Window & { ServGoPWA?: PwaApi }).ServGoPWA

export function PwaSettingsButton({ className, iconOnly = false }: { className: string; iconOnly?: boolean }) {
  const ref = useRef<HTMLButtonElement>(null)
  const [state, setState] = useState(() => core()?.state())
  useEffect(() => {
    const sync = () => setState(core()?.state())
    window.addEventListener('servgo-pwa-state', sync)
    sync()
    return () => window.removeEventListener('servgo-pwa-state', sync)
  }, [])
  const available = !!state?.eligible && state.mode !== 'telegram'
  useEffect(() => {
    if (available && ref.current?.getClientRects().length) core()?.enableInstallPrompt()
  }, [available])
  if (!available) return null
  const label = state?.updateAvailable ? 'Приложение ServGo — доступно обновление' : 'Приложение ServGo'
  return <button ref={ref} type="button" className={className} aria-label={label}
    aria-haspopup="dialog" title={label} onClick={() => core()?.openSettings(ref.current || undefined)}
    style={{ minWidth: 44, minHeight: 44, touchAction: 'manipulation' }}>
    <Smartphone size={20} aria-hidden="true" />
    {!iconOnly && <span>Приложение ServGo{state?.updateAvailable ? ' · Обновление' : ''}</span>}
  </button>
}
