import test from "node:test";
import assert from "node:assert/strict";
import {parsePreview,cardView,verifiedReceipt} from "../src/contract.js";
import {makePreview,makeCases} from "./fixtures.js";
test("all four canonical previews and receipts",()=>{
 for(const [operation,raw,flag] of makeCases()){
  const p=parsePreview(operation,raw,17);
  assert.deepEqual(p,raw);
  assert.ok(Object.isFrozen(p));
  assert.ok(cardView(operation,p).rows.length>=6);
  const receipt={business_id:17,request_id:"a".repeat(32),booking_id:9,[flag]:true};
  assert.ok(verifiedReceipt(operation,p,receipt));
  assert.ok(!verifiedReceipt(operation,p,{...receipt,business_id:18}));
  assert.ok(!verifiedReceipt(operation,p,{...receipt,[flag]:false}));
  if(p.old)assert.ok(!verifiedReceipt(operation,p,{...receipt,booking_id:10}));
 }
});
test("reject altered shape, wrong company, impossible dates, full phone, private fingerprint",()=>{
 for(const extra of [{business_id:18},{day:"2026-02-31"},{time:"24:00"},
  {phone_hint:"+79990000001"},{service_id:"4"},{fingerprint:"private"},{price:-1}])
  assert.throws(()=>parsePreview("prepare_booking",{...makePreview(),...extra},17));
});
test("snapshot nested data and show before/after for every change",()=>{
 const [operation,raw]=makeCases()[1];
 const p=parsePreview(operation,raw,17);
 raw.new.resource_name="changed";
 assert.equal(p.new.resource_name,"Иван");
 assert.ok(Object.isFrozen(p.new));
 assert.deepEqual(cardView(operation,p).changes,[["Новый мастер","Иван"],["Новая дата и время","06.12.2026, 14:00 (МСК)"]]);
});
