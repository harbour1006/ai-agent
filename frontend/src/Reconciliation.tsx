import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Alert, Button, Checkbox, Empty, Input, Modal, Pagination, Result, Spin, Tag } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, type User } from './api'
import {
  conclusionLabels, DetailEntries, errorText, findingTypeLabels, formatBytes, isFinancial, label,
  RangeControls, runStatusLabels, serverMessage, severityLabels, time, useRange,
} from './insightUi'
import s from './Insights.module.css'

type Review = {
  id: string; at: string | null; operator: string; reason: string | null
  conclusion: string | null; source: string | null
}
type Finding = {
  id: string; type: string; severity: string; request_id: string | null
  upstream_request_id: string | null; customer_id: string | null; key_id: string | null
  model: string | null; details: Record<string, unknown>; created_at: string
  reviews: Review[]; review: Review | null
}
type RunItem = {
  id: string; date: string; period_start: string; period_end: string; status: string
  previous_run_id: string | null; rules_version: string; started_at: string; finished_at: string
  summary: Record<string, unknown>
  environment?: string; source_scope?: string; source_digest?: string
}
type RunDetail = RunItem & {
  finding_types?: { type: string; severity: string; count: number }[]
  findings: Finding[]
}
type RunPage = {
  items: RunItem[]; total: number; page: number; page_size: number; date_from: string; date_to: string
}
type UploadResult = {
  run_id: string; previous_run_id: string | null; status: string
  summary: Record<string, unknown>; exit_code: number
}
type ParsedManifest = { date: string; scope: string; complete: boolean; total: number; pages: string[] }
const pageSize = 20
const statusColors: Record<string, string> = { completed: 'green', incomplete: 'orange', failed: 'red' }
const conclusionColors: Record<string, string> = { follow_up: 'orange', no_adjustment: 'blue' }
const reasonLabels: Record<string, string> = {
  estimated: '估算用量', incomplete_usage: '用量不完整', ambiguous_completion_tokens: '思考 token 口径待确认',
  missing_model: '缺少模型', unverified_model_alias: '模型别名未验证', unknown_status: '状态码未知',
  cross_midnight: '跨日完成', unverified_id_mapping: '请求标识映射未验证',
}
const fieldLabels: Record<string, string> = {
  prompt_tokens: '输入 Token', cached_tokens: '缓存 Token', completion_tokens: '输出 Token',
  reasoning_tokens: '思考 Token（本地）', think_tokens: '思考 Token（上游）', outcome: '结果',
  status_code: '上游状态码', call_result: '调用结果', model: '模型', sent_model: '发送模型',
  reported_model: '上游报告模型', started_at: '开始时间', estimated: '估算标记',
}

export function parseManifest(text: string): { manifest?: ParsedManifest; error?: string } {
  let data: unknown
  try {
    data = JSON.parse(text)
  } catch {
    return { error: 'manifest.json 不是有效的 JSON。' }
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) return { error: 'manifest.json 应为 JSON 对象。' }
  const value = data as Record<string, unknown>
  if (typeof value.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value.date)) return { error: 'manifest.json 缺少有效 date。' }
  if (typeof value.scope !== 'string') return { error: 'manifest.json 缺少 scope。' }
  if (typeof value.complete !== 'boolean') return { error: 'manifest.json 缺少 complete 布尔值。' }
  if (typeof value.total !== 'number' || !Number.isInteger(value.total) || value.total < 0) {
    return { error: 'manifest.json 的 total 应为非负整数。' }
  }
  if (!Array.isArray(value.pages) || !value.pages.length || !value.pages.every(page => typeof page === 'string')) {
    return { error: 'manifest.json 的 pages 应为非空文件名列表。' }
  }
  return { manifest: { date: value.date, scope: value.scope, complete: value.complete, total: value.total, pages: value.pages as string[] } }
}

export function validReviewReason(value: string) {
  const reason = value.trim()
  if (Array.from(reason).length < 1 || Array.from(reason).length > 160) return false
  if (!/^[\p{L}\p{N}_ .，。-]+$/u.test(reason)) return false
  return !/(?:gw-|sk-|bearer|authorization)/i.test(reason)
}

