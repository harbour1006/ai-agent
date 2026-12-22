import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Alert, Button, Drawer, Empty, Pagination, Result, Spin, Tag } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'
import { api, type User } from './api'
import {
  canSeeKeys, errorText, isFinancial, label, outcomeLabels, RangeControls,
  time, usageSourceLabels, useRange, uuidPattern,
} from './insightUi'
import s from './Insights.module.css'

type UsageItem = {
  id: string; customer_id: string; customer_name: string | null; model: string; stream: boolean
  started_at: string; finished_at: string | null; outcome: string; usage_source: string; needs_reconcile: boolean
  prompt_tokens: number; cached_tokens: number; completion_tokens: number; reasoning_tokens: number | null
  amount: string
  request_id?: string; upstream_request_id?: string | null; upstream_model_reported?: string | null
  sent_model?: string | null; channel_id?: string | null; config_revision?: number | null; cost_amount?: string | null
  price_input?: string; price_cached?: string; price_output?: string
  cost_input?: string; cost_cached?: string; cost_output?: string
  key_id?: string; key_name?: string | null
}
type UsagePage = {
  items: UsageItem[]; total: number; page: number; page_size: number; financial: boolean
  date_from: string; date_to: string; generated_at: string
}
const pageSize = 20
const outcomeColors: Record<string, string> = { completed: 'green', upstream_error: 'red', gateway_error: 'red', key_revoked: 'default' }

function UsageDetail({ id, userId }: { id: string; userId: string }) {
  const detail = useQuery({
    queryKey: ['operations', 'usage', userId, 'detail', id],
    queryFn: () => api<UsageItem>(`/api/admin/usage/${encodeURIComponent(id)}`),
    retry: false, gcTime: 0,
  })
  if (detail.isPending) return <div className={s.placeholder}><Spin /></div>
  if (detail.isError || !detail.data) return <div className={s.drawerBody}>
    <Alert showIcon type="error" message={errorText(detail.error, '用量详情加载失败。')} />
    <Button onClick={() => void detail.refetch()}>重试</Button>
  </div>
  const d = detail.data
  const rows: { title: string; value: ReactNode }[] = [
    { title: '开始时间（北京时间）', value: time(d.started_at) },
    { title: '完成时间（北京时间）', value: time(d.finished_at) },
    { title: '客户', value: <>{d.customer_name || '—'}<small className={s.mono}>{d.customer_id}</small></> },
    { title: '模型', value: d.model },
    { title: '流式请求', value: d.stream ? '是' : '否' },
    { title: '结果', value: <Tag color={outcomeColors[d.outcome] ?? 'orange'}>{label(outcomeLabels, d.outcome)}</Tag> },
    { title: '用量来源', value: label(usageSourceLabels, d.usage_source) },
    { title: '待复核', value: d.needs_reconcile ? <Tag color="orange">是</Tag> : '否' },
    { title: '输入 Token', value: d.prompt_tokens.toLocaleString('zh-CN') },
    { title: '缓存 Token', value: d.cached_tokens.toLocaleString('zh-CN') },
    { title: '输出 Token', value: d.completion_tokens.toLocaleString('zh-CN') },
    { title: '思考 Token', value: d.reasoning_tokens == null ? '—' : d.reasoning_tokens.toLocaleString('zh-CN') },
    { title: '售价金额（元）', value: d.amount },
  ]
  if ('key_id' in d) rows.push(
    { title: 'Key 名称', value: d.key_name || '—' },
    { title: 'Key ID', value: <span className={s.mono}>{d.key_id || '—'}</span> },
  )
  if ('request_id' in d) {
    rows.push(
      { title: '内部请求 ID', value: <span className={s.mono}>{d.request_id || '—'}</span> },
      { title: '上游请求 ID', value: <span className={s.mono}>{d.upstream_request_id || '—'}</span> },
      { title: '发送模型', value: d.sent_model || '—' },
      { title: '上游报告模型', value: d.upstream_model_reported || '—' },
      { title: '渠道 ID', value: d.channel_id || '—' },
      { title: '配置版本', value: d.config_revision == null ? '—' : String(d.config_revision) },
      { title: '估算成本（元）', value: d.cost_amount ?? '—' },
      { title: '售价快照（输入 / 缓存 / 输出，元/百万 Token）', value: [d.price_input, d.price_cached, d.price_output].every(v => v != null) ? `${d.price_input} / ${d.price_cached} / ${d.price_output}` : '—' },
      { title: '成本快照（输入 / 缓存 / 输出，元/百万 Token）', value: [d.cost_input, d.cost_cached, d.cost_output].every(v => v != null) ? `${d.cost_input} / ${d.cost_cached} / ${d.cost_output}` : '—' },
    )
  }
  return <div className={s.drawerBody}>
    <dl className={s.details}>{rows.map(row => <div key={row.title}><dt>{row.title}</dt><dd>{row.value}</dd></div>)}</dl>
    <div className={s.note}>金额为后端返回的十进制字符串，页面不进行浮点换算。用量数据不代表全部入口流量，不含记录前被拒或限流请求。</div>
  </div>
}

