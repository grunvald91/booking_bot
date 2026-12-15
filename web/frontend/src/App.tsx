import { lazy, Suspense, useState, useEffect, useRef } from 'react'
import { Routes, Route, Navigate, useSearchParams, useLocation, useNavigate } from 'react-router-dom'
import { api, ApiError } from './api/client'
import { clearLogin, saveLogin } from './authUtils'
import { Layout } from './components/Layout'
import { AdminShell } from './components/AdminShell'
import { ClientShell } from './components/ClientShell'
import { RecoveryBoundary, RecoveryActions } from './components/RecoveryBoundary'
import { OfflineNotice } from './components/OfflineNotice'
import { cleanupExpiredOfflineSnapshots } from './utils/offlineStore'
import { HomePage } from './pages/client/HomePage'
import { BusinessPage } from './pages/client/BusinessPage'
import { BusinessBlogPage } from './pages/client/BusinessBlogPage'
import { BookingStatusPage } from './pages/client/BookingStatusPage'
import { MyBookingsPage } from './pages/client/MyBookingsPage'
import { SubscriptionsPage } from './pages/client/SubscriptionsPage'
import { LoginPage } from './pages/client/LoginPage'
import { YandexLoginPage } from './pages/client/YandexLoginPage'
import { VkLoginPage } from './pages/client/VkLoginPage'
import { OwnerMailPage } from './pages/client/OwnerMailPage'
import { GrowthWorkspacePage } from './pages/client/GrowthWorkspacePage'
import { StudioSignInPage } from './pages/client/StudioSignInPage'
import { AccountPage } from './pages/client/AccountPage'
import { PrepaymentsPage } from './pages/admin/PrepaymentsPage'
import { AdminPaymentAttention } from './components/AdminPaymentAttention'
import { AdminDashboard } from './pages/admin/AdminDashboard'
import { ServicesPage } from './pages/admin/ServicesPage'
import { EmployeesPage } from './pages/admin/EmployeesPage'
import { AnalyticsPage } from './pages/admin/AnalyticsPage'
import { ContactsPage } from './pages/admin/ContactsPage'
import { SubscriptionsAdminPage } from './pages/admin/SubscriptionsAdminPage'
import { ChatPage } from './pages/client/ChatPage'
import { NotFoundPage } from './pages/client/NotFoundPage'
import { SalesInboxPage } from './pages/admin/SalesInboxPage'
import { SalesSettingsPage } from './pages/admin/SalesSettingsPage'
import { RentalBookingStatusPage } from './pages/client/RentalBookingStatusPage'
import { LegalPage } from './pages/client/LegalPage'
import { applySeo } from './utils/seo'
import { postLoginPath, loginPathFor } from './utils/postLogin'
import { routeAccess, showStartupShell } from './utils/authRouteAccess'
import { AirFrame } from './pages/client/AirFrame'
import { invalidateServGoPush } from './utils/pwa'

const BookingPage = lazy(() => import('./pages/client/BookingPage').then(module => ({ default: module.BookingPage })))
const MasterPage = lazy(() => import('./pages/master/MasterPage').then(module => ({ default: module.MasterPage })))
const SchedulePage = lazy(() => import('./pages/admin/SchedulePage').then(module => ({ default: module.SchedulePage })))
const SettingsPage = lazy(() => import('./pages/admin/SettingsPage').then(module => ({ default: module.SettingsPage })))

/** Redirect /book?business_id=X → /book/X, or /book → / */
function BookRedirect() {
  const [params] = useSearchParams()
  const bizId = params.get('business_id')
  if (bizId) return <Navigate to={`/book/${bizId}`} replace />
  return <Navigate to="/" replace />
}

/** Redirect /schedule, /analytics, /calendar → admin routes */
function LegacyAdminRedirect({ to }: { to: string }) {
  return <Navigate to={to} replace />
}

/** Finish Growth -> ServGo sign-out on the canonical same-origin PWA. */
function UnifiedLogoutPage() {
  const navigate = useNavigate()
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true
    void clearLogin()
      .then(() => { if (active) navigate('/login?logged_out=1', { replace: true }) })
      .catch(() => { if (active) setError('Не удалось завершить выход на сервере. Проверьте интернет и повторите.') })
    return () => { active = false }
  }, [navigate, attempt])
  if (error) return <main role="alert" style={{ padding: 24 }}>
    <p>{error}</p>
    <button type="button" onClick={() => { setError(''); setAttempt(n => n + 1) }}>Повторить выход</button>
  </main>
  return <div role="status" style={{ padding: 24 }}>Завершаем выход из аккаунта…</div>
}

function explicitlyLoggedOut() {
  return localStorage.getItem('servgoExplicitLogout') === '1' || sessionStorage.getItem('servgoExplicitLogout') === '1'
}

