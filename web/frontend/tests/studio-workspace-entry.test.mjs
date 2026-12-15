import { readFileSync } from 'node:fs'
import test from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import ts from 'typescript'

const root = new URL('../src/', import.meta.url)
const ticketSource = readFileSync(new URL('hooks/useStudioTicket.ts', root), 'utf8')
const urlSource = readFileSync(new URL('utils/studioTicketUrl.ts', root), 'utf8')
const js = urlSource.replace('raw: string', 'raw').replace('): boolean', ')')
const { isTrustedStudioTicketUrl } = await import('data:text/javascript,' + encodeURIComponent(js))

test('accepts only fixed trusted one-time Studio ticket destinations', () => {
  assert.equal(isTrustedStudioTicketUrl('https://growth.servgo.ru/studio/sso?t=a.b_c-9'), false)
  assert.equal(isTrustedStudioTicketUrl('https://servgo.ru/studio/sso?t=a.b_c-9'), true)
  for (const bad of [
    'http://servgo.ru/studio/sso?t=abc',
    'https://servgo.ru.evil.example/studio/sso?t=abc',
    'https://servgo.ru@evil.example/studio/sso?t=abc',
    'https://user@servgo.ru/studio/sso?t=abc',
    'https://mail.servgo.ru/studio/sso?t=abc',
    'https://servgo.ru/studio/login?t=abc',
    'https://servgo.ru/studio/sso?next=https://evil.example&t=abc',
    'https://servgo.ru/studio/sso?t=abc&t=def',
    'https://servgo.ru/studio/sso?t=abc#next',
    'https://servgo.ru/studio/sso',
    '/studio/sso?t=abc',
  ]) assert.equal(isTrustedStudioTicketUrl(bad), false, bad)
})

