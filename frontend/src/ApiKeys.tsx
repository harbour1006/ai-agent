import Secret from './Secret'
import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Checkbox, Empty, Form, Input, InputNumber, Modal, Pagination, Select, Spin, Tag } from 'antd'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { api, ApiError, expiredEvent, hasReports, type User } from './api'
import s from './ApiKeys.module.css'

type Customer = { id: string; name: string; status?: string }
type KeyRow = {
  ef_callable?: boolean
  exercise_callable?: boolean
  id: string; name: string; customer_id: string; customer_name: string; customer_status: string
  masked_key: string; status: 'active' | 'revoked'; allowed_models: string[]; version: string
  rpm_limit: number; concurrency_limit: number; created_at: string; last_used_at: string | null; revoked_at: string | null
}
type Page<T> = { items: T[]; total: number; page: number; page_size: number }
type Draft = Pick<KeyRow, 'customer_id' | 'name' | 'rpm_limit' | 'concurrency_limit' | 'allowed_models'>
type Issued = { id: string; plaintext?: string | null; replayed: boolean }
type Usage = {
  from: string; to: string; as_of: string; timezone: string; requests: number; completed: number
  prompt_tokens: number; completion_tokens: number; cached_tokens: number; reasoning_tokens: number
  estimated: number; missing: number; trend: { date: string; requests: number; tokens: number | null }[]
}
type Action = { kind: 'issue' } | { kind: 'edit' | 'revoke' | 'usage'; row: KeyRow }
const base = '/api/admin/api-keys'
const uncertain = '请先核对列表。明文无法找回，如已签发但未保存，请吊销后重新签发。'
const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'medium', hour12: false })
const time = (v: string | null) => v ? clock.format(new Date(/(Z|[+-]\d\d:\d\d)$/.test(v) ? v : v + 'Z')) : '—'
const sensitive = (v: string) => /gw-[\w-]{32}|sk-[\w-]{16,}|<API_KEY>/i.test(v)
const uuid = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i
const unique = (models: string[]) => [...new Map(models.map(m => [m.toLowerCase(), m])).values()]

function Retry({ retry }: { retry: () => void }) {
  return <Alert type="error" message="加载失败" action={<Button onClick={retry}>重试</Button>} />
}

function CustomerSelect({ userId, issue, selected, value, onChange, id, disabled }: {
  userId: string; issue?: boolean; selected?: Customer; value?: string; onChange?: (id?: string) => void; id?: string; disabled?: boolean
}) {
  const [search, setSearch] = useState('')
  const source = issue ? 'customer-options' : 'customers'
  const list = useInfiniteQuery({
    queryKey: ['operations', userId, 'key-selector', source, search], initialPageParam: 1,
    queryFn: ({ pageParam }) => api<Page<Customer>>(`/api/admin/${source}?${new URLSearchParams({ q: search, page: String(pageParam), page_size: '20' })}`),
    getNextPageParam: (last, pages) => pages.length * 20 < last.total ? pages.length + 1 : undefined,
  })
  const items = list.data?.pages.flatMap(p => p.items) ?? []
  if (selected && !items.some(c => c.id === selected.id)) items.unshift(selected)
  const customer = items.find(c => c.id === value)
  return <div>
    <Select id={id} aria-label={issue ? '所属客户' : '筛选客户'} style={{ width: '100%' }} placeholder="全部客户"
      allowClear showSearch virtual={false} filterOption={false} disabled={disabled} value={value} loading={list.isFetching}
      onSearch={v => setSearch(sensitive(v) ? '' : v.trim())} onChange={v => { onChange?.(v); setSearch('') }}
      onPopupScroll={e => {
        const el = e.currentTarget
        if (list.hasNextPage && !list.isFetching && el.scrollHeight - el.scrollTop - el.clientHeight < 48) void list.fetchNextPage()
      }} notFoundContent={list.isFetching ? '加载中…' : '未找到客户'}
      options={items.map(c => ({ value: c.id, label: `${c.name}${c.status === 'disabled' ? '（已停用）' : ''} · ${c.id}` }))} />
    {issue && customer && <div className={s.note}>{customer.name} · {customer.id}</div>}
    {list.isError && <Retry retry={list.refetch} />}
  </div>
}

function Subject({ row }: { row: KeyRow }) {
  return <p className={s.subject}><strong>{row.name}</strong> · {row.masked_key}<br />所属客户：{row.customer_name}<br /><small>{row.customer_id}</small></p>
}

