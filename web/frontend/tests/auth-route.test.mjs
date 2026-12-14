import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('../src/utils/authRouteAccess.ts', import.meta.url), 'utf8')
const javascript = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { routeAccess, showStartupShell } = await import(`data:text/javascript;base64,${Buffer.from(javascript).toString('base64')}`)

test('an owner with a slow shared-cookie session waits instead of being redirected to login', () => {
  assert.equal(routeAccess(null, null, true, true, false), 'wait')
  assert.equal(routeAccess('restored', 'owner', true, false, false), 'allow')
})

test('public-page timeout does not authenticate missing or wrong-role tokens', () => {
  assert.equal(routeAccess(null, null, true, false, false), 'login')
  assert.equal(routeAccess('client', 'client', true, true, false), 'wait')
  assert.equal(routeAccess('client', 'client', true, false, false), 'login')
  assert.equal(routeAccess('client', 'client', false, false, false), 'allow')
})

test('explicit logout never restores an old shared-cookie session', () => {
  assert.equal(routeAccess(null, null, true, true, true), 'login')
  assert.equal(routeAccess('stale', 'owner', true, true, true), 'login')
})

test('stored identity never mounts protected routes before restoration settles', () => {
  assert.equal(routeAccess('stored', 'owner', true, true, false), 'wait')
  assert.equal(routeAccess('stored', 'client', false, true, false), 'wait')
  assert.equal(routeAccess('stored', 'owner', true, false, false), 'allow')
  assert.equal(routeAccess('stored', 'client', true, false, false), 'login')
})
test('public anonymous catalog renders immediately during slow cookie restoration', () => {
  for (const path of ['/', '/business/1', '/business/1/blog/example']) {
    assert.equal(showStartupShell(path, null, false, true, false), false)
    assert.equal(showStartupShell(path, 'stored', false, true, false), true)
    assert.equal(showStartupShell(path, null, true, true, false), true)
  }
})
test('account-dependent routes use a neutral shell until restoration finishes', () => {
  for (const path of ['/admin/schedule','/my','/master','/account','/workspace/growth','/chat','/subscriptions','/book/1','/login/yandex']) {
    assert.equal(showStartupShell(path, null, false, true, false), true)
    assert.equal(showStartupShell(path, 'stored', false, true, false), true)
    assert.equal(showStartupShell(path, 'stored', false, false, false), false)
  }
})
test('explicit logout and logout route are never held by restoration', () => {
  assert.equal(showStartupShell('/logout', 'stored', true, true, false), false)
  assert.equal(showStartupShell('/login', null, true, true, true), false)
  assert.equal(routeAccess('stored', 'owner', true, true, true), 'login')
})
