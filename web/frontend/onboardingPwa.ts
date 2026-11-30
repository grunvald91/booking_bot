// Produce the canonical document from the existing trusted promo template.
// The promo deployment remains unchanged. Never import its persisted drafts.
export function buildOnboardingPwa(source: string): string {
  function replaceOnce(before: string, after: string) {
    if (source.split(before).length !== 2) throw new Error('Onboarding template changed: ' + before.slice(0, 80))
    source = source.replace(before, () => after)
  }
  replaceOnce('<meta name="theme-color" content="#ffffff">', '<meta name="theme-color" content="#ffffff">\n  <meta name="robots" content="noindex,nofollow,noarchive">\n  <link rel="icon" type="image/svg+xml" href="/favicon.svg">\n  <link rel="manifest" href="/manifest.webmanifest">\n  <link rel="apple-touch-icon" href="/apple-touch-icon.png">\n  <meta name="apple-mobile-web-app-capable" content="yes">\n  <meta name="apple-mobile-web-app-title" content="ServGo">\n  <script defer src="/pwa-core.js"></script>')
  // In-memory only: no form contents or idempotency payload in origin-wide storage.
  replaceOnce("const KEY='servgo-owner-onboarding-v1';", "const draft = new Map();\n    const formMemory = {getItem: key => draft.get(key) ?? null, setItem: (key, value) => draft.set(key, value), removeItem: key => draft.delete(key)};\n    const KEY='servgo-owner-onboarding-v1';")
  source = source.replaceAll('localStorage.', 'formMemory.')
  if (/\b(?:localStorage|sessionStorage|indexedDB)\b/.test(source)) throw new Error('Persistent onboarding storage is forbidden')
  replaceOnce('Черновик сохранится в этом браузере.', 'Данные остаются только в открытой анкете. Перед закрытием скачайте копию или отправьте заявку.')
  replaceOnce('Черновик останется на вашем устройстве.', 'Черновик не сохраняется автоматически после закрытия или обновления страницы.')
  replaceOnce('Очистить черновик на устройстве', 'Очистить анкету')
  replaceOnce('Удалить все введённые данные и отметки с этого устройства?', 'Удалить все введённые данные и отметки в этой анкете?')
  replaceOnce('Откройте анкету на promo.servgo.ru.', 'Откройте анкету на servgo.ru.')
  replaceOnce('Ошибка сети. Ваш черновик сохранён; повторите отправку.', 'Ошибка сети. Данные остаются в открытой анкете; повторите отправку.')
  replaceOnce("method:'POST',credentials:'omit',", "method:'POST',credentials:'omit',cache:'no-store',")
  // A native keyboard/scroll gesture must not be interpreted as a destructive action.
  replaceOnce('</style>', '\n  @media (pointer:coarse){button,.btn,.add,.remove-entry,.icon-btn{min-height:44px;min-width:44px}.task-check{min-width:24px;min-height:24px}}\n  @media (prefers-reduced-motion:reduce){html{scroll-behavior:auto}*,*::before,*::after{animation-duration:0.01ms!important;transition-duration:0.01ms!important}}\n  :focus-visible{outline:2px solid var(--accent);outline-offset:3px}\n  </style>')
  replaceOnce("const button=$('submitBtn');button.disabled=true;", "const button=$('submitBtn');if(button.disabled)return;button.disabled=true;")
  replaceOnce("const resultStatus=(message,kind='info')=>{const el=$('submitStatus');", "const resultStatus=(message,kind='info')=>{const el=$('submitStatus');el.setAttribute('role','status');el.setAttribute('aria-live','polite');")
  // Prevent a back/forward cache or shared device from showing a previous form.
  replaceOnce("makeDays();addRow('service');addRow('staff');restore();initialized=true;updateProgress();", "makeDays();addRow('service');addRow('staff');restore();initialized=true;updateProgress();\n    document.querySelectorAll('input,textarea,select').forEach(el=>el.setAttribute('autocomplete','off'));\n    for(const tpl of document.querySelectorAll('template'))tpl.content.querySelectorAll('input,textarea,select').forEach(el=>el.setAttribute('autocomplete','off'));\n    window.addEventListener('beforeunload',event=>{if(draft.has(KEY)||$('submitBtn').disabled){event.preventDefault();event.returnValue='';}});\n    window.addEventListener('pagehide',()=>{draft.clear();document.querySelectorAll('input,textarea,select').forEach(el=>{if(el.type==='checkbox'||el.type==='radio')el.checked=false;else el.value=''});$('submitStatus').textContent='';});\n    window.addEventListener('pageshow',event=>{if(event.persisted)location.reload()});")
  replaceOnce('<body>', '<body>\n  <a href="/" style="display:block;padding:12px 24px;color:var(--accent);font-weight:600">← ServGo</a>')
  return source
}
