import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { Script } from 'node:vm'
import ts from 'typescript'
const root = new URL('../', import.meta.url)
const compiled = ts.transpileModule(readFileSync(new URL('onboardingPwa.ts',root),'utf8'), {compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText
const {buildOnboardingPwa}=await import('data:text/javascript,'+encodeURIComponent(compiled))
const original=readFileSync(new URL('../../webapp/static/onboarding.html',root),'utf8')
test('canonical onboarding reuses all form controls and submit contract without persistent drafts',()=>{
  const page=buildOnboardingPwa(original)
  assert.equal((page.match(/rel="manifest"/g)||[]).length,1)
  assert.match(page,/href="\/manifest\.webmanifest"/)
  assert.match(page,/src="\/pwa-core\.js"/)
  assert.doesNotMatch(page,/\b(?:localStorage|sessionStorage|indexedDB)\b/)
  assert.match(page,/const draft = new Map/)
  assert.match(page,/pagehide/)
  assert.match(page,/pageshow/)
  assert.match(page,/\/api\/landing\/connect-request\?onboarding=submit/)
  assert.match(page,/credentials:'omit',cache:'no-store'/)
  assert.match(page,/idempotency_key:key/)
  assert.match(page,/noindex,nofollow,noarchive/)
  assert.equal((page.match(/data-field=/g)||[]).length,(original.match(/data-field=/g)||[]).length)
  for(const [,js] of page.matchAll(/<script>([\s\S]*?)<\/script>/g))new Script(js)
  assert.match(original,/localStorage/)
  assert.doesNotMatch(original,/pwa-core\.js/)
})
test('unreviewed template storage additions and missing markers fail the build',()=>{
  assert.throws(()=>buildOnboardingPwa(original.replace('const KEY=','const OTHER=')))
  assert.throws(()=>buildOnboardingPwa(original.replace('</body>','<script>sessionStorage.setItem("x","y")</script></body>')))
})

test('gesture and keyboard accessibility guardrails are present',()=>{
  const page=buildOnboardingPwa(original)
  assert.match(page,/prefers-reduced-motion:reduce/)
  assert.match(page,/pointer:coarse/)
  assert.match(page,/beforeunload/)
  assert.match(page,/aria-live','polite'/)
  const sheet=readFileSync(new URL('src/components/CreateBusinessSheet.tsx',root),'utf8')
  assert.match(sheet,/dialog\.showModal\(\)/)
  assert.match(sheet,/onCancel=/)
  assert.match(sheet,/submitLock\.current/)
  assert.doesNotMatch(sheet,/ds-sheet-grip/)
  const css=readFileSync(new URL('src/components/create-business-sheet.css',root),'utf8')
  assert.match(css,/pan-y pinch-zoom/)
  assert.match(css,/font-size: 16px/)
  assert.match(css,/safe-area-inset-bottom/)
  assert.match(page,/hover: hover\) and \(pointer: fine/)
  assert.match(page,/font-size:16px/)
  assert.doesNotMatch(page,/user-scalable=no|maximum-scale=1/)
})

test('review link reads the exact request_id query supplied in existing emails',()=>{
  const review=readFileSync(new URL('../../webapp/static/onboarding-request.html',root),'utf8')
  assert.match(review,/getAll\('request_id'\)/)
  assert.match(review,/ids\.length===1/)
  assert.match(review,/onboarding=view&request_id=/)
  assert.match(review,/credentials:'same-origin',cache:'no-store'/)
})
