import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Empty, Segmented, Skeleton, Tag, theme } from 'antd'
import { KeyOutlined, PlusOutlined, ReloadOutlined, TeamOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, type User } from './api'
import s from './Overview.module.css'

type Day = { date: string; requests: number; tokens: number | null }
type Summary = {
  from: string; to: string; timezone: string; as_of: string
  requests: number; completed: number; active_customers: number; net: string
  prompt_tokens: number; completion_tokens: number; cached_tokens: number; reasoning_tokens: number
  estimated: number; missing: number; trend: Day[]
  customer_count: number; enabled_customers: number; key_count?: number; revoked_key_count?: number
  recent_customers: { id: string; name: string; status: string; created_at: string; balance: string; reserved: string; available: string }[]
}
const presets = ['今天', '昨天', '近 7 天', '近 30 天', '自定义']
const dateFormat = 'YYYY-MM-DD'
const shanghai = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit',
})
const count = (value: number | null | undefined) => value?.toLocaleString('zh-CN') ?? '—'
const createPath = '/admin/customers?create=1'

function DailyChart({ days, metric }: { days: Day[]; metric: 'requests' | 'tokens' }) {
  const node = useRef<HTMLDivElement>(null)
  const [failed, setFailed] = useState(false)
  const { token } = theme.useToken()
  const unit = metric === 'requests' ? '次' : 'Token'
  useEffect(() => {
    const el = node.current
    if (!el || !el.clientWidth) return
    let disposed = false
    let release: (() => void) | undefined
    async function draw() {
      const [core, { BarChart }, { GridComponent, TooltipComponent }, { SVGRenderer }] = await Promise.all([
        import('echarts/core'), import('echarts/charts'), import('echarts/components'), import('echarts/renderers'),
      ])
      if (disposed || !el) return
      core.use([BarChart, GridComponent, TooltipComponent, SVGRenderer])
      const chart = core.init(el, undefined, { renderer: 'svg' })
      const observer = new ResizeObserver(() => chart.resize())
      release = () => { observer.disconnect(); chart.dispose() }
      observer.observe(el)
      const dark = token.colorBgContainer === '#141414'
      chart.setOption({
        animation: false, color: [dark ? '#639aff' : '#2563eb'],
        grid: { top: 24, left: 4, bottom: 4, right: 12, containLabel: true },
        tooltip: { trigger: 'axis', confine: true, axisPointer: { type: 'shadow' }, renderMode: 'richText' },
        xAxis: { type: 'category', data: days.map(d => d.date), axisTick: { show: false },
          axisLine: { lineStyle: { color: token.colorBorder } },
          axisLabel: { formatter: (v: string) => v.slice(5), color: token.colorTextSecondary, hideOverlap: true } },
        yAxis: { type: 'value', minInterval: 1, splitNumber: 4,
          axisLabel: { color: token.colorTextSecondary, formatter: (v: number) => v.toLocaleString('zh-CN', { notation: 'compact' }) },
          splitLine: { lineStyle: { color: token.colorBorderSecondary, type: 'dashed' } } },
        series: [{ type: 'bar', name: unit, barMaxWidth: 24, barCategoryGap: '35%',
          itemStyle: { borderRadius: [4, 4, 0, 0] }, data: days.map(d => d[metric]),
          label: { show: days.length === 1, position: 'top', color: token.colorText } }],
      })
    }
    draw().catch(() => { if (!disposed) setFailed(true) })
    return () => { disposed = true; release?.() }
  }, [days, metric, unit, token])
  return failed ? <p role="alert">图表加载失败，请切换至表格查看。</p> :
    <div className={s.chart} ref={node} role="img" aria-label={`每日${metric === 'requests' ? '已记录请求数' : 'Token 用量'}（${unit}），可切换至表格查看明细`} />
}

function Trend({ data }: { data: Summary }) {
  const [view, setView] = useState('请求数')
  const allMissing = data.requests > 0 && data.missing === data.requests
  return <section className={s.card}>
    <div className={s.row}>
      <h2>按日趋势</h2>
      <Segmented options={['请求数', 'Token 用量', '表格']} value={view} onChange={setView} />
    </div>
    {!data.trend.length ? <Empty description="暂无趋势数据" /> : view === '表格' ?
      <div className={s.scroll}><table aria-label="按日趋势">
        <thead><tr><th>日期</th><th>已记录请求数（次）</th><th>Token 用量</th></tr></thead>
        <tbody>{data.trend.map(d => <tr key={d.date}><td>{d.date}</td><td>{count(d.requests)}</td><td>{allMissing && d.requests ? '—' : count(d.tokens)}</td></tr>)}</tbody>
      </table></div> : !data.requests ? <Empty description="所选区间暂无请求记录" /> :
      allMissing && view === 'Token 用量' ? <Empty description="所选区间用量全部缺失" /> : <>
        <p>{view === '请求数' ? '已记录请求数（次）' : '输入与输出合计（Token）'}{view !== '请求数' && data.missing > 0 && ' · 不含缺失用量'}</p>
        <DailyChart days={data.trend} metric={view === '请求数' ? 'requests' : 'tokens'} />
      </>}
  </section>
}