function SummaryView({ summary, compact = false }: { summary: Record<string, unknown>; compact?: boolean }) {
  const entries: [string, string][] = [
    ['匹配数', 'matched_count'], ['配对数', 'paired_count'], ['估算数', 'estimated_count'],
    ['未转发数', 'not_forwarded_count'], ['待复核差异', 'review_count'], ['错误差异', 'error_count'],
    ['相邻日匹配', 'adjacent_count'], ['扣费覆盖', 'charge_coverage'], ['支付差异', 'payment_differences'],
  ].flatMap(([title, key]) => {
    const value = summary[key]
    if (typeof value !== 'string' && typeof value !== 'number') return []
    return [[title, String(value)] as [string, string]]
  })
  const rawIssues = summary.issues
  const issues = rawIssues && typeof rawIssues === 'object' && !Array.isArray(rawIssues)
    ? Object.entries(rawIssues as Record<string, unknown>).filter(([, count]) => typeof count === 'number') as [string, number][]
    : []
  const reason = typeof summary.reason === 'string' ? summary.reason : ''
  const environment = typeof summary.environment === 'string' ? summary.environment : ''
  if (compact) {
    return <div className={s.tagList}>
      {entries.map(([title, value]) => <Tag key={title}>{title} {value}</Tag>)}
      {issues.map(([type, count]) => <Tag key={type} color={type.includes('mismatch') || type.includes('charge') ? 'red' : 'orange'}>
        {label(findingTypeLabels, type)} ×{count}
      </Tag>)}
      {!issues.length && <Tag color="green">无差异类型</Tag>}
      {environment && <small>环境 {environment}</small>}
      {reason && <small>原因：{reason}</small>}
    </div>
  }
  return <div className={s.stack}>
    {entries.length > 0 && <dl className={s.summaryList}>{entries.map(([title, value]) => <div key={title}><dt>{title}</dt><dd>{value}</dd></div>)}</dl>}
    {issues.length > 0 && <div className={s.tagList}>{issues.map(([type, count]) =>
      <Tag key={type} color={type.includes('mismatch') || type.includes('charge') ? 'red' : 'orange'}>{label(findingTypeLabels, type)} ×{count}</Tag>)}</div>}
    {typeof summary.billing_effective_at === 'string' && summary.billing_effective_at &&
      <small>计费生效时间：{time(summary.billing_effective_at)}</small>}
    {reason && <div className={s.note}>批次原因：{reason}</div>}
  </div>
}

function scalar(value: unknown) {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}
const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value)

function FindingDetails({ details }: { details: Record<string, unknown> }) {
  const local = isRecord(details.local) ? details.local : null
  const upstream = isRecord(details.upstream) ? details.upstream : null
  const diff = isRecord(details.local_minus_upstream) ? details.local_minus_upstream : null
  const fields = Array.isArray(details.fields) ? details.fields.map(String) : []
  const reasons = Array.isArray(details.reasons) ? details.reasons.map(String) : []
  const known = new Set(['local', 'upstream', 'local_minus_upstream', 'fields', 'reasons'])
  const rest = Object.fromEntries(Object.entries(details).filter(([key]) => !known.has(key)))
  const standard: { title: string; lk: string; uk: string; dk?: string }[] = [
    { title: fieldLabels.prompt_tokens, lk: 'prompt_tokens', uk: 'prompt_tokens', dk: 'prompt_tokens' },
    { title: fieldLabels.cached_tokens, lk: 'cached_tokens', uk: 'cached_tokens', dk: 'cached_tokens' },
    { title: fieldLabels.completion_tokens, lk: 'completion_tokens', uk: 'completion_tokens', dk: 'completion_tokens' },
    { title: '思考 Token（本地 / 上游）', lk: 'reasoning_tokens', uk: 'think_tokens' },
    { title: '结果 / 上游状态码', lk: 'outcome', uk: 'status_code' },
    { title: '模型', lk: 'model', uk: 'model' },
    { title: '发送模型', lk: 'sent_model', uk: 'model' },
    { title: '上游报告模型', lk: 'reported_model', uk: 'model' },
    { title: '开始时间', lk: 'started_at', uk: 'started_at' },
    { title: '调用结果', lk: '__none__', uk: 'call_result' },
  ]
  const rows = local && upstream ? standard.filter(row => (row.lk in local) || (row.uk in upstream)) : []
  return <div className={s.stack}>
    {(fields.length > 0 || reasons.length > 0) && <div className={s.tagList}>
      {fields.map(field => <Tag key={`field-${field}`} color="red">不一致字段：{fieldLabels[field] ?? field}</Tag>)}
      {reasons.map(reason => <Tag key={`reason-${reason}`} color="orange">复核原因：{reasonLabels[reason] ?? reason}</Tag>)}
    </div>}
    {local && upstream && <div className={s.scroll} tabIndex={0}>
      <table className={s.medium} aria-label="本地与上游差异">
        <thead><tr><th>字段</th><th>本地</th><th>上游</th>{diff && <th className={s.num}>本地 − 上游</th>}</tr></thead>
        <tbody>{rows.map(row => <tr key={row.title}>
          <td>{row.title}</td>
          <td>{row.lk === '__none__' ? '—' : scalar(local[row.lk])}</td>
          <td>{scalar(upstream[row.uk])}</td>
          {diff && <td className={s.num}>{row.dk ? scalar(diff[row.dk]) : '—'}</td>}
        </tr>)}</tbody>
      </table>
    </div>}
    {Object.keys(rest).length > 0 && <DetailEntries data={rest} />}
    {!local && !upstream && !Object.keys(rest).length && <DetailEntries data={details} />}
  </div>
}

