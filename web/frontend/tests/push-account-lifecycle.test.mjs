import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import ts from 'typescript'
import vm from 'node:vm'
const src=readFileSync(new URL('../src/utils/pwa.ts',import.meta.url),'utf8')
const options={compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}
const js=ts.transpileModule(src,options).outputText
const deadlineJs=ts.transpileModule(readFileSync(new URL('../src/api/requestDeadline.ts',import.meta.url),'utf8'),options).outputText
function harness({enabled=false,offline=false,locks=false,refuseRemoval=false,stallPath='',subscribeOk=true,holdLock=false}={}){
 let timerId=0
 const pendingTimers=new Map()
 const deadlines={}
 const uiTimers=new Map(), listeners=new Map()
 let unlock
 const firstLock=holdLock?new Promise(resolve=>{unlock=resolve}):Promise.resolve()
 vm.runInNewContext(deadlineJs,{exports:deadlines,AbortController,FormData,
   setTimeout(fn,ms){pendingTimers.set(++timerId,{fn,ms});return timerId},
   clearTimeout(id){pendingTimers.delete(id)}
 })
 let resolveStarted
 const started=new Promise(resolve=>{resolveStarted=resolve})
 let resolveBody
 const calls=[],storage=new Map([['token','account-A']]),lockRequests=[]
 let sub,closed=0,prompted=0
 function makeSub(endpoint){return {toJSON:()=>({endpoint,keys:{p256dh:'key',auth:'secret'}}),unsubscribe:async()=>{if(refuseRemoval)return false;sub=null;return true}}}
 sub=makeSub('https://push.example/old')
 const reg={active:{},pushManager:{getSubscription:async()=>sub,subscribe:async()=>{sub=makeSub('https://push.example/new');return sub}},getNotifications:async()=>[{close(){closed++}}]}
 const env={window:{PushManager:{},Notification:{},atob,
   setTimeout(fn,ms){const id=++timerId;uiTimers.set(id,{fn,ms});return id},
   clearTimeout(id){uiTimers.delete(id)},
   addEventListener(name,fn){if(!listeners.has(name))listeners.set(name,[]);listeners.get(name).push(fn)}
 },navigator:{serviceWorker:{getRegistration:async()=>reg,ready:Promise.resolve(reg)}},Notification:{permission:'granted',requestPermission:async()=>{prompted++;return 'granted'}},localStorage:{getItem:k=>storage.get(k)||null},AbortController,Uint8Array,fetch:async(url,options)=>{
   calls.push({url,options})
   if(offline) throw Error('offline')
   if(stallPath && url.endsWith('/'+stallPath)){
     return {ok:true,json:()=>new Promise(resolve=>{resolveBody=resolve;resolveStarted(options.signal)})}
   }
   return {ok:true,json:async()=>url.endsWith('subscription-status')?{enabled}:url.endsWith('vapid-public-key')?{public_key:'YWJj'}:url.endsWith('/prepare-subscription')?{enrollment_id:'a'.repeat(22)}:{ok:url.endsWith('/subscribe')?subscribeOk:true}}
 }}
 if(locks) { let queue=firstLock; env.navigator.locks={request:(name,task)=>{lockRequests.push(name);const next=queue.then(task);queue=next.catch(()=>{});return next}} }
 env.exports={}
 env.require=name=>{if(name==='../api/requestDeadline')return deadlines;throw Error(name)}
 vm.runInNewContext(js,env)
 return {...env.exports,calls,storage,lockRequests,started,
   unlock,fire(name,event={}){for(const fn of listeners.get(name)||[])fn(event)},
   fireUiDeadline(ms){const timer=[...uiTimers.values()].find(t=>t.ms===ms);assert.ok(timer);timer.fn()},
   fireDeadline(){const timer=pendingTimers.values().next().value;assert.ok(timer);assert.equal(timer.ms,8000);timer.fn()},
   finishBody(value){resolveBody(value)},get sub(){return sub},get closed(){return closed},get prompted(){return prompted}}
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
 assert.deepEqual(h.calls.map(c=>c.url.split('/').pop()),['subscription-status','revoke','vapid-public-key','prepare-subscription','subscribe']
 )
 assert.equal(JSON.parse(h.calls.at(-1).options.body).enrollment_id,'a'.repeat(22)
 )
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


test('stalled push status body releases lifecycle lock after deadline without reporting enabled',async()=>{
 const h=harness({stallPath:'subscription-status',locks:true})
 const pending=h.servGoPushEnabled()
 const signal=await h.started
 h.fireDeadline()
 await assert.rejects(pending,{name:'RequestTimeoutError',mutation:false})
 assert.equal(signal.aborted,true)
 h.finishBody({enabled:true})
 assert.equal(await h.invalidateServGoPush(),true)
 assert.equal(h.sub,null)
 assert.equal(h.calls.filter(c=>c.url.endsWith('/subscription-status')).length,1)
})

test('unacknowledged push subscription is retired rather than reported enabled',async()=>{
 const h=harness({subscribeOk:false})
 await assert.rejects(h.enableServGoPush(),/не подтверждено/)
 assert.equal(h.sub,null)
 assert.equal(h.calls.filter(c=>c.url.endsWith('/subscribe')).length,1)
 assert.equal(h.calls.filter(c=>c.url.endsWith('/revoke')).length,2)
})

test('stalled subscribe response is not replayed; late body cannot restore removed subscription',async()=>{
 const h=harness({stallPath:'subscribe'})
 const pending=h.enableServGoPush()
 const signal=await h.started
 h.fireDeadline()
 await assert.rejects(pending,{name:'RequestTimeoutError',mutation:true})
 assert.equal(signal.aborted,true)
 h.finishBody({ok:true})
 assert.equal(h.sub,null)
 assert.equal(h.calls.filter(c=>c.url.endsWith('/subscribe')).length,1)
})


test('push status times out behind a held lifecycle lock and skips the expired queued read',async()=>{
 const h=harness({locks:true,holdLock:true})
 const pending=h.servGoPushEnabled()
 h.fireUiDeadline(12000)
 await assert.rejects(pending,/Сервис уведомлений не ответил/)
 h.unlock()
 assert.equal(await h.servGoPushEnabled(),false)
 assert.equal(h.calls.filter(c=>c.url.endsWith('/subscription-status')).length,1)
})

test('cross-tab A-B-A change invalidates a delayed push status response',async()=>{
 const h=harness({stallPath:'subscription-status'})
 const pending=h.servGoPushEnabled()
 await h.started
 h.storage.set('token','account-B')
 h.fire('storage',{key:'token'})
 h.storage.set('token','account-A')
 h.fire('storage',{key:'token'})
 h.finishBody({enabled:true})
 assert.equal(await pending,false)
})


test('account change during server preparation never activates the stale enrollment',async()=>{
 const h=harness({stallPath:'prepare-subscription'})
 const pending=h.enableServGoPush()
 await h.started
 h.storage.set('token','account-B')
 h.fire('servgo-account-changed')
 h.finishBody({enrollment_id:'b'.repeat(22)})
 await assert.rejects(pending,/Аккаунт изменился/)
 assert.equal(h.sub,null)
 assert.equal(h.calls.filter(c=>c.url.endsWith('/subscribe')).length,0)
})

test('lost preparation is not repeated and a late grant never activates push',async()=>{
 const h=harness({stallPath:'prepare-subscription'})
 const pending=h.enableServGoPush()
 const signal=await h.started
 h.fireDeadline()
 await assert.rejects(pending,{name:'RequestTimeoutError',mutation:true})
 assert.equal(signal.aborted,true)
 h.finishBody({enrollment_id:'b'.repeat(22)})
 assert.equal(h.sub,null)
 assert.equal(h.calls.filter(c=>c.url.endsWith('/prepare-subscription')).length,1)
 assert.equal(h.calls.filter(c=>c.url.endsWith('/subscribe')).length,0)
})