function Editor({ user, row, customer, models, busy, save }: {
  user: User; row?: KeyRow; customer?: Customer; models: string[]; busy: boolean; save: (body: object) => void
}) {
  const [form] = Form.useForm<Draft>()
  const exercise = user.enterprise_open && !user.business_open
  const previous = row?.allowed_models ?? []
  const existingAll = previous.includes('*')
  const [all, setAll] = useState(existingAll)
  const [confirmAll, setConfirmAll] = useState(false)
  const selected = Form.useWatch('allowed_models', form) ?? []
  const canonical = new Map(models.map(m => [m.toLowerCase(), m]))
  const initial = unique(previous.filter(m => m !== '*').map(m => canonical.get(m.toLowerCase()) ?? m))
  const unavailable = initial.filter(m => !canonical.has(m.toLowerCase()))
  const submit = (draft: Draft) => {
    if (all && exercise) return
    if (all && !existingAll && (user.role !== 'super_admin' || !confirmAll)) return
    const allowed_models = all ? ['*'] : unique(draft.allowed_models ?? [])
    const { rpm_limit, concurrency_limit } = draft
    if (!row) return save({ customer_id: draft.customer_id, name: draft.name.trim(), allowed_models, rpm_limit, concurrency_limit })
    const changed = existingAll !== all || (!all && (initial.length !== allowed_models.length || initial.some(m => !allowed_models.includes(m))))
    save({ version: row.version, ...(changed && { allowed_models }), ...(rpm_limit !== row.rpm_limit && { rpm_limit }),
      ...(concurrency_limit !== row.concurrency_limit && { concurrency_limit }) })
  }
  return <Form form={form} layout="vertical" disabled={busy} onFinish={submit} initialValues={{
    customer_id: customer?.id, allowed_models: initial, rpm_limit: row?.rpm_limit ?? 60, concurrency_limit: row?.concurrency_limit ?? 5,
  }}>
    {row ? <Subject row={row} /> : <>
      <Form.Item label="所属客户" name="customer_id" rules={[{ required: true, message: '请选择启用中的客户' }]}>
        <CustomerSelect issue selected={customer} userId={user.id} />
      </Form.Item>
      <Form.Item label="Key 名称" name="name" rules={[{ required: true, whitespace: true, message: '请输入 Key 名称' },
        { validator: (_, v) => sensitive(v) ? Promise.reject(new Error('请勿输入凭据')) : Promise.resolve() }]}>
        <Input autoComplete="off" maxLength={200} placeholder="例如：生产环境" />
      </Form.Item>
    </>}
    {!exercise && (user.role === 'super_admin' || existingAll) && <Checkbox checked={all} onChange={e => { setAll(e.target.checked); setConfirmAll(false) }}>
      {existingAll ? '保留' : '授予'}全部当前及未来模型（*）
    </Checkbox>}
    {all && !existingAll && <Alert type="warning" message="未来新增模型也将自动授权" description={
      <Checkbox checked={confirmAll} onChange={e => setConfirmAll(e.target.checked)}>确认授予全部模型权限</Checkbox>} />}
    <Form.Item label="允许模型" name="allowed_models" hidden={all} rules={!row && !all ? [{ type: 'array', required: true, min: 1, message: '请至少选择一个模型' }] : []}
      extra={!all && row && !selected.length ? '空白名单将禁用全部模型。' : undefined}>
      <Select mode="multiple" virtual={false} allowClear placeholder="请选择对外模型" options={[
        ...models.map(value => ({ value, label: value })), ...unavailable.filter(value => selected.includes(value)).map(value => ({ value, label: `${value}（不可用）` })),
      ]} />
    </Form.Item>
    {!models.length && <Alert type="warning" message="暂无已配置的对外模型" />}
    <div className={s.pair}>{(['rpm_limit', 'concurrency_limit'] as const).map(name =>
      <Form.Item key={name} name={name} label={name === 'rpm_limit' ? 'RPM' : '并发上限'} rules={[{ required: true, type: 'integer', min: 1, max: 2147483647, message: '请输入有效正整数' }]}>
        <InputNumber style={{ width: '100%' }} />
      </Form.Item>)}</div>
    <p className={s.note}>限制仅适用于此 Key，不改变共享上游闸门。修改对后续请求生效，不重置 RPM 窗口或在途计数。</p>
    <div className={s.end}><Button type="primary" htmlType="submit" loading={busy} disabled={(!row && !models.length) || (all && !existingAll && !confirmAll)}>
      {row ? '保存修改' : '确认签发'}
    </Button></div>
  </Form>
}

