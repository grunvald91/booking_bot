import "@ui-sdk/web/collapsible";
import {parsePreview,cardView,verifiedReceipt} from "./contract.js";
import "./booking.css";
export {parsePreview,cardView,verifiedReceipt} from "./contract.js";

const mounted = new WeakMap();
function el(tag, cls, text) {
  const node=document.createElement(tag);
  if(cls) node.className=cls;
  if(text!==undefined) node.textContent=text;
  return node;
}
function button(label, cls) {
  const b=el("button",cls,label); b.type="button"; return b;
}
function rows(items) {
  const dl=el("dl","sg-booking-fields");
  for(const [label,value] of items) {
    const row=el("div","sg-booking-field");
    row.append(el("dt","",label),el("dd","",value));dl.append(row);
  }
  return dl;
}
function explanation() {
  const section=el("ui-collapsible","sg-booking-explanation");
  const trigger=el("ui-collapsible-trigger","");
  trigger.append(button("Как работает подтверждение","sg-booking-link"));
  const panel=el("ui-collapsible-panel","");
  panel.hidden=true;
  panel.append(el("p","","Запись меняется только после подтверждения. При неизвестном результате сначала проверьте состояние операции."));
  section.append(trigger,panel);
  return section;
}

// The host must pass the original MCP structuredContent, and authorize
// confirm/receipt using its own current authenticated session. No HTTP, keys,
// global event bus, or model-controlled callback is provided by this package.
export function mountBookingCard(container,{operation,preview,businessId,onConfirm,onReceipt,onEdit}) {
  if(!(container instanceof HTMLElement) || typeof onConfirm!=="function" ||
     typeof onReceipt!=="function") throw new TypeError("Trusted host callbacks required");
  const p=parsePreview(operation,preview,businessId);
  const view=cardView(operation,p);
  const article=el("article","sg-booking-card");
  article.setAttribute("aria-label",view.title);
  const heading=el("h3","sg-booking-title",view.title);
  const status=el("p","sg-booking-status");
  status.setAttribute("role","status");status.setAttribute("aria-live","polite");
  const controls=el("div","sg-booking-actions");
  const confirm=button(view.confirm,"sg-booking-primary");
  if(operation==="prepare_cancellation") confirm.classList.add("sg-booking-danger");
  const receipt=button("Проверить результат","sg-booking-secondary");
  const edit=button("Изменить параметры","sg-booking-secondary");
  article.append(heading,rows(view.rows));
  if(view.changes.length) {
    article.append(el("h4","sg-booking-subtitle","После изменения"),rows(view.changes));
  }
  article.append(status,controls,explanation());
  controls.append(confirm,receipt);
  if(typeof onEdit==="function") controls.append(edit);
  mounted.get(container)?.destroy();
  container.replaceChildren(article);
  let state="ready",destroyed=false,timer;
  const expired=()=>Date.now()>=p.expires_at*1000;
  function paint() {
    if(destroyed)return;
    if(state==="ready"&&expired())state="expired";
    const busy=state==="submitting"||state==="checking";
    article.setAttribute("aria-busy",String(busy));
    confirm.disabled=state!=="ready";
    confirm.hidden=["done","unknown","checking","expired"].includes(state);
    receipt.hidden=!["unknown","checking"].includes(state);
    receipt.disabled=state==="checking";
    edit.disabled=busy||state==="unknown"||state==="done";
    edit.hidden=state==="done";
    const messages={ready:"Проверьте параметры перед подтверждением.",
      expired:"Карточка устарела. Подготовьте запись заново.",
      submitting:"Подтверждаем операцию…",checking:"Проверяем результат…",
      unknown:"Результат не подтверждён. Сначала проверьте его, не создавайте новую запись.",
      done:view.success};
    status.textContent=messages[state];
    status.dataset.state=state;
    if(state!=="ready")clearTimeout(timer);
  }
  async function submit(event,action) {
    if(!event.isTrusted||destroyed)return;
    paint();
    if(action==="confirm"?state!=="ready":state!=="unknown")return;
    state=action==="confirm"?"submitting":"checking";paint();
    try {
      const result=await (action==="confirm"?onConfirm:onReceipt)({operation,preview:p});
      if(destroyed)return;
      state=verifiedReceipt(operation,p,result)?"done":"unknown";
    } catch { if(!destroyed)state="unknown"; }
    paint();
  }
  confirm.addEventListener("click",event=>void submit(event,"confirm"));
  receipt.addEventListener("click",event=>void submit(event,"receipt"));
  edit.addEventListener("click",event=>{
    if(!event.isTrusted||destroyed||!["ready","expired"].includes(state)||typeof onEdit!=="function")return;
    // Invalidate this exact card before requesting a fresh preview.
    destroy();
    onEdit({operation,preview:p});
  });
  function destroy() {
    if(destroyed)return;
    destroyed=true;clearTimeout(timer);article.remove();
    if(mounted.get(container)===controller)mounted.delete(container);
  }
  timer=setTimeout(paint,Math.max(0,Math.min(p.expires_at*1000-Date.now(),2147483647)));
  paint();
  const controller=Object.freeze({destroy});
  mounted.set(container,controller);
  return controller;
}

// Simple shared picker for the draft workflow. Only IDs returned by the host
// may be selected; the next availability/preview is always fetched by the host.
export function mountBookingPicker(container,{label,choices,value,onSelect}) {
  if(!(container instanceof HTMLElement)||typeof label!=="string"||
     !Array.isArray(choices)||typeof onSelect!=="function")throw new TypeError("Invalid picker");
  const snapshot=structuredClone(choices);
  const ids=new Set();
  for(const choice of snapshot) {
    if(!choice||typeof choice.label!=="string"||
       !((typeof choice.value==="string"&&choice.value.length>0)||
         (Number.isSafeInteger(choice.value)&&choice.value>0))||
       ids.has(String(choice.value)))throw new TypeError("Invalid picker choice");
    ids.add(String(choice.value));
  }
  const wrapper=el("label","sg-booking-picker");
  wrapper.append(el("span","",label));
  const select=el("select","");
  const placeholder=el("option","","Выберите");placeholder.value="";placeholder.disabled=true;
  select.append(placeholder);
  for(const choice of snapshot) {
    const option=el("option","",choice.label);option.value=String(choice.value);select.append(option);
  }
  select.value=ids.has(String(value))?String(value):"";
  select.disabled=snapshot.length===0;
  mounted.get(container)?.destroy();
  wrapper.append(select);container.replaceChildren(wrapper);
  let destroyed=false;
  select.addEventListener("change",event=>{
    if(!event.isTrusted||destroyed)return;
    const picked=snapshot.find(c=>String(c.value)===select.value);
    if(picked)onSelect(picked.value);
  });
  const controller=Object.freeze({destroy(){
    destroyed=true;wrapper.remove();
    if(mounted.get(container)===controller)mounted.delete(container);
  }});
  mounted.set(container,controller);
  return controller;
}
