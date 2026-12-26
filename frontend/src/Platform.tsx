import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Checkbox, Drawer, Form, Input, Modal, Pagination, Select, Space, Spin, Tag } from 'antd'
import Procurement from './Procurement'
import { PlusOutlined } from '@ant-design/icons'
import { api, ApiError } from './api'
import styles from './Platform.module.css'

const base = '/api/platform/tenants'
const phases = { none: '未邀请', pending: '待激活', active: '已开通' }
const actions = { create: '新建租户', edit: '编辑名称', enable: '启用', disable: '停用', invite: '邀请首管', resend: '重发首邀' }
type Tenant = { id: string; code: string; name: string; revision: number; self_operated: boolean; status: 'active'|'disabled'; first_admin: keyof typeof phases }
type Command = { action: keyof typeof actions; tenant?: Tenant }
type Impact = Tenant & { accounts: number; sessions: number; links: number }
const required = [{ required: true, whitespace: true, message: '请填写此项' }]

function Operation({ command: { action, tenant }, close }: { command: Command; close: () => void }) {
  const cache = useQueryClient()
  const inviting = action === 'invite' || action === 'resend'
  const target = tenant ? `${base}/${tenant.id}` : base
  const impact = useQuery({queryKey:['platform','detail',tenant?.id], enabled:action === 'disable', gcTime:0,
    queryFn: ({signal}) => api<Impact>(target, undefined, {signal})})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<{link?: string; revision?: number; replayed: boolean}>()
  const key = useRef(crypto.randomUUID())
  const inFlight = useRef(false)
  const stale = action === 'disable' && (!impact.data || impact.data.revision !== tenant?.revision)
  async function submit(values: Record<string, unknown>) {
    if (stale || inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError('')
    const suffix = inviting ? '/first-admin-invitations' : action === 'edit' || action === 'create' ? '' : `/${action}`
    try {
      const response = await api<Tenant & {link?: string; replayed: boolean}>(target + suffix, {
        ...values, revision: tenant?.revision, resend: inviting ? action === 'resend' : undefined,
      }, { method: action === 'edit' ? 'PATCH' : 'POST', idempotencyKey: key.current })
      setResult(response)
      void cache.invalidateQueries({queryKey:['platform']})
    } catch (err) {
      setError(err instanceof ApiError && err.status === 429 ? '邀请过于频繁，请稍后重试。'
        : err instanceof ApiError && err.code === 'identity_unavailable' ? '该账号组合不可用，请核对后重试。'
        : err instanceof ApiError && err.status < 500 ? '提交被拒绝，请检查输入、账号可用性及租户版本。' : '结果尚未确认，请核对列表或使用相同内容重试。')
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }
  return <Modal open title={actions[action]} onCancel={close} footer={null} maskClosable={false} closable={!busy} keyboard={!busy}>
    {tenant && <p className={styles.subject}>{tenant.name} · {tenant.code}</p>}
    {result ? <Space direction="vertical" style={{width:'100%'}}>
      <Alert type="success" showIcon message={result.replayed ? '已处理，不重复展示凭证' : '操作成功'} />
      {result.link && <>
        <p>请安全转交一次性链接，24 小时内有效。请独立核验人员按租户代码和修订号 {result.revision} 签发激活码，分开交付。</p>
        <Input.TextArea aria-label="一次性链接" value={result.link} readOnly autoSize onFocus={e=>e.currentTarget.select()} />
      </>}
      <Button onClick={close}>完成</Button>
    </Space> : <Form layout="vertical" disabled={busy} onFinish={submit} initialValues={{name:tenant?.name}}>
      {action === 'disable' && (impact.isPending ? <Spin /> : stale ? <Alert type="error" message="预览不可用，请关闭并刷新列表。" /> :
        <Alert showIcon type="warning" message={`影响 ${impact.data?.accounts} 个账号，撤销 ${impact.data?.sessions} 个会话及 ${impact.data?.links} 条未用链接。重新启用不会恢复旧凭证。`} />)}
      {action === 'create' && <Form.Item label="租户代码" name="code" rules={[...required,{pattern:/^[a-z0-9-]{3,48}$/, message:'请输入 3～48 位小写字母、数字或短横线'}]}><Input placeholder="创建后不可修改" /></Form.Item>}
      {(action === 'edit' || action === 'create') && <Form.Item label="租户名称" name="name" rules={required}><Input maxLength={100} /></Form.Item>}
      {action === 'create' && <Form.Item name="self_operated" valuePropName="checked"><Checkbox>设为唯一自营租户（不可更改）</Checkbox></Form.Item>}
      {inviting && <>
        {action === 'resend' && <Alert type="warning" message="请填写原接收人资料，重发后旧链接和激活码立即失效。" />}
        <Form.Item label="用户名" name="username" rules={required}><Input autoComplete="off" /></Form.Item>
        <Form.Item label="邮箱" name="email" rules={[...required,{type:'email',message:'邮箱格式不正确'}]}><Input autoComplete="off" /></Form.Item>
        <Form.Item label="显示名" name="display_name" rules={required}><Input maxLength={100} /></Form.Item>
      </>}
      <Form.Item label="操作原因" name="reason" rules={required}><Input maxLength={160} /></Form.Item>
      <Form.Item name="confirmed" valuePropName="checked" rules={[{validator:(_,value)=>value ? Promise.resolve() : Promise.reject(new Error('请先确认'))}]}><Checkbox>已核对目标和操作影响</Checkbox></Form.Item>
      {error && <Alert type="error" message={error} />}
      <Button type="primary" danger={action==='disable'} htmlType="submit" disabled={stale} loading={busy}>确认{actions[action]}</Button>
    </Form>}
  </Modal>
}

export default function Platform({showPermits = false, showTotals = false}: {showPermits?: boolean; showTotals?:boolean}) {
  const [target, setTarget] = useState<Tenant>()
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('')
  const [page,setPage] = useState(1)
  const [command,setCommand] = useState<Command>()
  const totals = useQuery({queryKey:['platform','summary'], queryFn:({signal})=>api<{total:number;active:number;disabled:number;requests?:number|null;tokens?:number|null}>('/api/platform/workspace',undefined,{signal})})
  const params = new URLSearchParams({q:search,page:String(page),page_size:'10'})
  if (status) params.set('status',status)
  const list = useQuery({queryKey:['platform','list',search,status,page],queryFn:({signal})=>api<{items:Tenant[];total:number}>(`${base}?${params}`,undefined,{signal})})
  return <section className={styles.page}>
    <div className={styles.line}><div><h1>租户管理</h1>
      {totals.data && <p>共 {totals.data.total} 个租户 · 已启用 {totals.data.active} · 已停用 {totals.data.disabled}</p>}
      {showTotals && <p>全平台已记录请求：{totals.data?.requests ?? '不可用'} · Token 总量：{totals.data?.tokens ?? '不可用'}</p>}</div>
      <Button type="primary" icon={<PlusOutlined />} onClick={()=>setCommand({action:'create'})}>新建租户</Button>
    </div>
    <Alert type="info" showIcon message={showTotals ? '本机模拟经营，仅显示全平台合计。平台账号不能查看租户资金、企业或调用明细。' : showPermits
      ? '启用租户不会自动开放调用。仅获准企业的新签测试 Key 可调用本机假上游，不开放真实采购或资金业务。'
      : '启用仅允许登录和人员管理。企业与 Key 管理需另行授权，演练不开放模型调用与资金业务。'} />
    <div className={styles.filters}>
      <Input.Search placeholder="搜索租户代码或名称" allowClear onSearch={s=>{setSearch(s.trim());setPage(1)}} />
      <Select aria-label="租户状态" value={status} onChange={s=>{setStatus(s);setPage(1)}} options={[{value:'',label:'全部状态'},{value:'active',label:'已启用'},{value:'disabled',label:'已停用'}]} />
    </div>
    {(list.isError || totals.isError) && <Alert type="error" message="加载失败" action={<Button onClick={()=>{void totals.refetch();void list.refetch()}}>重试</Button>} />}
    {list.isPending && <Spin />}
    {list.data && <div className={styles.rows}>
      {!list.data.total && <p>没有符合条件的租户</p>}
      {list.data.items.map(t=>{
        const enabled = t.status === 'active'
        function button(action:keyof typeof actions) {return <Button type="link" danger={action==='disable'} onClick={()=>setCommand({action,tenant:t})}>{actions[action]}</Button>}
        return <article key={t.id} className={styles.line}>
          <div><h2>{t.name} {t.self_operated && <Tag>自营</Tag>}</h2><p>{t.code} · 修订 {t.revision}</p><p>租户 ID：{t.id}</p></div>
          <div><Tag color={enabled?'success':undefined}>{enabled?'已启用':'已停用'}</Tag> 首管{phases[t.first_admin]}</div>
          <div>{button('edit')}{enabled && t.first_admin!=='active' && button(t.first_admin==='none'?'invite':'resend')}
            {showPermits && <Button type="link" onClick={()=>setTarget(t)}>采购许可</Button>}
            {button(enabled?'disable':'enable')}</div>
        </article>
      })}
      <Pagination current={page} total={list.data.total} onChange={setPage} showSizeChanger={false} hideOnSinglePage />
    </div>}
    {command && <Operation command={command} close={()=>setCommand(undefined)} />}
    {showPermits && target && <Drawer open title="采购许可" width={460} onClose={()=>setTarget(undefined)}>
      <Procurement key={target.id} target={target} />
    </Drawer>}
  </section>
}
