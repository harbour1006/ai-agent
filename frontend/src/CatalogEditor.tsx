import { useRef, useState } from 'react'
import { Alert, Button, Input, Modal } from 'antd'
import { api, ApiError } from './api'
import type { Directory, Model, Prices, Version } from './Catalog'
import s from './Catalog.module.css'

export type Change =
  | { action: 'create' | 'enable' | 'disable' | 'capacity'; model?: never }
  | { action: 'edit' | 'prices' | 'publish' | 'unpublish'; model: Model }
  | { action: 'restore'; model: Model; version: Version }
const titles = {
  create:'新建模型', edit:'编辑模型', publish:'上架模型', unpublish:'下架模型', prices:'调整价格',
  restore:'恢复历史价格', enable:'启用渠道', disable:'停用渠道', capacity:'调整并发',
}
const kinds = {sale:'售价', cost:'成本'}
const labels = ['输入','缓存','输出']
const empty: Prices = ['', '', '']
// Compare integer hundredths without ever converting an amount to a JS number.
function cents(value: string) {
  const [whole, fraction = ''] = value.split('.')
  return BigInt(whole + fraction.padEnd(2, '0'))
}
export function checkPrices(sale: Prices, cost: Prices) {
  if (![...sale,...cost].every(p => /^(0|[1-9]\d{0,5})(\.\d{1,2})?$/.test(p))) return '单价须为 0 至 999999.99 的十进制数，最多两位小数。'
  const a = sale.map(cents), b = cost.map(cents)
  if (a.some(p => !p)) return '三项售价均须大于零。'
  if (a[1] > a[0] || b[1] > b[0]) return '缓存价不能高于对应输入价。'
  if (a.some((p,i) => p < b[i])) return '售价不能低于对应成本。'
}

