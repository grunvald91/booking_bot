import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import ts from 'typescript'
import vm from 'node:vm'
const src=readFileSync(new URL('../src/utils/pwa.ts',import.meta.url),'utf8')
const js=ts.transpileModule(src,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText.replace(/^export /gm,'')
function harness({enabled=false,offline=false,locks=false,refuseRemoval=false}={}){
 const calls=[],storage=new Map([['token','account-A']]),lockRequests=[]
 let sub,closed=0,prompted=0
 function makeSub(endpoint){return {toJSON:()=>({endpoint,keys:{p256dh:'key',auth:'secret'}}),unsubscribe:async()=>{if(refuseRemoval)return false;sub=null;return true}}}
 sub=makeSub('https://push.example/old')
 const reg={active:{},pushManager:{getSubscription:async()=>sub,subscribe:async()=>{sub=makeSub('https://push.example/new');return sub}},getNotifications:async()=>[{close(){closed++}}]}
 const env={window:{PushManager:{},Notification:{},setTimeout,clearTimeout,atob},navigator:{serviceWorker:{getRegistration:async()=>reg,ready:Promise.resolve(reg)}},Notification:{permission:'granted',requestPermission:async()=>{prompted++;return 'granted'}},localStorage:{getItem:k=>storage.get(k)||null},AbortController,Uint8Array,fetch:async(url,options)=>{
   calls.push({url,options})
   if(offline) throw Error('offline')
   return {ok:true,json:async()=>url.endsWith('subscription-status')?{enabled}:url.endsWith('vapid-public-key')?{public_key:'YWJj'}:{ok:true}}
 }}
 if(locks) { let queue=Promise.resolve(); env.navigator.locks={request:(name,task)=>{lockRequests.push(name);const next=queue.then(task);queue=next.catch(()=>{});return next}} }
 vm.runInNewContext(js+'\nglobalThis.h={servGoPushEnabled,invalidateServGoPush,enableServGoPush}',env)
 return {...env.h,calls,storage,lockRequests,get sub(){return sub},get closed(){return closed},get prompted(){return prompted}}
}
test('local subscription alone does not mean enabled',async()=>{
 const h=harness()
 assert.equal(await h.servGoPushEnabled(),false)
 assert.equal(h.calls[0].options.headers.Authorization,'Bearer account-A')
 assert.equal(h.prompted,0)
})
test('offline logout unsubscribes locally and closes old notifications',async()=>{
 const h=harness({offline:true})
 const pending=h.invalidateServGoPush()
 h.storage.delete('token')
 assert.equal(await pending,true)
 assert.equal(h.sub,null)
 assert.equal(h.closed,1)
 assert.equal(h.calls[0].url,'/api/notifications/revoke')
 assert.equal(h.calls[0].options.headers.Authorization,undefined)
})
test('explicit enable retires mismatched local subscription before creating a new one',async()=>{
 const h=harness()
 const sub=await h.enableServGoPush()
 assert.equal(sub.toJSON().endpoint,'https://push.example/new')
 assert.deepEqual(h.calls.map(c=>c.url.split('/').pop()),['subscription-status','revoke','vapid-public-key','subscribe'])
 assert.equal(h.prompted,1)
})
test('account change during permission does not subscribe under a new account',async()=>{
 const h=harness()
 const enabling=h.enableServGoPush()
 h.storage.set('token','account-B')
 await assert.rejects(enabling,/Аккаунт изменился/)
 assert.equal(h.calls.length,0)
})

test('logout queues cross-tab lock before changing the published login',async()=>{
 const h=harness({locks:true})
 const cleanup=h.invalidateServGoPush()
 assert.deepEqual(h.lockRequests,['servgo-push-lifecycle'])
 h.storage.set('token','account-B')
 assert.equal(await cleanup,true)
})

test('opaque server revocation acknowledgement does not prove browser unsubscribe',async()=>{
 const h=harness({refuseRemoval:true})
 assert.equal(await h.invalidateServGoPush(),false)
 assert.notEqual(h.sub,null)
})
