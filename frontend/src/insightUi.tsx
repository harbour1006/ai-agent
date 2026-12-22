import { useState } from 'react'
import { Segmented } from 'antd'
import dayjs from 'dayjs'
import { ApiError, type User } from './api'
import s from './Insights.module.css'

export type Role = User['role']
export const isFinancial = (user: User) => user.role === 'super_admin' || user.role === 'finance'
export const canSeeKeys = (user: User) => user.role === 'super_admin' || user.role === 'operator'
export const isAdmin = (user: User) => user.role !== 'customer'

export const rangePresets = ['今天', '昨天', '近 7 天', '近 30 天', '自定义'] as const
export type Preset = (typeof rangePresets)[number]
const dateFormat = 'YYYY-MM-DD'
const shanghaiDate = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
export const todayShanghai = () => shanghaiDate.format(new Date()).slice(0, 10)
export const instant = (utc: string) => new Date(/(?:Z|[+-]\d\d:\d\d)$/i.test(utc) ? utc : `${utc}Z`)
export const time = (utc: string | null | undefined) => utc ? clock.format(instant(utc)) : '—'

export function useRange(initial: Preset = '近 7 天') {
  const today = todayShanghai()
  const initialOffset = initial === '昨天' ? 1 : initial === '近 7 天' ? 6 : initial === '近 30 天' ? 29 : 0
  const [preset, setPreset] = useState<Preset>(initial)
  const [start, setStart] = useState(dayjs(today).subtract(initialOffset, 'day').format(dateFormat))
  const [end, setEnd] = useState(today)
  const custom = preset === '自定义'
  const offset = preset === '昨天' ? 1 : preset === '近 7 天' ? 6 : preset === '近 30 天' ? 29 : 0
  const from = custom ? start : dayjs(today).subtract(offset, 'day').format(dateFormat)
  const to = custom ? end : preset === '昨天' ? from : today
  const invalid = !from || !to || from > to || to > today || dayjs(to).diff(dayjs(from), 'day') >= 90
  return { preset, setPreset, custom, start, setStart, end, setEnd, from, to, invalid, today }
}

export function RangeControls({ range }: { range: ReturnType<typeof useRange> }) {
  return <>
    <div className={s.row}>
      <Segmented className={s.presets} options={[...rangePresets]} value={range.preset} onChange={value => range.setPreset(value as Preset)} />
    </div>
    {range.custom && <div className={s.filters}>
      <label>开始日期<input type="date" aria-label="开始日期" max={range.today} value={range.start} onChange={event => range.setStart(event.target.value)} /></label>
      <label>结束日期<input type="date" aria-label="结束日期" max={range.today} value={range.end} onChange={event => range.setEnd(event.target.value)} /></label>
    </div>}
    {range.invalid && <div className={s.note}>请选择截至今天的有效日期区间，按时间顺序最长 90 天（含首尾）。</div>}
  </>
}

export function errorText(error: unknown, fallback = '读取失败，请稍后重试。') {
  if (!(error instanceof ApiError)) return fallback
  if (error.status === 403) return '无访问权限或安全验证失效，请刷新页面。'
  if (error.status === 404) return '记录不存在或不可访问，请刷新后重试。'
  if (error.status === 413) return error.message && error.message !== error.code ? error.message : '文件超过大小或数量限制。'
  if (error.status === 400 || error.status === 422) return error.message && error.message !== error.code ? error.message : '请求条件无效，请核对日期、标识与筛选条件。'
  if (error.status === 401) return '会话已失效，请重新登录。'
  if (error.status === 409) return '记录状态已变化，请刷新后重试。'
  return fallback
}

export function serverMessage(error: unknown, fallback: string) {
  if (error instanceof ApiError) {
    if (error.status === 403) return '无操作权限或安全验证失效，请刷新页面核对角色。'
    if (error.status === 404) return '记录不存在或不可访问，请刷新后重试。'
    if (error.status === 413) return error.message && error.message !== error.code ? error.message : '文件超过大小或数量限制。'
    if (error.status === 400 || error.status === 422) return error.message && error.message !== error.code ? error.message : fallback
  }
  return fallback
}