function KeyUsage({ userId, row }: { userId: string; row: KeyRow }) {
  const [range, setRange] = useState('')
  const [dates, setDates] = useState<{ from: string; to: string }>()
  const [invalid, setInvalid] = useState(false)
  const query = useQuery({ queryKey: ['operations', userId, 'key-usage', row.id, range], queryFn: () => api<Usage>(`${base}/${row.id}/usage${range}`) })
  const u = query.data
  const from = dates?.from ?? u?.from ?? ''
  const to = dates?.to ?? u?.to ?? ''
  return <>
    <Subject row={row} />
    <form className={s.range} onSubmit={e => {
      e.preventDefault()
      const days = (Date.parse(to) - Date.parse(from)) / 86400000
      setInvalid(days < 0 || days >= 90)
      if (days < 0 || days >= 90) return
      const next = `?from=${from}&to=${to}`
      if (next === range) void query.refetch()
      else setRange(next)
    }}>
      <Input type="date" aria-label="开始日期" required value={from} onChange={e => setDates({ from: e.target.value, to })} />
      <Input type="date" aria-label="结束日期" required value={to} onChange={e => setDates({ from, to: e.target.value })} />
      <Button htmlType="submit">查询</Button><Button onClick={() => void query.refetch()}>刷新</Button>
    </form>
    {invalid && <Alert type="warning" message="请选择有效日期范围，最长 90 天。" />}
    {query.isError ? <Retry retry={query.refetch} /> : !u ? <Spin /> : <>
      <p className={s.note}>{u.from} 至 {u.to} · {u.timezone} · 截至 {time(u.as_of)}</p>
      <p>已记录请求 {u.requests} 次 · 完成 {u.completed} 次 · 完成率（按已记录请求）{u.requests ? `${(100 * u.completed / u.requests).toFixed(2)}%` : '—'}</p>
      <p>输入 {u.prompt_tokens} Token（含缓存 {u.cached_tokens}）<br />输出 {u.completion_tokens} Token（含思考 {u.reasoning_tokens}）</p>
      <p>估算 {u.estimated} 笔 · 缺失用量 {u.missing} 笔</p>
      <table className={s.trend}><thead><tr><th>日期</th><th>已记录请求（次）</th><th>Token</th></tr></thead>
        <tbody>{u.trend.map(day => <tr key={day.date}><td>{day.date}</td><td>{day.requests}</td><td>{day.tokens ?? '—'}</td></tr>)}</tbody></table>
    </>}
  </>
}

