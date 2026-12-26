import AccessPolicy from './AccessPolicy'
import { useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeftOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { Alert, Button, Empty, Form, Input, Modal, Pagination, Result, Select, Spin, Tag, Typography } from 'antd'
import { api, ApiError, hasFunds, hasReports, type User } from './api'
import layout from './Management.module.css'
import s from './Customers.module.css'

type Customer = {
  id: string; name: string; status: 'active' | 'disabled'; created_at: string
  balance?: string; reserved?: string; available?: string
}
type Usage = {
  from: string; to: string; as_of: string; timezone: string
  requests: number; completed: number; prompt_tokens: number; completion_tokens: number
  cached_tokens: number; reasoning_tokens: number; estimated: number; missing: number; net: string
  trend: { date: string; requests: number; tokens: number | null }[]
}
type Props = { user: User; customerId?: string }
const base = '/api/admin/customers'
const path = '/admin/customers'
const pageSize = 20
const states = { active: '已启用', disabled: '已停用' }
const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'medium', hourCycle: 'h23' })
const time = (iso: string) => clock.format(new Date(/(Z|[+-]\d\d:\d\d)$/.test(iso) ? iso : iso + 'Z'))
const writable = (user: User) => user.role === 'operator' || user.role === 'super_admin'

function Status({ status }: Pick<Customer, 'status'>) {
  return <Tag bordered={false} color={status === 'active' ? 'success' : 'error'}>{states[status]}</Tag>
}
function Identifier({ id }: Pick<Customer, 'id'>) {
  return <div className={s.identifier}><Typography.Text copyable={{ tooltips: ['复制客户 ID', '已复制'] }}>{id}</Typography.Text></div>
}
function Failure({ retry }: { retry: () => void }) {
  return <Result status="error" title="加载失败" subTitle="请核对查询条件、访问权限和网络连接。" extra={<Button onClick={retry}>重试</Button>} />
}
function invalidate(client: ReturnType<typeof useQueryClient>) {
  void client.invalidateQueries({ queryKey: ['operations'] })
  void client.invalidateQueries({ queryKey: ['management'] })
}

