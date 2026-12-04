const mounted = new WeakMap();
function el(tag, cls, text) {
  const node=document.createElement(tag);
  if(cls) node.className=cls;
  if(text!==undefined) node.textContent=text;
  return node;
}
function validatedChoices(choices) {
  if(!Array.isArray(choices))throw new TypeError("Invalid picker choices");
  const snapshot=structuredClone(choices);
  const ids=new Set();
  for(const choice of snapshot) {
    if(!choice||typeof choice.label!=="string"||
       !((typeof choice.value==="string"&&choice.value.length>0)||
         (Number.isSafeInteger(choice.value)&&choice.value>0))||
       ids.has(String(choice.value)))throw new TypeError("Invalid picker choice");
    ids.add(String(choice.value));
  }
  return snapshot;
}
// Local draft selection only. Preserve the native select node and focus when
// the host refreshes options, selection or disabled state.
export function mountBookingPicker(container,options) {
  if(!(container instanceof HTMLElement))throw new TypeError("Invalid picker");
  const wrapper=el("label","sg-booking-picker");
  const caption=el("span","");
  const select=el("select","");
  wrapper.append(caption,select);
  let snapshot=[], current, destroyed=false;
  function update({label,choices,value,onSelect,disabled=false,id,placeholderText="Выберите"}) {
    if(destroyed)return;
    if(typeof label!=="string"||typeof onSelect!=="function")throw new TypeError("Invalid picker");
    const next=validatedChoices(choices);
    if(!current||JSON.stringify(next)!==JSON.stringify(snapshot)||current.placeholderText!==placeholderText) {
      const placeholder=el("option","",placeholderText);
      placeholder.value="";placeholder.disabled=true;
      const options=next.map(choice=>{
        const option=el("option","",choice.label);option.value=String(choice.value);return option;
      });
      select.replaceChildren(placeholder,...options);
    }
    snapshot=next;
    current={onSelect,placeholderText};
    caption.textContent=label;
    if(id)select.id=id;else select.removeAttribute("id");
    select.value=snapshot.some(c=>String(c.value)===String(value))?String(value):"";
    select.disabled=disabled||snapshot.length===0;
  }
  update(options);
  mounted.get(container)?.destroy();
  container.replaceChildren(wrapper);
  select.addEventListener("change",()=>{
    if(destroyed||select.disabled)return;
    const picked=snapshot.find(c=>String(c.value)===select.value);
    if(picked)current.onSelect(picked.value);
  });
  const controller=Object.freeze({update,destroy(){
    if(destroyed)return;
    destroyed=true;wrapper.remove();
    if(mounted.get(container)===controller)mounted.delete(container);
  }});
  mounted.set(container,controller);
  return controller;
}
