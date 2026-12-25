import { useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { CopyOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Empty, Form, Input, Modal, Pagination, Result, Select, Spin, Tag } from 'antd'
import { api, ApiError, type User } from './api'
import styles from './Management.module.css'

type Props = { user: User; view: 'users' | 'invitations' }
type Page<T> = { items: T[]; total: number }
type Customer = { id: string; name: string }
type Invitation = {
  id: string
  user_id: string
  username: string
  purpose: 'activate' | 'reset'
  status: 'pending' | 'used' | 'expired' | 'revoked'
  created_at: string
  expires_at: string
}
type NewAccount = Pick<User, 'username' | 'email' | 'display_name' | 'role' | 'customer_id'>
const roles = { customer: '客户', operator: '运营管理员', finance: '财务管理员', super_admin: '超级管理员' }
const accountStates = { active: '已启用', invited: '待激活', reset_required: '待重置', disabled: '已停用' }
const inviteStates = { pending: '待使用', used: '已使用', expired: '已过期', revoked: '已撤销' }
const states: Record<string, string> = { ...accountStates, ...inviteStates }
const colors: Record<string, string> = { active: 'success', invited: 'processing', disabled: 'error', pending: 'processing', used: 'success' }
const options = (labels: Record<string, string>) => Object.entries(labels).map(([value, label]) => ({ value, label }))
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
// SQLite serializes UTC timestamps without an offset.
const time = (iso: string) => clock.format(new Date(/(Z|[+-]\d\d:\d\d)$/.test(iso) ? iso : iso + 'Z'))
const pageSize = 20

function CustomerField({ userId }: { userId: string }) {
  const [search, setSearch] = useState('')
  const customers = useInfiniteQuery({
    queryKey: ['management', userId, 'customers', search],
    initialPageParam: 1,
    queryFn: ({ pageParam, signal }) => api<Page<Customer>>(`/api/admin/customer-options?${new URLSearchParams({
      q: search, page: String(pageParam), page_size: String(pageSize),
    })}`, undefined, {signal}),
    getNextPageParam: (last, pages) => pages.length * pageSize < last.total ? pages.length + 1 : undefined,
    retry: false,
  })
  const items = customers.data?.pages.flatMap(page => page.items) ?? []
  return <>
    <Form.Item label="所属客户" name="customer_id" rules={[{ required: true, message: '请选择已有客户' }]}>
      <Select showSearch filterOption={false} placeholder="按客户名称或 ID 搜索" onSearch={q => setSearch(q.trim())}
        onChange={() => setSearch('')} loading={customers.isFetching} virtual={false}
        notFoundContent={customers.isFetching ? '正在搜索…' : customers.isError ? '加载失败' : '未找到启用的客户'}
        options={items.map(({ id, name }) => ({ value: id, label: name }))}
        optionRender={({ label, value }) => <>{label}<small className={styles.detail}>{value}</small></>}
        onPopupScroll={({ currentTarget: list }) => {
          if (customers.hasNextPage && !customers.isFetching && list.scrollHeight - list.scrollTop - list.clientHeight < 48) {
            void customers.fetchNextPage()
          }
        }} />
    </Form.Item>
    {customers.isError && <Alert type="error" message="无法加载客户" action={<Button onClick={() => void customers.refetch()}>重试</Button>} />}
  </>
}

function InviteForm({ user, busy, submit, customer }: { user: User; busy: boolean; submit: (values: NewAccount) => void; customer?: Customer }) {
  const [form] = Form.useForm<NewAccount>()
  const initial = (user.enterprise_open || user.business_open) ? 'customer' : 'operator'
  const role = Form.useWatch('role', form) ?? initial
  const allowed = (user.enterprise_open || user.business_open) ? roles : { operator: roles.operator, finance: roles.finance, super_admin: roles.super_admin }
  return <Form form={form} id="invite-form" layout="vertical" disabled={busy} autoComplete="off"
    initialValues={{ role: initial }} onFinish={values => submit({
      ...values, username: values.username.trim(), email: values.email.trim(), display_name: values.display_name.trim(),
      customer_id: customer?.id ?? (values.role === 'customer' ? values.customer_id : null),
    })}>
    <Form.Item label="用户名" name="username" rules={[
      { required: true, whitespace: true, message: '请输入用户名' }, { pattern: /^[^@]+$/, message: '用户名不能含 @' },
    ]}><Input autoFocus placeholder="不含 @" /></Form.Item>
    <Form.Item label="邮箱" name="email" rules={[
      { required: true, message: '请输入邮箱' }, { type: 'email', message: '请输入有效邮箱' },
    ]}><Input inputMode="email" placeholder="用作登录账号，不会自动发信" /></Form.Item>
    <Form.Item label="显示名" name="display_name" rules={[{ required: true, whitespace: true, message: '请输入显示名' }]}>
      <Input placeholder="账号持有人的姓名或称呼" />
    </Form.Item>
    <Form.Item label="角色" name="role">
      <Select disabled={busy || !!customer || user.role !== 'super_admin'} options={options(user.role === 'super_admin' ? allowed : { customer: roles.customer })} />
    </Form.Item>
    {customer ? <Alert type="info" showIcon message="请确认网页登录账号的归属" description={<div className={styles.subject}>
      所属客户：<strong>{customer.name}</strong><small className={styles.detail}>{customer.id}</small>
    </div>} /> : role === 'customer' ? <CustomerField userId={user.id} /> : <Alert showIcon type="warning" message={`将授予${roles[role as keyof typeof roles]}权限，请核对身份。`} />}
  </Form>
}

const actions = {
  disable: ['停用', '所有会话和未使用链接将立即失效。不影响模型 Key、余额或其他账号。'],
  enable: ['启用', '启用后请重新邀请或签发重置链接，完成设置后才能登录。旧会话和链接不会恢复。'],
  revoke: ['撤销', '此链接将立即失效。撤销重置链接不会恢复旧密码，需重新签发。'],
  'reset-link': ['重置密码', '请先核实本人身份。签发后，现有会话和旧密码立即失效。即使链接过期或被撤销，也需完成重置才能登录。'],
  reissue: ['重新邀请', '旧激活链接将立即失效，请将新链接安全转交给本人。'],
}
type Action = { kind: keyof typeof actions; target: User | Invitation } | { kind: 'create'; customer?: Customer }

function LinkDialog({ link, close }: { link: string; close: () => void }) {
  const [feedback, setFeedback] = useState('')
  async function copy() {
    try {
      await navigator.clipboard.writeText(link)
      setFeedback('已复制，请通过安全渠道转交本人。')
    } catch {
      setFeedback('无法访问剪贴板，请选中链接手动复制。')
    }
  }
  return <Modal open title="一次性链接已生成" onCancel={close} maskClosable={false} footer={[
    <Button key="copy" icon={<CopyOutlined />} onClick={copy}>复制链接</Button>,
    <Button key="close" type="primary" onClick={close}>完成</Button>,
  ]}>
    <p>此链接仅显示一次，关闭后无法找回。请复制后通过安全渠道转交本人，不要截图或公开分享。</p>
    <Input.TextArea aria-label="一次性链接" autoComplete="off" readOnly rows={3} value={link} onFocus={event => event.target.select()} />
    <div className={styles.detail} role="status">{feedback}</div>
  </Modal>
}

function failure(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 403) return '无权操作或验证已失效，请刷新页面。'
    if (error.status === 404) return '记录不存在或不可访问，请刷新列表。'
    if (error.code === 'identity_unavailable') return '该账号组合不可用，请核对后重试。'
    if (error.status === 429) return '邀请过于频繁，请稍后重试。'
    if (error.status === 409) return '记录状态已变化，请刷新列表后重试。'
    if (error.status === 400 || error.status === 422) return '请核对账号信息及客户状态后重试。'
  }
  return '未能确认操作结果，请先刷新列表核对，再决定是否重试。'
}

