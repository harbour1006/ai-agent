export function takeToken() {
  if (!['/activate', '/reset-password'].includes(location.pathname)) return
  const token = new URLSearchParams(location.hash.slice(1)).get('token')
  history.replaceState(null, '', location.pathname)
  return token || undefined
}

