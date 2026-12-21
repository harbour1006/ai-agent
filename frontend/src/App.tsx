import { lazy, Suspense, useEffect, useState } from 'react'
import { Link, Navigate, NavLink, useLocation, useNavigate } from 'react-router-dom'
import { WalletOutlined, FileTextOutlined, ApiOutlined, ClusterOutlined, DollarOutlined, AppstoreOutlined, BankOutlined, KeyOutlined, LogoutOutlined, MailOutlined, MenuOutlined, SafetyOutlined, TeamOutlined } from '@ant-design/icons'
import { Alert, Avatar, Button, Drawer, Result, Spin } from 'antd'
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, expiredEvent, type User } from './api'
import { Auth } from './Auth'
import { Brand, Core } from './Brand'

import styles from './App.module.css'

const Management = lazy(() => import('./Management'))
const Overview = lazy(() => import('./Overview'))
const Customers = lazy(() => import('./Customers'))
const ApiKeys = lazy(() => import('./ApiKeys'))
const Funds = lazy(() => import('./Funds'))
const funds = '/admin/funds'
const orders = '/admin/orders'
const Catalog = lazy(() => import('./Catalog'))
const catalogPages = [
  { view: 'models', label: '模型管理', icon: <ClusterOutlined /> },
  { view: 'prices', label: '价格管理', icon: <DollarOutlined /> },
  { view: 'channels', label: '渠道管理', icon: <ApiOutlined /> },
] as const
const customers = '/admin/customers'
const keys = '/admin/api-keys'
const customerPath = /^\/admin\/customers\/([a-f0-9-]{36})$/i
const roles = { super_admin: '超级管理员', operator: '运营管理员', finance: '财务管理员', customer: '客户' }
const security = '/account/security'
const management = ['/admin/users', '/admin/invitations']
const home = (user: User) => user.role === 'customer' ? '/console' : '/admin'
const canManage = (user: User) => ['super_admin', 'operator'].includes(user.role) && user.permissions.includes('manage_users')
const display = (user: User) => user.display_name || user.username
const title = (user: User) => user.role === 'customer' ? '客户工作区' : '运营首页'

export function takeToken() {
  if (!['/activate', '/reset-password'].includes(location.pathname)) return
  const token = new URLSearchParams(location.hash.slice(1)).get('token')
  history.replaceState(null, '', location.pathname)
  return token || undefined
}

function Failure({ forbidden = false }: { forbidden?: boolean }) {
  return <Result status={forbidden ? '403' : '404'} title={<h1>{forbidden ? '无访问权限' : '页面不存在'}</h1>}
    subTitle={forbidden ? '403 · 当前账号无权访问此页面' : '404 · 请检查访问地址'} extra={<Link to="/">返回首页</Link>} />
}

function Loading() {
  return <div className={styles.center} role="status"><Spin /> 正在加载…</div>
}

function Retry({ retry }: { retry: () => void }) {
  return <Result status="warning" title="暂时无法连接服务" extra={<Button onClick={retry}>重试</Button>} />
}

