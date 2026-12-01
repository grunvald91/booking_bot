/**
 * Offline snapshots are explicitly permitted by the ServGo owner:
 * seven days, read-only offline, erased on logout.
 *
 * Never put authenticated JSON or pages into the shared SW CacheStorage.
 * Each IDB snapshot is scoped to a digest of the *current* login token.
 */
export const OFFLINE_RETENTION_MS = 7 * 24 * 60 * 60 * 1000
const DB_NAME = 'servgo-offline-snapshots-v1'
const STORE = 'snapshots'

type RecordInDb = {
  id: string
  savedAt: number
  expiresAt: number
  accessStamp?: string
  data: unknown
}
export type OfflineSnapshot<T> = { data: T; savedAt: number }

export function canSaveOffline(path: string): boolean {
  const p = path.split('?')[0]
  return p === '/my/bookings'
    || p === '/master/me'
    || p === '/master/schedule'
    || p === '/admin/businesses'
    || p === '/admin/bookings'
    || /^\/admin\/businesses\/\d+\/(?:employees|services)$/.test(p)
}

/** Equivalent URLs must select the same snapshot, including sorted query params. */
function canonicalPath(path: string) {
  const url = new URL(path, window.location.origin)
  url.searchParams.sort()
  return url.pathname + url.search
}

// A confirmed server denial is different from loss of connectivity. A small
// non-secret generation marker is shared across tabs. An old request or snapshot
// must never restore data after its permissions were explicitly revoked.
// 401 invalidates the login's whole offline view; 403 is restricted to the
// relevant business (or the master/client resource family).
const ACCESS_PREFIX = 'servgoOfflineAccess:'
const ACCESS_EVENT = 'servgo-offline-access-revoked'

function accessScope(path: string): string {
  const url = new URL(path, window.location.origin)
  const p = url.pathname
  if (p === '/admin/bookings') {
    const id = url.searchParams.get('business_id')
    return id && /^[1-9]\d*$/.test(id) ? 'admin:' + id : 'admin'
  }
  const business = /^\/admin\/businesses\/([1-9]\d*)\/(?:employees|services)$/.exec(p)
  if (business) return 'admin:' + business[1]
  if (p.startsWith('/admin/')) return 'admin'
  if (p.startsWith('/master/')) return 'master'
  return 'client'
}

export function offlineAccessStamp(path: string): string {
  const scope = accessScope(path)
  const keys = scope.startsWith('admin:') ? ['all', 'admin', scope] : ['all', scope]
  return keys.map(key => localStorage.getItem(ACCESS_PREFIX + key) || '0').join('|')
}

function scopeMatches(path: string, scope: string) {
  const current = accessScope(path)
  return scope === 'all' || scope === current || (scope === 'admin' && current.startsWith('admin:'))
}

export function watchOfflineAccess(path: string, callback: () => void): () => void {
  const revoked = (event: Event) => {
    const scope = (event as CustomEvent<string>).detail
    if (typeof scope === 'string' && scopeMatches(path, scope)) callback()
  }
  const stored = (event: StorageEvent) => {
    if (event.key?.startsWith(ACCESS_PREFIX) && event.oldValue !== event.newValue
      && scopeMatches(path, event.key.slice(ACCESS_PREFIX.length))) callback()
  }
  window.addEventListener(ACCESS_EVENT, revoked)
  window.addEventListener('storage', stored)
  return () => {
    window.removeEventListener(ACCESS_EVENT, revoked)
    window.removeEventListener('storage', stored)
  }
}

export async function invalidateOfflineAccess(path: string, status: number, token: string, stamp: string) {
  if ((status !== 401 && status !== 403) || !canSaveOffline(path)
    || localStorage.getItem('token') !== token || offlineAccessStamp(path) !== stamp) return
  const scope = status === 401 ? 'all' : accessScope(path)
  // Rotate synchronously before any await. The marker contains no token,
  // client data or credentials and invalidates concurrent reads and writes.
  localStorage.setItem(ACCESS_PREFIX + scope, crypto.randomUUID())
  window.dispatchEvent(new CustomEvent(ACCESS_EVENT, { detail: scope }))
  window.dispatchEvent(new CustomEvent('servgo-offline-context-reset'))
  await cleanupExpiredOfflineSnapshots()
}

async function accountKey(token: string) {
  const bytes = new TextEncoder().encode(token)
  const digest = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1)
    req.onupgradeneeded = () => {
      if (!req.result.objectStoreNames.contains(STORE)) {
        req.result.createObjectStore(STORE, { keyPath: 'id' })
      }
    }
    req.onsuccess = () => {
      // Let logout in another tab delete the database without an IDB block.
      req.result.onversionchange = () => req.result.close()
      resolve(req.result)
    }
    req.onerror = () => reject(req.error)
    req.onblocked = () => reject(new Error('Offline database blocked'))
  })
}

function transact<T>(mode: IDBTransactionMode, task: (store: IDBObjectStore, finish: (v: T) => void) => void): Promise<T> {
  return openDb().then(db => new Promise<T>((resolve, reject) => {
    let outcome: T
    let resultReady = false
    const tx = db.transaction(STORE, mode)
    const store = tx.objectStore(STORE)
    const finish = (value: T) => { outcome = value; resultReady = true }
    tx.oncomplete = () => { db.close(); if (resultReady) resolve(outcome); else reject(new Error('Offline transaction unfinished')) }
    tx.onerror = () => { db.close(); reject(tx.error) }
    tx.onabort = () => { db.close(); reject(tx.error) }
    try { task(store, finish) } catch (e) { tx.abort(); reject(e) }
  }))
}

