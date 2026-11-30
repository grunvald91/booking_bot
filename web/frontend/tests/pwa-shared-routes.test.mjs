import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const root = new URL('../', import.meta.url)
const shell = readFileSync(new URL('index.html', root), 'utf8')
const app = readFileSync(new URL('src/App.tsx', root), 'utf8')
const worker = readFileSync(new URL('public/sw.js', root), 'utf8')
const policy = JSON.parse(readFileSync(new URL('../../docs/pwa-route-policy.json', root), 'utf8'))

test('all SPA screens share exactly one root manifest and public PWA runtime', () => {
  assert.equal((shell.match(/rel="manifest"/g) || []).length, 1)
  assert.match(shell, /rel="manifest" href="\/manifest\.webmanifest"/)
  assert.equal((shell.match(/src="\/pwa-core\.js"/g) || []).length, 1)
  const paths = [...app.matchAll(/<Route\b[\s\S]*?\bpath="([^"]+)"/g)].map(match => match[1])
  const declared = policy.rules.filter(rule => rule.source === 'web/frontend/src/App.tsx').map(rule => rule.path)
  assert.deepEqual([...new Set(paths)].sort(), [...new Set(declared)].sort())
  for (const path of ['/admin/schedule', '/admin/analytics', '/admin/employees', '/account', '/my', '/master', '/business/:id', '/legal/:docType/:businessId']) {
    assert.ok(paths.includes(path), 'missing shared route ' + path)
  }
  assert.match(worker, /\/pwa-core\.js/)
})
