import { useRef, useState, type FormEvent } from 'react'
import { Alert, Button, Empty, Input, Modal, Result, Spin, Tabs } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, type User } from './api'
import {
  errorText, isFinancial, RangeControls, serverMessage, time, useRange, uuidPattern,
} from './insightUi'
import s from './Insights.module.css'

type Group = {
  requests: number; completed: number; estimated: number; missing: number
  prompt_tokens: number; cached_tokens: number; completion_tokens: number
  usage_amount: string; net_consumption: string; known_cost?: string
}
type Summary = {
  requests: number; completed: number; estimated: number; missing: number; pending_review: number
  unsettled: number; unverified: number; prompt_tokens: number; cached_tokens: number; completion_tokens: number
  charged: string; reversed: string; net_consumption: string; cross_day_charges: number; cross_day_reversals: number
  unmatched_entries: number; cost_coverage: string; missing_cost: number
  known_cost?: string; estimated_profit?: string | null; margin_rate?: string | null
}
type Report = {
  range: { from: string; to: string; start: string; end: string }
  generated_at: string; data_updated_at: string | null; financial: boolean; summary: Summary
  daily: (Group & { date: string })[]
  by_model: (Group & { model: string })[]
  by_customer: (Group & { customer_id: string; customer_name: string | null })[]
}
type Snapshot = { id: string; account: string; balance: string; observed_at: string; operator: string; created_at: string }
type BalanceData = {
  account: string; generated_at: string; mock_enabled: boolean; snapshots: Snapshot[]
  estimate: {
    as_of: string; observed_at: string | null; balance: string | null; consumed: string; remaining: string | null
    usage: {
      requests: number; estimated: number; pending_review: number; missing_cost: number
      prompt_tokens: number; cached_tokens: number; completion_tokens: number
    }
    notes: string[]
  }
}
const count = (value: number | null | undefined) => value == null ? '—' : value.toLocaleString('zh-CN')

export function validSnapshotAmount(value: string) {
  if (!/^[0-9]{1,13}(\.[0-9]{1,6})?$/.test(value)) return false
  const [whole, fraction = ''] = value.split('.')
  return BigInt(whole + fraction.padEnd(6, '0')) < 9223372036854775808n
}
export function toBeijingIso(value: string) {
  const trimmed = value.trim()
  if (!trimmed) return undefined
  if (/(?:Z|[+-]\d\d:\d\d)$/i.test(trimmed)) return trimmed
  return `${trimmed.length === 16 ? `${trimmed}:00` : trimmed}+08:00`
}

function Metric({ title, value, hint, accent = false, negative = false }: {
  title: string; value: string; hint?: string; accent?: boolean; negative?: boolean
}) {
  return <div className={`${s.metric} ${accent ? s.accent : ''} ${negative ? s.negative : ''}`}>
    <span>{title}</span><strong>{value}</strong>{hint && <small>{hint}</small>}
  </div>
}

function GroupTable({ title, rows, financial, kind }: {
  title: string; rows: (Group & { date?: string; model?: string; customer_id?: string; customer_name?: string | null })[]
  financial: boolean; kind: 'daily' | 'model' | 'customer'
}) {
  const first = kind === 'daily' ? '日期' : kind === 'model' ? '模型' : '客户'
  return <section className={s.panel}>
    <div className={s.bar}><h2>{title}</h2></div>
    {!rows.length ? <Empty className={s.placeholder} image={Empty.PRESENTED_IMAGE_SIMPLE} description="所选区间暂无数据" /> :
      <div className={s.scroll} tabIndex={0}>
        <table className={s.wide} aria-label={title}>
          <thead><tr>
            <th>{first}</th><th className={s.num}>请求数</th><th className={s.num}>完成</th><th className={s.num}>估算</th>
            <th className={s.num}>缺失</th><th className={s.num}>输入 Token</th><th className={s.num}>缓存 Token</th>
            <th className={s.num}>输出 Token</th><th className={s.num}>用量金额（元）</th><th className={s.num}>净消费（元）</th>
            {financial && <th className={s.num}>估算成本（元）</th>}
          </tr></thead>
          <tbody>{rows.map((row, index) => <tr key={row.date ?? row.model ?? row.customer_id ?? index}>
            <td>{kind === 'customer' ? <>{row.customer_name || '—'}<small className={s.mono}>{row.customer_id}</small></> : row.date ?? row.model}</td>
            <td className={s.num}>{count(row.requests)}</td><td className={s.num}>{count(row.completed)}</td>
            <td className={s.num}>{count(row.estimated)}</td><td className={s.num}>{count(row.missing)}</td>
            <td className={s.num}>{count(row.prompt_tokens)}</td><td className={s.num}>{count(row.cached_tokens)}</td>
            <td className={s.num}>{count(row.completion_tokens)}</td><td className={s.num}>{row.usage_amount}</td>
            <td className={s.num}>{row.net_consumption}</td>
            {financial && <td className={s.num}>{row.known_cost ?? '—'}</td>}
          </tr>)}</tbody>
        </table>
      </div>}
  </section>
}

