/** Only accept the two server-issued Mail ticket destinations, never arbitrary URLs. */
export function isTrustedMailTicketUrl(raw: string, canonicalOnly: boolean): boolean {
  try {
    const url = new URL(raw)
    if (url.username || url.password || url.hash) return false
    const canonical = url.origin === 'https://servgo.ru' && url.pathname === '/api/owner-mail/claim'
    const legacy = url.origin === 'https://mail.servgo.ru' && url.pathname === '/claim'
    if (!canonical && (canonicalOnly || !legacy)) return false
    const tickets = url.searchParams.getAll('ticket')
    return tickets.length === 1 && !!tickets[0] && [...url.searchParams.keys()].every(key => key === 'ticket')
  } catch {
    return false
  }
}