test('PWA Growth entry issues fresh ticket, not an unauthenticated /studio redirect', () => {
  const app = readFileSync(new URL('App.tsx', root), 'utf8')
  const entry = readFileSync(new URL('components/StudioEntry.tsx', root), 'utf8')
  const screen = readFileSync(new URL('pages/client/GrowthWorkspacePage.tsx', root), 'utf8')
  assert.match(app, /path="\/workspace\/growth" element=\{<AdminRoute/)
  assert.match(screen, /<Navigate to="\/workspace\/studio-entry" replace/)
  assert.match(screen, /<AdminShell title="AI Growth OS"/)
  assert.doesNotMatch(screen, /<ClientShell/)
  assert.match(entry, /api\.studioTicket\(id, signal\)/)
  assert.match(entry, /useStudioTicket\(/)
  assert.match(ticketSource, /window\.location\.assign\(url\)/)
})


test('first visit uses native ServGo confirmation, no ticket or personal data in URL', () => {
  const screen = readFileSync(new URL('pages/client/GrowthWorkspacePage.tsx', root), 'utf8')
  assert.match(screen, /searchParams\.get\('setup'\) === '1'/)
  assert.match(screen, /Подготовить маркетинг для этого бизнеса\?/)
  assert.match(screen, /method="post" action="\/studio\/sso\/create"/)
  assert.match(screen, /name="business_id" value=\{businessId\}/)
  assert.match(screen, /Создать и открыть/)
  assert.match(screen, /to="\/admin"/)
  assert.doesNotMatch(screen, /searchParams\.get\('(c|ticket|t)'\)/)
  assert.doesNotMatch(screen, /localStorage\.setItem\(['"]sg_growth_setup/)
})

test('Growth entry from admin fails closed in the admin shell instead of legacy login', () => {
  const hook = readFileSync(new URL('hooks/useOpenStudio.ts', root), 'utf8')
  const dashboard = readFileSync(new URL('pages/admin/AdminDashboard.tsx', root), 'utf8')
  assert.match(ticketSource, /isTrustedStudioTicketUrl\(url\)/)
  assert.match(hook, /Не удалось открыть маркетинг/)
  assert.doesNotMatch(hook, /location\.assign\('https:\/\/growth\.servgo\.ru\/studio'\)/)
  assert.match(dashboard, /studioError && <p role="alert"/)
})

test('native Growth setup has a safe error screen and a protected admin route', () => {
  const app = readFileSync(new URL('App.tsx', root), 'utf8')
  const screen = readFileSync(new URL('pages/client/GrowthWorkspacePage.tsx', root), 'utf8')
  assert.match(app, /path="\/workspace\/growth" element=\{<AdminRoute/)
  for (const state of ['expired', 'denied', 'origin', 'business', 'conflict', 'owner-required']) {
    assert.match(screen, new RegExp(state))
  }
  assert.match(screen, /action="\/studio\/sso\/create"/)
  assert.doesNotMatch(screen, /searchParams\.get\('(c|ticket|t)'\)/)
})


test('admin mail item requires server-confirmed platform owner permission', () => {
  const admin = readFileSync(new URL('components/AdminShell.tsx', root), 'utf8')
  const permission = readFileSync(new URL('utils/mailEntry.ts', root), 'utf8')
  const hook = readFileSync(new URL('hooks/useOwnerMailPermission.ts', root), 'utf8')
  assert.match(admin, /useOwnerMailPermission\(!loadingOnly\)/)
  assert.match(permission, /fetch\('\/api\/owner-mail\/permission'/)
  assert.match(permission, /data\.allowed === true/)
  assert.match(hook, /requestOwnerMailPermission\(token, controller\.signal\)/)
  assert.match(admin, /mailAllowed && <OwnerMailEntry/)
  assert.match(admin, /to: '\/workspace\/mail', label: 'Почта ServGo'/)
  assert.match(admin, /MORE\.filter\(item => mailAllowed \|\| item\.to !== '\/workspace\/mail'\)/)
  assert.doesNotMatch(admin, /localStorage\.getItem\('userRole'\).*mailAllowed/)
})


test('general Studio entry never depends on a booking company', () => {
  const entry = readFileSync(new URL('pages/client/StudioSignInPage.tsx', root), 'utf8')
  const account = readFileSync(new URL('pages/client/AccountPage.tsx', root), 'utf8')
  const admin = readFileSync(new URL('components/AdminShell.tsx', root), 'utf8')
  assert.match(entry, /api\.studioAccountTicket\(signal\)/)
  assert.match(entry, /useStudioTicket\(/)
  assert.doesNotMatch(entry, /StudioEntry|studioBusinesses|businessId/)
  assert.match(account, /to="\/workspace\/studio-entry"/)
  assert.match(admin, /to="\/workspace\/studio-entry"/)
})


function ticketHarness() {
  const slots=[],listeners=new Map(),storage=new Map([['token','A']]),locations=[],requests=[]
  let index=0,layout,scopeDeps,cleanup
  const react={
    useRef(initial){const i=index++;return slots[i]??(slots[i]={current:initial})},
    useState(initial){const i=index++;if(!(i in slots))slots[i]=initial;return [slots[i],v=>{slots[i]=typeof v==='function'?v(slots[i]):v}]},
    useCallback(fn){return fn},
    useMemo(fn,deps){const i=index++;if(!slots[i]||deps.some((value,j)=>value!==slots[i].deps[j]))slots[i]={value:fn(),deps};return slots[i].value},
    useLayoutEffect(fn,deps){layout={fn,deps}}
  }
  const exports={}
  vm.runInNewContext(ts.transpileModule(ticketSource,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{
    exports,AbortController,localStorage:{getItem:key=>storage.get(key)??null},
    window:{location:{assign:url=>locations.push(url)},
      addEventListener(name,fn){if(!listeners.has(name))listeners.set(name,new Set());listeners.get(name).add(fn)},
      removeEventListener(name,fn){listeners.get(name)?.delete(fn)}},
    require(name){if(name==='react')return react;if(name==='../utils/studioTicketUrl')return {isTrustedStudioTicketUrl};throw Error(name)}
  })
  function render(scope) {
    index=0
    const result=exports.useStudioTicket(scope,'Не удалось открыть')
    if(!scopeDeps||layout.deps.some((value,i)=>value!==scopeDeps[i])){
      cleanup?.();cleanup=layout.fn();scopeDeps=layout.deps
    }
    return result
  }
  const issue=signal=>new Promise((resolve,reject)=>requests.push({signal,resolve,reject}))
  const fire=(name,event={})=>{for(const fn of listeners.get(name)||[])fn(event)}
  return {render,issue,fire,storage,locations,requests,unmount(){cleanup?.()}}
}

const trustedTicket='https://servgo.ru/studio/sso?t=a.b'

test('Studio ticket from the old company cannot navigate after company switch',async()=>{
  const h=ticketHarness()
  const a=h.render(1).open(h.issue)
  const b=h.render(2).open(h.issue)
  assert.equal(h.requests[0].signal.aborted,true)
  h.requests[0].resolve({url:trustedTicket})
  await a
  assert.deepEqual(h.locations,[])
  h.requests[1].resolve({url:trustedTicket})
  await b
  assert.deepEqual(h.locations,[trustedTicket])
})

test('account invalidation aborts a pending ticket even if the old token returns',async()=>{
  const h=ticketHarness()
  const previous=h.render('account')
  const opening=previous.open(h.issue)
  h.storage.set('token','B')
  h.fire('servgo-account-changed')
  h.storage.set('token','A')
  h.fire('servgo-account-changed')
  assert.equal(h.requests[0].signal.aborted,true)
  h.requests[0].resolve({url:trustedTicket})
  await opening
  await previous.open(h.issue)
  assert.equal(h.requests.length,1)
  assert.deepEqual(h.locations,[])
  const next=h.render('account')
  const retry=next.open(h.issue)
  h.requests[1].resolve({url:trustedTicket})
  await retry
  assert.deepEqual(h.locations,[trustedTicket])
})

test('unmount aborts navigation and an untrusted ticket cannot redirect',async()=>{
  const h=ticketHarness()
  const opening=h.render(1).open(h.issue)
  h.unmount()
  h.requests[0].resolve({url:trustedTicket})
  await opening
  assert.equal(h.requests[0].signal.aborted,true)
  assert.deepEqual(h.locations,[])
  const other=ticketHarness()
  const pending=other.render(1).open(other.issue)
  other.requests[0].resolve({url:'https://evil.test/sso?t=x'})
  await pending
  assert.equal(other.render(1).error,'Не удалось открыть')
  assert.equal(other.render(1).busy,false)
  assert.deepEqual(other.locations,[])
})

test('duplicate click does not issue another ticket and explicit logout blocks entry',async()=>{
  const h=ticketHarness()
  const screen=h.render(1)
  const first=screen.open(h.issue)
  await screen.open(h.issue)
  assert.equal(h.requests.length,1)
  h.storage.set('servgoExplicitLogout','1')
  h.fire('storage',{key:'servgoExplicitLogout'})
  h.requests[0].resolve({url:trustedTicket})
  await first
  await h.render(1).open(h.issue)
  assert.equal(h.requests.length,1)
  assert.deepEqual(h.locations,[])
})


test('returning to the same company does not reactivate an obsolete callback',async()=>{
  const h=ticketHarness()
  const oldA=h.render(1)
  h.render(2)
  const newA=h.render(1)
  await oldA.open(h.issue)
  assert.equal(h.requests.length,0)
  const opening=newA.open(h.issue)
  assert.equal(h.requests.length,1)
  h.requests[0].resolve({url:trustedTicket})
  await opening
  assert.deepEqual(h.locations,[trustedTicket])
})


function permissionHarness() {
  const slots=[], listeners=new Map(), storage=new Map([['token','A']]), requests=[]
  let index=0, layout, deps, cleanup
  const react={
    useState(initial){const i=index++;if(!(i in slots))slots[i]=initial;return [slots[i],v=>{slots[i]=typeof v==='function'?v(slots[i]):v}]},
    useLayoutEffect(fn,dependencies){layout={fn,dependencies}}
  }
  const exports={}
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('hooks/useOwnerMailPermission.ts',root),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}
  }).outputText,{
    exports,AbortController,localStorage:{getItem:key=>storage.get(key)??null},
    window:{addEventListener(name,fn){if(!listeners.has(name))listeners.set(name,new Set());listeners.get(name).add(fn)},
      removeEventListener(name,fn){listeners.get(name)?.delete(fn)}},
    require(name){
      if(name==='react')return react
      if(name==='../utils/mailEntry')return {requestOwnerMailPermission:(token,signal)=>new Promise((resolve,reject)=>requests.push({token,signal,resolve,reject}))}
      throw Error(name)
    }
  })
  function render(enabled=true){
    index=0
    const result=exports.useOwnerMailPermission(enabled)
    if(!deps||layout.dependencies.some((v,i)=>v!==deps[i])){
      cleanup?.();cleanup=layout.fn();deps=layout.dependencies
    }
    return result
  }
  const fire=(name,event={})=>{for(const fn of listeners.get(name)||[])fn(event)}
  return {render,requests,storage,fire,unmount(){cleanup?.()}}
}
async function settlePermission(){for(let i=0;i<8;i++)await Promise.resolve()}

test('admin Mail permission fails closed on account A-B-A change and ignores late grants',async()=>{
  const h=permissionHarness()
  assert.equal(h.render(),false)
  await settlePermission()
  h.requests[0].resolve(true)
  await settlePermission()
  assert.equal(h.render(),true)
  h.storage.set('token','B')
  h.fire('storage',{key:'token'})
  assert.equal(h.render(),false)
  await settlePermission()
  h.storage.set('token','A')
  h.fire('storage',{key:'token'})
  assert.equal(h.render(),false)
  await settlePermission()
  assert.equal(h.requests[1].signal.aborted,true)
  h.requests[1].resolve(true)
  await settlePermission()
  assert.equal(h.render(),false)
  h.requests[2].resolve(true)
  await settlePermission()
  assert.equal(h.render(),true)
  h.storage.set('servgoExplicitLogout','1')
  h.fire('servgo-logout')
  assert.equal(h.render(),false)
  await settlePermission()
  assert.equal(h.requests.length,3)
})

test('admin startup placeholder does not issue Mail permission; unmount cancels real read',async()=>{
  const h=permissionHarness()
  assert.equal(h.render(false),false)
  await settlePermission()
  assert.equal(h.requests.length,0)
  assert.equal(h.render(true),false)
  await settlePermission()
  assert.equal(h.requests.length,1)
  h.unmount()
  assert.equal(h.requests[0].signal.aborted,true)
  h.requests[0].resolve(true)
  await settlePermission()
  assert.equal(h.render(false),false)
})
