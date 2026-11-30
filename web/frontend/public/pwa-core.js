/* ServGo shared PWA lifecycle. No auth, business data or module-specific UI. */
(() => {
  'use strict'
  if (window.ServGoPWA) return
  const canonical = location.origin === 'https://servgo.ru'
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)
  const eligible = (canonical || local) && window.top === window
  const standalone = window.matchMedia('(display-mode: standalone)')
  const fullscreen = window.matchMedia('(display-mode: fullscreen)')
  let installEvent = null
  let registration = null
  let registrationPromise = null
  let captureInstallPrompt = false
  let installed = false
  let updated = false
  const sw = navigator.serviceWorker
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
      canonical,
    })
  }
  function publish() {
    const current = state()
    document.documentElement.dataset.pwaMode = current.mode
    window.dispatchEvent(new CustomEvent('servgo-pwa-state', { detail: current }))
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
      registrationPromise = sw.register('/sw.js', { scope: '/' }).then(value => {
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
  async function checkForUpdate() {
    const value = await register()
    if (!value) return false
    try { await value.update(); return true } catch { return false }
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
  window.ServGoPWA = Object.freeze({ state, install, register, checkForUpdate, enableInstallPrompt })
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
    if (document.readyState === 'complete') void register()
    else window.addEventListener('load', register, { once: true })
  }
  for (const media of [standalone, fullscreen]) {
    if (media.addEventListener) media.addEventListener('change', publish)
    else media.addListener?.(publish)
  }
  window.addEventListener('pageshow', publish)
  publish()
})()
