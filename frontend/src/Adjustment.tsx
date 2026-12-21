import { useRef, useState } from 'react'
import { Alert, Button, Checkbox, Input, Modal } from 'antd'
import { api, ApiError } from './api'
import s from './Funds.module.css'

export const types = {credit:'人工入账',debit:'人工扣减',charge:'消费',topup:'充值入账',reversal:'冲正'}
export type Entry = {
  id:string; customer_id:string; amount:string; entry_type:keyof typeof types; balance_after:string; created_at:string
  request_id:string|null; order_id:string|null; reverses_entry_id:string|null; reversed_by:string|null
  reason?:string; operator?:string; source?:string
}
export type Account = {
  customer_id:string; name:string; status:string; balance:string|null; reserved:string|null; available:string|null
  checked_at:string; consistent?:boolean; mock_enabled:boolean
}
export type Action = {action:'credit'|'debit'; original?:never} | {action:'reverse'; original:Entry}
type Preview = Account & {delta:string;balance_after:string;available_after:string;negative:boolean;preview_token:string;original?:Entry}
export type Receipt = {entry:Entry;replayed:boolean}
const labels = {credit:'人工入账',debit:'人工扣减',reverse:'全额冲正'}
export const signed = (amount:string) => amount.startsWith('-') ? amount : `+${amount}`
export function positive(value:string) {
  if (!/^\d{1,13}(\.\d{1,6})?$/.test(value)) return false
  const [whole,fraction=''] = value.split('.')
  const micro = BigInt(whole + fraction.padEnd(6,'0'))
  return micro > 0n && micro <= 9223372036854775807n
}

type Props = {account:Account; target:Action; close:()=>void; success:(receipt:Receipt)=>void}
export function Adjustment({account,target:{action,original},close,success}:Props) {
  const [amount,setAmount] = useState('')
  const [note,setNote] = useState('')
  const [risk,setRisk] = useState(false)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const [uncertain,setUncertain] = useState(false)
  const [draft,setDraft] = useState<{params:object;key:string;preview:Preview}>()
  const lock = useRef(false)
  const p = draft?.preview
  const customer = p ?? account
  const reason = note.trim()
  function edit() { setDraft(undefined); setRisk(false); setError('') }
  async function submit() {
    if (lock.current) return
    if (!reason || [...reason].length > 200 || /\p{C}|\p{Zl}|\p{Zp}|Bearer\s+\S+|sk-[\w-]{16}/iu.test(note)) return setError('原因限 1～200 个字符，不得包含控制字符或凭据。')
    if (!original && !positive(amount)) return setError('请输入范围内的正数，最多 6 位小数，不含符号或指数。')
    lock.current = true
    setBusy(true)
    setError('')
    try {
      if (!draft) {
        const params = original ? {action,reason,entry_id:original.id} : {action,reason,amount,customer_id:account.customer_id}
        const preview = await api<Preview>('/api/admin/funds/preview',params)
        if (!preview.preview_token || preview.customer_id !== account.customer_id || (original && preview.original?.id !== original.id)) {
          setError('预览对象不符，请刷新核对。'); return
        }
        setDraft({params,preview,key:crypto.randomUUID()})
      } else {
        if (draft.preview.negative && !risk) return
        const result = await api<Receipt>('/api/admin/funds/commit',{
          ...draft.params,preview_token:draft.preview.preview_token,confirmed:true,risk_confirmed:risk,
        },{idempotencyKey:draft.key})
        if (!result.entry?.id || result.entry.customer_id !== account.customer_id) throw new Error()
        success(result)
      }
    } catch(e) {
      if (draft && (!(e instanceof ApiError) || e.status >= 500)) {
        setUncertain(true)
        setError('结果待核实。可按原标识核实提交；若关闭或刷新，请先查询流水，切勿重新发起。')
      } else if (e instanceof ApiError && e.status === 409) {
        edit(); setUncertain(false)
        setError('预览已过期、账户状态变化或提交冲突。请先核实流水，刷新后重新预览。')
      } else setError('操作未确认，请核对账户、权限、金额和原因，确认流水后再操作。')
    } finally { lock.current = false; setBusy(false) }
  }
  return <Modal open title={`${labels[action]}${p ? ' · 确认预览' : ''}`} width={560} onCancel={close}
    maskClosable={false} closable={!busy} keyboard={!busy} footer={<div className={s.end}>
      <Button disabled={busy} onClick={p && !uncertain ? edit : close}>{p && !uncertain ? '返回修改' : '关闭'}</Button>
      <Button loading={busy} type="primary" danger={!!p?.negative} disabled={p?.negative && !risk} onClick={submit}>
        {uncertain ? '按原标识核实' : p ? '确认记账' : '预览变动'}</Button>
    </div>}>
    <div className={s.stack}>
      <div><strong>{customer.name} · {customer.status==='active' ? '启用' : '停用'}</strong><small>客户 ID：{customer.customer_id}</small></div>
      {customer.status==='disabled' && <Alert type="warning" showIcon message="客户已停用，调账不会恢复调用权限。" />}
      {original && <div>原流水 · {types[original.entry_type]} {signed(original.amount)} 元<small>{original.id}</small>全额反向追加一次，不修改原记录，不退款。</div>}
      {action==='credit' && <small>人工入账不是模拟充值，不生成订单。</small>}
      {!p ? <>
        {!original && <label>金额（元）<Input value={amount} disabled={busy} autoComplete="off" inputMode="decimal" onChange={e=>setAmount(e.target.value)} placeholder="正数，最多 6 位小数" /></label>}
        <label>操作原因<Input disabled={busy} value={note} onChange={e=>setNote(e.target.value)} autoComplete="off" placeholder="必填，1～200 字符，不含凭据" /></label>
      </> : <>
        <strong className={s.delta}>{p.delta.startsWith('-') ? '扣减' : '增加'} {signed(p.delta)} 元</strong>
        <table className={s.compare}><thead><tr><th>元</th><th>变动前</th><th>预计变动后</th></tr></thead>
          <tbody><tr><th>余额</th><td>{p.balance}</td><td>{p.balance_after}</td></tr>
            <tr><th>冻结</th><td>{p.reserved}</td><td>{p.reserved}</td></tr>
            <tr><th>可用</th><td>{p.available}</td><td>{p.available_after}</td></tr></tbody></table>
        <p>操作原因：{reason}</p>
        {p.negative && <><Alert type="warning" showIcon message="余额或可用余额将为负，后续请求可能因余额不足被拒。冻结不变，在途请求不受影响。" />
          <Checkbox checked={risk} disabled={busy || uncertain} onChange={e=>setRisk(e.target.checked)}>已核对负数差额，确认承担风险</Checkbox></>}
      </>}
      {error && <Alert type="error" showIcon message={error} />}
    </div>
  </Modal>
}
