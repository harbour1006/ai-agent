import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Checkbox, Input, InputNumber, Modal, Spin } from 'antd'
import { api, type User } from './api'
import { useSubmit, type Key } from './consoleApi'
import s from './Console.module.css'

type Policy = {
  configured: boolean; revision: number; self_service: boolean; allowed_models: string[]
  rpm_limit: number | null; concurrency_limit: number | null; max_keys: number | null
  active_keys: number; available_models: string[]; keys: Pick<Key, 'id'|'name'|'rpm_limit'|'concurrency_limit'|'allowed_models'>[]
}
const limits = {rpm_limit: '客户总 RPM', concurrency_limit: '客户总并发', max_keys: '有效 Key 上限'}
const fields = Object.keys(limits) as (keyof typeof limits)[]
const names = (ids: string[]) => ids.join('、') || '无'
const norm = (id: string) => id.toLowerCase()

function Editor({policy: p, path, name, close}: {policy: Policy; path: string; name: string; close: (saved?: boolean) => void}) {
  const [self, setSelf] = useState(p.self_service)
  const [models, setModels] = useState(p.allowed_models)
  const [values, setValues] = useState({rpm_limit: p.rpm_limit ?? 60, concurrency_limit: p.concurrency_limit ?? 5, max_keys: p.max_keys ?? 3})
  const [reason, setReason] = useState('')
  const [confirm, setConfirm] = useState(false)
  const {submit, busy, error} = useSubmit('operations')
  const selected = new Set(models.map(norm))
  const available = new Set(p.available_models.map(norm))
  const choices = [...p.allowed_models, ...p.available_models.filter(id => !p.allowed_models.map(norm).includes(norm(id)))]
  const wildcard = p.keys.filter(k => k.allowed_models.includes('*'))
  const outside = p.keys.filter(k => k.allowed_models.some(m => m !== '*' && !selected.has(norm(m))))
  const exceeded = p.keys.filter(k => k.rpm_limit > values.rpm_limit || k.concurrency_limit > values.concurrency_limit)
  const conflicts = [...new Set([...wildcard, ...outside, ...exceeded])]
  const over = p.active_keys > values.max_keys
  const invalid = over || !!conflicts.length || !reason.trim() || !models.length || fields.some(f => !Number.isInteger(values[f]) || values[f] < 1 || values[f] > 2147483647)
  function save() {
    if (invalid) return
    if (!confirm) return setConfirm(true)
    void submit(path, {revision: p.revision, self_service: self, allowed_models: models, ...values, reason: reason.trim(), confirmed: true}, () => close(true))
  }
  return <Modal open title={`${confirm ? '确认变更' : '编辑授权策略'} · ${name}`} onCancel={() => close()} onOk={save}
    okText={confirm ? '确认保存策略' : '预览变更'} okButtonProps={{disabled: invalid}} confirmLoading={busy}
    cancelText="取消" cancelButtonProps={{disabled: busy}} closable={!busy} maskClosable={false} keyboard={!busy}>
    <div className={s.stack}>
      {!confirm && <>
        <Checkbox checked={self} onChange={e => setSelf(e.target.checked)}>允许同一客户所有账号自助创建及吊销 Key</Checkbox>
        <div className={s.row}>{fields.map(f => <label key={f}>{limits[f]}<br />
          <InputNumber aria-label={limits[f]} value={values[f] || null} onChange={n => setValues({...values, [f]: n ?? 0})} /></label>)}</div>
        <strong>授权模型（至少一个）</strong>
        {!choices.length ? <p>暂无可授权模型，请联系租户管理员。</p> : <Checkbox.Group value={models} onChange={setModels}
          options={choices.map(id => ({value: id, label: id + (available.has(norm(id)) ? '' : '（当前不可用）')}))} />}
        <Input.TextArea aria-label="变更原因" placeholder="请填写变更原因" value={reason} maxLength={200} onChange={e => setReason(e.target.value)} />
      </>}
      <div>有效 Key {p.active_keys} 把 · 通配 {wildcard.length} · 超范围 {outside.length} · 单 Key 超限 {exceeded.length}</div>
      {confirm && <>
        <div>自助管理：{p.self_service ? '开启' : '关闭'} → {self ? '开启' : '关闭'}</div>
        {fields.map(f => <div key={f}>{limits[f]}：{p.configured ? p[f] : '未配置'} → {values[f]}</div>)}
        <div>授权：{names(p.allowed_models)} → {names(models)}</div>
        <div>当前可用授权：{names(models.filter(m => available.has(norm(m))))}</div>
        <div>原因：{reason}</div>
        <Button onClick={() => setConfirm(false)} disabled={busy}>返回修改</Button>
      </>}
      {(over || conflicts.length > 0) && <Alert type="error" showIcon message="请先处理冲突，不会自动修改或吊销 Key。"
        description={<>{over && <p>有效 Key 数量超限</p>}{conflicts.map(k => <p key={k.id}>{k.name} · {k.id}</p>)}</>} />}
      <Alert showIcon type="warning" message="所有模型与签发渠道共享总限额。关闭自助保留已有 Key 和总限额；开启后所有账号均可吊销管理员签发的 Key。" />
      {error && <Alert type="error" message={error} />}
    </div>
  </Modal>
}

export default function AccessPolicy({user, customer}: {user: User; customer: {id: string; name: string}}) {
  const [edit, setEdit] = useState<Policy>()
  const [saved, setSaved] = useState(false)
  const path = `/api/admin/customers/${customer.id}/access-policy`
  const allowed = user.role === 'super_admin' || user.role === 'operator'
  const query = useQuery({queryKey: ['operations', user.id, path], enabled: allowed, queryFn: ({signal}) => api<Policy>(path, undefined, {signal})})
  if (!allowed) return null
  const p = query.data
  return <section className={s.card}>
    <div className={s.row}><h2>授权与总限额</h2>
      <Button onClick={() => void query.refetch()} loading={query.isFetching}>刷新策略</Button>
      {user.role === 'super_admin' && p?.keys && query.isSuccess && <Button onClick={() => {setEdit(p); setSaved(false)}}>编辑授权策略</Button>}
    </div>
    {query.isPending ? <Spin /> : query.isError || !p?.keys ? <p>授权策略暂不可用，请刷新策略。</p> : <>
      {saved && <Alert type="success" message="策略已保存" showIcon />}
      {!p.configured ? <p>未配置策略 · 客户自助关闭，保留原有签发规则。</p> : <>
        <p>自助管理已{p.self_service ? '开启' : '关闭'} · 有效 Key {p.active_keys} / {p.max_keys} · 总 RPM {p.rpm_limit} · 总并发 {p.concurrency_limit}</p>
        <p>授权模型：{names(p.allowed_models)}</p></>}
    </>}
    {edit && <Editor path={path} name={customer.name} policy={edit} close={done => { setEdit(undefined); setSaved(!!done) }} key={edit.revision} />}
  </section>
}
