/* Regression tests for a single ServGo origin. Uses only Node's built-in test runner. */
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'

const script = readFileSync(new URL('../public/sw.js', import.meta.url), 'utf8')
const offline = readFileSync(new URL('../public/offline.html', import.meta.url), 'utf8')
const ORIGIN = 'https://servgo.ru'

function response(body, type = 'text/plain', headers = {}) {
  const value = new Response(body, { headers: { 'Content-Type': type, ...headers } })
  // A same-origin fetch returns 'basic'; Response() constructed in Node is 'default'.
  Object.defineProperty(value, 'type', { value: 'basic' })
  return value
}

function createHarness(network = async () => response('live'), { failBundle = false, windows = [], clock = { setTimeout, clearTimeout }, installAssetHook, manifestHook } = {}) {
  const listeners = new Map()
  const entries = new Map()
  const networkRequests = []
  const opened = []
  const notifications = []
  let skippedWaiting = false
  let failNextBundle = failBundle
  const key = (request) => new URL(typeof request === 'string' ? request : request.url, ORIGIN).href

  function makeCache() {
    const items = new Map()
    return {
      items,
      async addAll(paths) {
        if (installAssetHook) await installAssetHook(paths)
        if (failNextBundle && paths.some(path => String(path).endsWith('.js'))) {
          // Emulate Cache.addAll partially writing before the network fails.
          items.set(key(paths[0]), response('partial download'))
          throw Error('Simulated offline bundle download failure')
        }
        for (const path of paths) {
          items.set(key(path), path === '/offline.html'
            ? response(offline, 'text/html')
            : response('public asset'))
        }
      },
      async match(request) { return items.get(key(request))?.clone() },
      async put(request, value) { items.set(key(request), value.clone()) },
      async delete(request) { return items.delete(key(request)) },
    }
  }

  const caches = {
    async open(name) {
      if (!entries.has(name)) entries.set(name, makeCache())
      return entries.get(name)
    },
    async keys() { return [...entries.keys()] },
    async delete(name) { return entries.delete(name) },
  }

  const clients = {
    claim: async () => undefined,
    matchAll: async () => windows,
    openWindow: async (url) => { opened.push(url); return undefined },
  }

  const self = {
    location: { origin: ORIGIN },
    addEventListener(name, handler) { listeners.set(name, handler) },
    skipWaiting: async () => { skippedWaiting = true },
    clients,
    registration: { showNotification: async (...args) => { notifications.push(args) } },
  }

  const fetch = async (request, options) => {
    networkRequests.push(request)
    if (request === '/offline-assets.json') {
      if (manifestHook) return manifestHook(options)
      return new Response(JSON.stringify(['/assets/app-123.js', '/assets/app-123.css']), {
        headers: { 'Content-Type': 'application/json' },
      })
    }
    return network(request, options)
  }

  runInNewContext(script, { self, caches, fetch, URL, Response, AbortController,
    setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout })

  function dispatch(name, data = {}) {
    const waits = []
    const event = {
      ...data,
      waitUntil(promise) { waits.push(promise) },
      respondWith(promise) { this.response = Promise.resolve(promise) },
    }
    const handler = listeners.get(name)
    assert.ok(handler, 'no ' + name + ' handler')
    handler(event)
    return { event, done: Promise.all(waits) }
  }

  async function request(path, { method = 'GET', mode = 'navigate', cache = 'default' } = {}) {
    const request = { url: new URL(path, ORIGIN).href, method, mode, cache }
    const fired = dispatch('fetch', { request })
    return fired.event.response ? fired.event.response : null
  }

  async function activeCacheName() {
    const meta = await caches.open('servgo-pwa-cache-meta')
    const pointer = await meta.match('/__servgo-active-cache__')
    return pointer ? pointer.text() : 'servgo-pwa-v4'
  }
  return {
    dispatch, request, caches, entries, networkRequests, self, opened, notifications,
    hasActivatedNewWorker: () => skippedWaiting,
    setFailBundle: value => { failNextBundle = value },
    activeCacheName,
    activeCache: async () => caches.open(await activeCacheName()),
  }
}

