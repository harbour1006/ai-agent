export type User = {
  id: string
  username: string
  email: string
  display_name: string
  tenant_id?: string | null
  business_open?: boolean
  funds_open?: boolean
  reports_open?: boolean
  enterprise_open?: boolean
  procurement_open?: boolean
  directory_open?: boolean
  role: 'platform_admin' | 'super_admin' | 'operator' | 'finance' | 'customer'
  customer_id: string | null
  customer_name: string | null
  permissions: string[]
  last_login_at: string | null
  status: string
}

// Explicit denials take precedence, even on a legacy self-operated workspace.
export const hasFunds = (user: User) => (user.funds_open ?? user.business_open) === true
export const hasReports = (user: User) => user.reports_open === undefined
  ? user.business_open === true
  : user.reports_open === true && hasFunds(user) && (user.business_open === true || (user.directory_open === true && user.enterprise_open === true))

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly retryAfter?: number

  constructor(status: number, code: string, retryAfter?: number, message?: string) {
    super(message || code)
    this.status = status
    this.code = code
    this.retryAfter = retryAfter
  }
}

export const expiredEvent = 'session:expired'
const publicPaths = ['/api/auth/login', '/api/auth/activate', '/api/auth/reset-password']

// Invalidate slow reads and one-time responses when the authenticated workspace changes.
let workspace = new AbortController()
export function cancelWorkspace() {
  workspace.abort()
  workspace = new AbortController()
}

export async function api<T>(path: string, body?: unknown, write?: {method?: 'POST'|'PATCH', idempotencyKey?: string, signal?: AbortSignal}): Promise<T> {
  const signal = path.startsWith('/api/auth/') ? write?.signal : write?.signal ? AbortSignal.any([workspace.signal, write.signal]) : workspace.signal
  const options: RequestInit = { credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal }
  if (body !== undefined) {
    const { csrf_token } = await api<{ csrf_token: string }>('/api/auth/csrf', undefined, {signal})
    signal?.throwIfAborted()
    if (!csrf_token) throw new ApiError(403, 'csrf_missing')
    options.method = write?.method ?? 'POST'
    options.headers = { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token }
    if (write?.idempotencyKey) options.headers['Idempotency-Key'] = write.idempotencyKey
    options.body = JSON.stringify(body)
  }
  const response = await fetch(path, options)
  signal?.throwIfAborted()
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    signal?.throwIfAborted()
    const code = data?.error?.code ?? data?.code ?? 'request_failed'
    const message = data?.error?.message ?? data?.message
    if (response.status === 401 && !publicPaths.includes(path) && path !== '/api/auth/me') {
      window.dispatchEvent(new Event(expiredEvent))
    }
    throw new ApiError(response.status, code, Number(response.headers.get('Retry-After')) || undefined, typeof message === 'string' ? message : undefined)
  }
  if (response.status === 204) return undefined as T
  const text = await response.text()
  signal?.throwIfAborted()
  return text ? JSON.parse(text) : undefined as T
}
