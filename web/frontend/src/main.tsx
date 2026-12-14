import { StrictMode, useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
// Шрифты свои, а не с Google Fonts: у части российских провайдеров Google Fonts не открывается,
// и страница оставалась пустой до таймаута.
import '@fontsource-variable/onest/index.css'
import '@fontsource-variable/montserrat/index.css'
import './index.css'
import App from './App'
import { RecoveryBoundary, RootRecovery } from './components/RecoveryBoundary'
import { initTelegramWebApp } from './utils/telegram'
import { initializeServgoTheme } from './utils/servgoTheme'

window.dispatchEvent(new Event('servgo:app-starting'))

function BootCommitted() {
  useEffect(() => {
    window.dispatchEvent(new Event('servgo:app-ready'))
  }, [])
  return null
}

try {
  initTelegramWebApp()
  initializeServgoTheme()
} catch (error) {
  window.dispatchEvent(new Event('servgo:app-failed'))
  throw error
}

// The shared core registers the root worker. Preserve recovery when the core asset is unavailable.
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    if ('ServGoPWA' in window) return
    const local = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)
    if (window.top !== window || (location.origin !== 'https://servgo.ru' && !local)) return
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch((error) => {
      console.warn('ServGo service worker registration failed:', error)
    })
  })
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <RecoveryBoundary fallback={<RootRecovery />}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </RecoveryBoundary>
    <BootCommitted />
  </StrictMode>,
)