function ReviewModal({ finding, run, close, done }: {
  finding: Finding; run: RunDetail; close: () => void; done: (notice: string) => void
}) {
  const [step, setStep] = useState<'edit' | 'confirm'>('edit')
  const [conclusion, setConclusion] = useState<'follow_up' | 'no_adjustment'>('follow_up')
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const lock = useRef(false)
  const trimmed = reason.trim()

  function next() {
    if (!validReviewReason(reason)) {
      setError('原因限 1～160 个字符，仅支持文字、数字、空格及 . ， 。 -，且不得包含凭据或控制字符。'); return
    }
    setError(''); setStep('confirm')
  }
  async function submit() {
    if (lock.current) return
    lock.current = true
    setBusy(true); setError('')
    try {
      await api(`/api/admin/reconciliation/findings/${encodeURIComponent(finding.id)}/review`,
        { conclusion, reason: trimmed })
      done('复核结论已追加，原差异与账务数据未修改。')
    } catch (cause) {
      if (!(cause instanceof ApiError) || cause.status >= 500) {
        setUncertain(true)
        setError('提交结果待核实。请刷新批次核对，切勿重复提交。')
      } else if (cause.status === 400 || cause.status === 422) {
        setStep('edit')
        setError(serverMessage(cause, '复核原因或结论无效，请检查格式与长度。'))
      } else {
        setUncertain(false)
        setError(serverMessage(cause, '复核提交失败，请核对权限与网络后重试。'))
      }
    } finally { lock.current = false; setBusy(false) }
  }
  return <Modal open title={finding.review ? '追加复核结论' : '复核差异'} width={620}
    maskClosable={false} closable={!busy} keyboard={!busy} onCancel={busy ? undefined : close}
    footer={step === 'edit' ? [
      <Button key="cancel" disabled={busy} onClick={close}>取消</Button>,
      <Button key="next" type="primary" disabled={busy} onClick={next}>核对并继续</Button>,
    ] : [
      <Button key="back" disabled={busy} onClick={() => { setError(''); setStep('edit') }}>返回修改</Button>,
      uncertain
        ? <Button key="refresh" type="primary" onClick={() => done('')}>关闭并刷新批次</Button>
        : <Button key="submit" type="primary" loading={busy} onClick={() => void submit()}>确认提交复核</Button>,
    ]}>
    <div className={s.stack}>
      <dl className={s.summaryList}>
        <div><dt>原批次</dt><dd className={s.mono}>{run.id}</dd></div>
        <div><dt>批次日期</dt><dd>{run.date}</dd></div>
        <div><dt>差异类型 / 严重度</dt><dd>{label(findingTypeLabels, finding.type)} / {label(severityLabels, finding.severity)}</dd></div>
        <div><dt>内部请求 ID</dt><dd className={s.mono}>{finding.request_id || '—'}</dd></div>
        <div><dt>上游请求 ID</dt><dd className={s.mono}>{finding.upstream_request_id || '—'}</dd></div>
        <div><dt>客户 / 模型</dt><dd>{finding.customer_id || '—'} / {finding.model || '—'}</dd></div>
      </dl>
      {finding.review && <Alert showIcon type="info" message={`当前最新复核：${label(conclusionLabels, finding.review.conclusion)}（${finding.review.reason || '—'}）`} />}
      {step === 'edit' ? <>
        <label className={s.stack}>复核结论
          <select aria-label="复核结论" value={conclusion} onChange={event => setConclusion(event.target.value as 'follow_up' | 'no_adjustment')}>
            <option value="follow_up">需后续处理</option>
            <option value="no_adjustment">已说明，不调整账务</option>
          </select>
        </label>
        <label className={s.stack}>复核原因（必填）
          <Input.TextArea aria-label="复核原因" value={reason} onChange={event => setReason(event.target.value)}
            maxLength={160} showCount rows={3} placeholder="1～160 字符，不含凭据或控制字符" />
          <span className={s.fieldHint}>最新结论决定展示状态，历史复核保留；原因将写入只追加审计。</span>
        </label>
      </> : <>
        <Alert showIcon type="warning" message="确认追加复核？"
          description="复核只追加一条记录，不修改差异、原批次、用量、订单或账本，也不会自动调账、退款或解除冻结。" />
        <dl className={s.summaryList}>
          <div><dt>结论</dt><dd>{conclusionLabels[conclusion]}</dd></div>
          <div><dt>原因</dt><dd>{trimmed}</dd></div>
        </dl>
      </>}
      {error && <Alert showIcon type="error" message={error} />}
    </div>
  </Modal>
}

