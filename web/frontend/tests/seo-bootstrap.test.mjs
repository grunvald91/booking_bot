/** Regression checks for the synchronous, route-specific canonical bootstrap.
 * Run: node --test tests/seo-bootstrap.test.mjs
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8')
const match = html.match(/<script id="seo-route-bootstrap">([\s\S]*?)<\/script>/)
assert.ok(match, 'route-aware SEO script must be embedded in the HTML head')
const entryTag = html.match(/<script\b[^>]*\btype="module"[^>]*\bsrc="\/src\/main\.tsx"[^>]*>/)
assert.ok(entryTag, 'React module entry must exist')
assert.ok(html.indexOf('id="seo-route-bootstrap"') < entryTag.index,
  'canonical must be set before React loads')

function bootstrap(pathname) {
  const elements = []
  const robots = {
    content: 'index, follow',
    setAttribute(name, value) {
      if (name === 'content') this.content = value
    },
  }
  const document = {
    head: {
      querySelector(selector) {
        return selector === 'meta[name="robots"]' ? robots : null
      },
      appendChild(element) { elements.push(element) },
    },
    createElement(tagName) {
      return {
        tagName,
        attributes: {},
        setAttribute(name, value) { this.attributes[name] = value },
      }
    },
  }
  vm.runInNewContext(match[1], { document, window: { location: { pathname } } },
    { timeout: 500 })
  const canonical = elements.find(el => el.rel === 'canonical')
  const ogUrl = elements.find(el => el.attributes?.property === 'og:url')
  return { robots: robots.content, canonical: canonical?.href, ogUrl: ogUrl?.attributes?.content }
}

for (const [path, expected] of [
  ['/', 'https://servgo.ru/'],
  ['/business/42', 'https://servgo.ru/business/42'],
  ['/business/42/', 'https://servgo.ru/business/42'],
  ['/business/00042', 'https://servgo.ru/business/42'],
  ['/business/42/blog', 'https://servgo.ru/business/42/blog'],
  ['/business/00042/blog/', 'https://servgo.ru/business/42/blog'],
  ['/business/42/blog/article-slug', 'https://servgo.ru/business/42/blog/article-slug'],
]) {
  test(`canonical for ${path}`, () => {
    const result = bootstrap(path)
    assert.equal(result.canonical, expected)
    assert.equal(result.ogUrl, expected)
    assert.equal(result.robots, 'index, follow')
  })
}

for (const path of [
  '/business/0', '/business/unknown', '/business/999999999999999999999999',
  '/business/42/blog/sitemap.xml', '/business/42/blog/INVALID', '/book/42', '/admin', '/studio',
]) {
  test(`no premature index of SPA fallback on ${path}`, () => {
    const result = bootstrap(path)
    assert.equal(result.canonical, undefined)
    assert.equal(result.robots, 'noindex, follow')
  })
}


// The recovery bootstrap is deliberately inline and independent of React.
const recovery = html.match(/<script id="sg-boot-recovery">([\s\S]*?)<\/script>/)
assert.ok(recovery)
function boot({path = '/admin/schedule', search = '', offline = false, blockedStorage = false,
  memory = new Map(), readyState = 'complete', confirm = true} = {}) {
  const events = new Map(), docEvents = new Map(), navigations = []
  const panel = {hidden:true}, button = {addEventListener() {}}
  let watchdog, cleared = false
  const location = new URL('https://servgo.test' + path + search)
  location.replace = url => navigations.push(url)
  const document = {readyState,
    getElementById: id => id === 'sg-boot-recovery-panel' ? panel : button,
    addEventListener: (type, fn) => docEvents.set(type, fn)}
  const window = {addEventListener: (type,fn) => events.set(type,fn), confirm: () => confirm}
  const sessionStorage = {
    getItem: key => { if(blockedStorage) throw Error('disabled'); return memory.get(key) || null },
    setItem: (key,value) => memory.set(key,value),
    removeItem: key => memory.delete(key),
  }
  vm.runInNewContext(recovery[1], {window,document,location,navigator:{onLine:!offline},
    sessionStorage,URL,setTimeout: fn => {watchdog=fn;return 1},
    clearTimeout: () => {cleared=true}})
  return {events,docEvents,panel,navigations,memory,watchdog,cleared:()=>cleared,
    fail: (src='/assets/index-abc.js') => events.get('error')({target:{tagName:'SCRIPT',type:'module',src}})}
}
test('entry module failure gets exactly one automatic navigation across reloads',()=>{
  const first=boot()
  first.fail()
  first.fail()
  assert.equal(first.navigations.length,1)
  const next=boot({memory:first.memory})
  next.fail()
  assert.equal(next.navigations.length,0)
  assert.equal(next.panel.hidden,false)
  next.events.get('servgo:app-ready')()
  assert.equal(next.panel.hidden,true)
  assert.equal(next.memory.size,0)
  assert.equal(next.cleared(),true)
})
test('no automatic navigation when offline, storage unavailable, or URL contains a callback/form',()=>{
  for (const options of [{offline:true},{blockedStorage:true},{path:'/login/yandex'},
    {path:'/book/42'},{path:'/admin',search:'?booking_id=1'},{path:'/logout'}]) {
    const h=boot(options)
    h.fail()
    assert.equal(h.navigations.length,0)
    assert.equal(h.panel.hidden,false)
  }
})
test('after app code starts, errors and watchdog never navigate automatically',()=>{
  const h=boot()
  h.events.get('servgo:app-starting')()
  h.fail()
  assert.equal(h.navigations.length,0)
  assert.equal(h.panel.hidden,false)
  const delayed=boot()
  delayed.watchdog()
  assert.equal(delayed.panel.hidden,false)
  assert.equal(delayed.navigations.length,0)
  delayed.events.get('servgo:app-ready')()
  assert.equal(delayed.panel.hidden,true)
})
test('unrelated external or non-module script failure cannot trigger a retry',()=>{
  const h=boot()
  h.fail('https://example.test/assets/index-abc.js')
  h.events.get('error')({target:{tagName:'SCRIPT',type:'text/javascript',src:'/pwa-core.js'}})
  assert.equal(h.navigations.length,0)
  assert.equal(h.panel.hidden,true)
  h.events.get('servgo:app-ready')()
  h.fail()
  assert.equal(h.navigations.length,0)
})

test('watchdog and refresh work even when module loading delays DOMContentLoaded',()=>{
  const h=boot({readyState:'loading'})
  h.watchdog()
  assert.equal(h.panel.hidden,false)
  h.docEvents.get('click')({target:{id:'sg-boot-refresh'}})
  assert.equal(h.navigations.length,1)
  const cancelled=boot({readyState:'loading',confirm:false})
  cancelled.watchdog()
  cancelled.docEvents.get('click')({target:{id:'sg-boot-refresh'}})
  assert.equal(cancelled.navigations.length,0)
})
