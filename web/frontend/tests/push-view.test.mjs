import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'
const src=readFileSync(new URL('../src/utils/pushView.ts',import.meta.url),'utf8')
const js=ts.transpileModule(src,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText
const {readPushView,dateOffset}=await import('data:text/javascript,'+encodeURIComponent(js))
test('exact dates and business/booking IDs are view-only parameters',()=>{
  assert.deepEqual(readPushView('?business_id=3&date=2026-12-01&booking_id=42','schedule'),{businessId:3,date:'2026-12-01',bookingId:42})
  assert.deepEqual(readPushView('?date=2026-12-01&booking_id=42','master'),{businessId:null,date:'2026-12-01',bookingId:42})
  assert.deepEqual(readPushView('?business_id=3&booking_id=42','payment'),{businessId:3,date:null,bookingId:42})
  assert.equal(dateOffset('2026-12-01',new Date(2026,10,30)),1)
})
test('malformed dates, ambiguous IDs and additional parameters never select a view',()=>{
  for(const query of ['?date=2026-02-31&booking_id=42','?date=2026-12-01&booking_id=0','?date=2026-12-01&booking_id=9007199254740992','?date=2026-12-01&booking_id=42&booking_id=43','?date=2026-12-01&booking_id=42&next=/logout']) assert.equal(readPushView(query,'master'),null,query)
  assert.equal(readPushView('?business_id=3&booking_id=42&date=2026-12-01','payment'),null)
})
