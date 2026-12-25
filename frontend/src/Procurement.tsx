import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Checkbox, Form, Input, Modal, Radio, Space, Spin, Tag } from 'antd'
import { api, ApiError } from './api'
import styles from './Platform.module.css'

type Target = { id: string; name: string; code: string }
type Permit = { revision: number; approved: boolean; ceiling: number; enabled: boolean }
type Binding = Permit & {
  permitted?: boolean; capacity: number; bound: boolean; subscribed: boolean; ready: boolean
  alias: string; versions: number[]; version: number | null; model: string
}

const labels = {
  pause: '暂停许可', resume: '恢复许可', ceiling: '收紧上限',
  bind: '绑定账号', rotate: '轮换凭据', subscribe: '登记订购', unsubscribe: '停用订购',
  enable: '启用渠道', disable: '停用渠道', capacity: '调整并发',
}
type Action = keyof typeof labels
type Change = {
  action: Action; revision: number; subject: string
  versions?: number[]; maximum?: number; current?: number
}
const warnings: Partial<Record<Action, string>> = {
  pause: '暂停后拒绝新的使用请求，已转发请求仍按原配置收尾。',
  resume: '恢复许可不代表渠道就绪，也不会恢复失效的排队请求。',
  rotate: '旧版本排队请求不会切换到新凭据。已转发请求仍按原配置收尾。',
  unsubscribe: '停用后该规格不可用于新请求，不会在厂商侧退订。',
  disable: '停用后不再发送新请求，不会终止已转发的请求。',
  subscribe: '仅登记已获准的订购规格，不会向厂商下单。',
  ceiling: '仅可收紧当前许可。降容不终止在途请求。',
  capacity: '同一账号下的模型别名共用并发额度。降容不终止在途请求。',
}

function Confirm({change, url, close, refresh}: {
  change: Change; url: string; close: () => void; refresh: () => void
}) {
  const {action, subject, revision, versions, maximum, current} = change
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [key] = useState(() => crypto.randomUUID())
  const sending = useRef(false)
  const [retry, setRetry] = useState<{value?: number; reason: string}>()
  async function submit(values: {value?: string | number; reason: string}) {
    if (sending.current || conflict) return
    const fields = retry ?? {reason: values.reason.trim(), ...(values.value !== undefined && {value:Number(values.value)})}
    sending.current = true
    setBusy(true)
    setError('')
    try {
      await api(url, {action, revision, ...fields, confirmed:true}, {idempotencyKey:key})
      refresh()
    } catch (err) {
      if (err instanceof ApiError && err.status < 500) {
        setConflict(true)
        setError(err.status === 409 ? '配置已变化，请重新加载后核对。' : '操作未获准，请重新加载并核对许可与版本。')
      } else {
        setRetry(fields)
        setError('提交结果未确认。可使用相同内容重试，或关闭后重新核对。')
      }
    } finally {
      sending.current = false
      setBusy(false)
    }
  }
  const destructive = ['pause','unsubscribe','disable'].includes(action)
  return <Modal open title={labels[action]} onCancel={retry || conflict ? refresh : close} footer={null} maskClosable={false} closable={!busy} keyboard={!busy}>
    <p className={styles.subject}>{subject} · 修订 {revision}</p>
    {warnings[action] && <Alert showIcon type={destructive ? 'warning' : 'info'} message={warnings[action]} />}
    <Form layout="vertical" disabled={busy || !!retry || conflict} onFinish={submit} style={{marginTop:16}}>
      {versions && <Form.Item label="已批准的凭据版本" name="value" rules={[{required:true, message:'请选择版本'}]}>
        <Radio.Group options={versions.map(value => ({value, label:`版本 ${value}`}))} />
      </Form.Item>}
      {maximum !== undefined && <Form.Item label={`新并发值（当前 ${current}，可填 1～${maximum}）`} name="value" rules={[{
        validator: (_, value) => /^[1-9]\d?$/.test(value) && Number(value) <= maximum && Number(value) !== current
          ? Promise.resolve() : Promise.reject(new Error('请输入范围内且不同于当前值的整数')),
      }]}><Input inputMode="numeric" maxLength={2} /></Form.Item>}
      <Form.Item name="reason" label="变更原因" rules={[{required:true, whitespace:true, message:'请填写变更原因'}]}>
        <Input maxLength={160} placeholder="请勿填写密钥、地址或其他敏感信息" />
      </Form.Item>
      <Form.Item name="confirmed" valuePropName="checked" rules={[{validator: (_, checked) => checked ? Promise.resolve() : Promise.reject(new Error('请先核对并确认'))}]}>
        <Checkbox>已核对目标和操作影响</Checkbox>
      </Form.Item>
      {error && <Alert type="error" showIcon message={error} />}
      {!conflict && !retry && <Button type="primary" danger={destructive} loading={busy} htmlType="submit">确认{labels[action]}</Button>}
    </Form>
    {conflict && <Button onClick={refresh}>重新加载</Button>}
    {retry && !conflict && <Button loading={busy} onClick={()=>submit(retry)}>重试原提交</Button>}
  </Modal>
}