function ReportView({ user }: { user: User }) {
  const financial = isFinancial(user)
  const range = useRange('近 7 天')
  const [filters, setFilters] = useState<Record<string, string>>({})
  const [formError, setFormError] = useState('')
  const query = new URLSearchParams({ date_from: range.from, date_to: range.to })
  if (filters.customer_id) query.set('customer_id', filters.customer_id)
  if (filters.model) query.set('model', filters.model)
  const report = useQuery({
    queryKey: ['operations', 'reports', user.id, user.role, range.from, range.to, filters],
    queryFn: () => api<Report>(`/api/admin/reports/operations?${query}`),
    enabled: !range.invalid, retry: false,
  })
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values: Record<string, string> = {}
    new FormData(event.currentTarget).forEach((value, key) => {
      const text = String(value).trim()
      if (text) values[key] = text
    })
    if (values.customer_id && !uuidPattern.test(values.customer_id)) {
      setFormError('客户 ID 应为完整 UUID。'); return
    }
    setFormError('')
    setFilters(values)
  }
  const data = report.data
  const summary = data?.summary
  const profit = summary?.estimated_profit == null ? '不适用' : summary.estimated_profit
  const margin = summary?.margin_rate == null ? '不适用' : `${summary.margin_rate}%`
  return <>
    <section className={s.panel}>
      <div className={s.stack}>
        <RangeControls range={range} />
        <form className={s.filters} onSubmit={submit} onReset={() => { setFilters({}); setFormError('') }}>
          <label>客户 ID<input name="customer_id" placeholder="完整 UUID（可选）" aria-label="客户 ID" /></label>
          <label>模型<input name="model" maxLength={200} placeholder="模型 ID" aria-label="模型" /></label>
          <Button htmlType="submit" type="primary" loading={report.isFetching}>查询</Button>
          <Button htmlType="reset">重置</Button>
        </form>
        {formError && <Alert showIcon type="warning" message={formError} />}
        {!financial && <Alert showIcon type="info" message="当前角色仅显示用量与消费脱敏汇总，不包含估算成本、毛利、毛利率或上游信息。" />}
      </div>
    </section>
    {range.invalid ? <Result status="warning" title="日期范围无效" subTitle="请选择截至今天的有效日期区间，最长 90 天（含首尾）。" />
      : report.isError ? <Result status="error" title="经营报表加载失败" subTitle={errorText(report.error)}
        extra={<Button onClick={() => void report.refetch()}>重试</Button>} />
      : report.isPending || !data || !summary ? <section className={s.panel}><div className={s.placeholder}><Spin /></div></section> : <>
        <section className={s.panel}>
          <div className={s.stack}>
            <div className={s.row}>
              <h2>区间汇总</h2>
              <small>统计范围 {data.range.from} 至 {data.range.to} · 查询时间 {time(data.generated_at)} · 数据更新时间 {data.data_updated_at ? time(data.data_updated_at) : '暂无用量记录（未采集）'} · 北京时间</small>
            </div>
            <div className={s.metrics}>
              <Metric title="已记录请求数" value={count(summary.requests)} hint="仅到达转发流程，不含入口拒绝/限流" />
              <Metric title="完成数" value={count(summary.completed)} hint={`估算 ${count(summary.estimated)} · 缺失 ${count(summary.missing)} · 待复核 ${count(summary.pending_review)}`} />
              <Metric title="Token 用量" value={`${count(summary.prompt_tokens + summary.completion_tokens)}`}
                hint={`输入 ${count(summary.prompt_tokens)} · 缓存 ${count(summary.cached_tokens)} · 输出 ${count(summary.completion_tokens)}`} />
              <Metric title="净消费（元）" value={summary.net_consumption} accent hint="消费入账 − 消费冲正（按入账日）" />
              {financial && <Metric title="估算成本（元）" value={summary.known_cost ?? '—'} hint={`缺失成本 ${count(summary.missing_cost)} 笔 · 覆盖率 ${summary.cost_coverage}`} />}
              {financial && <Metric title="估算毛利（元）" value={profit} hint="净消费 − 估算成本；缺成本或覆盖不全时不计算" negative={summary.estimated_profit != null && summary.estimated_profit.startsWith('-')} />}
              {financial && <Metric title="毛利率" value={margin} hint="净消费不大于零或数据不完整时不适用" />}
            </div>
            <div className={s.metrics}>
              <Metric title="消费入账（元）" value={summary.charged} hint="按账本入账日" />
              <Metric title="消费冲正（元）" value={summary.reversed} hint="仅消费相关冲正" />
              <Metric title="未结算 / 未核验" value={`${count(summary.unsettled)} / ${count(summary.unverified)}`} hint="未结算、未核验请求数" />
              <Metric title="跨日入账 / 冲正" value={`${count(summary.cross_day_charges)} / ${count(summary.cross_day_reversals)}`} hint="收入入账日与成本发起日差异单列" />
              <Metric title="未匹配流水" value={count(summary.unmatched_entries)} hint="无法关联用量的消费流水" />
              <Metric title="成本覆盖率" value={summary.cost_coverage} hint={`缺失成本 ${count(summary.missing_cost)} 笔`} />
            </div>
            <div className={s.note}>
              统计口径：用量来自 <code>usage_records</code>，行数为到达转发流程的请求，不代表全部入口流量（不含记录前被拒/限流）；
              净消费按账本实际消费入账减消费相关冲正，充值、人工入账/扣减、充值冲正不计模型收入；成本按请求发起日、使用请求记录中的价格快照，不按当前价重算。
              缺少可靠数据时显示缺口或“不适用”，不以 0 代替。
            </div>
          </div>
        </section>
        <GroupTable title="按日趋势" rows={data.daily} financial={financial} kind="daily" />
        <GroupTable title="按模型汇总" rows={data.by_model} financial={financial} kind="model" />
        <GroupTable title="按客户汇总" rows={data.by_customer} financial={financial} kind="customer" />
      </>}
  </>
}

