import { lazy, Suspense, useEffect, useState } from 'react'
import { Link, Navigate, NavLink, useLocation, useNavigate } from 'react-router-dom'
import { WalletOutlined, FileTextOutlined, ApiOutlined, ClusterOutlined, DollarOutlined, AppstoreOutlined, BankOutlined, KeyOutlined, LogoutOutlined, MailOutlined, MenuOutlined, SafetyOutlined, TeamOutlined, BarChartOutlined, PieChartOutlined, AuditOutlined, FileSearchOutlined } from '@ant-design/icons'
import { Alert, Avatar, Button, Drawer, Result, Spin } from 'antd'
import { hashKey, QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, cancelWorkspace, expiredEvent, hasFunds, hasReports, type User } from './api'
import { Auth } from './Auth'
import { Brand } from './Brand'

import styles from './App.module.css'

const Platform = lazy(() => import('./Platform'))
const Procurement = lazy(() => import('./Procurement'))
const procurement = '/admin/procurement'
const Management = lazy(() => import('./Management'))
const Overview = lazy(() => import('./Overview'))
const Customers = lazy(() => import('./Customers'))
const ApiKeys = lazy(() => import('./ApiKeys'))
const Funds = lazy(() => import('./Funds'))
const funds = '/admin/funds'
const orders = '/admin/orders'
const Catalog = lazy(() => import('./Catalog'))
const Usage = lazy(() => import('./Usage'))
const Reports = lazy(() => import('./Reports'))
const Reconciliation = lazy(() => import('./Reconciliation'))
const Audit = lazy(() => import('./Audit'))
const usage = '/admin/usage'
const reports = '/admin/reports'
const balances = '/admin/balances'
const reconciliation = '/admin/reconciliation'
const audit = '/admin/audit'
const insightPaths = [usage, reports, balances, reconciliation, audit]
const catalogPages = [
  { view: 'models', label: '模型管理', icon: <ClusterOutlined /> },
  { view: 'prices', label: '价格管理', icon: <DollarOutlined /> },
  { view: 'channels', label: '渠道管理', icon: <ApiOutlined /> },
] as const
const customers = '/admin/customers'
const keys = '/admin/api-keys'
const customerPath = /^\/admin\/customers\/([a-f0-9-]{36})$/i
const security = '/account/security'
const management = ['/admin/users', '/admin/invitations']
const home = (user: User) => user.role === 'platform_admin' ? '/platform' : user.role === 'customer' ? '/console' : '/admin'
const canManage = (user: User) => ['super_admin', 'operator'].includes(user.role) && user.permissions.includes('manage_users')
const isFinancial = (user: User) => user.role === 'super_admin' || user.role === 'finance'
const display = (user: User) => user.display_name || user.username
const title = (user: User) => user.role === 'platform_admin' ? '平台管理' : user.role === 'customer' ? '客户工作区' : hasReports(user) ? '运营首页' : '租户工作区'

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

const Console = lazy(() => import('./Console'))
const exerciseAccount = '/console/exercise-account'
const consolePages = [
  { path: exerciseAccount, label: '测试账户', icon: <WalletOutlined /> },
  { path: '/console/models', label: '模型与售价', icon: <ClusterOutlined /> },
  { path: '/console/api-keys', label: 'API Key 管理', icon: <KeyOutlined /> },
  { path: '/console/usage', label: '用量与消费', icon: <BarChartOutlined /> },
  { path: '/console/funds', label: '资金流水', icon: <WalletOutlined /> },
  { path: '/console/orders', label: '订单与充值', icon: <FileTextOutlined /> },
  { path: '/console/guide', label: '接入指引', icon: <ApiOutlined /> },
]