/** A neutral frame with real navigation, but no account or company data. */
function StartupShell() {
  const { pathname } = useLocation()
  const workspace = pathname.startsWith('/admin') || pathname.startsWith('/workspace')
  const title = workspace ? 'Рабочее пространство' : pathname === '/my' ? 'Мои записи' : 'ServGo'
  return <AirFrame label={title} tabs sessionPending>
    <section className="bf-screen" aria-label={title}>
      <div className="bf-inner bf-page bf-shell-page">
        <h1 className="bf-h2">{title}</h1>
        <div role="status" aria-live="polite" aria-busy="true">
          <p className="bf-intro">Восстанавливаем вход…</p>
          <div className="bf-list" aria-hidden="true">
            {[1, 2, 3].map(i => <div key={i} className="bf-biz is-skeleton">
              <span className="bf-thumb bf-skel" />
              <span className="bf-biz-body"><span className="bf-skel" style={{ width: '62%', height: 13 }} />
                <span className="bf-skel" style={{ width: '88%', height: 10, marginTop: 6 }} /></span>
            </div>)}
          </div>
        </div>
      </div>
    </section>
  </AirFrame>
}

/** Only used inside the already-authorized route, never during session restore. */
function SectionLoading({ title, admin = false, tabs = true }: { title: string; admin?: boolean; tabs?: boolean }) {
  const content = <div role="status" aria-busy="true" aria-live="polite">
    <p className="ds-sub">Загружаем раздел…</p>
    <div aria-hidden="true" style={{ display: 'grid', gap: 12, marginTop: 12 }}>
      {[1, 2, 3].map(i => <div key={i} className="skeleton" style={{ height: 84, borderRadius: 'var(--r-lg)' }} />)}
    </div>
  </div>
  return admin
    ? <AdminShell title={title} loadingOnly>{content}</AdminShell>
    : <ClientShell title={title} tabs={tabs}>{content}</ClientShell>
}

function ProtectedRoute({ children, restorationPending, loginPath }: { children: React.ReactNode; restorationPending: boolean; loginPath?: string }) {
  const location = useLocation()
  const access = routeAccess(
    localStorage.getItem('token'), localStorage.getItem('userRole'), false, restorationPending,
    localStorage.getItem('servgoExplicitLogout') === '1' || sessionStorage.getItem('servgoExplicitLogout') === '1',
  )
  if (access === 'wait') return <StartupShell />
  if (access === 'login') return <Navigate to={loginPath || loginPathFor(location.pathname, location.search)} replace />
  return <>{children}</>
}

function AdminRoute({ children, restorationPending }: { children: React.ReactNode; restorationPending: boolean }) {
  const location = useLocation()
  const access = routeAccess(
    localStorage.getItem('token'), localStorage.getItem('userRole'), true, restorationPending,
    localStorage.getItem('servgoExplicitLogout') === '1' || sessionStorage.getItem('servgoExplicitLogout') === '1',
  )
  if (access === 'wait') return <StartupShell />
  if (access === 'login') return <Navigate to={loginPathFor(location.pathname, location.search)} replace />
  return <>{children}</>
}

// Мета-теги по маршруту. Страница бизнеса ставит свои сама, когда загрузит данные.
function RouteSeo() {
  const { pathname } = useLocation()
  useEffect(() => {
    if (pathname.startsWith('/business/')) return
    // В поиск идут только главная и страницы бизнесов; всё остальное — служебное или личное.
    applySeo({ path: pathname, noindex: pathname !== '/' })
  }, [pathname])
  return null
}