function BalanceView({ user }: { user: User }) {
  const client = useQueryClient()
  const state = useQuery({
    queryKey: ['operations', 'upstream-balances', user.id, user.role],
    queryFn: () => api<BalanceData>('/api/admin/upstream-balances?account=default'),
    retry: false, gcTime: 0,
  })
  const [amount, setAmount] = useState('')
  const [observed, setObserved] = useState('')
  const [formError, setFormError] = useState('')
  const [draft, setDraft] = useState<{ amount: string; observed_at?: string; key: string }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [uncertain, setUncertain] = useState(false)
  const [notice, setNotice] = useState('')
  const lock = useRef(false)

  function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const value = amount.trim()
    if (!validSnapshotAmount(value)) {
      setFormError('请输入非负金额，最多 6 位小数、最多 13 位整数，不含符号或指数。'); return
    }
    const observed_at = toBeijingIso(observed)
    const check = observed_at ? Date.parse(observed_at) : NaN
    if (observed_at && (!Number.isFinite(check) || check > Date.now())) {
      setFormError('观测时间应为不超过当前时间的有效北京时间。'); return
    }
    setFormError(''); setError(''); setUncertain(false)
    setDraft({ amount: value, ...(observed_at ? { observed_at } : {}), key: crypto.randomUUID() })
  }
  async function confirm() {
    if (!draft || lock.current) return
    lock.current = true
    setBusy(true)
    setError('')
    try {
      const body: { amount: string; observed_at?: string } = { amount: draft.amount }
      if (draft.observed_at) body.observed_at = draft.observed_at
      const result = await api<{ snapshot: Snapshot; replayed: boolean }>('/api/admin/upstream-balances', body, { idempotencyKey: draft.key })
      if (!result.snapshot?.id) throw new Error('missing snapshot')
      setNotice(result.replayed ? '已核实原记录，未重复录入快照。' : `已录入上游余额快照：${result.snapshot.balance} 元。`)
      setAmount(''); setObserved(''); setDraft(undefined); setUncertain(false); setError('')
      void client.invalidateQueries({ queryKey: ['operations', 'upstream-balances'] })
      void client.invalidateQueries({ queryKey: ['operations', 'audit'] })
    } catch (cause) {
      if (!(cause instanceof ApiError) || cause.status >= 500) {
        setUncertain(true)
        setError('结果待核实。可按原标识核实提交；请勿重复录入，刷新后可查看最新快照。')
      } else if (cause.status === 400 || cause.status === 422) {
        setUncertain(false)
        setError(serverMessage(cause, '金额、观测时间或上游账号无效，请检查后重试。'))
      } else if (cause.status === 409) {
        setUncertain(false)
        setError('提交冲突或原回执不存在，请刷新余额与快照列表后重试。')
      } else {
        setUncertain(false)
        setError(serverMessage(cause, '录入失败，请核对权限与网络后重试。'))
      }
    } finally { lock.current = false; setBusy(false) }
  }
  function closeDraft() {
    if (busy) return
    setDraft(undefined); setError(''); setUncertain(false)
    if (uncertain) void client.invalidateQueries({ queryKey: ['operations', 'upstream-balances'] })
  }
  const data = state.data
  return <>
    {state.isError ? <Result status="error" title="上游余额数据加载失败" subTitle={errorText(state.error)}
      extra={<Button onClick={() => void state.refetch()}>重试</Button>} />
      : state.isPending || !data ? <section className={s.panel}><div className={s.placeholder}><Spin /></div></section> : <>
        <section className={s.panel}>
          <div className={s.stack}>
            <div className={s.row}>
              <h2>估算与上限提示</h2>
              <small>生成时间 {time(data.generated_at)} · {user.reports_open ? '本租户已核实采购账号' : `账号 ${data.account}`} · 仅财务管理员与超级管理员可见</small>
            </div>
            <Alert showIcon type="warning" message="估算值，非官方实时余额"
              description={<div>仅为基于人工快照与本地估算成本的参考值，不写回上游余额，也不会自动调账或停服。充值或校准后请录入新快照，旧快照不会修改或删除。</div>} />
            {data.mock_enabled && <Alert showIcon type="warning" message="隔离演示环境 · 模拟数据，不涉及真实资金" />}
            <div className={s.note}>限制说明：{data.estimate.notes.join(' ')}</div>
            {data.estimate.usage.missing_cost > 0 && <Alert showIcon type="warning"
              message={`存在缺失成本记录 ${data.estimate.usage.missing_cost} 笔，估算剩余金额仅扣除已知成本，数据覆盖不完整。`} />}
            {data.estimate.usage.estimated > 0 && <Alert showIcon type="info"
              message={`区间估算包含 ${data.estimate.usage.estimated} 笔估算用量，消耗仅供参考。`} />}
            {data.estimate.usage.pending_review > 0 && <Alert showIcon type="info"
              message={`有 ${data.estimate.usage.pending_review} 笔待复核/未结算记录，请结合对账结果查看。`} />}
            <dl className={s.summaryList}>
              <div><dt>截至时间（北京时间）</dt><dd>{time(data.estimate.as_of)}</dd></div>
              <div><dt>最新快照时间</dt><dd>{data.estimate.observed_at ? time(data.estimate.observed_at) : '暂无快照'}</dd></div>
              <div><dt>最新快照余额（元）</dt><dd>{data.estimate.balance ?? '尚未录入快照'}</dd></div>
              <div><dt>区间估算消耗（元）</dt><dd>{data.estimate.consumed}</dd></div>
              <div><dt>估算剩余（元）</dt><dd>{data.estimate.remaining ?? '不可估算（需先录入快照）'}</dd></div>
              <div><dt>估算请求数</dt><dd>{count(data.estimate.usage.requests)}</dd></div>
              <div><dt>缺失成本 / 待复核</dt><dd>{count(data.estimate.usage.missing_cost)} / {count(data.estimate.usage.pending_review)}</dd></div>
              <div><dt>估算 Token（输入 / 缓存 / 输出）</dt><dd>{count(data.estimate.usage.prompt_tokens)} / {count(data.estimate.usage.cached_tokens)} / {count(data.estimate.usage.completion_tokens)}</dd></div>
            </dl>
            <div className={s.note}>以上“估算剩余”不是实时余额；没有快照时不伪造剩余余额，仅显示已记录消耗估算。</div>
          </div>
        </section>
        <section className={s.panel}>
          <div className={s.stack}>
            <div className={s.bar}>
              <h2>录入余额快照</h2>
              <small>人工确认后只追加新快照，不修改或删除历史记录；金额使用十进制字符串，页面不进行浮点入账计算。</small>
            </div>
            {notice && <Alert showIcon type="success" closable onClose={() => setNotice('')} message={notice} />}
            <form className={s.stack} onSubmit={prepare}>
              <label>余额金额（元）
                <Input aria-label="余额金额（元）" value={amount} onChange={event => setAmount(event.target.value)}
                  placeholder="非负金额，最多 6 位小数，例如 10.500000" inputMode="decimal" autoComplete="off" />
                <span className={s.fieldHint}>允许 0；不支持负数、符号或科学计数法。</span>
              </label>
              <label>观测时间（北京时间，可选）
                <Input aria-label="观测时间（北京时间，可选）" type="datetime-local" value={observed}
                  onChange={event => setObserved(event.target.value)} />
                <span className={s.fieldHint}>留空表示服务端当前时刻；必须带时区，不能晚于当前时间。</span>
              </label>
              {formError && <Alert showIcon type="warning" message={formError} />}
              <div><Button type="primary" htmlType="submit" loading={busy}>核对并录入</Button></div>
            </form>
          </div>
        </section>
        <section className={s.panel}>
          <div className={s.bar}>
            <div><h2>历史快照</h2><small>仅追加，不提供修改或删除；校准或充值后请录入新快照。</small></div>
            <Button className={s.end} icon={<ReloadOutlined />} loading={state.isFetching}
              onClick={() => void client.invalidateQueries({ queryKey: ['operations', 'upstream-balances'] })}>刷新</Button>
          </div>
          {!data.snapshots.length ? <Empty className={s.placeholder} image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无上游余额快照" /> :
            <div className={s.scroll} tabIndex={0}>
              <table className={s.medium} aria-label="上游余额快照历史">
                <thead><tr><th>观测时间（北京时间）</th><th className={s.num}>余额（元）</th><th>录入人</th><th>记录时间</th></tr></thead>
                <tbody>{data.snapshots.map(snapshot => <tr key={snapshot.id}>
                  <td>{time(snapshot.observed_at)}</td><td className={s.num}>{snapshot.balance}</td>
                  <td><span className={s.mono}>{snapshot.operator}</span></td><td>{time(snapshot.created_at)}</td>
                </tr>)}</tbody>
              </table>
            </div>}
        </section>
      </>}
    {draft && <Modal open title="确认录入上游余额快照" maskClosable={false} keyboard={!busy} closable={!busy}
      onCancel={closeDraft} footer={[
        <Button key="cancel" disabled={busy} onClick={closeDraft}>{uncertain ? '关闭并刷新' : '返回修改'}</Button>,
        <Button key="confirm" type="primary" loading={busy} onClick={() => void confirm()}>
          {uncertain ? '按原标识核实' : '确认录入'}
        </Button>,
      ]}>
      <div className={s.stack}>
        <dl className={s.summaryList}>
          <div><dt>上游账号</dt><dd>{user.reports_open ? '本租户已核实采购账号' : data?.account ?? 'default'}</dd></div>
          <div><dt>余额（元）</dt><dd>{draft.amount}</dd></div>
          <div><dt>观测时间（北京时间）</dt><dd>{draft.observed_at ? time(draft.observed_at) : '当前时间（服务端确定）'}</dd></div>
        </dl>
        <Alert showIcon type="warning" message="请确认这是从上游管理台人工核对的余额。"
          description="新快照只追加，不修改或删除旧快照；不会自动调账、补扣、退款或停服。重复提交将按 Idempotency-Key 防重。" />
        {error && <Alert showIcon type="error" message={error} />}
      </div>
    </Modal>}
  </>
}

export default function Reports({ user, initialTab = 'report' }: { user: User; initialTab?: 'report' | 'balances' }) {
  const financial = isFinancial(user)
  const [tab, setTab] = useState<'report' | 'balances'>(financial ? initialTab : 'report')
  if (user.role === 'customer') return <Result status="403" title="无访问权限" subTitle="客户账号无权访问经营报表。" />
  const active = financial ? tab : 'report'
  return <div className={s.page}>
    <div className={s.between}>
      <div><h1>{active === 'balances' ? '上游余额' : '经营报表'}</h1>
        <p>按北京时间自然日查看用量、消费、估算成本与毛利；金额均为后端十进制字符串。运营视图不包含成本、毛利与上游信息。</p></div>
    </div>
    {financial ? <Tabs activeKey={active} onChange={key => setTab(key as 'report' | 'balances')} items={[
      { key: 'report', label: '经营报表', children: <ReportView user={user} /> },
      { key: 'balances', label: '上游余额', children: <BalanceView user={user} /> },
    ]} /> : <ReportView user={user} />}
  </div>
}