function UploadPanel({ openRun, requireSource }: { requireSource: boolean; openRun: (result: UploadResult) => void }) {
  const client = useQueryClient()
  const [confirmed, setConfirmed] = useState(false)
  const manifestRef = useRef<File | null>(null)
  const pagesRef = useRef<Map<string, File>>(new Map())
  const keyRef = useRef<string | null>(null)
  const lock = useRef(false)
  const [manifest, setManifest] = useState<ParsedManifest | null>(null)
  const [manifestError, setManifestError] = useState('')
  const [pageNames, setPageNames] = useState<string[]>([])
  const [pageBytes, setPageBytes] = useState(0)
  const [pageError, setPageError] = useState('')
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [uncertain, setUncertain] = useState(false)
  useEffect(() => () => { manifestRef.current = null; pagesRef.current.clear(); keyRef.current = null }, [])

  async function chooseManifest(file: File | undefined) {
    manifestRef.current = null; keyRef.current = null
    setManifest(null); setManifestError(''); setError(''); setUncertain(false); setOpen(false)
    if (!file) return
    if (file.size > 64 * 1024) { setManifestError('manifest.json 超过 64 KiB 限制。'); return }
    try {
      const result = parseManifest(await file.text())
      if (!result.manifest) { setManifestError(result.error || 'manifest.json 无法解析。'); return }
      manifestRef.current = file
      setManifest(result.manifest)
    } catch {
      setManifestError('无法读取 manifest.json。')
    }
  }
  function choosePages(input: HTMLInputElement) {
    keyRef.current = null
    setError(''); setUncertain(false); setOpen(false); setPageError('')
    const files = Array.from(input.files ?? [])
    const map = new Map<string, File>()
    let problem = ''
    let bytes = 0
    if (files.length > 2000) problem = '分页数量超过 2000 限制。'
    for (const file of files) {
      if (map.has(file.name)) problem = problem || `存在重复分页文件名：${file.name}`
      if (file.size > 8 * 1024 * 1024) problem = problem || `分页 ${file.name} 超过单页 8 MiB 限制。`
      map.set(file.name, file)
      bytes += file.size
    }
    if (bytes > 32 * 1024 * 1024) problem = problem || '分页文件总大小超过 32 MiB 限制。'
    pagesRef.current = map
    setPageNames([...map.keys()].sort())
    setPageBytes(bytes)
    setPageError(problem)
  }
  function clearSelection() {
    manifestRef.current = null
    pagesRef.current = new Map()
    keyRef.current = null
    setManifest(null); setManifestError(''); setPageNames([]); setPageBytes(0); setPageError('')
    setError(''); setUncertain(false); setOpen(false)
  }
  const manifestProblems = useMemo(() => {
    if (!manifest) return []
    const problems: string[] = []
    if (manifest.scope !== 'all') problems.push('仅支持 scope=all 的完整日账。')
    if (manifest.complete !== true) problems.push('仅支持 complete=true 的完整日账单。')
    if (manifest.total > 100000) problems.push('单日记录数超过 100000 限制。')
    if (manifest.pages.length > 2000) problems.push('清单页数超过 2000 限制。')
    if (new Set(manifest.pages).size !== manifest.pages.length) problems.push('清单存在重复分页文件名。')
    if (manifest.pages.some(page => !/^[A-Za-z0-9_][A-Za-z0-9_.-]*\.json$/.test(page) || page === 'manifest.json')) {
      problems.push('清单包含非法分页文件名。')
    }
    const invalidDate = Number.isNaN(Date.parse(`${manifest.date}T00:00:00Z`))
    if (invalidDate) problems.push('清单日期无效。')
    return problems
  }, [manifest])
  const missing = manifest ? manifest.pages.filter(name => !pageNames.includes(name)) : []
  const extra = manifest ? pageNames.filter(name => !manifest.pages.includes(name)) : []
  const totalBytes = pageBytes + (manifestRef.current?.size ?? 0)
  const problems = [
    ...manifestProblems,
    ...(manifestError ? [manifestError] : []),
    ...(pageError ? [pageError] : []),
    ...(missing.length ? [`缺少分页文件：${missing.join('、')}`] : []),
    ...(extra.length ? [`存在清单未列出的分页：${extra.join('、')}`] : []),
    ...(totalBytes > 32 * 1024 * 1024 ? ['文件总大小超过 32 MiB 限制。'] : []),
  ]
  const ready = !!manifest && !!manifestRef.current && pageNames.length > 0 && problems.length === 0

  function reviewSelection() {
    setConfirmed(false)
    setError(''); setUncertain(false)
    if (!keyRef.current) keyRef.current = crypto.randomUUID()
    setOpen(true)
  }
  async function upload() {
    if (lock.current || !manifest || !manifestRef.current || (requireSource && !confirmed)) return
    lock.current = true
    setBusy(true); setError('')
    try {
      const manifestText = await manifestRef.current.text()
      const pages: Record<string, string> = {}
      for (const [name, file] of pagesRef.current) pages[name] = await file.text()
      const result = await api<UploadResult>('/api/admin/reconciliation/upload',
        { date: manifest.date, manifest: manifestText, pages, ...(requireSource && {source_confirmed:true}) },
        { idempotencyKey: keyRef.current ?? (keyRef.current = crypto.randomUUID()) })
      if (!result?.run_id) throw new Error('missing run')
      clearSelection()
      void client.invalidateQueries({ queryKey: ['operations', 'reconciliation'] })
      void client.invalidateQueries({ queryKey: ['operations', 'audit'] })
      openRun(result)
    } catch (cause) {
      if (!(cause instanceof ApiError) || cause.status >= 500) {
        setUncertain(true)
        setError('上传结果待核实。可按原标识核实提交；相同输入重复提交会复用原批次，请勿重复创建。')
      } else if (cause.status === 400 || cause.status === 413 || cause.status === 422) {
        setUncertain(false)
        setError(serverMessage(cause, '日账文件校验失败，请核对日期、范围、页数、总数、字段与文件大小。'))
      } else {
        setUncertain(false)
        setError(serverMessage(cause, '上传失败，请核对权限、安全令牌或网络后重试。'))
      }
    } finally { lock.current = false; setBusy(false) }
  }
  function cancelOpen() {
    if (busy) return
    setOpen(false)
    if (uncertain) {
      clearSelection()
      void client.invalidateQueries({ queryKey: ['operations', 'reconciliation'] })
    }
  }
  return <section className={s.panel}>
    <div className={s.stack}>
      <div className={s.bar}>
        <div><h2>上传完整日账</h2>
          <small>仅支持完整 all 日账（manifest.json 及其列出的全部分页文件）。文件只在当前请求内存中处理，不落库、不提供下载；原始内容不会显示或持久化。</small></div>
      </div>
      <div className={s.fileBox}>
        <label>选择 manifest.json
          <input type="file" aria-label="选择 manifest.json" accept=".json,application/json"
            onChange={event => { void chooseManifest(event.target.files?.[0]); event.target.value = '' }} />
        </label>
        <label>选择全部分页文件（可多选）
          <input type="file" aria-label="选择全部分页文件" accept=".json,application/json" multiple
            onChange={event => { choosePages(event.currentTarget); event.target.value = '' }} />
        </label>
        <span className={s.fieldHint}>限制：清单 ≤ 64 KiB，单页 ≤ 8 MiB，总大小 ≤ 32 MiB，页数 ≤ 2000，单日记录 ≤ 100000。</span>
      </div>
      {manifest && <dl className={s.summaryList}>
        <div><dt>日期</dt><dd>{manifest.date}</dd></div>
        <div><dt>范围（scope）</dt><dd>{manifest.scope}</dd></div>
        <div><dt>完整（complete）</dt><dd>{manifest.complete ? '是（true）' : '否（false）'}</dd></div>
        <div><dt>清单页数</dt><dd>{manifest.pages.length}</dd></div>
        <div><dt>总记录数</dt><dd>{manifest.total}</dd></div>
        <div><dt>已选分页</dt><dd>{pageNames.length} / {manifest.pages.length}</dd></div>
        <div><dt>文件总大小</dt><dd>{formatBytes(totalBytes)}</dd></div>
      </dl>}
      {problems.length > 0 && <Alert showIcon type="warning" message="上传前校验未通过"
        description={<ul className={s.kvRows}>{problems.map(problem => <li key={problem}>{problem}</li>)}</ul>} />}
      <div className={s.actions}>
        <Button type="primary" disabled={!ready || busy} onClick={reviewSelection}>确认提交核对</Button>
        <Button disabled={busy || !manifest && !pageNames.length} onClick={clearSelection}>清除已选文件</Button>
        {ready && <span className={s.okText}>校验通过，请点击“确认提交核对”核对信息并提交。</span>}
      </div>
    </div>
    {open && manifest && <Modal open title="确认上传完整日账" width={580}
      maskClosable={false} closable={!busy} keyboard={!busy} onCancel={cancelOpen} footer={[
        <Button key="cancel" disabled={busy} onClick={cancelOpen}>{uncertain ? '关闭并刷新列表' : '返回修改'}</Button>,
        <Button key="upload" type="primary" loading={busy} disabled={requireSource && !confirmed} onClick={() => void upload()}>
          {uncertain ? '按原标识核实' : '确认上传并核对'}
        </Button>,
      ]}>
      <div className={s.stack}>
        <dl className={s.summaryList}>
          <div><dt>日期（北京时间自然日）</dt><dd>{manifest.date}</dd></div>
          <div><dt>范围（scope）</dt><dd>{manifest.scope}</dd></div>
          <div><dt>完整（complete）</dt><dd>{manifest.complete ? '是（true）' : '否（false）'}</dd></div>
          <div><dt>页数</dt><dd>{manifest.pages.length}</dd></div>
          <div><dt>总记录数</dt><dd>{manifest.total}</dd></div>
          <div><dt>文件总大小</dt><dd>{formatBytes(totalBytes)}</dd></div>
        </dl>
        {requireSource && <Checkbox checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)}>我已核实清单及全部分页来自本租户已批准的采购账号，覆盖所选北京时间自然日。</Checkbox>}
        <Alert showIcon type="warning" message="将提交完整日账并生成核对批次"
          description="只报告差异，不自动调账、补扣、退款或修改账本。相同日期、范围与输入重复提交会复用原批次；网络超时请按原标识核实，不要重复创建。" />
        {error && <Alert showIcon type="error" message={error} />}
      </div>
    </Modal>}
  </section>
}

