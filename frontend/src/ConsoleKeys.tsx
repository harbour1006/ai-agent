import { useState } from 'react'
import { Alert, Button, Checkbox, Input, Modal, Tag } from 'antd'
import { Link } from 'react-router-dom'
import { base, useRead, useSubmit, type Key, type Model, type Summary } from './consoleApi'
import { Choice, List, Read } from './ConsoleUI'
import { time } from './insightUi'
import Secret from './Secret'
import s from './Console.module.css'

type Issued = {id: string; plaintext: string | null; replayed: boolean}
export type KeySummary = Pick<Summary, 'self_service' | 'remaining_keys' | 'max_keys' | 'active_keys' | 'rpm_limit' | 'concurrency_limit'>
function Create({close, done, grants, directory, financial}: {financial?:boolean; directory?: boolean; grants?: string[]; close: () => void; done: (data: Issued) => void}) {
  const options = useRead<{items: Model[]}>('models', !grants)
  const [name, setName] = useState('')
  const [models, setModels] = useState<string[]>([])
  const {submit, busy, error} = useSubmit()
  const allowed = grants?.filter(id => id !== '*') ?? options.data?.items.filter(m => m.grantable && m.id !== '*').map(m => m.id) ?? []
  const choices = allowed.length ? <><strong>{financial ? '选择可调用模型' : directory ? '选择测试模型' : grants ? '选择演练授权' : '选择可调用模型'}</strong>
    <Checkbox.Group options={allowed} value={models} disabled={busy} onChange={setModels} /></> : <p>暂无获授权且可申请的模型，请联系管理员。</p>
  return <Modal open title="创建 API Key" onCancel={close} maskClosable={false} keyboard={!busy} closable={!busy}
    okText="确认创建" cancelText="取消" confirmLoading={busy} cancelButtonProps={{disabled: busy}}
    okButtonProps={{disabled: !name.trim() || (!grants && !options.isSuccess) || !models.length || models.some(id => !allowed.includes(id))}}
    onOk={() => void submit(base + 'api-keys', {name: name.trim(), allowed_models: models}, done)}>
    <div className={s.stack}>
      <Input aria-label="Key 名称" placeholder="Key 名称，例如：测试环境" maxLength={100} autoComplete="off" disabled={busy} value={name} onChange={e => setName(e.target.value)} />
      {grants ? <><Alert type="info" message={financial ? '仅限本机模拟经营。余额查询与模拟充值权限由租户管理员单独授权。' : directory ? '测试 Key 仅限本机假上游。' : '仅验证授权，暂不可调用。'} />{choices}</> : <Read query={options}>{() => choices}</Read>}
      <p>明文仅在创建成功时显示一次。所有账号共享客户额度，创建后不可编辑权限。</p>
      {error && <Alert type="warning" message={error} />}
    </div>
  </Modal>
}
function Detail({id, close}: {id: string; close: () => void}) {
  const key = useRead<Key>(`api-keys/${id}`)
  return <Modal open title="Key 详情" onCancel={close} footer={<Button onClick={close}>关闭</Button>}>
    <Read query={key}>{k => <div className={s.stack}>
      <strong>{k.name} · {k.masked_key}</strong><p>Key ID：{k.id}</p>
      <p>授权模型：{k.allowed_models.join('、') || '无'}</p>
      <p>单 Key 上限：{k.rpm_limit} RPM · {k.concurrency_limit} 并发</p>
      <p>创建于 {time(k.created_at)} · 最后使用 {time(k.last_used_at)}</p>
      {k.revoked_at && <p>已吊销于 {time(k.revoked_at)}</p>}
    </div>}</Read>
  </Modal>
}
function Revoke({item, close, done}: {item: Key; close: () => void; done: () => void}) {
  const {submit, busy, error} = useSubmit()
  return <Modal open title="吊销 API Key" onCancel={close} closable={!busy} keyboard={!busy} maskClosable={false}
    cancelButtonProps={{disabled: busy}} okButtonProps={{danger: true}} okText="确认吊销" cancelText="取消" confirmLoading={busy}
    onOk={() => void submit(`${base}api-keys/${item.id}/revoke`, {confirmed: true}, done)}>
    <div className={s.stack}><strong>{item.name} · {item.masked_key}</strong>
      <Alert showIcon type="warning" message="吊销后不可恢复，所有使用此 Key 的应用将无法发起新请求。" />
      {error && <Alert type="error" message={error} />}
    </div>
  </Modal>
}
export default function ConsoleKeys({data, grants, directory, financial}: {financial?:boolean; data: KeySummary & {confirmed?:boolean}; directory?: boolean; grants?: string[]}) {
  const [create, setCreate] = useState(false)
  const [revoke, setRevoke] = useState<Key>()
  const [detail, setDetail] = useState('')
  const [secret, setSecret] = useState('')
  const [notice, setNotice] = useState('')
  const reviewed = !directory || data.confirmed === true
  const canIssue = reviewed && data.self_service && (data.remaining_keys ?? 0) > 0
  return <>
    <section className={s.card}>
      <div className={s.row}><h2>有效 Key {data.active_keys}{data.max_keys !== null && ` / ${data.max_keys}`}</h2>
        {canIssue && <Button type="primary" onClick={() => {setNotice(''); setCreate(true)}}>创建 Key</Button>}</div>
      {data.rpm_limit !== null && <p>全部账号和模型共享 {data.rpm_limit} RPM、{data.concurrency_limit} 并发。每把 Key 另受自身限额约束。</p>}
      {!reviewed && <Alert type="warning" message={financial ? '策略待复核，暂不能新签企业 Key。请联系租户管理员。' : '策略待复核，暂不能新签测试 Key。请联系租户管理员。'} />}
      {!data.self_service ? <p>{grants ? '由租户管理员管理。如需签发或吊销，请联系租户管理员。' : '由平台管理员管理。如需签发或吊销，请联系平台。'}</p> : <>
        <p>同一客户的所有账号均可吊销任意 Key，包括管理员签发的 Key。{(!grants || directory) && <Link to="/console/models">核对模型授权</Link>}</p>
        {reviewed && !canIssue && <Alert showIcon type="warning" message="有效 Key 名额已满。若无法先停用旧 Key，请联系管理员。" />}
      </>}
      {notice && <Alert type="info" showIcon message={notice} />}
    </section>
    <List<Key> resource="api-keys" fields={<Choice name="status" label="状态" options={{active:'有效',revoked:'已吊销'}} />}>
      {items => items.map(k => <article key={k.id} className={s.record}>
        <div className={s.row}><strong>{k.name}</strong><code>{k.masked_key}</code>
          <Tag color={k.status === 'active' ? 'green' : 'default'}>{k.status === 'active' ? '有效' : '已吊销'}</Tag>
          {financial && <Tag>{k.ef_callable ? '企业消费用途' : '旧演练用途 · 不可调用'}</Tag>}
          {!financial && directory && <Tag>{k.exercise_callable ? '本机测试用途' : '旧演练用途 · 不可调用'}</Tag>}
          <Button onClick={() => setDetail(k.id)}>详情</Button>
          {data.self_service && k.status === 'active' && <Button danger onClick={() => {setNotice(''); setRevoke(k)}}>吊销</Button>}
        </div>
        <p>授权模型：{k.allowed_models.join('、') || '无'} · {k.rpm_limit} RPM · {k.concurrency_limit} 并发</p>
        <small>创建于 {time(k.created_at)} · 最后使用 {time(k.last_used_at)}</small>
      </article>)}
    </List>
    {detail && <Detail id={detail} close={() => setDetail('')} />}
    {create && canIssue && <Create financial={financial} directory={directory} grants={grants} close={() => setCreate(false)} done={result => {
      setCreate(false)
      if (result.plaintext && !result.replayed) setSecret(result.plaintext)
      else setNotice('此提交已处理，无法再次获取明文。请检查列表，必要时吊销后重建。')
    }} />}
    {revoke && data.self_service && <Revoke item={revoke} close={() => setRevoke(undefined)} done={() => {setRevoke(undefined); setNotice('Key 已吊销。')}} />}
    {secret && <Secret financial={financial} directory={directory} exercise={!!grants} value={secret} close={() => setSecret('')} />}
  </>
}