function PlatformPermit({info, target, start}: {info: Permit; target: Target; start: (change: Change) => void}) {
  const subject = `${target.name} · ${target.code}`
  const {revision, enabled, ceiling} = info
  const action = enabled ? 'pause' : 'resume'
  return <>
    <h2>{subject}</h2>
    {!info.approved ? <Alert type="info" message="暂无已批准的采购许可，请联系本机核验人员。" /> : <>
      <div><Tag color={enabled ? 'green' : 'orange'}>{enabled ? '许可有效' : '许可已暂停'}</Tag>修订 {revision}</div>
      <p>许可并发上限：{ceiling}</p>
      <Space wrap>
        <Button danger={enabled} onClick={()=>start({action, subject, revision})}>{labels[action]}</Button>
        <Button disabled={ceiling <= 1} onClick={()=>start({action:'ceiling', subject, revision, current:ceiling, maximum:ceiling - 1})}>收紧上限</Button>
      </Space>
    </>}
  </>
}

function TenantBinding({info, start}: {info: Binding; start: (change: Change) => void}) {
  const {alias, revision, bound, subscribed, ready, enabled, capacity, ceiling, version, model} = info
  if (info.permitted === false) return <Alert type="warning" showIcon message="平台已暂停采购许可。请联系平台核实，恢复后再使用。" />
  const versions = info.versions.filter(item => version === null || item > version)
  const change = {subject:alias, revision}
  return <>
    <Alert type="info" showIcon message="本机隔离演练。登记不会向厂商下单，就绪仅表示通过本地校验，不代表真实凭据、余额或服务可用。" />
    <div className={styles.rows}>
      <article className={styles.line}>
        <div><h2>采购账号 · {alias}</h2><p>{bound ? `已绑定 · 凭据版本 ${version}` : '尚未绑定'} · 修订 {revision}</p>
          {!versions.length && <p>暂无其他已批准的凭据版本</p>}</div>
        <Button disabled={!versions.length} onClick={()=>start({...change,action:bound?'rotate':'bind',versions})}>{bound?'轮换凭据':'绑定账号'}</Button>
      </article>
      <article className={styles.line}>
        <div><h2>订购规格 · {model}</h2><p>{subscribed ? '已登记订购' : '未登记订购'}</p></div>
        <Button disabled={!bound} danger={subscribed} onClick={()=>start({...change, subject:`${alias} · ${model}`, action:subscribed?'unsubscribe':'subscribe'})}>{subscribed?'停用订购':'登记订购'}</Button>
      </article>
      <article className={styles.line}>
        <div><h2>渠道状态</h2><p>{enabled ? '已启用' : '已停用'} · {ready ? '已就绪' : '未就绪'}</p></div>
        <Button danger={enabled} disabled={!enabled && (!bound || !subscribed)} onClick={()=>start({...change,action:enabled?'disable':'enable'})}>{enabled?'停用渠道':'启用渠道'}</Button>
      </article>
      <article className={styles.line}>
        <div><h2>共享并发</h2><p>运行容量 {capacity} · 许可上限 {ceiling}</p></div>
        <Button disabled={!bound || ceiling < 1} onClick={()=>start({...change,action:'capacity',current:capacity,maximum:ceiling})}>调整并发</Button>
      </article>
    </div>
  </>
}

function isBinding(data: Permit & Partial<Binding>): data is Binding {
  return Array.isArray(data.versions) && data.versions.every(Number.isSafeInteger)
    && (data.version === null || Number.isSafeInteger(data.version))
    && typeof data.alias === 'string' && typeof data.model === 'string'
    && Number.isInteger(data.capacity) && Number.isInteger(data.ceiling)
    && [data.enabled, data.bound, data.subscribed, data.ready].every(value => typeof value === 'boolean')
}

export default function Procurement({target}: {target?: Target}) {
  const url = target ? `/api/platform/tenants/${encodeURIComponent(target.id)}/procurement` : '/api/admin/procurement'
  const [change, setChange] = useState<Change>()
  const query = useQuery({queryKey:['procurement',url], gcTime:0,
    queryFn:({signal})=>target ? api<Permit>(url,undefined,{signal}) : api<Binding>(url,undefined,{signal})})
  function refresh() {
    setChange(undefined)
    void query.refetch()
  }
  return <section className={styles.page}>
    {!target && <h1>采购管理</h1>}
    {query.isFetching ? <Spin /> : query.isError || !query.data ? <Alert type="error" message="采购信息加载失败" action={<Button onClick={refresh}>重试</Button>} />
      : target ? <PlatformPermit info={query.data} target={target} start={setChange} />
      : !query.data.approved ? <Alert type="warning" showIcon message="当前没有可用的采购许可，请联系平台核实。" />
      : isBinding(query.data) ? <TenantBinding info={query.data} start={setChange} />
      : <Alert type="error" message="采购配置不完整，请联系平台核实。" />}
    {change && !query.isError && query.data?.approved && <Confirm change={change} url={url} refresh={refresh} close={()=>setChange(undefined)} />}
  </section>
}