export const outcomeLabels: Record<string, string> = {
  completed: '已完成', client_disconnected: '客户端断开', upstream_error: '上游错误',
  upstream_unreachable: '上游不可达', upstream_timeout: '上游超时', upstream_failed: '上游失败',
  upstream_bad_response: '上游响应异常', queue_timeout: '排队超时', route_changed: '路由变更',
  key_revoked: 'Key 已吊销', gateway_error: '网关错误',
}
export const usageSourceLabels: Record<string, string> = { upstream: '上游返回', estimated: '估算', none: '无用量' }
export const runStatusLabels: Record<string, string> = { completed: '已完成', incomplete: '不完整', failed: '失败' }
export const severityLabels: Record<string, string> = { error: '错误', review: '待复核' }
export const conclusionLabels: Record<string, string> = { follow_up: '需后续处理', no_adjustment: '已说明，不调整账务' }
export const findingTypeLabels: Record<string, string> = {
  field_mismatch: '字段不一致', needs_review: '需复核', missing_id: '缺少请求标识', duplicate_id: '重复请求标识',
  only_local: '仅本地存在', only_upstream: '仅上游存在', charge_without_usage: '扣费无对应用量',
  missing_charge: '缺少扣费记录', charge_mismatch: '扣费金额或对象不一致', pending_hold: '存在冻结中记录',
  missing_file: '缺少日账文件', invalid_export: '导出文件无效', payment_mismatch: '支付记录不一致',
  balance_mismatch: '账实不一致',
}
export const auditSourceLabels: Record<string, string> = { web: '网页（web）', cli: 'CLI（cli）' }
export const actionLabels: Record<string, string> = {
  'balance.credit': '人工入账', 'balance.debit': '人工扣减', 'ledger.reverse': '流水冲正',
  'topup.create': '创建充值订单', 'reconcile.run': '执行对账', 'reconcile.reuse': '复用对账批次',
  'reconcile.review': '追加差异复核', 'upstream.snapshot': '录入上游余额快照',
  'catalog.prices': '调整价格', 'catalog.restore': '恢复历史价格', 'models.import': '导入模型配置',
  'user.login': '登录', 'user.logout': '退出登录', 'user.change_password': '修改密码',
  'user.disable': '停用账号', 'user.enable': '启用账号', 'invitation.revoke': '撤销邀请',
  'customer.create': '创建客户', 'customer.disable': '停用客户', 'customer.enable': '启用客户',
  'key.issue': '签发 API Key', 'key.update': '修改 API Key', 'key.revoke': '吊销 API Key',
}
export const auditResultLabels: Record<string, string> = {
  success: '成功', failure: '失败', completed: '已完成', incomplete: '不完整', failed: '失败',
}
export const detailLabels: Record<string, string> = {
  amount_micro: '金额（微元）', customer_id: '客户 ID', key_id: 'Key ID', source: '来源',
  reason: '原因', run_id: '批次 ID', conclusion: '结论', operator: '操作人', date: '日期',
  model_count: '模型数量', rpmlimit: 'RPM 上限', status: '状态', count: '数量', error_count: '错误数',
  review_count: '待复核数', matched_count: '匹配数', paired_count: '配对数', estimated_count: '估算数',
  not_forwarded_count: '未转发数', issue_digest: '差异摘要', state_digest: '状态摘要',
  expected_micro: '预期扣费（微元）', fields: '不一致字段', reasons: '复核原因', charges: '扣费记录',
  local: '本地记录', upstream: '上游记录', local_minus_upstream: '本地减上游',
  entry_id: '流水 ID', reserved_micro: '冻结金额（微元）', account: '上游账号', observed_at: '观测时间',
  balance_micro: '余额（微元）', reverses_entry_id: '原流水 ID', request_id: '内部请求 ID',
}
export const label = (map: Record<string, string>, value: string | null | undefined, empty = '—') =>
  value == null || value === '' ? empty : (map[value] ?? value)

function scalar(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

export function DetailEntries({ data }: { data: unknown }) {
  if (data === null || data === undefined) return <span>—</span>
  if (typeof data !== 'object' || Array.isArray(data)) return <span>{scalar(data)}</span>
  const entries = Object.entries(data as Record<string, unknown>).filter(([, value]) => value !== undefined)
  if (!entries.length) return <span>—</span>
  return <dl className={s.details}>{entries.map(([key, value]) => (
    <div key={key}><dt title={key}>{detailLabels[key] ?? key}</dt><dd>{scalar(value)}</dd></div>
  ))}</dl>
}

export const formatBytes = (bytes: number) => {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`
}

export const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