export async function cleanupExpiredOfflineSnapshots() {
  await transact<void>('readwrite', (store, finish) => {
    const now = Date.now()
    const cursor = store.openCursor()
    cursor.onsuccess = () => {
      const item = cursor.result
      if (!item) { finish(undefined); return }
      const row = item.value as RecordInDb | undefined
      const path = row?.id?.slice(65)
      if (!row || row.expiresAt <= now || !path || !canSaveOffline(path)
        || (row.accessStamp ?? offlineAccessStampBeforeRevocation(path)) !== offlineAccessStamp(path)) item.delete()
      item.continue()
    }
  })
}

// Records written by older clients are valid only before any applicable
// revocation marker exists. This keeps the existing seven-day cache compatible.
function offlineAccessStampBeforeRevocation(path: string) {
  return accessScope(path).startsWith('admin:') ? '0|0|0' : '0|0'
}

async function snapshotId(path: string, token: string) {
  return (await accountKey(token)) + ':' + canonicalPath(path)
}

/**
 * A downloaded week covers individual days too. Persist all seven day keys,
 * including empty days, so switching day while offline is reliable.
 */
function splitWeekIntoDays<T>(path: string, data: T): Array<{ path: string; data: T }> {
  if (path.split('?')[0] !== '/admin/bookings' || !Array.isArray(data)) return []
  const params = new URL(path, window.location.origin).searchParams
  const businessId = params.get('business_id')
  const start = params.get('start_date')
  const end = params.get('end_date')
  if (!businessId || !/^\d+$/.test(businessId) || !start || !end
    || !/^\d{4}-\d{2}-\d{2}$/.test(start) || !/^\d{4}-\d{2}-\d{2}$/.test(end)) return []
  const from = Date.parse(start + 'T00:00:00Z')
  const to = Date.parse(end + 'T00:00:00Z')
  if (!Number.isFinite(from) || !Number.isFinite(to) || to < from || to - from > 6 * 86400000) return []
  const result: Array<{ path: string; data: T }> = []
  for (let day = from; day <= to; day += 86400000) {
    const date = new Date(day).toISOString().slice(0, 10)
    result.push({
      path: `/admin/bookings?business_id=${businessId}&date=${date}`,
      data: data.filter((entry: { date?: string }) => entry.date === date) as T,
    })
  }
  return result
}

export async function saveOfflineSnapshot<T>(path: string, data: T, token: string, accessStamp = offlineAccessStamp(path)): Promise<void> {
  if (!canSaveOffline(path) || !token) return
  const account = await accountKey(token)
  const now = Date.now()
  const records: RecordInDb[] = [
    { id: account + ':' + canonicalPath(path), savedAt: now, expiresAt: now + OFFLINE_RETENTION_MS, accessStamp, data },
    ...splitWeekIntoDays(path, data).map(item => ({
      id: account + ':' + canonicalPath(item.path),
      savedAt: now, expiresAt: now + OFFLINE_RETENTION_MS, accessStamp, data: item.data,
    })),
  ]
  // A response from an earlier login must never repopulate cache after logout.
  if (localStorage.getItem('token') !== token || offlineAccessStamp(path) !== accessStamp) return
  await transact<void>('readwrite', (store, finish) => {
    // Also check after asynchronous database opening: a logout may have started
    // since the initial check, and must win over an in-flight response.
    if (localStorage.getItem('token') === token && offlineAccessStamp(path) === accessStamp) {
      records.forEach(record => store.put(record))
    }
    finish(undefined)
  })
  await cleanupExpiredOfflineSnapshots()
}

export async function loadOfflineSnapshot<T>(path: string, token: string, accessStamp = offlineAccessStamp(path)): Promise<OfflineSnapshot<T> | null> {
  if (!canSaveOffline(path) || !token) return null
  const id = await snapshotId(path, token)
  if (localStorage.getItem('token') !== token || offlineAccessStamp(path) !== accessStamp) return null
  const record = await transact<RecordInDb | undefined>('readonly', (store, finish) => {
    const req = store.get(id)
    req.onsuccess = () => finish(req.result as RecordInDb | undefined)
  })
  if (!record || record.expiresAt <= Date.now()
    || (record.accessStamp ?? offlineAccessStampBeforeRevocation(path)) !== accessStamp) return null
  if (localStorage.getItem('token') !== token || offlineAccessStamp(path) !== accessStamp) return null
  return { data: record.data as T, savedAt: record.savedAt }
}

/** Local snapshots contain client contact details; logout waits for this cleanup. */
export function clearOfflineSnapshots(): Promise<void> {
  if (typeof indexedDB === 'undefined') return Promise.resolve()
  return new Promise((resolve, reject) => {
    const req = indexedDB.deleteDatabase(DB_NAME)
    req.onsuccess = () => resolve()
    req.onerror = () => reject(req.error)
    req.onblocked = () => reject(new Error('Offline data cleanup blocked by another tab'))
  })
}

export function publishOfflineSnapshotUsed(savedAt: number, path: string) {
  window.dispatchEvent(new CustomEvent('servgo-offline-snapshot-used', { detail: { savedAt, path } }))
}
