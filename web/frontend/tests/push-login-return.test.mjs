import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import ts from 'typescript'
import vm from 'node:vm'
const read=path=>readFileSync(new URL('../src/'+path,import.meta.url),'utf8')
function harness(){
 const storage=new Map()
 const source=read('utils/pushView.ts')+'\n'+read('utils/postLogin.ts').replace(/^import .*$/gm,'')
 const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText.replace(/^export /gm,'')
 const env={URLSearchParams,sessionStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},api:{masterMe:async()=>({employees:[]})}}
 vm.runInNewContext(js+'\nglobalThis.h={validatedLoginDestination,rememberLoginDestination,pendingLoginDestination,postLoginPath,loginPathFor}',env)
 return {...env.h,storage}
}
test('exact notification destination survives login once; studio still works',async()=>{
 const h=harness()
 const target='/admin/schedule?business_id=3&date=2026-12-01&booking_id=42'
 assert.equal(h.loginPathFor('/admin/schedule','?business_id=3&date=2026-12-01&booking_id=42'),'/login?next='+encodeURIComponent(target))
 h.rememberLoginDestination(target)
 assert.equal(await h.postLoginPath('admin'),target)
 assert.equal(h.pendingLoginDestination(),null)
 h.rememberLoginDestination('/workspace/studio-entry')
 assert.equal(await h.postLoginPath('client'),'/workspace/studio-entry')
})
test('untrusted destinations, duplicates, wrong role, stale session are rejected',async()=>{
 const h=harness()
 for(const raw of ['//evil.test','https://servgo.ru/my','/logout','/studio/sso?t=abc','/my?x=1','/admin/schedule?business_id=3&date=2026-02-31&booking_id=42','/master?date=2026-12-01&booking_id=1&booking_id=2','/admin/prepayments?business_id=3&booking_id=42#x','/\\evil.test']){
   assert.equal(h.validatedLoginDestination(raw),null,raw)
 }
 h.rememberLoginDestination('/admin/prepayments?business_id=3&booking_id=42')
 assert.equal(await h.postLoginPath('client'),'/my')
 h.storage.set('servgoLoginNext',JSON.stringify({path:'/my',until:1}))
 assert.equal(h.pendingLoginDestination(),null)
 h.storage.set('servgoLoginNext',JSON.stringify({path:'/logout',until:Date.now()+1000}))
 assert.equal(h.pendingLoginDestination(),null)
})

test('mail entry returns through normal login without accepting tickets',async()=>{
 const h=harness()
 h.rememberLoginDestination('/mail')
 assert.equal(await h.postLoginPath('client'),'/mail')
 assert.equal(h.validatedLoginDestination('/mail?ticket=secret'),null)
})