test('upgrading v2 clears its cached private HTML but leaves unrelated caches untouched', async () => {
  const h = createHarness()
  const legacy = await h.caches.open('servgo-pwa-v2')
  await legacy.put('/index.html', response('<strong>Private account</strong>', 'text/html'))
  await h.caches.open('unrelated-app-cache')

  await h.dispatch('install').done
  await h.dispatch('activate').done

  const cacheNames = await h.caches.keys()
  assert.ok(cacheNames.includes('unrelated-app-cache'))
  assert.ok(cacheNames.includes('servgo-pwa-cache-meta'))
  assert.equal(cacheNames.filter(n => n.startsWith('servgo-pwa-v4-install-')).length, 1)
  assert.ok(!cacheNames.includes('servgo-pwa-v2'), 'legacy private HTML must be removed')
  const fresh = await h.activeCache()
  assert.ok((await fresh.match('/offline.html'))?.ok)
  assert.ok(await fresh.match('/index.html'), 'static PWA shell must exist for cold offline launch')
  assert.equal(await fresh.match('/'), undefined)
})

test('SW v4 does not activate when any required JS or CSS asset cannot be precached', async () => {
  const h = createHarness(undefined, { failBundle: true })
  await assert.rejects(h.dispatch('install').done, /Simulated offline bundle download failure/)
  assert.equal(h.hasActivatedNewWorker(), false)
})

test('failed update never damages the currently active offline cache', async () => {
  const h = createHarness()
  await h.dispatch('install').done
  await h.dispatch('activate').done
  const previousName = await h.activeCacheName()
  const previousCache = await h.activeCache()
  const oldShell = await (await previousCache.match('/index.html')).text()

  h.setFailBundle(true)
  await assert.rejects(h.dispatch('install').done, /Simulated offline bundle download failure/)
  assert.equal(await h.activeCacheName(), previousName)
  assert.equal(await (await previousCache.match('/index.html')).text(), oldShell)
  assert.equal(
    (await h.caches.keys()).filter(name => name.startsWith('servgo-pwa-v4-install-')).length,
    1,
    'failed staging cache must be removed'
  )
})

test('successful update keeps the old cache until activation and retains rollback generation', async () => {
  const h = createHarness()
  await h.dispatch('install').done
  await h.dispatch('activate').done
  const firstName = await h.activeCacheName()
  await h.dispatch('install').done
  assert.equal(await h.activeCacheName(), firstName, 'install must not switch active cache')
  await h.dispatch('activate').done
  assert.notEqual(await h.activeCacheName(), firstName)
  assert.ok((await h.caches.keys()).includes(firstName), 'keep previous complete generation')
})

test('online navigation is network-first, including private Mail and Growth pages', async () => {
  const h = createHarness(async () => response('<secret>PRIVATE</secret>', 'text/html', {
    'Cache-Control': 'private, no-store',
  }))
  await h.dispatch('install').done
  await h.dispatch('activate').done

  for (const path of ['/', '/admin', '/my', '/workspace/mail/inbox',
    '/workspace/growth/studio', '/studio/team', '/mail']) {
    const served = await h.request(path)
    assert.match(await served.text(), /PRIVATE/)
  }
  const fresh = await h.activeCache()
  assert.equal(fresh.items.size, 10, 'seven static assets, two hashed bundles and an install marker only')
  assert.ok(await fresh.match('/index.html'))
  assert.equal(h.networkRequests.length, 8, 'seven navigations and offline asset manifest request')
})

test('offline navigation shows a neutral page, not a cached authenticated SPA shell', async () => {
  const h = createHarness(async () => { throw Error('offline') })
  await h.dispatch('install').done
  await h.dispatch('activate').done
  const served = await h.request('/workspace/mail/inbox')
  const text = await served.text()
  assert.match(text, /Нет соединения с ServGo/)
  assert.doesNotMatch(text, /Private account|<secret>|Authorization/)
})

test('offline booking screens use the static shell, not saved personal HTML', async () => {
  const h = createHarness(async () => { throw Error('offline') })
  await h.dispatch('install').done
  await h.dispatch('activate').done
  for (const url of ['/admin/schedule', '/my', '/master', '/account', '/']) {
    const page = await h.request(url)
    assert.equal(await page.text(), 'public asset')
  }
  for (const url of ['/studio/team', '/workspace/growth', '/workspace/mail/inbox', '/mail']) {
    const page = await h.request(url)
    assert.match(await page.text(), /Нет соединения с ServGo/)
  }
  const cache = await h.activeCache()
  assert.equal(await cache.match('/admin/schedule'), undefined)
  assert.equal(await cache.match('/my'), undefined)
})

test('no interception for API requests, private resources or third-party URLs', async () => {
  const h = createHarness()
  const paths = ['/api/owner-mail/inbox', '/workspace/mail/attachments/private.png',
    '/studio/assets/private.css', '/admin/customer/photo.png', 'https://other.example/asset.js']
  for (const path of paths) {
    assert.equal(await h.request(path, { mode: 'cors' }), null)
  }
  assert.equal(await h.request('/api/owner-mail/inbox', { method: 'POST' }), null)
  assert.equal(h.networkRequests.length, 0)
})

