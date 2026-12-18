/*
 * ServGo PWA service worker — shared-origin migration foundation.
 * Asset refresh 2026-12-02: explicit Studio settings links and manual GET refresh.
 *
 * Keep authenticated network responses out of CacheStorage. Only the static,
 * user-independent Vite /index.html app shell is precached for offline launch.
 * Live booking data is stored separately (seven days) in account-scoped IndexedDB.
 * Growth/Mail HTML and every API response remain network-only.
 *
 * This worker owns only caches matching servgo-pwa-v<number>.
 * Do not delete push subscriptions or other apps' CacheStorage namespaces.
 */
const CACHE_NAME = 'servgo-pwa-v4'
const CACHE_PREFIX = CACHE_NAME + '-install-'
const META_CACHE = 'servgo-pwa-cache-meta'
const ACTIVE_CACHE_KEY = '/__servgo-active-cache__'
const NEXT_CACHE_KEY = '/__servgo-next-cache__'
const READY_KEY = '/__servgo-install-ready__'
const PRECACHE = ['/index.html', '/offline.html', '/favicon.svg', '/icon-192.png', '/icon-512.png', '/pwa-core.js', '/pwa-controls.css']
const NAVIGATION_DEADLINE_MS = 15_000
const STATIC_DEADLINE_MS = 15_000
const CACHE_DEADLINE_MS = 2_000
const INSTALL_DOWNLOAD_DEADLINE_MS = 60_000
const PUBLIC_ICONS = new Set(['/favicon.svg', '/icon-192.png', '/icon-512.png', '/pwa-core.js', '/pwa-controls.css'])

function offlineAppRoute(path) {
  // Only same-origin BookingBot PWA screens. Growth and Mail keep their own auth.
  return path === '/' || path === '/admin' || path.startsWith('/admin/')
    || path === '/my' || path === '/master' || path === '/account'
    || path === '/login' || path.startsWith('/login/')
    || path.startsWith('/book/') || path.startsWith('/business/')
    || path === '/subscriptions' || path === '/schedule' || path === '/calendar'
    || path === '/analytics'
}


function publicStaticAsset(path) {
  // /assets/ is reserved for Vite-built, publicly served static resources.
  // Do not broaden this matcher to /api, /studio, /workspace or arbitrary images.
  return path.startsWith('/assets/') && /\.(?:css|js|woff2?|ttf|eot|svg|png|jpe?g|webp|avif|ico)$/i.test(path)
}

function cacheableStaticResponse(response) {
  if (!response.ok || response.type !== 'basic') return false
  const cacheControl = response.headers.get('cache-control') || ''
  const contentType = response.headers.get('content-type') || ''
  return !/\b(?:private|no-store)\b/i.test(cacheControl)
    && !/\btext\/html\b/i.test(contentType)
}

// Bound the wait for response headers, not the consumption of a successful
// streamed document. Never retry a request automatically from this worker.
async function fetchWithHeaderDeadline(request, timeoutMs) {
  const controller = new AbortController()
  const original = request.signal
  const forwardAbort = () => controller.abort()
  let timer
  try {
    if (original?.aborted) controller.abort()
    else original?.addEventListener('abort', forwardAbort, { once: true })
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => {
        controller.abort()
        reject(new Error('ServGo network response deadline exceeded'))
      }, timeoutMs)
    })
    return await Promise.race([fetch(request, { signal: controller.signal }), deadline])
  } finally {
    clearTimeout(timer)
    original?.removeEventListener('abort', forwardAbort)
  }
}

// Do not reconstruct a navigation Request with RequestInit: Fetch would
// change its navigate mode and referrer. Race the original network request
// and discard a late response without retrying or caching it.
async function fetchNavigationWithDeadline(request) {
  let timer
  let expired = false
  try {
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => {
        expired = true
        reject(new Error('ServGo navigation deadline exceeded'))
      }, NAVIGATION_DEADLINE_MS)
    })
    const network = fetch(request).then(response => {
      if (expired && response.body) {
        response.body.cancel().catch(() => {})
      }
      return response
    })
    return await Promise.race([network, deadline])
  } finally {
    clearTimeout(timer)
  }
}

// CacheStorage has no cancellation API. Bound waiting without publishing a
// late read; this also keeps unavailable storage from blocking live assets.
async function withCacheDeadline(work) {
  let timer
  try {
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('ServGo cache deadline exceeded')), CACHE_DEADLINE_MS)
    })
    return await Promise.race([Promise.resolve().then(work), deadline])
  } finally { clearTimeout(timer) }
}