function RunView({ runId, user, notice, setNotice }: {
  runId: string; user: User; notice: string; setNotice: (value: string) => void
}) {
  const client = useQueryClient()
  const financial = isFinancial(user)
  const [target, setTarget] = useState<Finding>()
  const detail = useQuery({
    queryKey: ['operations', 'reconciliation', 'run', user.id, user.role, runId],
    queryFn: () => api<RunDetail>(`/api/admin/reconciliation/runs/${encodeURIComponent(runId)}`),
    retry: false, gcTime: 0,
  })
  const run = detail.data
  function closeReview(refresh: boolean) {
    setTarget(undefined)
    if (refresh) void client.invalidateQueries({ queryKey: ['operations', 'reconciliation'] })
  }
  return <div className={s.stack}>
    <div className={s.row}>
      <Link to="/admin/reconciliation">← 返回批次列表</Link>
    </div>
    {notice && <Alert showIcon type="success" closable onClose={() => setNotice('')} message={notice} />}
    {detail.isPending ? <section className={s.panel}><div className={s.placeholder}><Spin /></div></section>
      : detail.isError || !run ? <Result status="error" title="批次详情加载失败" subTitle={errorText(detail.error)}
        extra={<div className={s.actions}><Button onClick={() => void detail.refetch()}>重试</Button><Link to="/admin/reconciliation">返回列表</Link></div>} />
      : <>
        <section className={s.panel}>
          <div className={s.stack}>
            <div className={s.bar}>
              <h2>批次 {run.date}</h2>
              <Tag color={statusColors[run.status] ?? 'default'}>{label(runStatusLabels, run.status)}</Tag>
              {!financial && <Tag>脱敏摘要</Tag>}
              <Button className={s.end} icon={<ReloadOutlined />} loading={detail.isFetching} onClick={() => void detail.refetch()}>刷新</Button>
            </div>
            <dl className={s.summaryList}>
              <div><dt>批次 ID</dt><dd className={s.mono}>{run.id}</dd></div>
              <div><dt>规则版本</dt><dd>{run.rules_version}</dd></div>
              <div><dt>开始时间</dt><dd>{time(run.started_at)}</dd></div>
              <div><dt>完成时间</dt><dd>{time(run.finished_at)}</dd></div>
              <div><dt>上一批次</dt><dd>{run.previous_run_id
                ? <Link to={`/admin/reconciliation?run_id=${run.previous_run_id}`} className={s.mono}>{run.previous_run_id}</Link>
                : '无（首版）'}</dd></div>
              {'environment' in run && <div><dt>环境</dt><dd>{run.environment || '—'}</dd></div>}
              {'source_scope' in run && <div><dt>来源范围</dt><dd>{run.source_scope || '—'}</dd></div>}
              {'source_digest' in run && <div><dt>输入摘要</dt><dd className={s.mono}>{run.source_digest || '—'}</dd></div>}
            </dl>
            <SummaryView summary={run.summary} />
            <div className={s.note}>对账只报告差异，不自动调整账务。网页上传与 CLI 共用校验、去重和告警逻辑；外部告警只包含环境、日期、批次 ID、数量与类型。</div>
          </div>
        </section>
        {!financial ? <section className={s.panel}>
          <div className={s.stack}>
            <Alert showIcon type="info" message="运营只读脱敏摘要"
              description="仅显示批次摘要与差异类型计数，不显示客户明细、Key、内部/上游请求标识、差异原始值、复核原因或操作人。" />
            {!run.finding_types?.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该批次无差异类型" /> :
              <div className={s.scroll} tabIndex={0}>
                <table className={s.findingTable} aria-label="差异类型汇总">
                  <thead><tr><th>差异类型</th><th>严重度</th><th className={s.num}>数量</th></tr></thead>
                  <tbody>{run.finding_types.map(item => <tr key={`${item.type}:${item.severity}`}>
                    <td>{label(findingTypeLabels, item.type)}</td>
                    <td><Tag color={item.severity === 'error' ? 'red' : 'orange'}>{label(severityLabels, item.severity)}</Tag></td>
                    <td className={s.num}>{item.count}</td>
                  </tr>)}</tbody>
                </table>
              </div>}
          </div>
        </section> : <section className={s.panel}>
          <div className={s.stack}>
            <div className={s.bar}><h2>差异明细</h2><small>共 {run.findings.length} 条 · 复核只追加结论，不修改原差异或账务</small></div>
            {!run.findings.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该批次未发现差异" /> :
              run.findings.map(finding => <article className={s.finding} key={finding.id} aria-label={`差异 ${finding.id}`}>
                <div className={s.recordHead}>
                  <Tag color={finding.severity === 'error' ? 'red' : 'orange'}>{label(severityLabels, finding.severity)}</Tag>
                  <strong>{label(findingTypeLabels, finding.type)}</strong>
                  {finding.review && <Tag color={conclusionColors[finding.review.conclusion ?? ''] ?? 'default'}>
                    最新：{label(conclusionLabels, finding.review.conclusion)}
                  </Tag>}
                  {financial && <div className={s.end}><Button type="primary" onClick={() => setTarget(finding)}>{finding.review ? '追加复核' : '复核'}</Button></div>}
                </div>
                <dl className={s.details}>
                  <div><dt>差异 ID</dt><dd className={s.mono}>{finding.id}</dd></div>
                  <div><dt>内部请求 ID</dt><dd className={s.mono}>{finding.request_id || '—'}</dd></div>
                  <div><dt>上游请求 ID</dt><dd className={s.mono}>{finding.upstream_request_id || '—'}</dd></div>
                  <div><dt>客户 ID</dt><dd className={s.mono}>{finding.customer_id || '—'}</dd></div>
                  <div><dt>Key ID</dt><dd className={s.mono}>{finding.key_id || '—'}</dd></div>
                  <div><dt>模型</dt><dd>{finding.model || '—'}</dd></div>
                  <div><dt>创建时间</dt><dd>{time(finding.created_at)}</dd></div>
                </dl>
                <FindingDetails details={finding.details || {}} />
                {finding.reviews.length ? <div className={s.stack}>
                  <small>复核历史（仅追加，最新结论决定展示状态）</small>
                  {finding.reviews.map(review => <div className={s.reviewItem} key={review.id}>
                    <strong>{label(conclusionLabels, review.conclusion)}</strong>
                    <span>{review.reason || '—'}</span>
                    <small>{time(review.at)} · 操作人 {review.operator} · 来源 {review.source || '未知'}</small>
                  </div>)}
                </div> : <small>尚未复核</small>}
              </article>)}
          </div>
        </section>}
      </>}
    {target && run && <ReviewModal key={`${target.id}:${target.reviews.length}`} finding={target} run={run}
      close={() => closeReview(false)} done={message => { setTarget(undefined); setNotice(message)
        void client.invalidateQueries({ queryKey: ['operations', 'reconciliation'] })
        void client.invalidateQueries({ queryKey: ['operations', 'audit'] }) }} />}
  </div>
}

