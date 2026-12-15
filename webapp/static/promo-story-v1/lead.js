(() => {
  const box=document.querySelector('#lead-inline');
  const scene=document.querySelector('#start');
  if(!box||!scene)return;
  const frame=box.querySelector('iframe');
  const title=box.querySelector('#lead-title');
  const close=box.querySelector('.lead-close');
  const fallback=box.querySelector('.lead-fallback');
  const actions=scene.querySelector('.close-actions');
  const triggers=[...document.querySelectorAll('[data-lead-open]')];
  let timeout=0;
  const revealFields=()=>frame.classList.add('is-ready');

  const expand=value=>{
    box.hidden=!value;
    actions.hidden=value;
    triggers.forEach(a=>a.setAttribute('aria-expanded',String(value)));
  };
  expand(false);
  triggers.forEach(a=>a.addEventListener('click', e=>{
    if(e.defaultPrevented||e.button!==0||e.ctrlKey||e.metaKey||e.altKey||e.shiftKey)return;
    e.preventDefault();
    expand(true);
    if(!frame.getAttribute('src')){
      frame.addEventListener('load',revealFields,{once:true});
      frame.src=new URL('/static/platform-request.html?v=4&view=inline',a.href).href;
      timeout=setTimeout(()=>{revealFields();fallback.hidden=false;},5000);
    }
    const focus=()=>{
      if(box.hidden)return;
      title.focus({preventScroll:true});
      const r=title.getBoundingClientRect();
      if(r.top<70||r.bottom>innerHeight-60)title.scrollIntoView({block:'center'});
    };
    if(location.hash!=='#start'){
      location.hash='start';
      // Hash navigation lets the existing story controller activate the last scene.
      addEventListener('hashchange',()=>requestAnimationFrame(focus),{once:true});
    }else requestAnimationFrame(focus);
  }));
  close.addEventListener('click',()=>{
    expand(false);
    actions.querySelector('[data-lead-open]').focus();
  });
  addEventListener('message',e=>{
    if(e.origin!=='https://promo.servgo.ru'||e.source!==frame.contentWindow||e.data?.type!=='servgo-inline-size')return;
    if(!Number.isInteger(e.data.height)||e.data.height<120||e.data.height>1100)return;
    clearTimeout(timeout);
    frame.style.height=e.data.height+'px';
    revealFields();
  });
})();