async function offlineNavigation(path) {
  try {
    const cached = await withCacheDeadline(async () => {
      const cache = await activeOfflineCache()
      if (offlineAppRoute(path)) {
        const appShell = await cache.match('/index.html')
        if (appShell) return appShell
      }
      return cache.match('/offline.html')
    })
    if (cached) return cached
  } catch (_) { /* CacheStorage may be unavailable, stalled or evicted. */ }
  return new Response('ServGo: нет соединения. Проверьте интернет и обновите страницу.', {
    status: 503,
    headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' },
  })
}

// Every install stages into its own namespace. A failed upgrade must never
// mutate a functioning offline cache, even if both workers use SW v4.
async function activeOfflineCache() {
  const meta = await caches.open(META_CACHE)
  const pointer = await meta.match(ACTIVE_CACHE_KEY)
  const name = pointer ? await pointer.text() : CACHE_NAME
  return caches.open(name.startsWith(CACHE_PREFIX) ? name : CACHE_NAME)
}

// Stage downloads within one total budget. Cache.addAll cannot be aborted, but
// it only owns the unpublished staging cache. A late completion must never
// publish READY/NEXT or activate the worker after the deadline.
async function installDownloads(cache) {
  const controller = new AbortController()
  const signal = controller.signal
  let timer
  try {
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => {
        const error = new Error('ServGo offline asset download deadline exceeded')
        controller.abort(error)
        reject(error)
      }, INSTALL_DOWNLOAD_DEADLINE_MS)
    })
    const download = (async () => {
      await cache.addAll(PRECACHE)
      signal.throwIfAborted()
      const manifest = await fetch('/offline-assets.json', { cache: 'no-store', signal })
      if (!manifest.ok) throw new Error('Offline asset manifest unavailable')
      const assetPaths = await manifest.json()
      signal.throwIfAborted()
      if (!Array.isArray(assetPaths) || assetPaths.length === 0 ||
          !assetPaths.every((path) => typeof path === 'string' && publicStaticAsset(path)) ||
          !assetPaths.some((path) => /\.js$/i.test(path)) ||
          !assetPaths.some((path) => /\.css$/i.test(path))) {
        throw new Error('Invalid offline asset manifest')
      }
      await cache.addAll(assetPaths)
      signal.throwIfAborted()
    })()
    await Promise.race([download, deadline])
    signal.throwIfAborted()
  } finally {
    clearTimeout(timer)
  }
}

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const staging = CACHE_PREFIX + Date.now() + '-' + Math.random().toString(36).slice(2)
    try {
      const cache = await caches.open(staging)
      await installDownloads(cache)
      await cache.put(READY_KEY, new Response('ready'))
      const meta = await caches.open(META_CACHE)
      await meta.put(NEXT_CACHE_KEY, new Response(staging))
      await self.skipWaiting()
    } catch (error) {
      await caches.delete(staging)
      throw error
    }
  })())
})

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const names = await caches.keys()
    const meta = await caches.open(META_CACHE)
    const next = await meta.match(NEXT_CACHE_KEY)
    const staged = next ? await next.text() : ''
    if (!staged.startsWith(CACHE_PREFIX)) {
      // A storage eviction or unusual restart must not remove old offline data.
      await self.clients.claim()
      return
    }
    const cache = await caches.open(staged)
    if (!(await cache.match(READY_KEY)) || !(await cache.match('/index.html'))
        || !(await cache.match('/offline.html'))) {
      throw new Error('Incomplete ServGo offline cache: old cache preserved')
    }
    const oldPointer = await meta.match(ACTIVE_CACHE_KEY)
    const previous = oldPointer ? await oldPointer.text() : CACHE_NAME
    // Publish only the fully built cache after validation.
    await meta.put(ACTIVE_CACHE_KEY, new Response(staged))
    await meta.delete(NEXT_CACHE_KEY)
    await self.clients.claim()
    // Retain the previous complete generation for rollback; remove v2/v3
    // legacy private HTML caches and orphaned staging caches.
    await Promise.all(names
      .filter((name) => /^servgo-pwa-v\d+(?:-|$)/.test(name) &&
        name !== staged && name !== previous)
      .map((name) => caches.delete(name)))
  })())
})

