import { useCallback, useEffect, useRef, useState } from 'react'
import { Sparkles } from 'lucide-react'
import { api } from '../api/client'
import { useStudioTicket } from '../hooks/useStudioTicket'

type Entry = { id: number; name: string; role: string }

/**
 * Вход в маркетинговую студию (AI Growth OS) для тех, у кого он открыт: владельцев и администраторов,
 * которым владелец включил доступ. Ничего не показывает, пока доступа нет или вход не настроен.
 */
export function StudioEntry({ showUnavailable = false, autoOpen = false }: { showUnavailable?: boolean; autoOpen?: boolean } = {}) {
  const { open: issue, busy, error, identityVersion } = useStudioTicket(
    'business-list', 'Не удалось открыть маркетинг. Попробуйте ещё раз.',
  )
  const [list, setList] = useState<{ version: number; items: Entry[] } | null>(null)
  const autoOpened = useRef(false)
  const items = list?.version === identityVersion ? list.items : []
  const loading = list?.version !== identityVersion
  useEffect(() => {
    const controller = new AbortController()
    const token = localStorage.getItem('token')
    const current = () => !controller.signal.aborted && token === localStorage.getItem('token')
      && localStorage.getItem('servgoExplicitLogout') !== '1'
    if (!token || !current()) {
      setList({ version: identityVersion, items: [] })
      return
    }
    void Promise.resolve().then(async () => {
      if (!current()) return
      try {
        const result = await api.studioBusinesses(controller.signal)
        if (current()) setList({ version: identityVersion, items: result })
      } catch {
        if (current()) setList({ version: identityVersion, items: [] })
      }
    })
    return () => controller.abort()
  }, [identityVersion])
  const open = useCallback(async (id: number) => {
    if (!items.some(item => item.id === id)) return
    await issue(signal => api.studioTicket(id, signal))
  }, [items, issue])

  useEffect(() => {
    if (!autoOpen || loading || items.length !== 1 || autoOpened.current || identityVersion !== 0) return
    autoOpened.current = true
    void open(items[0].id)
  }, [autoOpen, loading, items, open, identityVersion])

  if (items.length === 0) return showUnavailable ? (
    <p role="status" className="ds-caption">
      {loading ? 'Проверяем доступ к маркетингу…' : 'Пока нет доступных бизнесов или вход в маркетинг не настроен.'}
    </p>
  ) : null
  return (
    <div className="bf-account-actions" style={{ marginTop: 0, marginBottom: 14 }}>
      {items.map((item) => (
        <button key={item.id} type="button" className="bf-account-row" disabled={busy} onClick={() => open(item.id)}>
          <Sparkles />
          <span>{items.length > 1 ? `Маркетинг — ${item.name}` : 'Маркетинг — AI Growth OS'}</span>
        </button>
      ))}
      {error && <p role="alert" className="ds-caption">{error}</p>}
    </div>
  )
}
