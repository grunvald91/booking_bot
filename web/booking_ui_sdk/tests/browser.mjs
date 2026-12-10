import assert from "node:assert/strict";
import { chromium } from "playwright";
import {readFile} from "node:fs/promises";
import {createServer} from "node:http";
import {makePreview,makeCases} from "./fixtures.js";

const js=await readFile(new URL("../dist/booking.js",import.meta.url));
const css=await readFile(new URL("../dist/booking.css",import.meta.url));
const server=createServer((req,res)=>{
 if(req.url==="/booking.js"){res.setHeader("Content-Type","text/javascript");res.end(js);}
 else if(req.url==="/booking.css"){res.setHeader("Content-Type","text/css");res.end(css);}
 else {res.setHeader("Content-Type","text/html; charset=utf-8");res.end('<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/booking.css"><main id="root"></main>');}
});
await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
const browser=await chromium.launch({headless:true});
try {
 const page=await browser.newPage({viewport:{width:320,height:780}});
 const errors=[];page.on("pageerror",err=>errors.push(err.message));
 await page.goto("http://127.0.0.1:"+server.address().port);
 await page.evaluate(async()=>{window.sdk=await import("/booking.js");window.calls=[];});
 async function mount(operation,preview,mode="ok"){
  await page.evaluate(({operation,preview,mode})=>{
   window.calls=[];
   const flag={prepare_booking:"created",prepare_reschedule:"moved",prepare_cancellation:"cancelled",prepare_service_change:"service_changed"}[operation];
   const receipt={business_id:17,booking_id:9,request_id:"a".repeat(32),[flag]:true};
   window.sdk.mountBookingCard(document.querySelector("#root"),{
    operation,preview,businessId:17,onConfirm:async payload=>{
     window.calls.push(["confirm",payload.preview.operation_ref]);
     if(mode==="unknown")throw Error("connection lost");
     if(mode==="not_sent"&&window.calls.length===1)return {not_sent:true};
     return receipt;
    },onReceipt:async payload=>{window.calls.push(["receipt",payload.preview.operation_ref]);return receipt;},
    onEdit:()=>window.calls.push(["edit"])
   });
  },{operation,preview,mode});
 }
 for(const [op,p] of makeCases()){
  await mount(op,p);
  assert.equal(await page.locator(".sg-booking-primary").isEnabled(),true);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.locator(".sg-booking-primary").evaluate(b=>b.click());
  assert.deepEqual(await page.evaluate(()=>window.calls),[]);
  await page.locator(".sg-booking-primary").click();
  await page.locator('[data-state="done"]').waitFor();
  assert.equal((await page.evaluate(()=>window.calls)).length,1);
 }
 await mount("prepare_booking",makePreview());
 await page.getByRole("button",{name:"Как работает подтверждение"}).click();
 await page.getByText("Запись меняется только после подтверждения.",{exact:false}).waitFor();
 await page.setViewportSize({width:1024,height:768});
 await mount("prepare_booking",makePreview(),"unknown");
 await page.locator(".sg-booking-primary").click();
 await page.locator('[data-state="unknown"]').waitFor();
 assert.equal(await page.locator(".sg-booking-primary").isVisible(),false);
 await page.getByRole("button",{name:"Проверить результат"}).click();
 await page.locator('[data-state="done"]').waitFor();
 assert.deepEqual((await page.evaluate(()=>window.calls)).map(x=>x[0]),["confirm","receipt"]);
 await mount("prepare_booking",makePreview(),"not_sent");
 await page.locator(".sg-booking-primary").click();
 await page.locator('[data-state="ready"]').waitFor();
 assert.equal(await page.locator(".sg-booking-primary").isEnabled(),true);
 assert.equal(await page.getByRole("button",{name:"Проверить результат"}).isVisible(),false);
 await page.locator(".sg-booking-primary").click();
 await page.locator('[data-state="done"]').waitFor();
 assert.deepEqual((await page.evaluate(()=>window.calls)).map(x=>x[0]),["confirm","confirm"]);
 await mount("prepare_booking",{...makePreview(),expires_at:Math.floor(Date.now()/1000)-1});
 await page.locator('[data-state="expired"]').waitFor();
 assert.equal(await page.locator(".sg-booking-primary").isVisible(),false);
 await mount("prepare_booking",makePreview());
 await page.getByRole("button",{name:"Изменить параметры"}).click();
 assert.equal(await page.locator(".sg-booking-card").count(),0);
 assert.deepEqual(await page.evaluate(()=>window.calls),[["edit"]]);
 await page.evaluate(()=>window.picker=window.sdk.mountBookingPicker(document.querySelector("#root"),{
  label:"Мастер",choices:[{value:5,label:"Алексей"},{value:6,label:"Иван"}],value:5,onSelect:v=>window.calls.push(v)
 }));
 await page.getByLabel("Мастер").focus();
 await page.getByLabel("Мастер").press("ArrowDown");
 await page.waitForFunction(()=>window.calls.at(-1)===6);
 assert.equal((await page.evaluate(()=>window.calls)).at(-1),6);
 await page.evaluate(()=>{
  const select=document.querySelector("select");
  window.picker.update({label:"Мастер",choices:[{value:5,label:"Алексей"},{value:6,label:"Иван"}],value:6,onSelect:v=>window.calls.push(v)});
  if(document.querySelector("select")!==select||document.activeElement!==select)throw Error("Picker lost focus or DOM identity");
  window.picker.update({label:"Мастер",choices:[{value:5,label:"Алексей"}],value:6,disabled:true,onSelect:()=>{throw Error("Disabled picker callback")}});
  if(!select.disabled||select.value!=="")throw Error("Invalid picker state");
  select.value="5";select.dispatchEvent(new Event("change"));
 });
 assert.deepEqual(errors,[]);
 console.log("Booking UI SDK browser checks passed");
} finally {await browser.close();await new Promise(resolve=>server.close(resolve));}