function Create({ close, back }: { close: () => void; back: string }) {
  const navigate = useNavigate()
  const client = useQueryClient()
  const attempt = useRef<{ name: string; key: string } | null>(null)
  const submitting = useRef(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit({ name }: { name: string }) {
    if (submitting.current) return
    submitting.current = true
    setBusy(true)
    name = name.trim()
    try {
      if (attempt.current?.name !== name) attempt.current = { name, key: crypto.randomUUID() }
      const result = await api<{ id: string; replayed: boolean }>(base, { name }, { idempotencyKey: attempt.current.key })
      invalidate(client)
      navigate(`${path}/${result.id}`, { replace: true, state: { back, created: !result.replayed } })
    } catch (cause) {
      setError(cause instanceof ApiError && cause.status < 500 ? '创建失败，请核对客户名称或刷新后确认权限。' : '未能确认结果，请先核对客户列表。保留原名称在本窗口重试不会重复创建。')
      void client.invalidateQueries({ queryKey: ['operations'] })
      submitting.current = false
      setBusy(false)
    }
  }
  return <Modal open title="新建客户" onCancel={close} closable={!busy} keyboard={!busy} maskClosable={false}
    cancelText="取消" cancelButtonProps={{ disabled: busy }} okText="确认创建" confirmLoading={busy}
    okButtonProps={{ form: 'create-customer', htmlType: 'submit' }}>
    <Form layout="vertical" id="create-customer" disabled={busy} onFinish={submit}>
      <Form.Item label="客户名称" name="name" extra="允许同名，请先核对已有客户。创建后以客户 ID 区分，名称不可修改。"
        rules={[{ required: true, whitespace: true, message: '请输入客户名称' }, { max: 200, message: '名称最多 200 个字符' }]}>
        <Input autoFocus autoComplete="off" placeholder="请输入企业或个人名称" />
      </Form.Item>
      <Alert showIcon type="info" message="初始余额为零，不会自动创建网页登录账号或签发 API Key。" />
      {error && <Alert type="error" message={error} />}
    </Form>
  </Modal>
}

function Directory({ user }: { user: User }) {
  const business = user.business_open === true && hasFunds(user)
  const [params, setParams] = useSearchParams()
  const q = params.get('q') || ''
  const status = params.get('status') || ''
  const page = Number(params.get('page')) || 1
  const filters = new URLSearchParams({ page: String(page) })
  if (q) filters.set('q', q)
  if (status) filters.set('status', status)
  const back = `?${filters}`
  const list = useQuery({
    queryKey: ['operations', user.id, 'customers', back], retry: false,
    queryFn: () => api<{ items: Customer[]; total: number }>(`${base}${back}&page_size=${pageSize}`),
  })
  function update(key: string, value?: string) {
    if (value) filters.set(key, value)
    else filters.delete(key)
    if (key !== 'page' && key !== 'create') filters.set('page', '1')
    setParams(filters, { replace: key !== 'create' || !value })
  }
  return <section className={layout.page}>
    <div className={layout.heading}>
      <div><h1>客户管理</h1><p>{business ? '按客户主体查看当前余额与服务状态。' : user.funds_open ? '企业账户相互独立，余额及冻结请到资金管理查看。' : user.directory_open ? '仅获准企业可使用本机假上游。测试账户与经营资金隔离。' : '仅显示本租户的客户。演练期间不开放资金、用量和模型调用。'}</p></div>
      {writable(user) && <Button type="primary" icon={<PlusOutlined />} onClick={() => update('create', '1')}>新建客户</Button>}
    </div>
    <div className={layout.panel}>
      <div className={layout.toolbar}>
        <Input.Search key={q} className={layout.search} defaultValue={q} allowClear maxLength={200} aria-label="搜索客户"
          placeholder="客户名称或完整客户 ID" onSearch={value => update('q', value.trim())} />
        <Select aria-label="筛选状态" className={layout.filter} placeholder="全部状态" allowClear value={status || undefined}
          options={Object.entries(states).map(([value, label]) => ({ value, label }))} onChange={value => update('status', value)} />
        <Button icon={<ReloadOutlined />} aria-label="刷新列表" loading={list.isFetching} onClick={() => void list.refetch()} />
      </div>
      {list.isError ? <Failure retry={() => void list.refetch()} /> : list.isPending ? <div className={layout.placeholder}><Spin /></div> : <>
        {!list.data.items.length ? <Empty className={layout.placeholder} image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={q || status ? '没有符合条件的客户' : '暂无客户'} /> : <div className={layout.scroll} tabIndex={0}>
          <table aria-label="客户列表" className={s.list}>
            <thead><tr>{['客户名称 / ID', '状态', ...(business ? ['余额（元）', '冻结（元）', '可用余额（元）'] : []), '创建时间'].map(title => <th key={title}>{title}</th>)}</tr></thead>
            <tbody>{list.data.items.map(row => <tr key={row.id}>
              <td><Link to={`${path}/${row.id}`} state={{ back }}>{row.name}</Link><Identifier id={row.id} /></td>
              <td><Status status={row.status} /></td>{business && <><td>{row.balance ?? '未知'}</td><td>{row.reserved ?? '未知'}</td><td>{row.available ?? '未知'}</td></>}<td>{time(row.created_at)}</td>
            </tr>)}</tbody>
          </table>
        </div>}
        <div className={layout.footer}><span>共 {list.data.total} 位客户 · 北京时间</span>
          <Pagination current={page} pageSize={pageSize} total={list.data.total} showSizeChanger={false} size="small" showLessItems onChange={n => update('page', String(n))} />
        </div>
      </>}
    </div>
    {writable(user) && params.get('create') === '1' && <Create close={() => update('create')} back={back} />}
  </section>
}

function Service({ customer, business }: { customer: Customer; business: boolean }) {
  const client = useQueryClient()
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const active = customer.status === 'active'
  const label = active ? '停用' : '启用'
  async function change() {
    if (busy) return
    setBusy(true)
    try {
      await api(`${base}/${customer.id}/${active ? 'disable' : 'enable'}`, {})
      invalidate(client)
      setConfirm(false)
    } catch {
      setFailed(true)
    } finally { setBusy(false) }
  }
  const keys = `/admin/api-keys?customer_id=${customer.id}`
  return <div className={s.actions}>
    {active && <Link className={s.primary} to={`${keys}&issue=1`}>签发 Key</Link>}
    {active && <Link to={`/admin/users?invite=${customer.id}`}>邀请登录</Link>}
    <Link to={keys}>查看 Key</Link>
    <Button danger={active} onClick={() => { setFailed(false); setConfirm(true) }}>{label}客户</Button>
    <Modal open={confirm} title={`${label}客户服务？`} okText={`确认${label}`} cancelText="取消" okButtonProps={{ danger: active, disabled: failed }}
      confirmLoading={busy} maskClosable={false} closable={!busy} keyboard={!busy} cancelButtonProps={{ disabled: busy }} onOk={change} onCancel={() => setConfirm(false)}>
      <p className={s.subject}><strong>{customer.name}</strong><br />{customer.id}</p>
      {!business ? <p>停用将撤销该企业的会话和未使用链接。重新启用不会恢复旧凭证，也不会开放模型调用。</p> : active ? <p>该客户所有网页登录会话和未使用链接将失效，不能再登录或发起模型调用。排队中的请求将被拦截。不会删除余额或历史记录，也不会中断已在途的调用。</p>
        : <p>仅未吊销的 Key 恢复使用，仍受白名单、余额和限额约束。已吊销的 Key、旧会话、邀请和重置链接不会恢复。</p>}
      {failed && <Alert type="error" message="无法确认操作结果，请取消并刷新详情后核对。" />}
    </Modal>
  </div>
}

function Summary({ data: u }: { data: Usage }) {
  const tokens = u.prompt_tokens + u.completion_tokens
  return <>
    <p className={s.note}>{u.from} 至 {u.to} · 统计截至 {time(u.as_of)}（北京时间）</p>
    <dl className={s.metrics}>
      <div><dt>已记录请求数</dt><dd>{u.requests}</dd><small>完成 {u.completed} 笔</small></div>
      <div><dt>完成率</dt><dd>{u.requests ? `${(100 * u.completed / u.requests).toFixed(2)}%` : '—'}</dd><small>完成数 / 已记录请求数</small></div>
      <div><dt>Token 用量</dt><dd>{u.missing && !tokens ? '—' : tokens}</dd><small>估算 {u.estimated} 笔 · 缺失 {u.missing} 笔</small></div>
      <div><dt>净消费（元）</dt><dd>{u.net}</dd><small>按入账日扣费减消费冲正</small></div>
    </dl>
    <p className={s.note}>输入 {u.prompt_tokens}（含缓存命中 {u.cached_tokens}） · 输出 {u.completion_tokens}（含思考 {u.reasoning_tokens}）。缺失用量不计入 Token 合计。</p>
    <p className={s.note}>请求按开始时间统计，不含记录前被拒的请求；净消费不含充值、人工调账或冻结。</p>
    {!u.requests && <p className={s.note}>所选区间暂无请求记录。</p>}
    <details className={s.trend}><summary>每日趋势</summary>
      <div className={layout.scroll} tabIndex={0}><table aria-label="每日趋势"><thead><tr><th>日期</th><th>已记录请求数</th><th>Token 用量</th></tr></thead>
        <tbody>{u.trend.map(day => <tr key={day.date}><td>{day.date}</td><td>{day.requests}</td><td>{day.tokens ?? '—'}</td></tr>)}</tbody>
      </table></div>
    </details>
  </>
}

function Detail({ user, id }: { user: User; id: string }) {
  const business = user.business_open === true && hasFunds(user)
  const { state } = useLocation()
  const [range, setRange] = useState('')
  const [invalid, setInvalid] = useState(false)
  const prefix = ['operations', user.id, 'customer', id]
  const detail = useQuery({ queryKey: prefix, queryFn: () => api<Customer>(`${base}/${id}`), retry: false })
  const usage = useQuery({ queryKey: [...prefix, 'usage', range], enabled: hasReports(user) && detail.isSuccess, retry: false,
    queryFn: () => api<Usage>(`${base}/${id}/usage${range}`) })
  const row = detail.data
  return <section className={layout.page}>
    <div className={layout.heading}>
      <Link to={path + (state?.back ?? '')}><ArrowLeftOutlined /> 返回客户列表</Link>
      <Button icon={<ReloadOutlined />} loading={detail.isFetching || usage.isFetching} onClick={() => {
        void detail.refetch()
        if (hasReports(user) && detail.isSuccess) void usage.refetch()
      }}>刷新</Button>
    </div>
    {detail.isError ? <Failure retry={() => void detail.refetch()} /> : !row ? <Spin /> : <>
      {state?.created && writable(user) && <Alert showIcon closable type="success" message="客户已创建。网页登录邀请和 API Key 需分别办理。" />}
      <section className={`${layout.panel} ${s.card}`}>
        <div className={layout.heading}>
          <div className={s.identity}><div className={s.title}><h1>{row.name}</h1><Status status={row.status} /></div>
            <Identifier id={row.id} /><p>创建于 {time(row.created_at)}（北京时间）</p></div>
          {hasFunds(user) && <Link to={`/admin/funds?customer_id=${row.id}`}>查看资金账户</Link>}
          {writable(user) && <Service key={row.status} customer={row} business={business || !!user.directory_open} />}
        </div>
        {business && <dl className={s.balances}>
          <div><dt>当前余额（元）</dt><dd>{row.balance ?? '未知'}</dd></div>
          <div><dt>冻结（元）</dt><dd>{row.reserved ?? '未知'}</dd></div>
          <div><dt>可用余额（元）</dt><dd>{row.available ?? '未知'}</dd></div>
        </dl>}
        {!hasFunds(user) && <p>{user.directory_open ? '仅限本机测试。正式经营资金、用量与订单未开放。' : '资金、用量与模型调用暂未开放。'}</p>}
      </section>
      {writable(user) && <AccessPolicy user={user} customer={row} />}
      {hasReports(user) && <section className={`${layout.panel} ${s.card}`}>
        <div className={layout.heading}><h2>用量与消费</h2>
          <form key={range || usage.data ? 'ready' : 'loading'} className={s.range} onSubmit={event => {
            event.preventDefault()
            const form = new FormData(event.currentTarget)
            const from = String(form.get('from')), to = String(form.get('to'))
            if (from > to || Date.parse(to) - Date.parse(from) >= 90 * 86400000) { setInvalid(true); return }
            setInvalid(false)
            const next = `?from=${from}&to=${to}`
            if (range === next) void usage.refetch()
            setRange(next)
          }}>
            <input aria-label="开始日期" type="date" name="from" required defaultValue={usage.data?.from} />至
            <input aria-label="结束日期" type="date" name="to" required defaultValue={usage.data?.to} />
            <Button htmlType="submit" loading={usage.isFetching}>查询</Button>
          </form>
        </div>
        {invalid && <Alert type="warning" message="结束日期不能早于开始日期，最多查询 90 天。" />}
        {usage.isError ? <Failure retry={() => void usage.refetch()} /> : usage.isPending ? <Spin /> : <Summary data={usage.data} />}
      </section>}
    </>}
  </section>
}

export default function Customers({ user, customerId }: Props) {
  if (!writable(user) && user.role !== 'finance') return <Result status="403" title="无权访问" />
  const key = `${user.id}:${user.role}`
  return customerId ? <Detail key={`${key}:${customerId}`} user={user} id={encodeURIComponent(customerId)} /> : <Directory key={key} user={user} />
}
