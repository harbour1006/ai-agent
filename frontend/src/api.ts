export type User = {
  id: string
  username: string
  email: string
  display_name: string
  role: 'super_admin' | 'operator' | 'finance' | 'customer'
  customer_id: string | null
  customer_name: string | null
  permissions: string[]
  last_login_at: string | null
  status: string
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly retryAfter?: number

  constructor(status: number, code: string, retryAfter?: number) {
    super(code)
    this.status = status
    this.code = code
    this.retryAfter = retryAfter
  }
}

export const expiredEvent = 'session:expired'
const publicPaths = ['/api/auth/login', '/api/auth/activate', '/api/auth/reset-password']

export async function api<T>(path: string, body?: unknown, write?: {method?: 'POST'|'PATCH', idempotencyKey?: string}): Promise<T> {
  const options: RequestInit = { credentials: 'same-origin', cache: 'no-store', redirect: 'error' }
  if (body !== undefined) {
    const { csrf_token } = await api<{ csrf_token: string }>('/api/auth/csrf')
    if (!csrf_token) throw new ApiError(403, 'csrf_missing')
    options.method = write?.method ?? 'POST'
    options.headers = { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf_token }
    if (write?.idempotencyKey) options.headers['Idempotency-Key'] = write.idempotencyKey
    options.body = JSON.stringify(body)
  }
  const response = await fetch(path, options)
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const code = data?.error?.code ?? data?.code ?? 'request_failed'
    if (response.status === 401 && !publicPaths.includes(path) && path !== '/api/auth/me') {
      window.dispatchEvent(new Event(expiredEvent))
    }
    throw new ApiError(response.status, code, Number(response.headers.get('Retry-After')) || undefined)
  }
  if (response.status === 204) return undefined as T
  const text = await response.text()
  return text ? JSON.parse(text) : undefined as T
}
