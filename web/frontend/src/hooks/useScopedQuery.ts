import { useEffect, useState } from 'react'

type Result<T> = { status: 'loading' } | { status: 'success'; data: T } | { status: 'error'; error: unknown }

/** A request belongs to a render scope, not merely to a mounted component. */
export function useScopedQuery<T>(scope: string | null, load: (signal: AbortSignal) => Promise<T>) {
  const [attempt, setAttempt] = useState(0)
  const [settled, setSettled] = useState<{ scope: string; attempt: number; result: Result<T> } | null>(null)
  useEffect(() => {
    if (scope === null) return
    const controller = new AbortController()
    const finish = (result: Result<T>) => {
      if (!controller.signal.aborted) setSettled({ scope, attempt, result })
    }
    void Promise.resolve().then(() => {
      controller.signal.throwIfAborted()
      return load(controller.signal)
    }).then(data => finish({ status: 'success', data }), error => finish({ status: 'error', error }))
    return () => controller.abort()
  }, [scope, load, attempt])

  // Never render A's result in the first render of B, even before effect cleanup.
  const result: Result<T> = scope !== null && settled && settled.scope === scope && settled.attempt === attempt
    ? settled.result : { status: 'loading' }
  return { ...result, retry: () => setAttempt(n => n + 1) }
}
