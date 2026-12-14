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
  let rejectDeadline: (reason: unknown) => void = () => {}
  const deadline = new Promise<never>((_, reject) => { rejectDeadline = reject })
  const cancel = () => {
    controller.abort(caller?.reason)
    rejectDeadline(controller.signal.reason)
  }
  if (caller?.aborted) caller.throwIfAborted()
  caller?.addEventListener('abort', cancel, { once: true })
  const timer = setTimeout(() => {
    const error = new RequestTimeoutError(timeoutMs, mutation)
    controller.abort(error)
    rejectDeadline(error)
  }, timeoutMs)
  try {
    const result = await Promise.race([deadline, work(controller.signal)])
    controller.signal.throwIfAborted()
    return result
  } finally {
    clearTimeout(timer)
    caller?.removeEventListener('abort', cancel)
  }
}