function Keys({ user }: { user: User }) {
  const exercise = user.enterprise_open && !user.business_open
  const financial = exercise && user.directory_open && user.funds_open
  const [params, setParams] = useSearchParams()
  const raw = params.get('customer_id') ?? ''
  const customerId = uuid.test(raw) ? raw : undefined
  const [action, setAction] = useState<Action | null>(params.get('issue') === '1' ? { kind: 'issue' } : null)
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [status, setStatus] = useState<string>()
  const [page, setPage] = useState(1)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [secret, setSecret] = useState('')
  const [notice, setNotice] = useState('')
  const requestId = useRef('')
  const client = useQueryClient()
  const prefix = ['operations', user.id, 'keys']
  const filters = new URLSearchParams({ page: String(page), page_size: '20' })
  if (customerId) filters.set('customer_id', customerId)
  if (q) filters.set('q', q)
  if (status) filters.set('status', status)
  const list = useQuery({ queryKey: [...prefix, filters.toString()], queryFn: () => api<Page<KeyRow>>(`${base}?${filters}`) })
  const customer = useQuery({ queryKey: [...prefix, 'customer', customerId], enabled: !!customerId,
    queryFn: () => api<Customer>(`/api/admin/customers/${customerId}`) })
  const options = useQuery({ queryKey: [...prefix, 'models'], queryFn: () => api<{ models: string[] }>('/api/admin/model-options') })
  const models = unique(options.data?.models.filter(m => m !== '*') ?? [])
  const disabled = !!customerId && customer.data?.status !== 'active'
  useEffect(() => {
    const clear = () => { requestId.current = ''; setSecret(''); setAction(null) }
    window.addEventListener('pagehide', clear)
    window.addEventListener(expiredEvent, clear)
    return () => {
      requestId.current = ''
      window.removeEventListener('pagehide', clear)
      window.removeEventListener(expiredEvent, clear)
    }
  }, [])
  function close() {
    setAction(null); setError(''); setSecret('')
    if (params.has('issue')) { params.delete('issue'); setParams(params, { replace: true }) }
  }
  function refresh() { void client.invalidateQueries({ queryKey: ['operations'] }) }
  async function save(body: object) {
    if (!action || requestId.current) return
    const id = crypto.randomUUID()
    requestId.current = id
    setBusy(true); setError(''); setNotice('')
    try {
      if (action.kind === 'issue') {
        // Never pass the one-time response through the query or mutation cache.
        const result = await api<Issued>(base, body, { idempotencyKey: id })
        if (requestId.current !== id) return
        close()
        if (result.replayed || !result.plaintext) setNotice(uncertain)
        else setSecret(result.plaintext)
      } else {
        if (action.kind === 'edit') {
          if (Object.keys(body).length === 1) { setError('尚未修改任何设置'); return }
          await api(`${base}/${action.row.id}`, body, { method: 'PATCH' })
        } else if (action.kind === 'revoke') await api(`${base}/${action.row.id}/revoke`, {})
        close()
      }
      refresh()
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.code === 'customer_policy_conflict') {
        setError(user.directory_open
          ? '操作被拒绝。请先在「客户管理 → 企业详情 → 编辑授权策略」确认保存策略，再核对授权模型、有效 Key 名额及 RPM、并发上限。'
          : '操作被拒绝，请核对企业授权模型、有效 Key 名额及 RPM、并发上限。')
        refresh()
      } else if (action.kind === 'issue' && (!(err instanceof ApiError) || err.status >= 500 || err.status === 409)) {
        close(); setNotice(uncertain); refresh()
      } else if (err instanceof ApiError && err.status === 409) {
        setError('状态已变化，请关闭并刷新列表后重新操作。'); refresh()
      } else setError('操作失败，请检查权限、客户状态及输入后重试。')
    } finally { requestId.current = ''; setBusy(false) }
  }
  return <section className={s.page}>
    <div className={s.heading}><div><h1>API Key 管理</h1><p>{financial ? '新签企业 Key 可按复核策略消费。余额查询和模拟充值订单须单独授权，旧演练 Key 不可用。' : user.directory_open ? '新签测试 Key 仅供本机假上游核价。旧演练 Key 仍占名额，但不能调用。' : exercise ? '演练 Key 仅验证授权，暂不可调用。' : '管理客户的模型调用凭据。未吊销不代表可调用，还需核对客户状态、模型权限和余额。'}</p></div>
      <Button type="primary" icon={<PlusOutlined />} disabled={disabled} onClick={() => setAction({ kind: 'issue' })}>签发 Key</Button></div>
    {notice && <Alert type="warning" showIcon message={notice} closable onClose={() => setNotice('')} />}
    <div className={s.panel}>
      <div className={s.toolbar}>
        <Input.Search value={search} allowClear autoComplete="off" placeholder="Key 名称或内部 ID" onChange={e => setSearch(e.target.value)}
          onSearch={v => { if (!sensitive(v)) { setQ(v.trim()); setPage(1) } }} />
        <CustomerSelect userId={user.id} value={customerId} selected={customer.data} onChange={id => { setParams(id ? { customer_id: id } : {}); setPage(1) }} />
        <Select aria-label="Key 状态" placeholder="全部状态" allowClear value={status} onChange={v => { setStatus(v); setPage(1) }}
          options={[{ value: 'active', label: '未吊销' }, { value: 'revoked', label: '已吊销' }]} />
        <Button icon={<ReloadOutlined />} loading={list.isFetching} onClick={refresh}>刷新</Button>
      </div>
      {sensitive(search) && <Alert type="warning" message="请勿使用完整 Key 搜索" />}
      {customer.isError && <Retry retry={customer.refetch} />}
      {options.isError && <Retry retry={options.refetch} />}
      {list.isError ? <Retry retry={list.refetch} /> : !list.data ? <div className={s.empty}><Spin /></div> : <>
        {!list.data.items.length ? <Empty className={s.empty} description="暂无匹配的 Key" /> :
          <table className={s.list}><thead><tr><th>Key / 所属客户</th><th>状态 / 允许模型</th><th>单 Key 限额</th><th>时间（北京）</th><th>操作</th></tr></thead>
            <tbody>{list.data.items.map(row => <tr key={row.id}>
              <td><strong>{row.name}</strong> <code>{row.masked_key}</code><div>{row.customer_name} {row.customer_status !== 'active' && <Tag>客户已停用</Tag>}</div><small>{row.id}</small></td>
              <td><Tag color={row.status === 'active' ? 'blue' : 'default'}>{row.status === 'active' ? '未吊销' : '已吊销'}</Tag>
                {financial && <Tag>{row.ef_callable ? '企业消费用途' : '旧演练用途 · 不可调用'}</Tag>}
                {!financial && user.directory_open && <Tag>{row.exercise_callable ? '本机测试用途' : '旧演练用途 · 不可调用'}</Tag>}
                <div>{row.allowed_models.includes('*') ? '全部当前及未来模型' : !row.allowed_models.length ? '禁用全部模型' : unique(row.allowed_models).map(m =>
                  <span key={m} className={s.model}>{m}{options.data && !options.isError && !models.some(v => v.toLowerCase() === m.toLowerCase()) && '（不可用）'}</span>)}</div></td>
              <td>RPM {row.rpm_limit}<br />并发 {row.concurrency_limit}</td>
              <td className={s.times}>创建 {time(row.created_at)}<br />最近使用 {time(row.last_used_at)}<br />吊销 {time(row.revoked_at)}</td>
              <td>{(hasReports(user) || (!exercise && user.reports_open === undefined)) && <Button type="link" onClick={() => setAction({ kind: 'usage', row })}>用量</Button>}
                {row.status === 'active' && <><Button type="link" disabled={row.customer_status !== 'active'} onClick={() => setAction({ kind: 'edit', row })}>编辑</Button>
                  <Button type="link" danger onClick={() => setAction({ kind: 'revoke', row })}>吊销</Button></>}</td>
            </tr>)}</tbody></table>}
        <div className={s.footer}><span>共 {list.data.total} 把 · 最近使用时间每分钟最多更新一次</span>
          <Pagination current={page} total={list.data.total} pageSize={20} showSizeChanger={false} onChange={setPage} size="small" showLessItems /></div>
      </>}
    </div>
    {action && <Modal open title={{ issue: '签发 Key', edit: '编辑 Key', revoke: '吊销 Key', usage: 'Key 用量' }[action.kind]}
      onCancel={close} closable={!busy} keyboard={!busy} maskClosable={false} footer={null}>
      {exercise && <Alert type="info" message={financial ? '请先复核企业策略。新签企业 Key 的资金权限由租户管理员单独授权。' : user.directory_open ? '请先保存企业策略完成复核。仅获准企业可使用测试 Key，编辑旧 Key 不会更改用途。' : '仅验证授权，暂不可调用。'} />}
      {error && <Alert type="error" message={error} />}
      {action.kind === 'usage' ? <KeyUsage userId={user.id} row={action.row} /> : action.kind === 'revoke' ? <>
        <Subject row={action.row} /><Alert type="warning" showIcon message="吊销后立即拒绝新请求，且不可恢复。" />
        <div className={s.end}><Button danger type="primary" loading={busy} onClick={() => void save({})}>确认吊销</Button></div>
      </> : options.isError ? <Retry retry={options.refetch} /> : action.kind === 'issue' && customer.isError ? <Retry retry={customer.refetch} /> :
        !options.data || (action.kind === 'issue' && customerId && !customer.data) ? <Spin /> :
        action.kind === 'issue' && disabled ? <Alert type="warning" message="客户已停用，无法签发" /> :
        <Editor user={user} row={action.kind === 'edit' ? action.row : undefined} customer={customer.data} models={models} busy={busy} save={save} />}
    </Modal>}
    {secret && <Secret financial={financial} directory={user.directory_open} exercise={exercise} value={secret} close={close} />}
  </section>
}

export default function ApiKeys({ user }: { user: User }) {
  if (!['operator', 'super_admin'].includes(user.role)) return <Alert type="error" message="无权访问" />
  return <Keys key={`${user.id}:${user.role}`} user={user} />
}
