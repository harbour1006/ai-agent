import { useState } from 'react'
import { Button, Modal, Tag } from 'antd'
import { Link } from 'react-router-dom'
import { useRead, type Usage } from './consoleApi'
import { Choice, Field, KeyPicker, List, Read } from './ConsoleUI'
import { time } from './insightUi'
import s from './Console.module.css'

const outcomes: Record<string,string> = {completed: '已完成', client_disconnected: '客户端断开', queue_timeout: '排队超时', key_revoked: 'Key 已吊销', route_changed: '模型状态变化', timeout: '请求超时', failed: '请求失败'}
const sources: Record<string,string> = {upstream: '模型返回', estimated: '估算', none: '未知'}
const states = {charged: '已扣费', reversed: '已冲正', free: '零收费', pending: '待结算', unknown: '无法核验'}
const tokens = (u: Usage, value: number | null) => u.usage_source === 'none' ? '未知' : value ?? '未知'
function Detail({id, close}: {id: string; close: () => void}) {
  const query = useRead<Usage>(`usage/${id}`)
  return <Modal open title="请求与消费详情" footer={<Button onClick={close}>关闭</Button>} onCancel={close}>
    <Read query={query}>{u => <div className={s.stack}>
      <strong>{u.model} · {u.stream ? '流式' : '非流式'} · {outcomes[u.outcome] || '未知'}</strong>
      <p>网关请求 ID：{u.request_id}</p><p>Key：{u.key_name || '未知'} · {u.key_id}</p>
      <p>发起 {time(u.started_at)} · 结束 {time(u.finished_at)}</p>
      <p>用量来源：{sources[u.usage_source] || '未知'}</p>
      <p>输入 {tokens(u, u.prompt_tokens)}（含缓存 {tokens(u, u.cached_tokens)}）<br />输出 {tokens(u, u.completion_tokens)}（含思考 {tokens(u, u.reasoning_tokens)}）</p>
      <p>计价金额（元）：{u.amount ?? '未知'}</p>
      <p>{states[u.settlement]} · 原扣费（元）：{u.charged ?? '未知'} · 冲正（元）：{u.reversed ?? '未知'}</p>
      <Link to={`/console/funds?request_id=${encodeURIComponent(u.request_id)}`}>按请求 ID 查看入账时间与流水</Link>
    </div>}</Read>
  </Modal>
}
export function UsageRows({items}: {items: Usage[]}) {
  const [id, setId] = useState('')
  return <>
    <div className={s.scroll}><table><thead><tr>
      {['发起时间','模型 / Key','结果','输入 / 缓存','输出 / 思考','来源','计价（元）','原扣费（元）','结算'].map(x => <th key={x}>{x}</th>)}
    </tr></thead><tbody>{items.map(u => <tr key={u.id}>
      <td><Button type="link" onClick={() => setId(u.id)}>{time(u.started_at)}</Button></td>
      <td>{u.model}<br /><small>{u.key_name || '未知'}</small></td>
      <td>{outcomes[u.outcome] || '未知'} · {u.stream ? '流式' : '非流式'}</td>
      <td>{tokens(u, u.prompt_tokens)} / {tokens(u, u.cached_tokens)}</td><td>{tokens(u, u.completion_tokens)} / {tokens(u, u.reasoning_tokens)}</td>
      <td>{sources[u.usage_source] || '未知'}</td><td>{u.amount ?? '未知'}</td><td>{u.charged ?? '未知'}</td><td><Tag>{states[u.settlement]}</Tag></td>
    </tr>)}</tbody></table></div>
    {id && <Detail id={id} close={() => setId('')} />}
  </>
}
export function History() {
  return <>
    <p>点击发起时间查看详情。缓存、思考分别包含在输入、输出 token 中。计价金额不等于实扣；净消费按入账日统计，扣费与冲正可能跨日。</p>
    <List<Usage> resource="usage" fields={<>
      <KeyPicker /><Field name="model" label="模型 ID（含历史）" /><Choice name="outcome" label="结果" options={outcomes} />
      <Choice name="stream" label="调用方式" options={{true:'流式',false:'非流式'}} /><Field name="request_id" label="网关请求 ID" />
    </>}>{items => <UsageRows items={items} />}</List>
  </>
}