function ActionDialog({ user, action, close }: { user: User; action: Action; close: (notice?: string) => void }) {
  const client = useQueryClient()
  const [link, setLink] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef(false)
  // Keep single-use links out of both Query and Mutation caches.
  async function submit(values?: NewAccount) {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      let path = '/api/admin/invitations'
      let body: unknown = values
      if (action.kind === 'reissue') body = { user_id: action.target.id }
      else if (action.kind !== 'create') {
        path = `/api/admin/${action.kind === 'revoke' ? 'invitations' : 'users'}/${action.target.id}/${action.kind}`
        body = {}
      }
      const result = await api<{ link: string } | undefined>(path, body)
      void client.invalidateQueries({ queryKey: ['management', user.id] })
      if (action.kind === 'create' || action.kind === 'reissue' || action.kind === 'reset-link') {
        if (!result?.link) throw new Error()
        setLink(result.link)
      } else close(`已${actions[action.kind][0]}${action.kind === 'revoke' ? '链接' : '账号'}`)
    } catch (cause) {
      setError(failure(cause))
      pending.current = false
      setBusy(false)
    }
  }
  if (link) return <LinkDialog link={link} close={() => close()} />
  const create = action.kind === 'create'
  const [label, description] = create ? ['新建邀请', ''] : actions[action.kind]
  return <Modal open title={label} maskClosable={false} keyboard={!busy} closable={!busy} onCancel={() => close()}
    footer={[
      <Button key="cancel" disabled={busy} onClick={() => close()}>取消</Button>,
      create ? <Button key="create" type="primary" loading={busy} htmlType="submit" form="invite-form">生成邀请链接</Button>
        : <Button key="confirm" type="primary" danger={action.kind !== 'enable' && action.kind !== 'reissue'} loading={busy}
            onClick={() => void submit()}>确认{label}</Button>,
    ]}>
    {create ? <InviteForm user={user} busy={busy} submit={submit} customer={action.customer} /> : <>
      <p className={styles.subject}>账号：<strong>{action.target.username}</strong>
        {'purpose' in action.target && (action.target.purpose === 'activate' ? ' · 激活链接' : ' · 重置链接')}</p>
      <p>{description}</p>
    </>}
    {error && <Alert showIcon type="error" message={error} />}
  </Modal>
}

