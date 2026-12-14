import { useEffect, useState } from 'react'

type Result<T> = { status: 'loading' } | { status: 'success'; data: T } | { status: 'error'; error: unknown }

/** A request belongs to a render scope, not merely to a mounted component.
 * Pass a stable loader (module function or useCallback). */
export function useScopedQuery<T>(scope: string | null, load: (signal: AbortSignal) => Promise<T>) {
  const [state, setState] = useState<{ scope: string | null; attempt: number; result: Result<T> }>(() => ({
    scope, attempt: 0, result: { status: 'loading' },
  }))
  const attempt = state.attempt
  if (state.scope !== scope) {
    // Reset before commit, including A -> B -> A while B is pending.
    setState({ scope, attempt: 0, result: { status: 'loading' } })
  }

  useEffect(() => {
    if (scope === null) return
    const controller = new AbortController()
    const finish = (result: Result<T>) => {
      if (!controller.signal.aborted) {
        setState(current => current.scope === scope && current.attempt === attempt
          ? { ...current, result } : current)
      }
    }
    void Promise.resolve().then(() => {
      controller.signal.throwIfAborted()
      return load(controller.signal)
    }).then(data => finish({ status: 'success', data }), error => finish({ status: 'error', error }))
    return () => controller.abort()
  }, [scope, load, attempt])

  const result: Result<T> = scope !== null && state.scope === scope ? state.result : { status: 'loading' }
  return {
    ...result,
    retry: () => setState(current => current.scope === scope
      ? { ...current, attempt: current.attempt + 1, result: { status: 'loading' } } : current),
  }
}
