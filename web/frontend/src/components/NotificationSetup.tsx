import { useEffect, useRef, useState } from 'react'
import { Bell, BellOff, CheckCircle2 } from 'lucide-react'
import { enableServGoPush, supportsWebPush, servGoPushEnabled, invalidateServGoPush } from '../utils/pwa'

type State = 'checking' | 'idle' | 'enabled' | 'denied' | 'unsupported' | 'error'

export function NotificationSetup({ notifyToken, staff = false }: { notifyToken?: string | null; staff?: boolean }) {
  const [state, setState] = useState<State>(() => !supportsWebPush() ? 'unsupported' : Notification.permission === 'denied' ? 'denied' : 'checking')
  const [message, setMessage] = useState('')

  const sequence = useRef(0)
  const action = useRef(false)
  const refreshAfterAction = useRef<(() => void) | null>(null)
  useEffect(() => {
    let active = true
    const refresh = () => {
      if (action.current) { refreshAfterAction.current = refresh; return }
      const seq = ++sequence.current
      if (!supportsWebPush()) { setState('unsupported'); return }
      if (Notification.permission === 'denied') { setState('denied'); return }
      setState('checking'); setMessage('')
      void servGoPushEnabled(notifyToken).then(enabled => {
        if (active && seq === sequence.current) setState(enabled ? 'enabled' : 'idle')
      }).catch(() => {
        if (active && seq === sequence.current) {
          setState('error'); setMessage('Не удалось проверить подписку. Повторите при подключении к интернету.')
        }
      })
    }
    refresh()
    const changed = () => { sequence.current++; setState('idle'); setMessage(''); refresh() }
    window.addEventListener('focus', refresh)
    window.addEventListener('servgo-account-changed', changed)
    window.addEventListener('servgo-logout', changed)
    return () => {
      active = false; sequence.current++
      refreshAfterAction.current = null
      window.removeEventListener('focus', refresh)
      window.removeEventListener('servgo-account-changed', changed)
      window.removeEventListener('servgo-logout', changed)
    }
  }, [notifyToken])

  const enable = async () => {
    if (action.current) return
    action.current = true
    const seq = ++sequence.current
    setState('checking')
    setMessage('')
    try {
      await enableServGoPush(notifyToken)
      if (sequence.current === seq) setState('enabled')
    } catch (error) {
      const text = error instanceof Error ? error.message : 'Не удалось включить уведомления'
      if (sequence.current === seq) {
        setMessage(text)
        setState(Notification.permission === 'denied' ? 'denied' : 'error')
      }
    } finally {
      action.current = false
      const pending = refreshAfterAction.current
      refreshAfterAction.current = null
      pending?.()
    }
  }

  const disable = async () => {
    if (action.current) return
    action.current = true
    const seq = ++sequence.current
    setState('checking'); setMessage('')
    try {
      const ok = await invalidateServGoPush()
      if (sequence.current === seq) {
        setState(ok ? 'idle' : 'error')
        if (!ok) setMessage('Не удалось подтвердить отключение. Повторите или запретите уведомления в настройках устройства.')
      }
    } finally {
      action.current = false
      const pending = refreshAfterAction.current
      refreshAfterAction.current = null
      pending?.()
    }
  }

  if (state === 'unsupported') {
    return (
      <div className="ds-card" style={{ marginTop: 12, padding: 14 }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
          <BellOff size={20} style={{ flexShrink: 0, marginTop: 1 }} />
          <div>
            <p className="ds-text" style={{ fontWeight: 700 }}>Системные уведомления недоступны</p>
            <p className="ds-sub" style={{ marginTop: 4 }}>
              Откройте ServGo в современном браузере. На iPhone Web Push работает для приложения, добавленного на экран «Домой».
            </p>
          </div>
        </div>
      </div>
    )
  }

  if (state === 'enabled') {
    return (
      <div className="ds-card" style={{ marginTop: 12, padding: 14 }}>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
          <CheckCircle2 size={20} className="ds-accent" />
          <div>
            <p className="ds-text" style={{ fontWeight: 700 }}>Напоминания ServGo включены</p>
            <p className="ds-sub" style={{ marginTop: 2 }}>{staff ? 'Будем присылать уведомления о новых записях и предоплатах на проверке.' : 'Будем присылать системные уведомления о предстоящих визитах.'}</p>
            <button type="button" className="ds-btn ds-btn--ghost ds-btn--sm" style={{ minHeight: 44, marginTop: 8 }} onClick={() => void disable()}>Отключить на этом устройстве</button>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="ds-card" style={{ marginTop: 12, padding: 14 }}>
      <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
        <Bell size={20} className="ds-accent" style={{ flexShrink: 0, marginTop: 1 }} />
        <div style={{ flex: 1 }}>
          <p className="ds-text" style={{ fontWeight: 700 }}>
            {state === 'denied' ? 'Уведомления запрещены' : staff ? 'Не пропустите предоплату' : 'Не пропустите запись'}
          </p>
          <p className="ds-sub" style={{ marginTop: 4 }}>
            {state === 'denied'
              ? 'Разрешите уведомления для ServGo в настройках браузера или телефона.'
              : staff ? 'Включите уведомления о записях и отправленных предоплатах. Они не зависят от Telegram.' : 'Включите системные напоминания ServGo. Они не зависят от Telegram.'}
          </p>
          {message && <p role="status" className="ds-sub" style={{ marginTop: 6, color: 'var(--s-danger)' }}>{message}</p>}
          {state !== 'denied' && (
            <button
              type="button"
              onClick={enable}
              disabled={state === 'checking'}
              className="ds-btn ds-btn--primary ds-btn--sm"
              style={{ marginTop: 10, minHeight: 44 }}
            >
              {state === 'checking' ? 'Подключаем…' : 'Включить напоминания'}
            </button>
          )}
          {state === 'error' && <button type="button" className="ds-btn ds-btn--ghost ds-btn--sm" style={{ minHeight: 44, marginTop: 8 }} onClick={() => void disable()}>Отключить на этом устройстве</button>}
        </div>
      </div>
    </div>
  )
}