function App() {
  const [authRestoring, setAuthRestoring] = useState(true)
  const [authRevoking, setAuthRevoking] = useState(false)
  const [sessionVersion, setSessionVersion] = useState(0)
  const location = useLocation()
  const navigate = useNavigate()
  const navigateRef = useRef(navigate)
  navigateRef.current = navigate
  // Enforce the approved seven-day retention when the PWA is next opened.
  useEffect(() => { void cleanupExpiredOfflineSnapshots().catch(console.warn) }, [])

  // localStorage changes are broadcast to other tabs by the browser. Full
  // navigation clears React's in-memory bookings, modal state and cached roles.
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== 'token' || event.oldValue === event.newValue) return
      // Another tab logged out or switched users; never keep showing its data.
      window.location.reload()
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])
  useEffect(() => {
    let active = true
    let committing = false
    let revoking = false
    const controller = new AbortController()
    const originalToken = localStorage.getItem('token')
    const current = () => active && !controller.signal.aborted &&
      !explicitlyLoggedOut() && localStorage.getItem('token') === originalToken
    const finish = () => {
      active = false
      controller.abort()
      setAuthRestoring(false)
    }
    const onExternalLogin = () => { if (!committing && !revoking) finish() }
    const onAccountChanged = () => {
      if (committing || revoking) return
      finish()
      // Login callbacks own their navigation; do not remount them mid-submit.
      if (!window.location.pathname.startsWith('/login')) setSessionVersion(n => n + 1)
    }
    // Preserve the established logout contract: the calling screen finishes
    // remote cookie cleanup before navigating. Only cancel a pending restore.
    const onLogout = () => { if (!revoking) finish() }
    window.addEventListener('servgo-login-saved', onExternalLogin)
    window.addEventListener('servgo-account-changed', onAccountChanged)
    window.addEventListener('servgo-logout', onLogout)
    const commit = (login: Awaited<ReturnType<typeof api.sharedSession>>) => {
      if (!current()) return false
      committing = true
      try { saveLogin(login) } finally { committing = false }
      return true
    }
    async function restoreAuth() {
      try {
        if (window.location.pathname === '/logout' || explicitlyLoggedOut()) return
        const initData = window.Telegram?.WebApp?.initData
        if (initData) {
          try {
            const login = await api.telegramAuth(initData, controller.signal)
            if (!commit(login)) return
            // Restore the existing master redirect only while still on home.
            if (window.location.pathname === '/' && !sessionStorage.getItem('servgoMasterRedirect')) {
              sessionStorage.setItem('servgoMasterRedirect', '1')
              const path = await postLoginPath(login.role)
              if (active && !explicitlyLoggedOut() && localStorage.getItem('token') === login.token &&
                  window.location.pathname === '/' && path === '/master') navigateRef.current(path, { replace: true })
            }
            return
          } catch (error) {
            if (!current()) return
            console.warn('Telegram auto-login failed:', error)
          }
        }
        if (!current()) return
        if (originalToken) {
          try {
            const me = await api.getMe(controller.signal)
            if (!current()) return
            const previousUser = localStorage.getItem('servgoUserId')
            if (previousUser && previousUser !== String(me.id)) {
              void invalidateServGoPush().then(ok => { if (!ok) console.warn('Previous push revocation not confirmed') })
            }
            localStorage.setItem('servgoUserId', String(me.id))
            return
          } catch (error) {
            if (!current()) return
            // Keep the existing token-scoped offline policy for temporary
            // network failures; a confirmed denial must remove local access.
            if (!(error instanceof ApiError) || ![401, 403].includes(error.status)) return
            // The logout tombstone is written synchronously, but server cookie
            // cleanup is asynchronous. Do not mount a new login screen while
            // the old logout can still clear the new session.
            revoking = true
            setAuthRevoking(true)
            try {
              await clearLogin()
            } catch (cleanupError) {
              console.warn('Offline cleanup after expired login:', cleanupError)
            } finally {
              revoking = false
              if (active) setAuthRevoking(false)
            }
            return
          }
        }
        try {
          const session = await api.sharedSession(controller.signal)
          commit(session)
        } catch { /* Not every visitor has a shared Telegram session. */ }
      } finally {
        if (active) setAuthRestoring(false)
      }
    }
    // StrictMode's discarded first effect must not start a second Telegram
    // authentication request. This does not delay the first paint.
    queueMicrotask(() => { if (active) void restoreAuth() })
    return () => {
      active = false
      controller.abort()
      window.removeEventListener('servgo-login-saved', onExternalLogin)
      window.removeEventListener('servgo-account-changed', onAccountChanged)
      window.removeEventListener('servgo-logout', onLogout)
    }
  }, [])

  const token = localStorage.getItem('token')
  const pending = authRevoking || showStartupShell(location.pathname, token, Boolean(window.Telegram?.WebApp?.initData),
    authRestoring, explicitlyLoggedOut())
  // Only public catalog screens may mount before restoration, without a
  // local token or Telegram identity. If login is restored, refetch under
  // the new session rather than publishing an earlier anonymous response.
  const catalogKey = token && !explicitlyLoggedOut() ? 'signed-in' : 'guest'
  const adminPath = location.pathname.startsWith('/admin') || location.pathname.startsWith('/workspace')
  const adminRecovery = adminPath && routeAccess(token, localStorage.getItem('userRole'), true,
    authRestoring, explicitlyLoggedOut()) === 'allow'

  return (
    <><OfflineNotice /><RouteSeo />{!authRestoring && !authRevoking && !explicitlyLoggedOut() && <AdminPaymentAttention />}{pending ? <StartupShell /> :
      <RecoveryBoundary resetKey={location.key + ':' + sessionVersion} fallback={
        adminRecovery
          ? <AdminShell title="Рабочее пространство" loadingOnly><RecoveryActions /></AdminShell>
          : <AirFrame label="ServGo" tabs sessionPending={authRestoring}>
              <section className="bf-screen"><div className="bf-inner bf-page"><RecoveryActions /></div></section>
            </AirFrame>
      }><Routes key={sessionVersion}>
      <Route element={<Layout />}>
        {/* Client routes */}
        <Route path="/" element={<HomePage key={catalogKey} />} />
        <Route path="/business/:id" element={<BusinessPage key={catalogKey} />} />
        <Route path="/business/:id/blog" element={<BusinessBlogPage key={catalogKey} />} />
        <Route path="/business/:id/blog/:slug" element={<BusinessBlogPage key={catalogKey} />} />
        <Route path="/book/:businessId" element={
          <Suspense fallback={<SectionLoading title="Онлайн-запись" tabs={false} />}><BookingPage /></Suspense>
        } />
        <Route path="/b/:token" element={<BookingStatusPage />} />
        <Route path="/rental/b/:token" element={<RentalBookingStatusPage />} />
        <Route
          path="/my"
          element={
            <ProtectedRoute restorationPending={authRestoring}>
              <MyBookingsPage />
            </ProtectedRoute>
          }
        />
        <Route path="/subscriptions" element={<SubscriptionsPage />} />
        <Route path="/chat" element={<ChatPage />} />
        <Route path="/legal/:docType/:businessId" element={<LegalPage />} />
        <Route path="/login" element={<LoginPage />} />
        <Route path="/logout" element={<UnifiedLogoutPage />} />
        <Route path="/workspace/studio-entry" element={
          <ProtectedRoute restorationPending={authRestoring}
            loginPath="/login?next=%2Fworkspace%2Fstudio-entry"><StudioSignInPage /></ProtectedRoute>
        } />
        <Route path="/login/yandex" element={<YandexLoginPage />} />
        <Route path="/login/vk" element={<VkLoginPage />} />
        <Route path="/mail" element={<OwnerMailPage />} />
        <Route path="/workspace/mail" element={<AdminRoute restorationPending={authRestoring}><OwnerMailPage /></AdminRoute>} />
        <Route path="/workspace/growth" element={<AdminRoute restorationPending={authRestoring}><GrowthWorkspacePage /></AdminRoute>} />
        <Route path="/account" element={<ProtectedRoute restorationPending={authRestoring}><AccountPage /></ProtectedRoute>} />
        <Route path="/master" element={<ProtectedRoute restorationPending={authRestoring}>
          <Suspense fallback={<SectionLoading title="Моё расписание" />}><MasterPage /></Suspense>
        </ProtectedRoute>} />
        <Route path="/admin/prepayments" element={<AdminRoute restorationPending={authRestoring}><PrepaymentsPage /></AdminRoute>} />

        {/* Legacy redirects */}
        <Route path="/book" element={<BookRedirect />} />
        <Route path="/schedule" element={<LegacyAdminRedirect to="/admin/schedule" />} />
        <Route path="/analytics" element={<LegacyAdminRedirect to="/admin/analytics" />} />
        <Route path="/calendar" element={<LegacyAdminRedirect to="/admin/schedule" />} />

        {/* Admin routes */}
        <Route path="/admin/sales" element={<AdminRoute restorationPending={authRestoring}><SalesInboxPage /></AdminRoute>} />
        <Route path="/admin/sales/settings" element={<AdminRoute restorationPending={authRestoring}><SalesSettingsPage /></AdminRoute>} />
        <Route
          path="/admin"
          element={
            <AdminRoute restorationPending={authRestoring}>
              <AdminDashboard />
            </AdminRoute>
          }
        />
        <Route
          path="/admin/schedule"
          element={
            <AdminRoute restorationPending={authRestoring}>
              <Suspense key="schedule" fallback={<SectionLoading title="Расписание" admin />}><SchedulePage /></Suspense>
            </AdminRoute>
          }
        />
        <Route
          path="/admin/services"
          element={
            <AdminRoute restorationPending={authRestoring}>
              <ServicesPage />
            </AdminRoute>
          }
        />
        <Route
          path="/admin/employees"
          element={
            <AdminRoute restorationPending={authRestoring}>
              <EmployeesPage />
            </AdminRoute>
          }
        />
        <Route path="/admin/contacts" element={<AdminRoute restorationPending={authRestoring}><ContactsPage /></AdminRoute>} />
        <Route
          path="/admin/analytics"
          element={
            <AdminRoute restorationPending={authRestoring}>
              <AnalyticsPage />
            </AdminRoute>
          }
        />
        <Route
          path="/admin/settings"
          element={
            <AdminRoute restorationPending={authRestoring}>
              <Suspense key="settings" fallback={<SectionLoading title="Настройки" admin />}><SettingsPage /></Suspense>
            </AdminRoute>
          }
        />
        <Route
          path="/admin/subscriptions"
          element={
            <AdminRoute restorationPending={authRestoring}>
              <SubscriptionsAdminPage />
            </AdminRoute>
          }
        />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes></RecoveryBoundary>}</>
  )
}

export default App
