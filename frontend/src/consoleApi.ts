import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, type User } from './api'

export type Page<T> = { items: T[]; total: number; page: number; page_size: number; completed?: number }
export type Key = {
  id: string; name: string; masked_key: string; status: 'active' | 'revoked'; allowed_models: string[]
  rpm_limit: number; concurrency_limit: number; created_at: string; last_used_at: string | null; revoked_at: string | null
}
export type Model = { id: string; sale: string[]; default_max_tokens: number; callable: boolean; grantable: boolean }
export type Usage = {
  id: string; model: string; stream: boolean; started_at: string; finished_at: string | null
  key_id: string; key_name: string; request_id: string; outcome: string; usage_source: string
  prompt_tokens: number | null; cached_tokens: number | null; completion_tokens: number | null; reasoning_tokens: number | null
  amount: string | null; charged: string | null; reversed: string; settlement: 'charged' | 'reversed' | 'free' | 'pending' | 'unknown'
}
export type Balance = { balance: string; reserved: string; available: string; checked_at: string }
export type Summary = Balance & {
  name: string; customer_id: string; mock_enabled: boolean; self_service: boolean; active_keys: number
  max_keys: number | null; rpm_limit: number | null; concurrency_limit: number | null; remaining_keys: number | null
  today: { requests: number; net_consumption: string }; recent: Usage[]; model_count: number | null
}
export const Session = createContext<User | null>(null)
export const base = '/api/console/'
export function useRead<T>(path: string, enabled = true) {
  const user = useContext(Session)
  return useQuery({
    queryKey: ['console', user?.id, user?.customer_id, path], enabled: enabled && user?.role === 'customer',
    queryFn: ({signal}) => api<T>(base + path, undefined, {signal}), retry: false,
  })
}

// Keep one submission identity per confirmed payload. Never cache the response (Key or checkout URL).
export function useSubmit(prefix = 'console') {
  const client = useQueryClient()
  const attempt = useRef<{payload: string; id: string} | null>(null)
  const active = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => () => active.current?.abort(), [])
  async function submit<T>(path: string, body: object, success: (data: T) => void) {
    if (active.current) return
    const payload = path + JSON.stringify(body)
    if (attempt.current?.payload !== payload) attempt.current = {payload, id: crypto.randomUUID()}
    const controller = new AbortController()
    active.current = controller
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)])
    setBusy(true); setError('')
    try {
      const data = await api<T>(path, body, {idempotencyKey: attempt.current.id, signal})
      if (controller.signal.aborted) return
      attempt.current = null
      success(data)
      void client.invalidateQueries({queryKey: [prefix]})
    } catch (e) {
      if (controller.signal.aborted) return
      const status = e instanceof ApiError ? e.status : 0
      setError(status === 409 ? '当前状态或额度已变更，请刷新后重新核对。' : status === 400 ? '请检查填写内容与授权范围。'
        : status === 403 || status === 404 ? '当前无权操作或记录不可用，请刷新。'
        : '提交结果待核实，请先刷新核对。' + (path === base + 'api-keys' ? '若未取得 Key 明文，请吊销后重建。' : ''))
    } finally {
      active.current = null
      setBusy(false)
    }
  }
  return {submit, busy, error}
}