function Metrics({ data: d }: { data: Summary }) {
  const tokens = (value: number) => d.requests && d.missing === d.requests ? '—' : count(value)
  const rate = d.requests ? (d.completed / d.requests).toLocaleString('zh-CN', { style: 'percent', maximumFractionDigits: 2 }) : '—'
  return <>
    <div className={s.metrics}>
      <div><span>已记录请求数</span><strong>{count(d.requests)}</strong>不含记录前被拒的请求</div>
      <div><span>完成率</span><strong>{rate}</strong>已完成 {count(d.completed)} / 已记录 {count(d.requests)}</div>
      <div><span>活跃客户</span><strong>{count(d.active_customers)}</strong>至少完成一次请求</div>
      <div><span>客户净消费（元）</span><strong>{d.net}</strong>按入账日扣费减消费冲正</div>
    </div>
    <div className={s.split}>
      <Trend data={d} />
      <section className={s.card}>
        <h2>Token 用量</h2>
        <strong>{tokens(d.prompt_tokens + d.completion_tokens)}</strong>
        <dl>
          <dt>输入</dt><dd>{tokens(d.prompt_tokens)}</dd><dt>其中缓存命中</dt><dd>{tokens(d.cached_tokens)}</dd>
          <dt>输出</dt><dd>{tokens(d.completion_tokens)}</dd><dt>其中思考</dt><dd>{tokens(d.reasoning_tokens)}</dd>
        </dl>
        <p>估算 {count(d.estimated)} 笔 · 缺失 {count(d.missing)} 笔{d.missing > 0 && '（未计入）'}</p>
      </section>
    </div>
  </>
}

function Current({ data: d, manage }: { data: Summary; manage: boolean }) {
  return <>
    <div className={s.row}><h2>当前存量</h2><span>不随日期筛选变化</span></div>
    <div className={s.split}>
      <section className={s.card}>
        <div className={s.row}><h3>近期新建客户</h3><Link to="/admin/customers">全部客户 →</Link></div>
        {d.recent_customers.length ? d.recent_customers.map(c => <div className={s.customer} key={c.id}>
          <div><Link to={`/admin/customers/${c.id}`}>{c.name}</Link><small>{c.id}</small></div>
          <Tag color={c.status === 'active' ? 'success' : 'default'}>{c.status === 'active' ? '启用' : '停用'}</Tag>
          <div>可用 ¥{c.available}<small>{shanghai.format(new Date(c.created_at)).slice(0, 10)} 创建</small></div>
        </div>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无客户">
          {manage && <Link to={createPath}>创建首个客户 →</Link>}
        </Empty>}
      </section>
      <section className={s.card}>
        <h3>{manage ? '客户与 API Key' : '客户状态'}</h3>
        <dl>
          <dt>客户总数</dt><dd>{count(d.customer_count)}</dd><dt>启用客户</dt><dd>{count(d.enabled_customers)}</dd>
          {manage && <><dt>未吊销 Key</dt><dd>{count(d.key_count)}</dd><dt>已吊销 Key</dt><dd>{count(d.revoked_key_count)}</dd></>}
        </dl>
        {manage && <p>未吊销不代表可调用，还需满足客户状态、模型白名单与余额等条件。</p>}
      </section>
    </div>
  </>
}

export default function Overview({ user }: { user: User }) {
  const manage = user.role === 'operator' || user.role === 'super_admin'
  const [period, setPeriod] = useState('今天')
  const today = shanghai.format(new Date()).slice(0, 10)
  const [start, setStart] = useState(today)
  const [end, setEnd] = useState(today)
  const custom = period === '自定义'
  const offset = period === '昨天' ? 1 : period === '近 7 天' ? 6 : period === '近 30 天' ? 29 : 0
  const from = custom ? start : dayjs(today).subtract(offset, 'day').format(dateFormat)
  const to = custom ? end : period === '昨天' ? from : today
  const invalid = !from || !to || from > to || to > today || dayjs(to).diff(dayjs(from), 'day') >= 90
  const search = period === '今天' ? '' : `?from=${from}&to=${to}`
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ['operations', 'overview', user.id, user.role, search],
    queryFn: () => api<Summary>(`/api/admin/overview${search}`),
    enabled: user.role !== 'customer' && !invalid, retry: false, refetchOnWindowFocus: false,
  })
  if (user.role === 'customer') return <Alert type="error" message="无权访问" />
  return <div className={s.page}>
    <div className={s.row}>
      <h1>运营首页</h1>
      {manage && <div className={s.actions}>
        <Link className={s.primary} to={createPath}><PlusOutlined />新建客户</Link>
        <Link to="/admin/api-keys?issue=1"><KeyOutlined />签发 Key</Link>
        {user.permissions.includes('manage_users') && <Link to="/admin/users"><TeamOutlined />账号管理</Link>}
      </div>}
    </div>
    <div className={s.row}>
      <Segmented options={presets} value={period} onChange={setPeriod} className={s.presets} />
      <Button icon={<ReloadOutlined />} disabled={invalid} loading={isFetching} onClick={() => refetch()}>刷新</Button>
    </div>
    {custom && <div className={s.actions}>
      <label>开始日期 <input type="date" max={today} value={start} onChange={e => setStart(e.target.value)} /></label>
      <label>结束日期 <input type="date" max={today} value={end} onChange={e => setEnd(e.target.value)} /></label>
    </div>}
    {invalid ? <Alert showIcon type="warning" message="请选择截至今天的有效日期区间，最长 90 天（含首尾）。" /> :
      isError ? <Alert type="error" showIcon message="运营数据加载失败" action={<Button onClick={() => refetch()}>重试</Button>} /> :
      !data ? <Skeleton active title={false} paragraph={{ rows: 6 }} /> : <>
        <div className={s.row}>
          <h2>区间概览 <small>{data.from}{data.to !== data.from && ` 至 ${data.to}`}</small></h2>
          <span>统计截至 {shanghai.format(new Date(data.as_of))}（北京时间）</span>
        </div>
        <Metrics data={data} />
        <Current data={data} manage={manage} />
      </>}
  </div>
}