type Props = { exercise?: boolean; data: Directory; change: Change; endpoint: string; close: () => void; done: (message: string) => void }
export function CatalogEditor({ exercise, data, change, endpoint, close, done }: Props) {
  const { channel } = data
  const { action, model } = change
  const creating = action === 'create'
  const editing = creating || action === 'edit'
  const pricing = creating || action === 'prices'
  const restore = change.action === 'restore' ? change.version : undefined
  const [publicId, setId] = useState(model?.id ?? '')
  const [display, setName] = useState(model?.name ?? '')
  const [tokens, setTokens] = useState(String(model?.default_max_tokens ?? ''))
  const [slots, setSlots] = useState(String(channel.capacity ?? ''))
  const [rates, setRates] = useState({sale:model?.sale ?? empty, cost:model?.cost ?? empty, ...(restore && {[restore.kind]:restore.prices})})
  const [why, setWhy] = useState('')
  const [key, setKey] = useState('')
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const [busy, setBusy] = useState(false)
  const pending = useRef(false)
  const id = publicId.trim(), name = display.trim(), reason = why.trim()
  const { sale, cost } = rates
  const capacity = Number(slots), default_max_tokens = Number(tokens)
  const impact = model ?? channel
  const isModel = !!model || creating
  const priceChange = pricing || !!restore
  const toggle = ['publish','unpublish','disable','enable'].includes(action)
  function preview() {
    if (!reason) return setError('请填写变更原因。')
    if (creating && (!/^[a-z0-9][a-z0-9._-]{0,199}$/i.test(id) || data.models.some(m => m.id.toLowerCase() === id.toLowerCase())))
      return setError('对外 ID 重复或格式不正确。请以字母或数字开头，仅使用字母、数字、点、横线和下划线。')
    if (editing && (!name || !/^\d+$/.test(tokens) || default_max_tokens < 1 || default_max_tokens > 393216)) return setError('请填写展示名称及 1 至 393216 之间的整数输出上限。')
    if (action === 'capacity' && (!/^\d+$/.test(slots) || !channel.limit || capacity < 1 || capacity > channel.limit)) return setError('共享并发必须为正整数，且不能超过服务器上限。')
    if (priceChange) {
      const invalid = checkPrices(sale,cost)
      if (invalid) return setError(invalid)
    }
    if ((action === 'prices' && model && [...sale,...cost].every((p,i) => cents(p) === cents([...model.sale,...(model.cost ?? empty)][i]))) ||
      (action === 'edit' && model?.name === name && model.default_max_tokens === default_max_tokens) ||
      (action === 'capacity' && channel.capacity === capacity)) return setError('尚未修改配置。')
    setError('')
    setKey(crypto.randomUUID())
  }
  async function submit() {
    if (pending.current || conflict || !key) return
    pending.current = true
    setBusy(true)
    setError('')
    const body = {action, revision:data.revision, reason, confirmed:true,
      ...(isModel && {id}), ...(editing && {name, default_max_tokens}), ...(pricing && {sale,cost}),
      ...(restore && {version_id:restore.id}), ...(action === 'capacity' && {capacity})}
    try {
      const result = await api<{replayed:boolean}>(endpoint, body, {idempotencyKey:key})
      done(result.replayed ? '此变更已处理，未重复提交。' : `${titles[action]}成功。`)
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setConflict(true)
      else setError(e instanceof ApiError && e.status < 500 ? '变更被拒绝，请核对权限与配置。' : '提交结果未确认，可原样重试或刷新目录核对。')
    } finally {
      pending.current = false
      setBusy(false)
    }
  }
  const back = () => { setKey(''); setError('') }
  return <Modal open title={`${titles[action]}${key ? ' · 变更预览' : ''}`} width={580} maskClosable={false}
    onCancel={close} closable={!busy} keyboard={!busy} footer={<div className={s.actions}>
      {!conflict && <Button disabled={busy} onClick={key ? back : close}>{key ? '返回修改' : '取消'}</Button>}
      {conflict ? <Button type="primary" onClick={() => done('')}>重新加载</Button> :
        <Button type="primary" danger={key !== '' && ['disable','unpublish'].includes(action)} loading={busy} onClick={key ? submit : preview}>
          {key ? '确认提交' : '预览变更'}</Button>}
    </div>}>
    <div className={s.editor}>
      <p>{channel.name} · 修订 {data.revision}{isModel && ` · ${id || '新模型'}`}{isModel && !exercise && ` → ${channel.upstream_model ?? '—'}`}</p>
      {!key && <>
        {creating && <label>对外 ID（创建后不可修改或复用）<Input value={publicId} maxLength={200} onChange={e => setId(e.target.value)} /></label>}
        {editing && <><label>展示名称<Input value={display} maxLength={200} onChange={e => setName(e.target.value)} /></label>
          <label>默认输出上限（tokens）<Input inputMode="numeric" value={tokens} onChange={e => setTokens(e.target.value)} /></label></>}
        {action === 'capacity' && <label>共享并发（服务器上限 {channel.limit}）<Input inputMode="numeric" value={slots} onChange={e => setSlots(e.target.value)} /></label>}
        {pricing && <><p>单价 · 元 / 百万 token，最多两位小数</p>
          {(['sale','cost'] as const).map(kind => <div className={s.grid} key={kind}>{labels.map((label,i) =>
            <label key={label}>{kinds[kind]} · {label}<Input inputMode="decimal" value={rates[kind][i]} maxLength={9}
              onChange={e => { const next: Prices = [...rates[kind]]; next[i] = e.target.value; setRates({...rates, [kind]:next}) }} /></label>)}</div>)}</>}
      </>}
      {creating && <p>新建后默认下架；使用本渠道的共享并发。</p>}
      {toggle && <p>{isModel ? (action === 'publish' ? '已下架 → 已上架' : '已上架 → 已下架') : (action === 'enable' ? '已停用 → 已启用' : '已启用 → 已停用')} · 显式授权 {impact.explicit_keys ?? '未知'} 个 Key{!exercise && `，通配授权 ${impact.wildcard_keys ?? '未知'} 个 Key`}。</p>}
      {!isModel && <p>关联模型：{data.models.map(m => m.id).join('、') || '无'}。不改变各模型上下架状态。</p>}
      {action === 'publish' && <p>{exercise ? '上架不会新增授权，旧演练 Key 不会转为测试 Key。' : '上架后恢复原授权，通配 Key 自动涵盖该模型。'}</p>}
      {['unpublish','disable'].includes(action) && <p>立即停止新调用，排队请求不再转发并解冻；已转发请求不中断，保留授权。</p>}
      {action === 'capacity' && <p>共享并发：{channel.capacity} → {slots}。立即生效，不撤销在途槽位。</p>}
      {restore && <p>复制{kinds[restore.kind]} v{restore.version} 生成新版本，不改写历史。</p>}
      {key && editing && <p>名称：{model?.name ?? '—'} → {name}<br />默认输出上限：{model?.default_max_tokens ?? '—'} → {tokens} tokens</p>}
      {(restore || (key && pricing)) && <div>
        <p>元 / 百万 token · 输入 / 缓存命中 / 输出</p>
        {(['sale','cost'] as const).map(kind => <p key={kind}>{kinds[kind]}：{model?.[kind]?.join(' / ') ?? '—'} → {rates[kind].join(' / ')}</p>)}
        <p>立即生效，仅影响该模型的新请求；排队及执行中的请求按原价结算。</p>
      </div>}
      {key && (priceChange || action === 'publish') && sale.some((p,i) => cents(p) === cents(cost[i])) && <Alert type="warning" showIcon message="部分或全部售价等于成本，存在零毛利项。" />}
      {key ? <p>变更原因：{reason}</p> : <label>变更原因<Input.TextArea value={why} onChange={e => setWhy(e.target.value)} maxLength={200} placeholder="必填，请勿输入凭据或个人信息" /></label>}
      {(error || conflict) && <Alert type="error" showIcon message={conflict ? '配置冲突，请重新加载目录后再编辑。' : error} />}
    </div>
  </Modal>
}