function CustomerWorkspace({user}: {user: User}) {
  const identity = useQuery({
    queryKey: ['workspace', user.id, user.tenant_id, user.customer_id],
    queryFn: ({signal}) => api<User>('/api/console/workspace', undefined, {signal}),
  })
  if (identity.isPending) return <Loading />
  if (identity.error instanceof ApiError && identity.error.status === 403) return <Failure forbidden />
  if (identity.isError || identity.data.id !== user.id || identity.data.tenant_id !== user.tenant_id || identity.data.customer_id !== user.customer_id) return <Retry retry={identity.refetch} />
  if ((!user.enterprise_open && !user.business_open) || identity.data.role !== 'customer' || identity.data.funds_open !== user.funds_open || identity.data.reports_open !== user.reports_open || identity.data.directory_open !== user.directory_open || identity.data.enterprise_open !== user.enterprise_open || identity.data.business_open !== user.business_open) return <Failure forbidden />
  return <Console user={identity.data} />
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
  const staff = ['super_admin','operator','finance'].includes(user.role)
  const business = staff && user.business_open === true
  const enterprises = business || (staff && user.enterprise_open === true)
  const fundsEnabled = enterprises && hasFunds(user)
  const insights = staff && hasReports(user)
  const canProcure = user.role === 'super_admin' && !!user.tenant_id && user.procurement_open === true
  const directory = user.directory_open === true && user.enterprise_open === true && !user.business_open
  const consoleLinks = consolePages.filter(({path}) => {
    if (path === '/console/funds' || path === '/console/orders') return hasFunds(user)
    if (path === exerciseAccount) return directory && !hasFunds(user)
    if (path === '/console/api-keys') return user.enterprise_open || user.business_open
    if (path === '/console/models') return directory || user.business_open
    return hasReports(user)
  })
  const pages = catalogPages.filter(({ view }) => view === 'channels' ? business && user.role !== 'finance' : business || (directory && staff))
  const catalog = pages.find(({ view }) => pathname === `/admin/${view}`)
  const nav = <nav className={styles.nav}>
    <Brand />
    <NavLink end onClick={() => setOpen(false)} to={home(user)}><AppstoreOutlined />{title(user)}</NavLink>
    {user.role === 'customer' && consoleLinks.map(({path,label,icon}) => <NavLink key={path} to={path} onClick={() => setOpen(false)}>{icon}{label}</NavLink>)}
    {enterprises && <NavLink onClick={() => setOpen(false)} to={customers}><BankOutlined />客户管理</NavLink>}
    {fundsEnabled && <>
      <NavLink onClick={() => setOpen(false)} to={funds}><WalletOutlined />资金管理</NavLink>
      <NavLink onClick={() => setOpen(false)} to={orders}><FileTextOutlined />模拟订单</NavLink>
    </>}
    {canManage(user) && <>
      {enterprises && <NavLink onClick={() => setOpen(false)} to={keys}><KeyOutlined />API Key 管理</NavLink>}
      <NavLink onClick={() => setOpen(false)} to="/admin/users"><TeamOutlined />账号管理</NavLink>
      <NavLink onClick={() => setOpen(false)} to="/admin/invitations"><MailOutlined />邀请管理</NavLink>
    </>}
    {canProcure && <NavLink onClick={() => setOpen(false)} to={procurement}><ApiOutlined />采购管理</NavLink>}
    {pages.map(({ view, label, icon }) => <NavLink key={view} onClick={() => setOpen(false)} to={`/admin/${view}`}>{icon}{label}</NavLink>)}
    {insights && <>
      <NavLink onClick={() => setOpen(false)} to={usage}><BarChartOutlined />用量查询</NavLink>
      <NavLink onClick={() => setOpen(false)} to={reports}><PieChartOutlined />经营报表</NavLink>
      {isFinancial(user) && <NavLink onClick={() => setOpen(false)} to={balances}><DollarOutlined />上游余额</NavLink>}
      <NavLink onClick={() => setOpen(false)} to={reconciliation}><AuditOutlined />对账管理</NavLink>
      {isFinancial(user) && <NavLink onClick={() => setOpen(false)} to={audit}><FileSearchOutlined />审计查询</NavLink>}
    </>}
    <NavLink onClick={() => setOpen(false)} to={security}><SafetyOutlined />账号安全</NavLink>
  </nav>
  let content
  const customerId = customerPath.exec(pathname)?.[1]
  if (pathname === '/platform' && user.role === 'platform_admin') content = <Platform showPermits={user.procurement_open === true} showTotals={user.reports_open === true} />
  else if (pathname === procurement && canProcure) content = <Procurement />
  else if (pathname === '/admin' && enterprises && !insights) content = <section className={styles.security}>
    <h1>租户工作区</h1>
    <p>{fundsEnabled ? '可查看本租户企业账户和模拟订单。仅限本机演练，不涉及真实收款。' : <>{directory ? '已开放本租户测试目录。仅限获准企业使用新签测试 Key 调用本机假上游。' : canManage(user) ? '可管理本租户的企业、账号和 Key。演练 Key 仅验证授权，暂不可调用。' : '仅可查看本租户的企业摘要。'}资金、订单和报表尚未开放。</>}</p>
    <Link to={customers}>查看客户列表</Link>
  </section>
  else if (pathname === '/admin' && staff && !enterprises) content = <section className={styles.security}><h1>租户工作区</h1><p>经营尚未开放。{canManage(user) ? '请通过账号管理邀请本租户人员。' : '目前仅可使用账号安全功能。'}</p></section>
  else if (user.role === 'customer' && (pathname === '/console' || consoleLinks.some(p => p.path === pathname))) content = <CustomerWorkspace key={pathname} user={user} />
  else if (pathname === '/admin' && insights) content = <Overview user={user} />
  else if ((pathname === customers || customerId) && enterprises) content = <Customers key={pathname} user={user} customerId={customerId} />
  else if ((pathname === funds || pathname === orders) && fundsEnabled) content = <Funds key={pathname} user={user} orders={pathname === orders} />
  else if (catalog) content = <Catalog key={pathname} user={user} {...catalog} />
  else if (pathname === keys && enterprises && canManage(user)) content = <ApiKeys user={user} />
  else if (pathname === usage && insights) content = <Usage user={user} />
  else if (pathname === reports && insights) content = <Reports key="reports" user={user} initialTab="report" />
  else if (pathname === balances && insights && isFinancial(user)) content = <Reports key="balances" user={user} initialTab="balances" />
  else if (pathname === reconciliation && insights) content = <Reconciliation user={user} />
  else if (pathname === audit && insights && isFinancial(user)) content = <Audit user={user} />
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
  const [client] = useState(() => new QueryClient({ defaultOptions: {queries: {
    retry: false,
    queryKeyHashFn: key => hashKey([user.id, user.tenant_id, user.customer_id, ...key]),
  }} }))
  useEffect(() => () => { client.clear(); cancelWorkspace() }, [client])
  return <QueryClientProvider client={client}><Shell user={user} leave={leave} /></QueryClientProvider>
}

