import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import ts from 'typescript'

function moduleFor(path, globals = {}) {
  const raw = readFileSync(new URL('../src/' + path, import.meta.url), 'utf8')
  const js = ts.transpileModule(raw, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const exports = {}
  vm.runInNewContext(js, { exports, AbortController, FormData, setTimeout, clearTimeout, ...globals })
  return exports
}

function timers() {
  let seq = 0
  const pending = new Map()
  return {
    setTimeout(fn, ms) { const id = ++seq; pending.set(id, { fn, ms }); return id },
    clearTimeout(id) { pending.delete(id) },
    fire() { const item = pending.entries().next().value; assert.ok(item); pending.delete(item[0]); item[1].fn() },
    delays() { return [...pending.values()].map(item => item.ms) },
  }
}

function pendingUntilAbort(signal) {
  return new Promise((_, reject) => {
    if (signal.aborted) reject(signal.reason)
    else signal.addEventListener('abort', () => reject(signal.reason), { once: true })
  })
}

test('deadline policy separates reads, mutations and slow voice/media requests', () => {
  const { requestTimeoutMs } = moduleFor('api/requestDeadline.ts')
  assert.equal(requestTimeoutMs('/admin/dashboard', 'GET'), 15000)
  assert.equal(requestTimeoutMs('/bookings', 'POST'), 60000)
  assert.equal(requestTimeoutMs('/admin/schedule/dispatch/confirm?business_id=1', 'POST'), 120000)
  assert.equal(requestTimeoutMs('/ai/chat', 'POST'), 120000)
  assert.equal(requestTimeoutMs('/bookings/1/receipt', 'POST', new FormData()), 120000)
})

test('deadline stays active through body consumption and is cleaned up', async () => {
  const clock = timers()
  const { withRequestDeadline } = moduleFor('api/requestDeadline.ts', clock)
  const pending = withRequestDeadline(50, false, undefined, async signal => {
    await Promise.resolve({ status: 200 })
    return pendingUntilAbort(signal)
  })
  await Promise.resolve()
  assert.deepEqual(clock.delays(), [50])
  clock.fire()
  await assert.rejects(pending, { name: 'RequestTimeoutError', mutation: false })
  assert.deepEqual(clock.delays(), [])
  assert.equal(await withRequestDeadline(50, false, undefined, async () => 42), 42)
  assert.deepEqual(clock.delays(), [])
})

test('caller cancellation is not a network timeout and pre-abort skips fetch', async () => {
  const clock = timers()
  const { withRequestDeadline } = moduleFor('api/requestDeadline.ts', clock)
  const caller = new AbortController()
  let calls = 0
  const work = signal => { calls++; return pendingUntilAbort(signal) }
  const pending = withRequestDeadline(50, false, caller.signal, work)
  caller.abort()
  await assert.rejects(pending, { name: 'AbortError' })
  await assert.rejects(withRequestDeadline(50, false, caller.signal, work), { name: 'AbortError' })
  assert.equal(calls, 1)
  assert.deepEqual(clock.delays(), [])
})

function apiHarness({ fetch, snapshot = null, offlineReadable = false, loadSnapshot, saveSnapshot }) {
  const clock = timers()
  let token = 'A'
  let loads = 0
  const events = []
  const deadline = moduleFor('api/requestDeadline.ts', clock)
  const offline = {
    canSaveOffline: () => offlineReadable,
    offlineAccessStamp: () => 'stamp',
    loadOfflineSnapshot: async () => { loads++; return loadSnapshot ? loadSnapshot() : snapshot },
    publishOfflineSnapshotUsed: () => events.push('snapshot'),
    saveOfflineSnapshot: async () => { if (saveSnapshot) await saveSnapshot() },
    invalidateOfflineAccess: async () => {},
  }
  const { api } = moduleFor('api/client.ts', {
    require(name) {
      if (name === './requestDeadline') return deadline
      if (name === '../utils/offlineStore') return offline
      throw Error(name)
    },
    fetch, localStorage: { getItem: () => token }, navigator: { onLine: true },
    window: { dispatchEvent: event => events.push(event.type) }, Event, console,
  })
  return { api, clock, events, loads: () => loads, switchAccount: () => { token = 'B' } }
}

test('timed-out eligible read may use only the authorized offline snapshot', async () => {
  const h = apiHarness({
    fetch: (_url, init) => pendingUntilAbort(init.signal),
    snapshot: { savedAt: 123, data: [{ id: 1 }] }, offlineReadable: true,
  })
  const pending = h.api.getAdminBookings('business_id=1')
  h.clock.fire()
  assert.deepEqual(await pending, [{ id: 1 }])
  assert.equal(h.loads(), 1)
  assert.ok(h.events.includes('snapshot'))
})

test('caller cancellation and HTTP 403 never fall back to a snapshot', async () => {
  const h = apiHarness({
    fetch: (_url, init) => pendingUntilAbort(init.signal),
    snapshot: { savedAt: 123, data: [{ id: 1 }] }, offlineReadable: true,
  })
  const controller = new AbortController()
  const pending = h.api.getAdminBookings('business_id=1', controller.signal)
  controller.abort()
  await assert.rejects(pending, { name: 'AbortError' })
  assert.equal(h.loads(), 0)
  assert.deepEqual(h.events, [])
  const denied = apiHarness({
    fetch: async () => ({ status: 403, ok: false, text: async () => 'denied' }),
    snapshot: { savedAt: 123, data: [{ id: 1 }] }, offlineReadable: true,
  })
  await assert.rejects(denied.api.getAdminBookings('business_id=1'), { status: 403 })
  assert.equal(denied.loads(), 0)
})

test('late non-cacheable response is rejected after account changes', async () => {
  let finish
  const h = apiHarness({ fetch: () => new Promise(resolve => { finish = resolve }) })
  const pending = h.api.getDashboard()
  h.switchAccount()
  finish({ status: 200, ok: true, json: async () => ({ today_bookings: 1 }) })
  await assert.rejects(pending, { name: 'ApiError', status: 0 })
})

test('mutation timeout sends exactly one request and reports unknown outcome', async () => {
  let calls = 0
  const h = apiHarness({ fetch: (_url, init) => { calls++; return pendingUntilAbort(init.signal) } })
  const pending = h.api.cancelBooking(123)
  h.clock.fire()
  await assert.rejects(pending, { name: 'RequestTimeoutError', mutation: true })
  assert.equal(calls, 1)
})

function queryHarness() {
  let state, dirty, cleanup, dependencies, effect
  const react = {
    useState(initial) {
      if (state === undefined) state = initial()
      return [state, update => {
        const next = typeof update === 'function' ? update(state) : update
        if (next !== state) { state = next; dirty = true }
      }]
    },
    useEffect(fn, deps) { effect = { fn, deps } },
  }
  const { useScopedQuery } = moduleFor('hooks/useScopedQuery.ts', { require: () => react })
  const requests = []
  const load = signal => new Promise((resolve, reject) => { requests.push({ signal, resolve, reject }) })
  function render(scope) {
    let output
    do { dirty = false; output = useScopedQuery(scope, load) } while (dirty)
    if (!dependencies || effect.deps.some((value, i) => value !== dependencies[i])) {
      cleanup?.()
      cleanup = effect.fn()
      dependencies = effect.deps
    }
    return output
  }
  return { render, requests }
}
async function settle() { for (let i = 0; i < 8; i++) await Promise.resolve() }

test('switching scopes aborts old request and never publishes old success', async () => {
  const h = queryHarness()
  assert.equal(h.render('A').status, 'loading')
  await settle()
  assert.equal(h.render('B').status, 'loading')
  await settle()
  assert.equal(h.requests[0].signal.aborted, true)
  h.requests[0].resolve('old A')
  h.requests[1].resolve('new B')
  await settle()
  assert.equal(h.render('B').data, 'new B')
  assert.equal(h.render('A').status, 'loading')
  await settle()
  h.requests[2].resolve('new A')
  await settle()
  assert.equal(h.render('A').data, 'new A')
})

test('A-B-A cannot display A’s previously settled result while reloading', async () => {
  const h = queryHarness()
  h.render('A')
  await settle()
  h.requests[0].resolve('old A')
  await settle()
  assert.equal(h.render('A').data, 'old A')
  assert.equal(h.render('B').status, 'loading')
  await settle()
  assert.equal(h.render('A').status, 'loading')
  await settle()
  assert.equal(h.requests[1].signal.aborted, true)
})

test('network failure is not an empty result; retry can return a genuine zero', async () => {
  const h = queryHarness()
  h.render('stats')
  await settle()
  h.requests[0].reject(new Error('offline'))
  await settle()
  const failed = h.render('stats')
  assert.equal(failed.status, 'error')
  assert.equal('data' in failed, false)
  failed.retry()
  assert.equal(h.render('stats').status, 'loading')
  await settle()
  h.requests[1].resolve(0)
  await settle()
  assert.equal(h.render('stats').status, 'success')
  assert.equal(h.render('stats').data, 0)
})

test('deadline rejects non-cooperative work and cancellation does not hang', async () => {
  const clock = timers()
  const { withRequestDeadline } = moduleFor('api/requestDeadline.ts', clock)
  const never = () => new Promise(() => {})
  const pending = withRequestDeadline(50, false, undefined, never)
  clock.fire()
  await assert.rejects(pending, { name: 'RequestTimeoutError' })
  const caller = new AbortController()
  const cancelled = withRequestDeadline(50, false, caller.signal, never)
  caller.abort()
  await assert.rejects(cancelled, { name: 'AbortError' })
  assert.deepEqual(clock.delays(), [])
})

test('stalled successful response body can use authorized offline data', async () => {
  const h = apiHarness({
    fetch: async (_url, init) => ({ status: 200, ok: true, json: () => pendingUntilAbort(init.signal) }),
    snapshot: { savedAt: 123, data: [{ id: 1 }] }, offlineReadable: true,
  })
  const pending = h.api.getAdminBookings('business_id=1')
  await settle()
  h.clock.fire()
  assert.deepEqual(await pending, [{ id: 1 }])
  assert.equal(h.loads(), 1)
  assert.ok(!h.events.includes('servgo-api-online'))
})

test('stalled HTTP 401 body preserves auth error, never uses offline data', async () => {
  const h = apiHarness({
    fetch: async () => ({ status: 401, ok: false, text: () => new Promise(() => {}) }),
    snapshot: { savedAt: 123, data: [{ id: 1 }] }, offlineReadable: true,
  })
  const pending = h.api.getAdminBookings('business_id=1')
  await settle()
  h.clock.fire()
  await assert.rejects(pending, { name: 'ApiError', status: 401 })
  assert.equal(h.loads(), 0)
})

test('stalled offline snapshot lookup has separate bounded deadline', async () => {
  const h = apiHarness({
    fetch: (_url, init) => pendingUntilAbort(init.signal),
    offlineReadable: true, loadSnapshot: () => new Promise(() => {}),
  })
  const pending = h.api.getAdminBookings('business_id=1')
  h.clock.fire()
  await settle()
  assert.deepEqual(h.clock.delays(), [2000])
  h.clock.fire()
  await assert.rejects(pending, { name: 'RequestTimeoutError', timeoutMs: 15000 })
})

test('stalled cache write does not hide valid network response', async () => {
  let notifySave
  const saveStarted = new Promise(resolve => { notifySave = resolve })
  const h = apiHarness({
    fetch: async () => ({ status: 200, ok: true, json: async () => [{ id: 2 }] }),
    offlineReadable: true, saveSnapshot: () => {
      notifySave()
      return new Promise(() => {})
    },
  })
  const pending = h.api.getAdminBookings('business_id=1')
  await saveStarted
  assert.deepEqual(h.clock.delays(), [2000])
  h.clock.fire()
  assert.deepEqual(await pending, [{ id: 2 }])
})

test('isolated HTTP 503 must not disable voice or other online workflows', async () => {
  const h = apiHarness({
    fetch: async () => ({ status: 503, ok: false, text: async () => 'temporarily unavailable' }),
  })
  await assert.rejects(h.api.prepaymentAttention(), { status: 503 })
  assert.ok(!h.events.includes('servgo-api-offline'))
  assert.ok(h.events.includes('servgo-api-online'))
})

test('gateway failure with a valid offline snapshot still reports offline use', async () => {
  const h = apiHarness({
    fetch: async () => ({ status: 503, ok: false, text: async () => 'temporarily unavailable' }),
    offlineReadable: true, snapshot: { savedAt: 123, data: [{ id: 1 }] },
  })
  assert.deepEqual(await h.api.getAdminBookings('business_id=1'), [{ id: 1 }])
  assert.ok(h.events.includes('servgo-api-offline'))
  assert.ok(h.events.includes('snapshot'))
  assert.ok(!h.events.includes('servgo-api-online'))
})


function mailEntryHarness(fetch) {
  const clock = timers()
  const deadline = moduleFor('api/requestDeadline.ts', clock)
  const trusted = moduleFor('utils/mailTicketUrl.ts', { URL })
  const { requestOwnerMailEntry, requestOwnerMailPermission } = moduleFor('utils/mailEntry.ts', {
    fetch,
    require(name) {
      if (name === '../api/requestDeadline') return deadline
      if (name === './mailTicketUrl') return trusted
      throw Error(name)
    },
  })
  return { requestOwnerMailEntry, requestOwnerMailPermission, clock }
}

test('Mail entry returns only a validated ticket and preserves authorization rejection', async () => {
  const url = 'https://servgo.ru/api/owner-mail/claim?ticket=abc'
  let calls = 0
  const h = mailEntryHarness(async (path, init) => {
    calls++
    assert.equal(path, '/api/owner-mail/entry')
    assert.equal(init.method, 'POST')
    assert.equal(init.cache, 'no-store')
    assert.equal(init.headers.Authorization, 'Bearer A')
    return { status: 200, ok: true, json: async () => ({ url }) }
  })
  const result = await h.requestOwnerMailEntry('A', true, new AbortController().signal)
  assert.equal(result.state, 'ready')
  assert.equal(result.url, url)
  assert.equal(calls, 1)
  for (const [status, expected] of [[401, 'login'], [403, 'denied'], [503, 'error']]) {
    const denied = mailEntryHarness(async () => ({ status, ok: false, json: () => { throw Error('must not read error body') } }))
    assert.equal((await denied.requestOwnerMailEntry('A', true, new AbortController().signal)).state, expected)
  }
  for (const bad of [null, {url: 42}, {url: 'https://evil.test/claim?ticket=x'}, {url: 'https://mail.servgo.ru/claim?ticket=x'}]) {
    const invalid = mailEntryHarness(async () => ({ status: 200, ok: true, json: async () => bad }))
    assert.equal((await invalid.requestOwnerMailEntry('A', true, new AbortController().signal)).state, 'error')
  }
})

test('Mail ticket timeout includes body consumption; a late response never returns a ticket', async () => {
  let signal, finish, calls = 0
  const h = mailEntryHarness(async (_path, init) => {
    signal = init.signal
    calls++
    return { status: 200, ok: true, json: () => new Promise(resolve => { finish = resolve }) }
  })
  const pending = h.requestOwnerMailEntry('A', true, new AbortController().signal)
  await settle()
  assert.deepEqual(h.clock.delays(), [60000])
  h.clock.fire()
  await assert.rejects(pending, { name: 'RequestTimeoutError', mutation: true })
  assert.equal(signal.aborted, true)
  finish({ url: 'https://servgo.ru/api/owner-mail/claim?ticket=late' })
  await settle()
  assert.equal(calls, 1)
  assert.deepEqual(h.clock.delays(), [])
})

test('leaving Mail entry or changing identity cancels the outstanding ticket request', async () => {
  let calls = 0, signal
  const h = mailEntryHarness((_path, init) => {
    calls++
    signal = init.signal
    return new Promise(() => {})
  })
  const caller = new AbortController()
  const pending = h.requestOwnerMailEntry('A', true, caller.signal)
  caller.abort()
  await assert.rejects(pending, {name: 'AbortError'})
  assert.equal(signal.aborted, true)
  await assert.rejects(h.requestOwnerMailEntry('A', true, caller.signal), {name: 'AbortError'})
  assert.equal(calls, 1)
  assert.deepEqual(h.clock.delays(), [])
})

test('Mail page guards navigation and cancels effect on cleanup and identity changes', () => {
  const source = readFileSync(new URL('../src/pages/client/OwnerMailPage.tsx', import.meta.url), 'utf8')
  assert.match(source, /if \(!current\(\)\) return\s+if \(result.state === 'ready'\) window.location.assign\(result.url\)/)
  assert.match(source, /token === localStorage.getItem\('token'\)/)
  assert.match(source, /localStorage.getItem\('servgoExplicitLogout'\) !== '1'/)
  assert.match(source, /addEventListener\('servgo-account-changed', invalidate\)/)
  assert.match(source, /return \(\) => \{\s+controller.abort\(\)/)
  assert.match(source, /void Promise.resolve\(\).then\(async \(\) => \{\s+if \(!current\(\)\) return/)
})


test('Mail permission requires exact server boolean and never follows redirects', async () => {
  for (const [status, payload, expected] of [[200,{allowed:true},true],[200,{allowed:'true'},false],[200,null,false],[200,{},false],[403,{allowed:true},false],[503,{allowed:true},false]]) {
    let calls=0
    const h=mailEntryHarness(async (path,init)=>{
      calls++
      assert.equal(path,'/api/owner-mail/permission')
      assert.equal(init.method,'GET')
      assert.equal(init.cache,'no-store')
      assert.equal(init.redirect,'error')
      assert.equal(init.headers.Authorization,'Bearer A')
      return {ok:status===200,status,json:async()=>payload}
    })
    assert.equal(await h.requestOwnerMailPermission('A',new AbortController().signal),expected)
    assert.equal(calls,1)
  }
})

test('Mail permission timeout covers a stalled response body and ignores a late grant', async () => {
  let signal, finish
  const h=mailEntryHarness(async (_path,init)=>{
    signal=init.signal
    return {ok:true,status:200,json:()=>new Promise(resolve=>{finish=resolve})}
  })
  const pending=h.requestOwnerMailPermission('A',new AbortController().signal)
  await settle()
  assert.deepEqual(h.clock.delays(),[15000])
  h.clock.fire()
  await assert.rejects(pending,{name:'RequestTimeoutError',mutation:false})
  assert.equal(signal.aborted,true)
  finish({allowed:true})
  await settle()
  assert.deepEqual(h.clock.delays(),[])
})
