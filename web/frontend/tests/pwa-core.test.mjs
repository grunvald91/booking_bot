import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
const script = readFileSync(new URL('../public/pwa-core.js', import.meta.url), 'utf8')
function harness({ origin = 'https://servgo.ru', standalone = false, telegram = false, controlled = false, framed = false, mobile = false } = {}) {
  const events = new Map(), swEvents = new Map(), calls = [], emitted = []
  const sw = { controller: controlled ? {} : null, register: async (...args) => { calls.push(args); return { update: async () => {} } },
    addEventListener: (name, fn) => swEvents.set(name, fn) }
  const window = { matchMedia: q => ({ matches: (standalone && q.includes('standalone')) || (mobile && q.includes('pointer: coarse')), addEventListener() {} }),
    Telegram: telegram ? { WebApp: { initData: 'present' } } : undefined,
    addEventListener: (name, fn) => events.set(name, fn), dispatchEvent: e => emitted.push(e) }
  window.top = framed ? {} : window
  const document = { readyState: 'loading', documentElement: { dataset: {} } }
  const context = { window, document, navigator: { serviceWorker: sw }, location: new URL(origin),
    CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail } } }
  runInNewContext(script, context)
  return { api: window.ServGoPWA, events, swEvents, calls, emitted, sw, context, document }
}
test('canonical root worker registers once, duplicate script is idempotent', async () => {
  const h = harness()
  runInNewContext(script, h.context)
  await Promise.all([h.api.register(), h.api.register()])
  assert.equal(h.calls.length, 1)
  assert.equal(h.calls[0][0], '/sw.js')
  assert.equal(h.calls[0][1].scope, '/')
})
test('legacy origin and embedded frames cannot register or install', async () => {
  for (const h of [harness({origin:'https://growth.servgo.ru'}), harness({framed:true})]) {
    assert.equal(await h.api.register(), null)
    assert.equal(h.events.has('beforeinstallprompt'), false)
    assert.equal(h.calls.length, 0)
  }
})
test('install prompt is single use and explicitly triggered', async () => {
  const h = harness()
  h.api.enableInstallPrompt()
  let prevented = 0, prompts = 0
  h.events.get('beforeinstallprompt')({ preventDefault() { prevented++ }, prompt: async () => { prompts++ }, userChoice: Promise.resolve({ outcome: 'accepted' }) })
  assert.equal(h.api.state().canInstall, true)
  assert.equal(prompts, 0)
  assert.equal(await h.api.install(), 'accepted')
  assert.equal(await h.api.install(), 'unavailable')
  assert.equal(prevented, 1)
  assert.equal(prompts, 1)
})
test('installed and Telegram modes do not intercept native install prompt', () => {
  for (const [options, mode] of [[{standalone:true}, 'installed'], [{telegram:true}, 'telegram']]) {
    const h = harness(options)
    h.api.enableInstallPrompt()
    h.events.get('beforeinstallprompt')({preventDefault() { throw Error('unexpected interception') }})
    assert.equal(h.api.state().mode, mode)
    assert.equal(h.api.state().canInstall, false)
  }
})
test('initial controller is not an update, replacement emits update state without reload', () => {
  const h = harness()
  h.sw.controller = {}
  h.swEvents.get('controllerchange')()
  assert.equal(h.api.state().updateAvailable, false)
  h.sw.controller = {}
  h.swEvents.get('controllerchange')()
  assert.equal(h.api.state().updateAvailable, true)
})
test('manifest preserves existing root identity and scope', () => {
  const m = JSON.parse(readFileSync(new URL('../public/manifest.webmanifest', import.meta.url)))
  assert.equal(m.id, '/')
  assert.equal(m.start_url, '/')
  assert.equal(m.scope, '/')
  assert.equal(m.display, 'standalone')
})

test('native install offer is preserved until shared UI opts in', () => {
  const h = harness()
  h.events.get('beforeinstallprompt')({ preventDefault() { throw Error('native prompt suppressed') } })
  assert.equal(h.api.state().canInstall, false)
})

test('shared settings API is present without automatically opening or navigating', () => {
  const h = harness({ controlled: true })
  assert.equal(typeof h.api.openSettings, 'function')
  assert.equal(h.api.openSettings(), false)
  assert.equal(h.api.state().eligible, true)
  assert.equal(harness({ framed: true }).api.state().eligible, false)
  assert.equal(harness({ telegram: true }).api.openSettings(), false)
})
test('concurrent update checks share registration and do not reload', async () => {
  const h = harness()
  const a = h.api.checkForUpdate(), b = h.api.checkForUpdate()
  assert.equal(a, b)
  assert.equal(await a, true)
  assert.equal(h.calls.length, 1)
})

test('mobile landing and explicit settings capture early, other routes retain native prompt', () => {
  for (const options of [{ mobile:true }, { origin:'https://servgo.ru/admin/settings' }, { origin:'https://servgo.ru/account' }]) {
    const h = harness(options)
    let prevented = false
    h.events.get('beforeinstallprompt')({ preventDefault() { prevented = true } })
    assert.equal(prevented, true)
    assert.equal(h.api.state().canInstall, true)
  }
  const h = harness({ origin:'https://servgo.ru/studio/products/test', mobile:true })
  h.events.get('beforeinstallprompt')({ preventDefault() { throw Error('native prompt suppressed') } })
  assert.equal(h.api.state().canInstall, false)
})

test('mobile install capture is not enabled for Telegram, framed or installed contexts', () => {
  for (const opts of [{mobile:true, telegram:true}, {mobile:true, standalone:true}]) {
    const h = harness(opts)
    h.events.get('beforeinstallprompt')({ preventDefault() { throw Error('unexpected capture') } })
    assert.equal(h.api.state().canInstall, false)
  }
  assert.equal(harness({mobile:true, framed:true}).events.has('beforeinstallprompt'), false)
})
