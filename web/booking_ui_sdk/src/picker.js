const mounted = new WeakMap();
function el(tag, cls, text) {
  const node=document.createElement(tag);
  if(cls) node.className=cls;
  if(text!==undefined) node.textContent=text;
  return node;
}
// Simple shared picker for the draft workflow. Only IDs returned by the host
// may be selected; the next availability/preview is always fetched by the host.
export function mountBookingPicker(container,{label,choices,value,onSelect,disabled=false,id,placeholderText="Выберите"}) {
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
  const placeholder=el("option","",placeholderText);placeholder.value="";placeholder.disabled=true;
  select.append(placeholder);
  for(const choice of snapshot) {
    const option=el("option","",choice.label);option.value=String(choice.value);select.append(option);
  }
  select.value=ids.has(String(value))?String(value):"";
  select.disabled=disabled||snapshot.length===0;
  if(id)select.id=id;
  mounted.get(container)?.destroy();
  wrapper.append(select);container.replaceChildren(wrapper);
  let destroyed=false;
  select.addEventListener("change",()=>{
    // Selection changes local draft state only, not a booking mutation.
    if(destroyed||select.disabled)return;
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
