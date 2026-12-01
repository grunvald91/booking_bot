/* ServGo shared PWA lifecycle. No auth, business data or module-specific UI. */
(() => {
  'use strict'
  if (window.ServGoPWA) return
  const canonical = location.origin === 'https://servgo.ru'
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)
  const eligible = (canonical || local) && window.top === window
  const standalone = window.matchMedia?.('(display-mode: standalone)') || { matches: false }
  const fullscreen = window.matchMedia?.('(display-mode: fullscreen)') || { matches: false }
  let installEvent = null
  let registration = null
  let registrationPromise = null
  let captureInstallPrompt = false
  let installed = false
  let updated = false
  let sw = null
  try { sw = navigator.serviceWorker } catch { /* restricted browsing context */ }
  let previousController = sw?.controller || null
  function mode() {
    if (navigator.standalone || standalone.matches || fullscreen.matches) return 'installed'
    if (window.Telegram?.WebApp?.initData) return 'telegram'
    return 'browser'
  }
  function state() {
    return Object.freeze({
      mode: mode(), canInstall: eligible && mode() === 'browser' && !installed && !!installEvent,
      updateAvailable: updated, registered: !!registration,
      canonical, eligible, installed,
    })
  }
  function publish() {
    const current = state()
    document.documentElement.dataset.pwaMode = current.mode
    window.dispatchEvent(new CustomEvent('servgo-pwa-state', { detail: current }))
    renderPanel()
  }
  async function install() {
    if (!state().canInstall) return 'unavailable'
    const prompt = installEvent
    installEvent = null
    publish()
    try {
      await prompt.prompt()
      const choice = await prompt.userChoice
      if (choice?.outcome === 'accepted') installed = true
      return choice?.outcome === 'accepted' ? 'accepted' : 'dismissed'
    } catch {
      return 'unavailable'
    } finally {
      publish()
    }
  }
  function register() {
    if (!eligible || !sw) return Promise.resolve(null)
    if (!registrationPromise) {
      registrationPromise = Promise.resolve().then(() => sw.register('/sw.js', { scope: '/' })).then(value => {
        registration = value
        publish()
        return value
      }).catch(() => {
        registrationPromise = null
        publish()
        return null
      })
    }
    return registrationPromise
  }
  let updatePromise = null
  function checkForUpdate() {
    if (!updatePromise) {
      updatePromise = (async () => {
        const value = await register()
        if (!value) return false
        try { await value.update(); return true } catch { return false }
      })().finally(() => { updatePromise = null })
    }
    return updatePromise
  }
  function onControllerChange() {
    const next = sw.controller
    if (previousController && next && next !== previousController) updated = true
    previousController = next
    publish()
    // Never force reload a form, recording, booking or active studio task.
  }
  function enableInstallPrompt() {
    captureInstallPrompt = true
  }
  // Common UI for React and trusted canonical server-rendered shells.
  // No modal or automatic refresh on page load. Only explicit user actions.
  let panel = null
  let opener = null
  let busy = false
  let notice = ''
  let stylesheet = null
  function node(tag, name, content) {
    const element = document.createElement(tag)
    if (name) element.className = name
    if (content) element.textContent = content
    return element
  }
  function ensureStyles() {
    if (!stylesheet) {
      stylesheet = document.querySelector?.('link[rel="stylesheet"][href="/pwa-controls.css"]') || null
      if (stylesheet) return
      stylesheet = node('link')
      stylesheet.rel = 'stylesheet'
      stylesheet.href = '/pwa-controls.css'
      document.head.append(stylesheet)
    }
  }
  function renderPanel() {
    if (!panel?.open) return
    const s = state()
    const active = s.mode === 'installed' || s.installed
    const online = navigator.onLine !== false
    const status = panel.querySelector('[data-pwa-summary]')
    status.textContent = active ? 'ServGo установлено' : 'ServGo в браузере'
    const installButton = panel.querySelector('[data-pwa-install]')
    installButton.hidden = active
    installButton.disabled = busy || !s.canInstall
    const instructions = panel.querySelector('[data-pwa-instructions]')
    instructions.hidden = active || s.canInstall
    const check = panel.querySelector('[data-pwa-check]')
    check.disabled = busy || !online || !sw
    const refresh = panel.querySelector('[data-pwa-refresh]')
    refresh.hidden = !s.updateAvailable
    refresh.disabled = busy || !online
    panel.querySelector('[data-pwa-message]').textContent = notice || (!online
      ? 'Нет соединения. Обновление будет доступно после подключения.'
      : s.updateAvailable
        ? 'Новая версия готова. Завершите текущую работу перед обновлением.'
        : '')
  }
  function openSettings(trigger) {
    if (!eligible || mode() === 'telegram' || !document.body || !document.createElement) return false
    ensureStyles()
    if (panel?.open) return true
    if (!panel) {
      panel = node('dialog', 'sg-pwa-panel')
      panel.setAttribute('aria-labelledby', 'sg-pwa-title')
      const head = node('div', 'sg-pwa-head')
      const title = node('h2', '', 'Приложение ServGo')
      title.id = 'sg-pwa-title'
      title.tabIndex = -1
      const close = node('button', 'sg-pwa-close', '×')
      close.type = 'button'
      close.setAttribute('aria-label', 'Закрыть')
      close.addEventListener('click', () => panel.close())
      head.append(title, close)
      const summary = node('p', 'sg-pwa-summary')
      summary.setAttribute('data-pwa-summary', '')
      const installButton = node('button', 'sg-pwa-primary', 'Установить ServGo')
      installButton.type = 'button'
      installButton.setAttribute('data-pwa-install', '')
      installButton.addEventListener('click', async () => {
        if (busy || !state().canInstall) return
        busy = true
        notice = ''
        renderPanel()
        const result = await install()
        busy = false
        notice = result === 'accepted' ? 'Запрос установки принят.' : result === 'dismissed'
          ? 'Установка отменена. Можно воспользоваться меню браузера.' : 'Установка недоступна в этом браузере.'
        renderPanel()
      })
      const instructions = node('div', 'sg-pwa-instructions')
      instructions.setAttribute('data-pwa-instructions', '')
      instructions.append(
        node('p', '', 'Если кнопка установки недоступна, воспользуйтесь меню браузера.'),
        node('p', '', 'iPhone / iPad: Safari → «Поделиться» → «На экран Домой».'),
        node('p', '', 'Android и компьютер: меню браузера → «Установить приложение» или «Добавить на главный экран», если доступно.')
      )
      const check = node('button', 'sg-pwa-secondary', 'Проверить обновления')
      check.type = 'button'
      check.setAttribute('data-pwa-check', '')
      check.addEventListener('click', async () => {
        if (busy || navigator.onLine === false) return
        busy = true
        notice = 'Проверяем обновления…'
        renderPanel()
        const ok = await checkForUpdate()
        busy = false
        notice = !ok ? 'Не удалось проверить обновления. Попробуйте позже.' : updated
          ? 'Новая версия готова. Завершите текущую работу перед обновлением.'
          : 'Проверка завершена. Если найдена новая версия, она будет подготовлена автоматически.'
        renderPanel()
      })
      const refresh = node('button', 'sg-pwa-primary', 'Обновить приложение')
      refresh.type = 'button'
      refresh.setAttribute('data-pwa-refresh', '')
      refresh.addEventListener('click', () => {
        if (busy || !updated || navigator.onLine === false) return
        if (!window.confirm('Завершите запись, диктовку и редактирование. Несохранённые данные могут быть потеряны. Обновить эту страницу?')) return
        // Studio may render a POST response. Navigate with an explicit GET,
        // never replay the previous form submission via location.reload().
        location.replace(location.href)
      })
      const message = node('p', 'sg-pwa-message')
      message.setAttribute('data-pwa-message', '')
      message.setAttribute('role', 'status')
      message.setAttribute('aria-live', 'polite')
      panel.append(head, summary, installButton, instructions, check, refresh, message)
      document.body.append(panel)
      panel.addEventListener('close', () => {
        if (opener?.isConnected) opener.focus({ preventScroll: true })
        opener = null
      })
    }
    if (typeof panel.showModal !== 'function') return false
    opener = trigger || document.activeElement
    panel.showModal()
    panel.querySelector('#sg-pwa-title').focus({ preventScroll: true })
    renderPanel()
    return true
  }
  function attachServerControls() {
    if (!eligible || mode() === 'telegram' || !document.querySelectorAll) return
    const path = location.pathname
    let selectors = []
    if (path === '/api/owner-mail/workspace' || path === '/api/owner-mail/workspace/mailbox') {
      selectors = ['.mail-workspace-links']
    } else if ((path === '/studio' || path.startsWith('/studio/') || path === '/intelligence') &&
      !path.toLowerCase().split('/').some(part => ['sso','login','logout','oauth','callback','group-callback','api','assets','files','design-preview'].includes(part))) {
      // Existing desktop and mobile menus; no new floating overlay.
      selectors = ['.sidebar-foot', '.m-more-list', '.sidebar-bottom']
      if (!selectors.some(selector => document.querySelector(selector))) selectors = ['header.topbar', 'header.dp-hello', 'header.sg-mobile-shell-head']
    }
    let attached = false
    for (const selector of selectors) for (const target of document.querySelectorAll(selector)) {
      if (target.querySelector('[data-servgo-pwa-entry]')) { attached = true; continue }
      const button = node('button', 'sg-pwa-entry', 'Приложение ServGo')
      button.type = 'button'
      button.setAttribute('data-servgo-pwa-entry', '')
      button.setAttribute('aria-haspopup', 'dialog')
      button.addEventListener('click', () => openSettings(button))
      target.append(button)
      attached = true
    }
    if (attached) {
      ensureStyles()
      enableInstallPrompt()
    }
  }
  // Only react to an actual visual-viewport occlusion with an editable focused.
  // Native resize already works through CSS; never treat pinch-zoom as a keyboard.
  let viewportFrame = 0
  function syncViewport() {
    viewportFrame = 0
    const root = document.documentElement
    const vv = window.visualViewport
    const focus = document.activeElement
    const editable = !!focus && !focus.readOnly && !focus.disabled &&
      (focus.isContentEditable || focus.tagName === 'TEXTAREA' ||
        (focus.tagName === 'INPUT' && /^(text|tel|email|number|password|search|url)$/i.test(focus.type || 'text')))
    const layoutHeight = root.clientHeight || window.innerHeight || 0
    const top = vv ? Math.max(0, vv.offsetTop || 0) : 0
    const bottom = vv ? Math.max(0, layoutHeight - vv.height - top) : 0
    const keyboard = eligible && mode() === 'installed' && editable && vv &&
      Math.abs(vv.scale - 1) < 0.02 && layoutHeight - vv.height > 120
    if (!root.style) return
    if (keyboard) {
      root.dataset.sgKeyboard = 'open'
      root.style.setProperty('--sg-keyboard-top', Math.round(top) + 'px')
      root.style.setProperty('--sg-keyboard-bottom', Math.round(bottom) + 'px')
      root.style.setProperty('--sg-keyboard-height', Math.round(vv.height) + 'px')
    } else {
      delete root.dataset.sgKeyboard
      for (const prop of ['--sg-keyboard-top','--sg-keyboard-bottom','--sg-keyboard-height']) root.style.removeProperty(prop)
    }
  }
  function queueViewport() {
    if (viewportFrame || !window.requestAnimationFrame) return
    viewportFrame = window.requestAnimationFrame(syncViewport)
  }
  window.ServGoPWA = Object.freeze({ state, install, register, checkForUpdate, enableInstallPrompt, openSettings })
  if (eligible) {
    window.addEventListener('beforeinstallprompt', event => {
      // Until an explicit UI opts in, preserve the browser's native offer.
      if (!captureInstallPrompt || mode() !== 'browser') return
      event.preventDefault()
      installEvent = event
      publish()
    })
    window.addEventListener('appinstalled', () => {
      installEvent = null
      installed = true
      publish()
    })
    sw?.addEventListener('controllerchange', onControllerChange)
    if (document.body) attachServerControls()
    window.visualViewport?.addEventListener('resize', queueViewport)
    window.visualViewport?.addEventListener('scroll', queueViewport)
    window.addEventListener('resize', queueViewport)
    document.addEventListener?.('focusin', queueViewport)
    document.addEventListener?.('focusout', queueViewport)
    window.addEventListener('pageshow', queueViewport)
    queueViewport()
    window.addEventListener('online', renderPanel)
    window.addEventListener('offline', renderPanel)
    if (document.readyState === 'complete') void register()
    else window.addEventListener('load', () => { attachServerControls(); publish(); void register() }, { once: true })
  }
  for (const media of [standalone, fullscreen]) {
    if (media.addEventListener) media.addEventListener('change', publish)
    else media.addListener?.(publish)
  }
  window.addEventListener('pageshow', publish)
  publish()
})()
