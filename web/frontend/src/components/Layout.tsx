import { Outlet } from 'react-router-dom'

// All concrete routes own their AirFrame or AdminShell (including schedule).
// Auth/redirect/loading states are content-only. Never mount a second navbar,
// theme menu, or independent install-prompt listener under a portal.
export function Layout() {
  return <Outlet />
}
