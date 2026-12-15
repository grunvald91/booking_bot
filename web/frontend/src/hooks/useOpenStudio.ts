import { useStudioTicket } from './useStudioTicket'
import { api } from '../api/client'

/** Open only a freshly issued, server-authorized Growth SSO link. */
export function useOpenStudio(businessId: number | null | undefined) {
  const { open: issue, busy, error, setError } = useStudioTicket(
    businessId, 'Не удалось открыть маркетинг. Проверьте доступ и попробуйте снова.',
  )
  const open = async () => {
    if (!businessId || !Number.isSafeInteger(businessId) || businessId < 1) {
      setError('Сначала выберите бизнес в админке.')
      return
    }
    await issue(signal => api.studioTicket(businessId, signal))
  }
  return { open, busy, error, clearError: () => setError('') }
}