test('only public static assets are runtime-cached; private or HTML responses never are', async () => {
  const h = createHarness(async (req) => {
    if (req.url.endsWith('/assets/index-abcdef123456.js')) {
      return response('compiled code', 'application/javascript')
    }
    if (req.url.endsWith('/assets/redirect-abcdef123456.js')) {
      return response('<html>Login</html>', 'text/html')
    }
    return response('sensitive', 'text/plain', { 'Cache-Control': 'private' })
  })
  await h.dispatch('install').done
  await h.dispatch('activate').done

  assert.equal(await (await h.request('/assets/index-abcdef123456.js', { mode: 'cors' })).text(), 'compiled code')
  assert.equal(await (await h.request('/assets/index-abcdef123456.js', { mode: 'cors' })).text(), 'compiled code')
  assert.equal(h.networkRequests.length, 2, 'one manifest fetch and one uncached asset fetch')

  await h.request('/assets/redirect-abcdef123456.js', { mode: 'cors' })
  await h.request('/assets/private-abcdef123456.js', { mode: 'cors' })
  const cache = await h.activeCache()
  assert.ok(await cache.match('/assets/index-abcdef123456.js'))
  assert.equal(await cache.match('/assets/redirect-abcdef123456.js'), undefined)
  assert.equal(await cache.match('/assets/private-abcdef123456.js'), undefined)
})

test('push notification target cannot navigate the installed app to an untrusted origin', async () => {
  const h = createHarness()
  const notification = { data: { url: 'https://external.example/phish' }, close() {} }
  await h.dispatch('notificationclick', { notification }).done
  assert.deepEqual(h.opened, [ORIGIN + '/my'])
})

test('notification routes reject unsafe same-origin endpoints and malformed query parameters', async () => {
  const bad = ['/logout','/studio/sso?t=secret','/api/owner-mail/workspace/logout',
    '/my?next=https://evil.example','/admin/schedule?business_id=1&date=2026-02-31&booking_id=2',
    '/admin/prepayments?business_id=1&booking_id=2&booking_id=3',
    '/admin/prepayments?business_id=1&booking_id=9007199254740992',
    'https://u@servgo.ru/my','/my#x','/b/a%2Fb','javascript:alert(1)']
  for (const url of bad) {
    const h = createHarness()
    await h.dispatch('notificationclick',{notification:{data:{url},close(){}}}).done
    assert.deepEqual(h.opened,[ORIGIN+'/my'],url)
  }
})
test('notification opens exact target without replacing a working client', async () => {
  let navigated=0, focused=0
  const target=ORIGIN+'/admin/schedule?business_id=3&date=2026-12-01&booking_id=42'
  const working={url:ORIGIN+'/studio/products/example/create',navigate(){navigated++},focus(){focused++}}
  const h=createHarness(undefined,{windows:[working]})
  await h.dispatch('notificationclick',{notification:{data:{url:target},close(){}}}).done
  assert.deepEqual(h.opened,[target])
  assert.equal(navigated,0)
  assert.equal(focused,0)
  const exact={url:target,focus:async()=>{focused++}}
  const h2=createHarness(undefined,{windows:[working,exact]})
  await h2.dispatch('notificationclick',{notification:{data:{url:target},close(){}}}).done
  assert.equal(focused,1)
  assert.deepEqual(h2.opened,[])
})
test('legacy client tokens and exact role-specific destinations survive', async () => {
  for (const url of ['/b/12345678-1234-1234-1234-123456789abc','/master?date=2026-12-01&booking_id=42',
    '/admin/prepayments?business_id=3&booking_id=42','/admin/schedule','/my']) {
    const h=createHarness()
    await h.dispatch('notificationclick',{notification:{data:{url},close(){}}}).done
    assert.deepEqual(h.opened,[ORIGIN+url])
  }
})
test('null payload is safe and prepayment wake-up carries no booking data', async () => {
  const messages=[]
  const h=createHarness(undefined,{windows:[
    {url:ORIGIN+'/admin/schedule',postMessage:m=>messages.push(m)},
    {url:ORIGIN+'/my',postMessage(){throw Error('wrong audience')}}]})
  await h.dispatch('push',{data:{json:()=>null}}).done
  assert.equal(h.notifications[0][0],'ServGo')
  await h.dispatch('push',{data:{json:()=>({event_kind:'prepayment_submitted',
    url:'/admin/prepayments?business_id=3&booking_id=42',booking_id:42})}}).done
  assert.equal(messages.length,1)
  assert.equal(messages[0].type,'servgo-prepayment-update')
  assert.deepEqual(Object.keys(messages[0]),['type'])
  assert.equal(h.notifications[1][1].requireInteraction,true)
})