function Directory({ user, view }: Props) {
  const users = view === 'users'
  const [paramsIn, setParams] = useSearchParams()
  const invite = users && (user.enterprise_open || user.business_open) ? paramsIn.get('invite') : null
  const target = useQuery({
    queryKey: ['operations', user.id, 'invite', invite],
    enabled: invite !== null,
    queryFn: async ({signal}) => {
      const query = new URLSearchParams({ q: invite ?? '', page: '1', page_size: String(pageSize) })
      const matches = await api<Page<Customer>>(`/api/admin/customer-options?${query}`, undefined, {signal})
      const customer = matches.items.find(item => item.id === invite)
      if (!customer) throw new Error()
      return customer
    },
    retry: false,
    refetchOnWindowFocus: false,
  })
  const [page, setPage] = useState(1)
  const [filters, setFilters] = useState<Record<string, string>>({})
  const [action, setAction] = useState<Action>()
  const [notice, setNotice] = useState('')
  function filter(key: string, value?: string) {
    const next = { ...filters }
    if (value) next[key] = value
    else delete next[key]
    setFilters(next)
    setPage(1)
  }
  const params = new URLSearchParams({ ...filters, page: String(page), page_size: String(pageSize) })
  const list = useQuery({
    queryKey: ['management', user.id, view, page, filters],
    queryFn: ({signal}) => api<Page<User | Invitation>>(`/api/admin/${view}?${params}`, undefined, {signal}),
    retry: false,
  })
  function controls(row: User | Invitation) {
    function button(kind: keyof typeof actions) {
      return <Button type="link" size="small" danger={kind === 'disable' || kind === 'revoke'}
        onClick={() => setAction({ kind, target: row })}>{actions[kind][0]}</Button>
    }
    if ('purpose' in row) return row.status === 'pending' && user.id !== row.user_id ? button('revoke') : '—'
    if (row.id === user.id) return <span className={styles.detail}>当前账号</span>
    if (user.role !== 'super_admin' && row.role !== 'customer') return '—'
    if (row.status === 'disabled') return button('enable')
    return <>{button(row.status === 'invited' ? 'reissue' : 'reset-link')}{button('disable')}</>
  }
  return <section className={styles.page}>
    <div className={styles.heading}>
      <div><h1>{users ? '账号管理' : '邀请管理'}</h1>
        <p>{users ? '管理网页登录权限。停用账号不会影响模型 Key。' : '查看激活与密码重置记录。完整链接仅在签发时显示。'}</p>
      </div>
      <Button type="primary" disabled={invite !== null} icon={<PlusOutlined />} onClick={() => setAction({ kind: 'create' })}>新建邀请</Button>
    </div>
    {notice && <Alert type="success" message={notice} showIcon closable onClose={() => setNotice('')} />}
    <div className={styles.panel}>
      <div className={styles.toolbar}>
        <Input.Search className={styles.search} aria-label="搜索账号" placeholder={users ? '搜索用户名或邮箱' : '搜索用户名'}
          allowClear onSearch={value => filter('q', value.trim())} />
        {user.role === 'super_admin' && <Select className={styles.filter} aria-label="筛选角色" placeholder="全部角色" allowClear
          options={options(roles)} onChange={value => filter('role', value)} />}
        <Select className={styles.filter} aria-label="筛选状态" placeholder="全部状态" allowClear
          options={options(users ? accountStates : inviteStates)} onChange={value => filter('status', value)} />
        <Button aria-label="刷新列表" title="刷新列表" icon={<ReloadOutlined />} loading={list.isFetching} onClick={() => void list.refetch()} />
      </div>
      {list.isError ? <Result status="error" title="列表加载失败" subTitle="请检查网络或访问权限后重试。"
        extra={<Button onClick={() => void list.refetch()}>重试</Button>} /> : list.isPending ? <div className={styles.placeholder}><Spin /></div> : <>
        {!list.data.items.length ? <Empty className={styles.placeholder} image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={Object.keys(filters).length ? '没有符合条件的记录' : users ? '暂无账号' : '暂无邀请记录'} /> :
          <div className={styles.scroll} tabIndex={0}>
            <table aria-label={users ? '账号列表' : '邀请列表'}>
              <thead><tr>{(users ? ['账号', '角色', '所属客户', '状态', '最近登录', '操作']
                : ['账号', '用途', '状态', '签发时间', '到期时间', '操作']).map(title => <th key={title}>{title}</th>)}</tr></thead>
              <tbody>{list.data.items.map(row => {
                const state = <Tag bordered={false} color={colors[row.status]}>{states[row.status]}</Tag>
                return <tr key={row.id}>
                  {'purpose' in row ? <>
                    <td><strong>{row.username}</strong></td><td>{row.purpose === 'activate' ? '账号激活' : '密码重置'}</td>
                    <td>{state}</td><td>{time(row.created_at)}</td><td>{time(row.expires_at)}</td>
                  </> : <>
                    <td><strong>{row.display_name}</strong><small className={styles.detail}>{row.username} · {row.email}</small></td>
                    <td>{roles[row.role as keyof typeof roles]}</td><td>{row.customer_name || '—'}</td><td>{state}</td>
                    <td>{row.last_login_at ? time(row.last_login_at) : '从未登录'}</td>
                  </>}
                  <td>{controls(row)}</td>
                </tr>
              })}</tbody>
            </table>
          </div>}
        <div className={styles.footer}><span>共 {list.data.total} 条 · 北京时间</span>
          <Pagination current={page} total={list.data.total} pageSize={pageSize} onChange={setPage} showSizeChanger={false} size="small" showLessItems />
        </div>
      </>}
    </div>
    {invite !== null ? target.isPending ? <Modal open footer={null} onCancel={() => setParams({}, { replace: true })}><Spin /> 正在核对所属客户…</Modal>
      : target.isError ? <Modal open title="无法确认所属客户" okText="重试" cancelText="取消"
        onCancel={() => setParams({}, { replace: true })} onOk={() => void target.refetch()}>
        请检查网络，并确认客户存在且已启用。
      </Modal> : <ActionDialog key={invite} user={user} action={{ kind: 'create', customer: target.data }} close={() => setParams({}, { replace: true })} />
      : action && <ActionDialog user={user} action={action} close={message => { setAction(undefined); setNotice(message ?? '') }} />}
  </section>
}

export default function Management(props: Props) {
  if (!props.user.permissions.includes('manage_users') || !['super_admin', 'operator'].includes(props.user.role)) {
    return <Result status="403" title="无权访问" />
  }
  return <Directory key={`${props.user.id}:${props.user.role}:${props.view}`} {...props} />
}