function Workspace({ user }: { user: User }) {
  const workspace = useQuery({
    queryKey: ['workspace', user.id],
    queryFn: () => api<User>(`/api${home(user)}/workspace`),
  })
  if (workspace.isPending) return <Loading />
  if (workspace.error instanceof ApiError && workspace.error.status === 403) return <Failure forbidden />
  const me = workspace.data
  if (workspace.isError || me?.id !== user.id) return <Retry retry={workspace.refetch} />
  return <>
    <section className={styles.welcome}>
      <div><div className={styles.kicker}>{roles[me.role]}</div><h1>{title(me)}</h1><p>你好，{display(me)}</p></div>
      <Core />
    </section>
    <section className={styles.panel}>
      <h2>当前账号</h2>
      <dl>
        {me.role === 'customer' && <div><dt>所属客户</dt><dd>{me.customer_name || me.customer_id}</dd></div>}
        <div><dt>用户名</dt><dd>{me.username}</dd></div>
        <div><dt>邮箱</dt><dd>{me.email}</dd></div>
        <div><dt>最近登录（北京时间）</dt><dd>{me.last_login_at ? new Date(me.last_login_at).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai'}) : '暂无记录'}</dd></div>
      </dl>
    </section>
  </>
}

function Shell({ user, leave }: { user: User; leave: (notice?: string) => void }) {
  const { pathname } = useLocation()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  async function logout() {
    setBusy(true)
    try {
      await api('/api/auth/logout', {})
      leave()
    } catch {
      setBusy(false)
      setFailed(true)
    }
  }
  const pages = catalogPages.filter(({ view }) => user.role !== 'customer' && (view !== 'channels' || user.role !== 'finance'))
  const catalog = pages.find(({ view }) => pathname === `/admin/${view}`)
  const nav = <nav className={styles.nav}>
    <Brand />
    <NavLink end onClick={() => setOpen(false)} to={home(user)}><AppstoreOutlined />{title(user)}</NavLink>
    {user.role !== 'customer' && <NavLink onClick={() => setOpen(false)} to={customers}><BankOutlined />客户管理</NavLink>}
    {user.role !== 'customer' && <>
      <NavLink onClick={() => setOpen(false)} to={funds}><WalletOutlined />资金管理</NavLink>
      <NavLink onClick={() => setOpen(false)} to={orders}><FileTextOutlined />模拟订单</NavLink>
    </>}
    {canManage(user) && <>
      <NavLink onClick={() => setOpen(false)} to={keys}><KeyOutlined />API Key 管理</NavLink>
      <NavLink onClick={() => setOpen(false)} to="/admin/users"><TeamOutlined />账号管理</NavLink>
      <NavLink onClick={() => setOpen(false)} to="/admin/invitations"><MailOutlined />邀请管理</NavLink>
    </>}
    {pages.map(({ view, label, icon }) => <NavLink key={view} onClick={() => setOpen(false)} to={`/admin/${view}`}>{icon}{label}</NavLink>)}
    <NavLink onClick={() => setOpen(false)} to={security}><SafetyOutlined />账号安全</NavLink>
  </nav>
  let content
  const customerId = customerPath.exec(pathname)?.[1]
  if (pathname === home(user)) content = user.role === 'customer' ? <Workspace user={user} /> : <Overview user={user} />
  else if ((pathname === customers || customerId) && user.role !== 'customer') content = <Customers key={pathname} user={user} customerId={customerId} />
  else if ((pathname === funds || pathname === orders) && user.role !== 'customer') content = <Funds key={pathname} user={user} orders={pathname === orders} />
  else if (catalog) content = <Catalog key={pathname} user={user} {...catalog} />
  else if (pathname === keys && canManage(user)) content = <ApiKeys user={user} />
  else if (pathname === security) content = <Auth action="change-password" onDone={(_, notice) => leave(notice)} />
  else if (management.includes(pathname) && canManage(user)) {
    content = <Management key={pathname} user={user} view={pathname === management[0] ? 'users' : 'invitations'} />
  } else content = <Failure forbidden />
  return <div className={styles.layout}>
    <aside>{nav}</aside>
    <Drawer placement="left" width={264} open={open} closeIcon={false} onClose={() => setOpen(false)} styles={{body:{padding:0}}} destroyOnHidden>{nav}</Drawer>
    <div className={styles.body}>
      <header>
        <Button className={styles.toggle} aria-label="打开导航" type="text" onClick={() => setOpen(true)} icon={<MenuOutlined />} />
        <Brand />
        <div className={styles.person}><Avatar>{Array.from(display(user))[0]}</Avatar><span>{display(user)}</span></div>
        <Button type="text" aria-label="退出登录" icon={<LogoutOutlined />} loading={busy} onClick={logout}>退出登录</Button>
      </header>
      <main>{failed && <Alert type="error" message="退出失败，请重试。" showIcon />}<Suspense fallback={<Loading />}>{content}</Suspense></main>
    </div>
  </div>
}

// Private data is scoped to one authenticated identity, including on focus revalidation.
function Private({ user, leave }: { user: User; leave: (notice?: string) => void }) {
  const [client] = useState(() => new QueryClient({ defaultOptions: {queries: {retry: false}} }))
  useEffect(() => () => client.clear(), [client])
  return <QueryClientProvider client={client}><Shell user={user} leave={leave} /></QueryClientProvider>
}

function Protected() {
  const client = useQueryClient()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const me = useQuery({ queryKey: ['me'], queryFn: () => api<User>('/api/auth/me'), retry: false, gcTime: 0 })
  useEffect(() => {
    function expire() {
      client.clear()
      navigate('/login', {replace:true})
    }
    window.addEventListener(expiredEvent, expire)
    return () => window.removeEventListener(expiredEvent, expire)
  }, [client, navigate])
  if (me.isPending) return <Loading />
  if (me.error instanceof ApiError && me.error.status === 401) return <Navigate replace to="/login" />
  if (me.isError) return <Retry retry={me.refetch} />
  if (pathname === '/') return <Navigate replace to={home(me.data)} />
  return <Private key={me.data.id} user={me.data} leave={notice => {
    client.clear()
    navigate('/login', {replace:true, state: notice})
  }} />
}

export default function App({ initialToken }: { initialToken?: string }) {
  const [token, setToken] = useState(initialToken)
  const { pathname, state } = useLocation()
  const navigate = useNavigate()
  const client = useQueryClient()
  if (token && pathname !== '/activate' && pathname !== '/reset-password') setToken(undefined)
  if (pathname === '/login' || pathname === '/activate' || pathname === '/reset-password') {
    return <Auth key={pathname} action={pathname === '/login' ? 'login' : pathname === '/activate' ? 'activate' : 'reset-password'}
      token={token} notice={typeof state === 'string' ? state : undefined} onDone={(user, notice) => {
        client.clear()
        setToken(undefined)
        navigate(user ? home(user) : '/login', {replace:true, state: notice})
      }} />
  }
  if (!['/', '/admin', '/console', security, customers, keys, funds, orders, ...management, ...catalogPages.map(({ view }) => `/admin/${view}`)].includes(pathname) && !customerPath.test(pathname)) return <><Brand /><Failure /></>
  return <Protected />
}