test('mail notifications use only the authenticated canonical entry, never mailbox APIs or tickets', async () => {
  for (const [url, expected] of [
    ['/mail','/mail'],
    ['/mail?ticket=secret','/my'],
    ['/api/owner-mail/workspace/mailbox','/my'],
    ['/api/owner-mail/claim?ticket=secret','/my'],
    ['https://mail.servgo.ru/','/my'],
  ]) {
    const h=createHarness()
    await h.dispatch('notificationclick',{notification:{data:{url},close(){}}}).done
    assert.deepEqual(h.opened,[ORIGIN+expected])
  }
})

test('Studio notification uses only the canonical authenticated workspace', async () => {
  for (const [url, expected] of [
    ['/workspace/growth','/workspace/growth'],
    ['/workspace/growth?product_id=private','/my'],
    ['/workspace/growth#private','/my'],
    ['/studio/sso?t=secret','/my'],
    ['/studio/products/private','/my'],
    ['https://growth.servgo.ru/','/my'],
  ]) {
    const h=createHarness()
    await h.dispatch('notificationclick',{notification:{data:{url},close(){}}}).done
    assert.deepEqual(h.opened,[ORIGIN+expected])
  }
})


function manualClock() {
  let id = 0
  const timers = new Map()
  return {
    setTimeout(fn, ms) { timers.set(++id, { fn, ms }); return id },
    clearTimeout(id) { timers.delete(id) },
    delays() { return [...timers.values()].map(item => item.ms) },
    expire() { for (const [id, item] of [...timers]) { timers.delete(id); item.fn() } },
  }
}

test('stalled navigation preserves original request, falls back and recovers on next request', async () => {
  const clock = manualClock()
  let online = false
  let lateResponse
  let discarded = 0
  const h = createHarness(async (_request, options) => {
    assert.equal(options, undefined, 'do not alter navigation Request metadata')
    if (online) return response('new live page', 'text/html')
    return new Promise(resolve => { lateResponse = resolve })
  }, { clock })
  await h.dispatch('install').done
  await h.dispatch('activate').done
  const before = h.networkRequests.length
  for (const [path, expected] of [['/admin/schedule', /public asset/], ['/studio/team', /Нет соединения с ServGo/]]) {
    const pending = h.request(path)
    assert.deepEqual(clock.delays(), [15000])
    clock.expire()
    assert.match(await (await pending).text(), expected)
    lateResponse({ body: { cancel: async () => { discarded++ } } })
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(clock.delays(), [])
  }
  assert.equal(discarded, 2)
  assert.equal(h.networkRequests.length, before + 2, 'no automatic retries')
  online = true
  assert.equal(await (await h.request('/studio/team')).text(), 'new live page')
  assert.deepEqual(clock.delays(), [], 'successful request clears deadline')
  assert.equal(await (await h.activeCache()).match('/studio/team'), undefined)
})

test('navigation preserves actual HTTP errors and never substitutes an offline page for 401/503', async () => {
  const clock = manualClock()
  for (const status of [401, 403, 503]) {
    const h = createHarness(async () => new Response('server response', { status }), { clock })
    const served = await h.request('/admin')
    assert.equal(served.status, status)
    assert.equal(await served.text(), 'server response')
    assert.deepEqual(clock.delays(), [])
  }
})

test('navigation with unavailable offline cache still returns a neutral 503', async () => {
  const h = createHarness(async () => { throw Error('offline') })
  h.caches.open = async () => { throw Error('cache storage unavailable') }
  const served = await h.request('/studio/team')
  assert.equal(served.status, 503)
  assert.equal(served.headers.get('cache-control'), 'no-store')
  assert.match(await served.text(), /нет соединения/)
})