self.addEventListener('fetch', (event) => {
  const request = event.request
  if (request.method !== 'GET') return

  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return

  if (request.mode === 'navigate') {
    // Always fetch live pages when online. Offline only: serve the prebuilt,
    // user-independent shell for BookingBot SPA routes. Never cache live HTML.
    event.respondWith(fetchNavigationWithDeadline(request)
      .catch(() => offlineNavigation(url.pathname)))
    return
  }

  // Do not intercept API requests or protected files. In particular:
  // /api, /admin, /workspace, /studio, /mail, /my, /attachments.
  if (request.cache === 'no-store' ||
      (!PUBLIC_ICONS.has(url.pathname) && !publicStaticAsset(url.pathname))) return

  let cacheWrite = Promise.resolve()
  const served = (async () => {
    let cache
    try {
      const result = await withCacheDeadline(async () => {
        const active = await activeOfflineCache()
        return { cache: active, cached: await active.match(request) }
      })
      cache = result.cache
      if (result.cached) return result.cached
    } catch (_) { /* Do not block a live asset when storage fails. */ }

    const response = await fetchWithHeaderDeadline(request, STATIC_DEADLINE_MS)
    if (cache && cacheableStaticResponse(response)) {
      try {
        const copy = response.clone()
        cacheWrite = withCacheDeadline(() => cache.put(request, copy)).catch(() => {})
      } catch (_) { /* A cache clone failure must not block live delivery. */ }
    }
    return response
  })()
  event.respondWith(served)
  event.waitUntil(served.then(() => cacheWrite, () => {}))
})

// Notification destinations are a small, read-only navigation contract.
// Same-origin alone is insufficient: logout, OAuth tickets, arbitrary API URLs
// and private resources must never be reached via a notification payload.
function notificationTarget(raw) {
  const fallback = new URL('/my', self.location.origin).href
  if (typeof raw !== 'string' || raw.length > 1024) return fallback
  try {
    const url = new URL(raw, self.location.origin)
    if (url.origin !== self.location.origin || url.username || url.password || url.hash) return fallback
    const path = url.pathname
    if (/^\/(?:rental\/)?b\/[A-Za-z0-9_-]{16,128}$/.test(path)) {
      return url.search ? fallback : url.href
    }
    const schemas = {
      '/my': [], '/mail': [], '/workspace/growth': [], '/master': ['date', 'booking_id'],
      '/admin/schedule': ['business_id', 'date', 'booking_id'],
      '/admin/prepayments': ['business_id', 'booking_id'],
    }
    const keys = schemas[path]
    if (!Array.isArray(keys)) return fallback
    if (!url.search) return url.href // Older notifications are still supported.
    const params = url.searchParams
    const received = [...params.keys()]
    if (received.length !== keys.length || keys.some(k => params.getAll(k).length !== 1)) return fallback
    for (const key of keys) {
      const value = params.get(key)
      if (key === 'date') {
        if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || Number(value.slice(0,4)) < 1000) return fallback
        const date = new Date(value + 'T00:00:00Z')
        if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0,10) !== value) return fallback
      } else if (!/^[1-9]\d{0,15}$/.test(value) || !Number.isSafeInteger(Number(value))) return fallback
    }
    // Canonical key order also makes exact-window reuse deterministic.
    url.search = keys.map(k => k + '=' + encodeURIComponent(params.get(k))).join('&')
    return url.href
  } catch { return fallback }
}

self.addEventListener('push', (event) => {
  let payload = {}
  try {
    const parsed = event.data ? event.data.json() : {}
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) payload = parsed
  } catch {
    payload = { body: event.data ? event.data.text() : '' }
  }
  const text = (value, fallback, limit) => typeof value === 'string' && value.trim()
    ? value.slice(0, limit) : fallback
  const url = notificationTarget(payload.url)
  const isPayment = payload.event_kind === 'prepayment_submitted' &&
    new URL(url).pathname === '/admin/prepayments'
  const options = {
    requireInteraction: isPayment,
    renotify: isPayment,
    body: text(payload.body, 'У вас есть обновление по записи', 500),
    icon: '/icon-192.png',
    tag: text(payload.tag, 'servgo', 180),
    data: { url },
  }
  event.waitUntil(Promise.all([
    self.registration.showNotification(text(payload.title, 'ServGo', 120), options),
    isPayment ? self.clients.matchAll({ type: 'window' }).then(clients => {
      for (const client of clients) {
        try {
          const current = new URL(client.url)
          if (current.origin === self.location.origin && /^\/admin(?:\/|$)/.test(current.pathname)) {
            client.postMessage({ type: 'servgo-prepayment-update' })
          }
        } catch { /* No private payload or cross-origin forwarding. */ }
      }
    }) : Promise.resolve(),
  ]))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const targetUrl = notificationTarget(event.notification?.data?.url)
  event.waitUntil((async () => {
    const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    // Only reuse an already matching screen. Never navigate an unrelated
    // window: it might contain a draft, voice recording or unsaved booking.
    for (const client of clients) {
      if (client.url === targetUrl && typeof client.focus === 'function') {
        try { await client.focus(); return } catch { /* Try another window. */ }
      }
    }
    if (typeof self.clients.openWindow === 'function') await self.clients.openWindow(targetUrl)
    // The browser/OS ultimately decides whether to open or reuse its app window.
  })())
})