function Protected() {
  const client = useQueryClient()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const [generation, renew] = useState(0)
  const me = useQuery({ queryKey: ['me', generation], queryFn: ({signal}) => api<User>('/api/auth/me', undefined, {signal}), retry: false, gcTime: 0 })
  useEffect(() => {
    function expire() {
      client.clear()
      navigate('/login', {replace:true})
    }
    function revalidate() {
      cancelWorkspace()
      client.clear()
      renew(value => value + 1)
    }
    window.addEventListener('popstate', revalidate)
    window.addEventListener(expiredEvent, expire)
    function restore(event: PageTransitionEvent) {
      if (event.persisted) window.location.reload()
    }
    window.addEventListener('pageshow', restore)
    return () => {
      window.removeEventListener('popstate', revalidate)
      window.removeEventListener(expiredEvent, expire)
      window.removeEventListener('pageshow', restore)
    }
  }, [client, navigate])
  if (me.isPending) return <Loading />
  if (me.error instanceof ApiError && me.error.status === 401) return <Navigate replace to="/login" />
  if (me.isError) return <Retry retry={me.refetch} />
  if (pathname === '/') return <Navigate replace to={home(me.data)} />
  return <Private key={`${me.data.role}:${me.data.id}:${me.data.tenant_id}:${me.data.customer_id}:${me.data.business_open}:${me.data.enterprise_open}:${me.data.procurement_open}:${me.data.directory_open}:${me.data.funds_open}:${me.data.reports_open}:${generation}`} user={me.data} leave={notice => {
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
  if (!['/', '/platform', '/admin', '/console', ...consolePages.map(p => p.path), security, procurement, customers, keys, funds, orders, ...management, ...insightPaths, ...catalogPages.map(({ view }) => `/admin/${view}`)].includes(pathname) && !customerPath.test(pathname)) return <><Brand /><Failure /></>
  return <Protected />
}
