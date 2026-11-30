import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'
const source = readFileSync(new URL('../src/utils/mailTicketUrl.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
const { isTrustedMailTicketUrl } = await import('data:text/javascript,' + encodeURIComponent(js))
test('canonical ticket is accepted in browser and installed app', () => {
  for (const installed of [true, false]) assert.equal(isTrustedMailTicketUrl('https://servgo.ru/api/owner-mail/claim?ticket=a.b-c', installed), true)
})
test('legacy fallback is browser-only', () => {
  const legacy = 'https://mail.servgo.ru/claim?ticket=abc'
  assert.equal(isTrustedMailTicketUrl(legacy, false), true)
  assert.equal(isTrustedMailTicketUrl(legacy, true), false)
})
test('reject unrelated origins, paths, credentials, duplicate or extra parameters', () => {
  for (const raw of ['http://servgo.ru/api/owner-mail/claim?ticket=a','https://servgo.ru.evil.test/api/owner-mail/claim?ticket=a','https://u@servgo.ru/api/owner-mail/claim?ticket=a','https://servgo.ru/api/owner-mail/claim?ticket=','https://servgo.ru/api/owner-mail/claim?ticket=a&ticket=b','https://servgo.ru/api/owner-mail/claim?ticket=a&next=https://evil.test','https://servgo.ru/api/owner-mail/claim?ticket=a#x','https://servgo.ru/api/owner-mail/workspace?ticket=a']) assert.equal(isTrustedMailTicketUrl(raw, false), false, raw)
})
