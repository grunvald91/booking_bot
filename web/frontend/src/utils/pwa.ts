import { withRequestDeadline } from '../api/requestDeadline'

// Browser subscription possession is not proof of the current account binding.
export interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed'; platform: string }>
}
export function isStandalonePwa() {
  return window.matchMedia?.('(display-mode: standalone)').matches
    || (window.navigator as Navigator & { standalone?: boolean }).standalone === true
}
export function supportsWebPush() {
  return 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window
}
export function urlBase64ToUint8Array(value: string) {
  const padding = '='.repeat((4 - (value.length % 4)) % 4)
  const base64 = (value + padding).replace(/-/g, '+').replace(/_/g, '/')
  const raw = window.atob(base64)
  return Uint8Array.from([...raw].map(char => char.charCodeAt(0)))
}

type SubscriptionBody = { endpoint: string; keys: { p256dh: string; auth: string }; notify_token?: string; enrollment_id?: string }
function bodyOf(subscription: PushSubscription, notifyToken?: string | null): SubscriptionBody {
  const json = subscription.toJSON()
  if (!json.endpoint || !json.keys?.p256dh || !json.keys?.auth) throw new Error('Браузер не вернул полную push-подписку')
  return { endpoint: json.endpoint, keys: { p256dh: json.keys.p256dh, auth: json.keys.auth }, notify_token: notifyToken || undefined }
}
let tail: Promise<unknown> = Promise.resolve()
let generation = 0
// Observe account changes even when another tab performs the login/logout.
// A restored token must not make an older in-flight operation current again.
const invalidateIdentity = () => { generation += 1 }
window.addEventListener('servgo-logout', invalidateIdentity)
window.addEventListener('servgo-account-changed', invalidateIdentity)
window.addEventListener('storage', event => {
  if (event.key === 'token' || event.key === 'servgoExplicitLogout' || event.key === null) invalidateIdentity()
})
// Serialize local changes and, where supported, cross-tab changes. No tokens,
// subscription endpoints or booking credentials are persisted by this module.
async function serialized<T>(task: () => Promise<T>): Promise<T> {
  // Request the cross-tab lock synchronously, before publishing a new login.
  // Delaying the request behind a local promise would let another tab overtake it.
  const next = navigator.locks?.request
    ? navigator.locks.request('servgo-push-lifecycle', task) : tail.then(task)
  tail = next.catch(() => {})
  return await next
}
function bounded<T>(promise: Promise<T>, ms = 8000): Promise<T> {
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => reject(new Error('Сервис уведомлений не ответил')), ms)
    promise.then(value => { window.clearTimeout(timer); resolve(value) }, err => { window.clearTimeout(timer); reject(err) })
  })
}
async function request<T>(path: string, body?: SubscriptionBody, token?: string | null): Promise<T> {
  // A read-only subscription-status POST does not change server state.
  // Race the complete network operation, not just cooperative fetch abortion.
  return withRequestDeadline<T>(8000, path === 'subscribe' || path === 'prepare-subscription' || path === 'revoke', undefined, async signal => {
    const response = await fetch('/api/notifications/' + path, {
      method: body ? 'POST' : 'GET', cache: 'no-store', credentials: 'omit',
      headers: { ...(body ? {'Content-Type':'application/json'} : {}), ...(token ? {Authorization:'Bearer '+token} : {}) },
      body: body ? JSON.stringify(body) : undefined, signal,
    })
    if (!response.ok) throw new Error('Не удалось проверить или изменить подписку (HTTP ' + response.status + ')')
    return await response.json() as T
  })
}
async function registration(create = false): Promise<ServiceWorkerRegistration | undefined> {
  if (!supportsWebPush()) return undefined
  const existing = await bounded(navigator.serviceWorker.getRegistration('/'))
  if (existing?.active || !create) return existing
  return bounded(navigator.serviceWorker.ready)
}
async function retire(reg: ServiceWorkerRegistration, sub: PushSubscription): Promise<boolean> {
  // Retire locally even offline. Server revoke requires the matching keys but
  // no active login and never reveals account information.
  const remote = (() => {
    try { return request<{ok:boolean}>('revoke', bodyOf(sub)).then(r => r.ok, () => false) }
    catch { return Promise.resolve(false) }
  })()
  const local = bounded(sub.unsubscribe()).then(Boolean, () => false)
  const close = bounded(reg.getNotifications()).then(items => items.forEach(item => item.close()), () => {})
  const [revoked, removed] = await Promise.all([remote, local, close])
  // Revoke intentionally returns an indistinguishable success for unknown or
  // mismatched keys; only verified local removal confirms device shutdown.
  const remaining = await bounded(reg.pushManager.getSubscription()).catch(() => sub)
  return !remaining && (removed || revoked)
}
export function invalidateServGoPush(): Promise<boolean> {
  generation += 1
  if (!supportsWebPush()) return Promise.resolve(true)
  const cleanup = serialized(async () => {
    const reg = await registration()
    if (!reg) return true
    const sub = await bounded(reg.pushManager.getSubscription())
    if (!sub) {
      await bounded(reg.getNotifications()).then(items => items.forEach(item => item.close()), () => {})
      return true
    }
    return retire(reg, sub)
  }).catch(() => false)
  // A hung browser push operation must not hold logout indefinitely. Keep the
  // actual queued task serialized, but report timeout to the caller as failure.
  return bounded(cleanup, 12000).catch(() => false)
}
function identity(notifyToken?: string | null) {
  const token = localStorage.getItem('token')
  const epoch = generation
  const current = () => epoch === generation && token === localStorage.getItem('token')
    && !(token && localStorage.getItem('servgoExplicitLogout') === '1')
  return { token, current, allowed: !!(token || notifyToken) }
}
export async function servGoPushEnabled(notifyToken?: string | null): Promise<boolean> {
  const context = identity(notifyToken)
  if (!supportsWebPush() || Notification.permission !== 'granted' || !context.allowed) return false
  let expired = false
  const current = () => !expired && context.current()
  // The read must not wait forever behind a browser subscription operation.
  // Leave the actual lifecycle lock intact; expired queued reads do no work.
  const check = serialized(async () => {
    if (!current()) return false
    const reg = await registration()
    if (!current()) return false
    const sub = reg && await bounded(reg.pushManager.getSubscription())
    if (!sub || !current()) return false
    const status = await request<{enabled:boolean}>('subscription-status',bodyOf(sub,notifyToken),context.token)
    return current() && status?.enabled === true
  })
  try {
    return await bounded(check, 12000)
  } finally {
    expired = true
  }
}
export async function enableServGoPush(notifyToken?: string | null) {
  if (!supportsWebPush()) throw new Error('Web Push не поддерживается этим браузером')
  const context = identity(notifyToken)
  if (!context.allowed || !context.current()) throw new Error('Войдите в аккаунт или откройте свою запись')
  // Request directly in the user gesture, before any async registration work.
  const permission = await Notification.requestPermission()
  if (permission !== 'granted') throw new Error(permission === 'denied' ? 'Уведомления запрещены в настройках браузера' : 'Разрешение на уведомления не получено')
  return serialized(async () => {
    if (!context.current()) throw new Error('Аккаунт изменился. Повторите подключение.')
    const reg = await registration(true)
    if (!reg) throw new Error('Приложение ещё не готово. Повторите подключение.')
    let sub = await bounded(reg.pushManager.getSubscription())
    if (sub) {
      const status = await request<{enabled:boolean}>('subscription-status',bodyOf(sub,notifyToken),context.token)
      if (!context.current()) throw new Error('Аккаунт изменился. Повторите подключение.')
      if (status.enabled) return sub
      if (!await retire(reg,sub)) throw new Error('Не удалось отключить предыдущую подписку')
      sub = await bounded(reg.pushManager.getSubscription())
      if (sub) throw new Error('Браузер не удалил предыдущую подписку. Повторите позже.')
    }
    const {public_key} = await request<{public_key:string}>('vapid-public-key')
    if (!context.current()) throw new Error('Аккаунт изменился. Повторите подключение.')
    const key = urlBase64ToUint8Array(public_key)
    // Keep creation serialized until it settles; a late subscription must not
    // be created after the account-switch cleanup has finished.
    sub = await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key})
    try {
      if (!context.current()) throw new Error('Аккаунт изменился. Повторите подключение.')
      const body = bodyOf(sub,notifyToken)
      const prepared = await request<{enrollment_id:string}>('prepare-subscription',body,context.token)
      if (!context.current()) throw new Error('Аккаунт изменился. Повторите подключение.')
      if (typeof prepared?.enrollment_id !== 'string' || !/^[A-Za-z0-9_-]{22}$/.test(prepared.enrollment_id)) {
        throw new Error('Подготовка подписки не подтверждена')
      }
      const acknowledgement = await request<{ok:boolean}>('subscribe',{...body,enrollment_id:prepared.enrollment_id},context.token)
      if (acknowledgement?.ok !== true) throw new Error('Подключение уведомлений не подтверждено')
      if (!context.current()) throw new Error('Аккаунт изменился. Повторите подключение.')
      return sub
    } catch (error) {
      await retire(reg,sub)
      throw error
    }
  })
}