function UsageView({ user }: { user: User }) {
  const range = useRange('近 7 天')
  const financial = isFinancial(user)
  const keys = canSeeKeys(user)
  const [page, setPage] = useState(1)
  const [filters, setFilters] = useState<Record<string, string>>({})
  const [formError, setFormError] = useState('')
  const [selected, setSelected] = useState<string>()
  useEffect(() => { setPage(1) }, [range.from, range.to])

  const query = new URLSearchParams({
    date_from: range.from, date_to: range.to, page: String(page), page_size: String(pageSize),
  })
  for (const [key, value] of Object.entries(filters)) {
    if (!value) continue
    if (key === 'key_id' && !keys) continue
    if (key === 'request_id' && !financial) continue
    query.set(key, value)
  }
  const list = useQuery({
    queryKey: ['operations', 'usage', user.id, user.role, range.from, range.to, page, filters],
    queryFn: () => api<UsagePage>(`/api/admin/usage?${query}`),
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
    if (values.key_id && !uuidPattern.test(values.key_id)) {
      setFormError('Key ID 应为完整 UUID。'); return
    }
    if (values.request_id && !/^[A-Za-z0-9_-]+$/.test(values.request_id)) {
      setFormError('请求 ID 仅可包含字母、数字、下划线和短横线。'); return
    }
    setFormError('')
    setFilters(values)
    setPage(1)
  }
  function reset() {
    setFormError('')
    setFilters({})
    setPage(1)
  }
  const columns = ['时间', '客户', '模型', '结果 / 来源', 'Token（输入 / 缓存 / 输出 / 思考）', '金额（元）']
  if (financial) columns.push('请求 ID', '成本（元）')
  if (keys) columns.push('Key')
  columns.push('待复核', '操作')

  return <div className={s.page}>
    <div className={s.between}>
      <div><h1>用量查询</h1><p>查询到达转发流程的用量记录。日期按北京时间自然日，金额单位为元。</p></div>
      <Button icon={<ReloadOutlined />} loading={list.isFetching} onClick={() => void list.refetch()}>刷新</Button>
    </div>
    <section className={s.panel}>
      <div className={s.stack}>
        <RangeControls range={range} />
        <form className={s.filters} onSubmit={submit} onReset={reset}>
          <label>客户 ID<input name="customer_id" placeholder="完整 UUID（可选）" aria-label="客户 ID" /></label>
          {keys && <label>Key ID<input name="key_id" placeholder="完整 UUID（可选）" aria-label="Key ID" /></label>}
          <label>模型<input name="model" maxLength={200} placeholder="模型 ID" aria-label="模型" /></label>
          <label>结果<select name="outcome" aria-label="结果">
            <option value="">全部结果</option>
            {Object.entries(outcomeLabels).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select></label>
          <label>用量来源<select name="usage_source" aria-label="用量来源">
            <option value="">全部来源</option>
            {Object.entries(usageSourceLabels).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select></label>
          <label>是否估算<select name="estimated" aria-label="是否估算">
            <option value="">全部</option><option value="true">估算</option><option value="false">非估算</option>
          </select></label>
          <label>是否待复核<select name="needs_reconcile" aria-label="是否待复核">
            <option value="">全部</option><option value="true">待复核</option><option value="false">无需复核</option>
          </select></label>
          {financial && <label>请求 ID<input name="request_id" maxLength={64} placeholder="内部请求 ID" aria-label="请求 ID" /></label>}
          <Button htmlType="submit" type="primary" loading={list.isFetching}>查询</Button>
          <Button htmlType="reset">重置</Button>
        </form>
        {formError && <Alert showIcon type="warning" message={formError} />}
        {!keys && <small>当前角色不显示 Key 维度字段与筛选。</small>}
        {!financial && <small>当前角色仅显示用量与售价脱敏字段，不显示成本、内部/上游请求 ID 或上游信息。</small>}
        {list.isSuccess && <small>{list.data.date_from} 至 {list.data.date_to} · 查询时间 {time(list.data.generated_at)} · 共 {list.data.total} 条 · 北京时间</small>}
      </div>
    </section>
    <section className={s.panel}>
      {range.invalid ? <Result status="warning" title="日期范围无效" subTitle="请选择截至今天的有效日期区间，最长 90 天（含首尾）。" />
        : list.isError ? <Result status="error" title="用量列表加载失败" subTitle={errorText(list.error)} extra={<Button onClick={() => void list.refetch()}>重试</Button>} />
        : list.isPending ? <div className={s.placeholder}><Spin /></div> : <>
          {!list.data.items.length ? <Empty className={s.placeholder} image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={Object.keys(filters).length ? '没有符合条件的用量记录' : '所选区间暂无用量的记录'} /> : <div className={s.scroll} tabIndex={0}>
            <table className={s.wide} aria-label="用量列表">
              <thead><tr>{columns.map((title, index) => <th key={title} className={index === columns.length - 2 ? 'num' : undefined}>{title}</th>)}</tr></thead>
              <tbody>{list.data.items.map(row => <tr key={row.id}>
                <td>{time(row.started_at)}<small>{row.stream ? '流式' : '非流式'}</small></td>
                <td>{row.customer_name || '—'}<small className={s.mono}>{row.customer_id}</small></td>
                <td>{row.model}</td>
                <td><Tag color={outcomeColors[row.outcome] ?? 'orange'}>{label(outcomeLabels, row.outcome)}</Tag>
                  <small>{label(usageSourceLabels, row.usage_source)}{row.needs_reconcile && ' · 待复核'}</small></td>
                <td>{row.prompt_tokens.toLocaleString('zh-CN')} / {row.cached_tokens.toLocaleString('zh-CN')} / {row.completion_tokens.toLocaleString('zh-CN')} / {row.reasoning_tokens == null ? '—' : row.reasoning_tokens.toLocaleString('zh-CN')}</td>
                <td className={s.num}>{row.amount}</td>
                {financial && <><td><span className={s.mono}>{row.request_id || '—'}</span></td><td className={s.num}>{row.cost_amount ?? '—'}</td></>}
                {keys && <td>{row.key_name || '—'}<small className={s.mono}>{row.key_id || ''}</small></td>}
                <td className={s.num}>{row.needs_reconcile ? <Tag color="orange">待复核</Tag> : '否'}</td>
                <td><Button type="link" size="small" onClick={() => setSelected(row.id)} aria-label={`查看用量 ${row.id} 详情`}>详情</Button></td>
              </tr>)}</tbody>
            </table>
          </div>}
          <div className={s.footer}>
            <span>共 {list.data.total} 条 · 仅统计到达转发流程的请求，不含入口拒绝/限流 · 金额为后端字符串</span>
            <Pagination current={list.data.page} pageSize={list.data.page_size} total={list.data.total}
              onChange={setPage} showSizeChanger={false} size="small" hideOnSinglePage showLessItems />
          </div>
        </>}
    </section>
    <Drawer open={!!selected} title="用量详情" width="min(580px, 100vw)" onClose={() => setSelected(undefined)} destroyOnHidden>
      {selected && <UsageDetail key={selected} id={selected} userId={user.id} />}
    </Drawer>
  </div>
}

export default function Usage({ user }: { user: User }) {
  if (user.role === 'customer') return <Result status="403" title="无访问权限" subTitle="客户账号无权访问管理用量数据。" />
  return <UsageView key={`${user.id}:${user.role}`} user={user} />
}

