// Keep the deadline active until the response body has been consumed.
export class RequestTimeoutError extends Error {
  readonly timeoutMs: number
  readonly mutation: boolean
  constructor(timeoutMs: number, mutation: boolean) {
    super(mutation
      ? 'Сервер не ответил вовремя. Результат операции неизвестен; проверьте данные перед повтором.'
      : 'Сервер не ответил вовремя. Попробуйте ещё раз.')
    this.name = 'RequestTimeoutError'
    this.timeoutMs = timeoutMs
    this.mutation = mutation
  }
}

export function requestTimeoutMs(path: string, method: string, body?: BodyInit | null): number {
  if (body instanceof FormData || /^\/(?:admin\/schedule\/(?:dispatch|voice)|ai)(?:\/|\?|$)/.test(path)) return 120_000
  return method === 'GET' || method === 'HEAD' ? 15_000 : 60_000
}

export async function withRequestDeadline<T>(
  timeoutMs: number, mutation: boolean, caller: AbortSignal | null | undefined,
  work: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  const controller = new AbortController()
  let timedOut = false
  const cancel = () => controller.abort(caller?.reason)
  if (caller?.aborted) cancel()
  else caller?.addEventListener('abort', cancel, { once: true })
  const timer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, timeoutMs)
  try {
    controller.signal.throwIfAborted()
    const result = await work(controller.signal)
    if (caller?.aborted) caller.throwIfAborted()
    // A caller may deliberately return an authorized offline snapshot after a timeout.
    return result
  } catch (error) {
    if (caller?.aborted) caller.throwIfAborted()
    if (timedOut) throw new RequestTimeoutError(timeoutMs, mutation)
    throw error
  } finally {
    clearTimeout(timer)
    caller?.removeEventListener('abort', cancel)
  }
}