function ReconciliationView({ user }: { user: User }) {
  const financial = isFinancial(user)
  const range = useRange('近 7 天')
  const [params, setParams] = useSearchParams()
  const runId = params.get('run_id') || ''
  const [page, setPage] = useState(1)
  const [status, setStatus] = useState('')
  const [notice, setNotice] = useState('')
  useEffect(() => { setPage(1) }, [range.from, range.to])
  const query = new URLSearchParams({ date_from: range.from, date_to: range.to, page: String(page), page_size: String(pageSize) })
  if (status) query.set('status', status)
  const runs = useQuery({
    queryKey: ['operations', 'reconciliation', 'runs', user.id, user.role, range.from, range.to, status, page],
    queryFn: () => api<RunPage>(`/api/admin/reconciliation/runs?${query}`),
    enabled: !range.invalid, retry: false,
  })
  function openRun(result: UploadResult) {
    setNotice(`上传核对完成：状态 ${label(runStatusLabels, result.status)}，退出码 ${result.exit_code}，批次 ${result.run_id}。`)
    setParams({ run_id: result.run_id })
  }
  if (runId) return <div className={s.page}>
    <div><h1>对账管理</h1><p>批次详情与只追加差异复核。北京时间 · 完整 all 日账。</p></div>
    <RunView key={runId} runId={runId} user={user} notice={notice} setNotice={setNotice} />
  </div>
  return <div className={s.page}>
    <div className={s.between}>
      <div><h1>对账管理</h1><p>{user.reports_open && '仅核对本租户当前已核实采购账号的离线文件，未上传不等于零差异。'}上传完整日账、查看核对批次并逐项追加复核。只报告差异，不自动调账、退款或修改账本。</p></div>
      <Button icon={<ReloadOutlined />} loading={runs.isFetching}
        onClick={() => void runs.refetch()}>刷新</Button>
    </div>
    {notice && <Alert showIcon type="success" closable onClose={() => setNotice('')} message={notice} />}
    {financial && <UploadPanel openRun={openRun} requireSource={user.reports_open === true} />}
    {!financial && <Alert showIcon type="info" message="运营只读脱敏视图"
      description="可查看批次状态、脱敏摘要与差异类型计数；不能上传日账、查看客户或请求明细、查看复核原因或提交复核。" />}
    <section className={s.panel}>
      <div className={s.stack}>
        <RangeControls range={range} />
        <div className={s.filters}>
          <label>批次状态
            <select aria-label="批次状态" value={status} onChange={event => { setStatus(event.target.value); setPage(1) }}>
              <option value="">全部状态</option>
              {Object.entries(runStatusLabels).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
            </select>
          </label>
          {runs.isSuccess && <small>{runs.data.date_from} 至 {runs.data.date_to} · 共 {runs.data.total} 个批次 · 北京时间</small>}
        </div>
      </div>
    </section>
    <section className={s.panel}>
      {range.invalid ? <Result status="warning" title="日期范围无效" subTitle="请选择截至今天的有效日期区间，最长 90 天（含首尾）。" />
        : runs.isError ? <Result status="error" title="对账批次加载失败" subTitle={errorText(runs.error)}
          extra={<Button onClick={() => void runs.refetch()}>重试</Button>} />
        : runs.isPending ? <div className={s.placeholder}><Spin /></div> : <>
          {!runs.data.items.length ? <Empty className={s.placeholder} image={Empty.PRESENTED_IMAGE_SIMPLE} description="所选范围暂无对账批次" /> :
            <div className={s.scroll} tabIndex={0}>
              <table className={s.wide} aria-label="对账批次列表">
                <thead><tr><th>日期 / 时间</th><th>状态</th><th>规则与分析</th><th>摘要</th><th>上一批次</th><th>操作</th></tr></thead>
                <tbody>{runs.data.items.map(run => <tr key={run.id}>
                  <td><strong>{run.date}</strong>
                    <small>开始 {time(run.started_at)} · 完成 {time(run.finished_at)}</small>
                    {'source_scope' in run && <small className={s.mono}>环境 {run.environment} · 范围 {run.source_scope}</small>}
                    {'source_digest' in run && <small className={s.mono}>摘要 {run.source_digest}</small>}
                  </td>
                  <td><Tag color={statusColors[run.status] ?? 'default'}>{label(runStatusLabels, run.status)}</Tag>
                    {!financial && <small>脱敏摘要</small>}</td>
                  <td>{run.rules_version}<small className={s.mono}>{run.id}</small></td>
                  <td><SummaryView summary={run.summary} compact /></td>
                  <td>{run.previous_run_id
                    ? <Link to={`/admin/reconciliation?run_id=${run.previous_run_id}`} className={s.mono}>{run.previous_run_id}</Link>
                    : '—'}</td>
                  <td><Link to={`/admin/reconciliation?run_id=${run.id}`}>查看详情</Link></td>
                </tr>)}</tbody>
              </table>
            </div>}
          <div className={s.footer}>
            <span>共 {runs.data.total} 个批次 · 对账只报告不改账 · 北京时间</span>
            <Pagination current={runs.data.page} pageSize={runs.data.page_size} total={runs.data.total}
              onChange={setPage} showSizeChanger={false} size="small" hideOnSinglePage showLessItems />
          </div>
        </>}
    </section>
  </div>
}

export default function Reconciliation({ user }: { user: User }) {
  if (user.role === 'customer') return <Result status="403" title="无访问权限" subTitle="客户账号无权访问对账数据。" />
  return <ReconciliationView key={`${user.id}:${user.role}`} user={user} />
}