test('uncached public asset aborts on deadline, cached assets remain available without network', async () => {
  const clock = manualClock()
  let started
  const ready = new Promise(resolve => { started = resolve })
  let signal
  const h = createHarness(async (_request, options) => {
    signal = options.signal
    started()
    return new Promise(() => {})
  }, { clock })
  await h.dispatch('install').done
  await h.dispatch('activate').done
  const before = h.networkRequests.length
  assert.equal(await (await h.request('/assets/app-123.js', { mode: 'cors' })).text(), 'public asset')
  assert.equal(h.networkRequests.length, before)
  const pending = h.request('/assets/missing.js', { mode: 'cors' })
  await ready
  assert.deepEqual(clock.delays(), [15000])
  clock.expire()
  await assert.rejects(pending, /deadline exceeded/)
  assert.equal(signal.aborted, true)
  assert.equal(await (await h.activeCache()).match('/assets/missing.js'), undefined)
  assert.deepEqual(clock.delays(), [])
})


test('stalled install bundle never publishes a late update and keeps active cache', async () => {
  const clock = manualClock()
  let stall = false, finish
  const h = createHarness(undefined, { clock, installAssetHook: async paths => {
    if (stall && paths.includes('/assets/app-123.js')) {
      await new Promise(resolve => { finish = resolve })
    }
  } })
  await h.dispatch('install').done
  await h.dispatch('activate').done
  const previous = await h.activeCacheName()
  stall = true
  const failed = h.dispatch('install').done
  while (!finish) await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(clock.delays(), [60000])
  clock.expire()
  await assert.rejects(failed, /offline asset download deadline exceeded/)
  assert.equal(await h.activeCacheName(), previous)
  const meta = await h.caches.open('servgo-pwa-cache-meta')
  assert.equal(await meta.match('/__servgo-next-cache__'), undefined)
  finish()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(await meta.match('/__servgo-next-cache__'), undefined)
  assert.equal((await h.caches.keys()).filter(name => name.startsWith('servgo-pwa-v4-install-')).length, 1)
  assert.ok(await (await h.activeCache()).match('/index.html'))
  assert.deepEqual(clock.delays(), [])
})

test('stalled manifest body aborts the install and cannot activate after a late response', async () => {
  const clock = manualClock()
  let signal, finish
  const h = createHarness(undefined, { clock, manifestHook: async options => {
    signal = options.signal
    return { ok: true, json: () => new Promise(resolve => { finish = resolve }) }
  } })
  const failed = h.dispatch('install').done
  while (!finish) await new Promise(resolve => setImmediate(resolve))
  clock.expire()
  await assert.rejects(failed, /offline asset download deadline exceeded/)
  assert.equal(signal.aborted, true)
  finish(['/assets/app-123.js', '/assets/app-123.css'])
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(h.hasActivatedNewWorker(), false)
  assert.equal((await h.caches.keys()).some(name => name.startsWith('servgo-pwa-v4-install-')), false)
  assert.deepEqual(clock.delays(), [])
})


test('cache failure never blocks a live public asset', async () => {
  const h = createHarness(async () => response('live asset', 'application/javascript'))
  h.caches.open = async () => { throw Error('Cache unavailable') }
  assert.equal(await (await h.request('/assets/new.js', { mode: 'cors' })).text(), 'live asset')
})

test('stalled cache read falls back to live public network', async () => {
  const clock = manualClock()
  const h = createHarness(async () => response('fresh', 'application/javascript'), { clock })
  h.caches.open = () => new Promise(() => {})
  const waiting = h.request('/assets/new.js', { mode: 'cors' })
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(clock.delays(), [2000])
  clock.expire()
  assert.equal(await (await waiting).text(), 'fresh')
  assert.deepEqual(clock.delays(), [])
})

test('stalled offline cache returns neutral 503 rather than hanging navigation', async () => {
  const clock = manualClock()
  const h = createHarness(async () => { throw Error('offline') }, { clock })
  h.caches.open = () => new Promise(() => {})
  const waiting = h.request('/my')
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(clock.delays(), [2000])
  clock.expire()
  const page = await waiting
  assert.equal(page.status, 503)
  assert.equal(page.headers.get('cache-control'), 'no-store')
})

test('stalled runtime cache write does not delay a successful public asset response', async () => {
  const clock = manualClock()
  const h = createHarness(async () => response('live code', 'application/javascript'), { clock })
  await h.dispatch('install').done
  await h.dispatch('activate').done
  const cache = await h.activeCache()
  cache.put = () => new Promise(() => {})
  const { event, done } = h.dispatch('fetch', { request: {
    url: ORIGIN + '/assets/new.js', method: 'GET', mode: 'cors', cache: 'default',
  } })
  assert.equal(await (await event.response).text(), 'live code')
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(clock.delays(), [2000])
  clock.expire()
  await done
  assert.deepEqual(clock.delays(), [])
})
