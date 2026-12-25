import { useState } from 'react'
import { Alert, Button, Empty, Input, Pagination, Select, Spin, Tag } from 'antd'
import { PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type User } from './api'
import { CatalogEditor, type Change } from './CatalogEditor'
import s from './Catalog.module.css'

export type Prices = [string, string, string]
export type Version = { id: string; kind: 'sale' | 'cost'; version: number; prices: Prices; created_at: string; reason?: string }
type Impact = { explicit_keys?: number; wildcard_keys?: number }
export type Model = Impact & {
  id: string; name: string; published: boolean; default_max_tokens: number
  sale: Prices; cost?: Prices; upstream_model?: string; history: Version[]
}
export type Directory = {
  writable: boolean; revision: number; models: Model[]
  channel: Impact & { name: string; enabled: boolean; ready: boolean; account?: string; capacity?: number; limit?: number; upstream_model?: string }
}
type Props = { user: User; view: 'models' | 'prices' | 'channels'; label: string }
type Open = (change: Change) => void
const endpoint = '/api/admin/catalog'
const published = (m: Model) => <Tag color={m.published ? 'green' : undefined}>{m.published ? '已上架' : '已下架'}</Tag>
// SQLite may omit the offset from UTC timestamps.
const instant = (utc: string) => new Date(/(?:Z|[+-]\d\d:\d\d)$/i.test(utc) ? utc : `${utc}Z`)
const date = (utc: string) => instant(utc).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })

function Models({ models, open, admin }: { models: Model[]; open?: Open; admin: boolean }) {
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('all')
  const [page, setPage] = useState(1)
  const rows = models.filter(m => (status === 'all' || m.published === (status === 'on')) &&
    `${m.id} ${m.name}`.toLowerCase().includes(search.trim().toLowerCase()))
  const current = Math.min(page, Math.ceil(rows.length / 10) || 1)
  return <section className={s.panel}>
    <div className={s.bar}>
      <Input placeholder="搜索名称或对外 ID" aria-label="搜索模型" prefix={<SearchOutlined />} value={search} allowClear
        onChange={e => { setSearch(e.target.value); setPage(1) }} />
      <Select aria-label="上架状态" value={status} onChange={v => { setStatus(v); setPage(1) }}
        options={[{value:'all', label:'全部状态'}, {value:'on', label:'已上架'}, {value:'off', label:'已下架'}]} />
      {open && <Button type="primary" icon={<PlusOutlined />} onClick={() => open({ action:'create' })}>新建模型</Button>}
    </div>
    {!rows.length && <Empty description={models.length ? '没有符合条件的模型' : '暂无模型'} />}
    {rows.slice((current-1)*10, current*10).map(model => <article className={s.row} key={model.id}>
      <div className={s.identity}><strong>{model.name}</strong><small>{model.id}</small></div>
      {published(model)}
      <div><small>默认输出上限</small>{model.default_max_tokens} tokens</div>
      {admin && <div><small>上游模型</small>{model.upstream_model || '—'}</div>}
      {open && <div className={s.actions}>
        <Button onClick={() => open({action:'edit', model})}>编辑</Button>
        <Button danger={model.published} onClick={() => open({action:model.published ? 'unpublish' : 'publish', model})}>
          {model.published ? '下架' : '上架'}</Button>
      </div>}
    </article>)}
    <Pagination current={current} pageSize={10} total={rows.length} showSizeChanger={false} hideOnSinglePage onChange={setPage} />
  </section>
}

function Pricing({ models, open, dual }: { models: Model[]; open?: Open; dual: boolean }) {
  const [id, setId] = useState<string>()
  const model = models.find(m => m.id === id) ?? models[0]
  if (!model) return <Empty description="暂无模型" />
  const history = model.history.filter(v => dual || v.kind === 'sale').sort((a,b) => instant(b.created_at).getTime()-instant(a.created_at).getTime())
  return <>
    <section className={s.panel}>
      <div className={s.bar}>
        <Select aria-label="对外模型" showSearch optionFilterProp="label" value={model.id} onChange={setId}
          options={models.map(m => ({value:m.id, label:m.name === m.id ? m.id : `${m.name} · ${m.id}`}))} />
        {published(model)}
        {open && <Button type="primary" onClick={() => open({action:'prices', model})}>调整价格</Button>}
      </div>
      <table className={s.prices}>
        <caption>当前单价 · 元 / 百万 token</caption>
        <thead><tr><th>价格类型</th><th>输入</th><th>缓存命中</th><th>输出</th></tr></thead>
        <tbody><tr><th>售价</th>{model.sale.map((p,i) => <td key={i}>{p}</td>)}</tr>
          {dual && model.cost && <tr><th>成本</th>{model.cost.map((p,i) => <td key={i}>{p}</td>)}</tr>}
        </tbody>
      </table>
    </section>
    <section className={s.panel}>
      <h2>版本历史</h2><small>北京时间 · 输入 / 缓存命中 / 输出（元 / 百万 token）</small>
      {!history.length && <Empty description="暂无版本记录" />}
      {history.map(v => <article className={s.row} key={v.id}>
        <div><Tag color={v.kind === 'sale' ? 'blue' : 'purple'}>{v.kind === 'sale' ? '售价' : '成本'} v{v.version}</Tag><small>{date(v.created_at)}</small></div>
        <div className={s.identity}><strong>{v.prices.join(' / ')}</strong>{dual && v.reason && <small>{v.reason}</small>}</div>
        {open && <Button onClick={() => open({action:'restore', model, version:v})}>恢复此版</Button>}
      </article>)}
    </section>
  </>
}

function Channel({ data: {channel:c, models}, open, admin }: { data: Directory; open?: Open; admin: boolean }) {
  return <section className={s.panel}>
    <div className={s.bar}><h2>{c.name}</h2><Tag color={c.enabled ? 'green' : undefined}>{c.enabled ? '已启用' : '已停用'}</Tag>
      <Tag color={c.ready ? 'blue' : 'orange'}>{c.ready ? '配置就绪' : '配置未就绪'}</Tag>
      {open && <Button danger={c.enabled} onClick={() => open({action:c.enabled ? 'disable' : 'enable'})}>{c.enabled ? '停用渠道' : '启用渠道'}</Button>}
    </div>
    <small>仅展示配置状态，不代表实时健康状况。</small>
    {admin && <div className={s.row}>
      <div><small>账号别名</small>{c.account || '—'}</div><div><small>上游模型</small>{c.upstream_model || '—'}</div>
      <div><small>共享并发 / 服务器上限</small>{c.capacity ?? '—'} / {c.limit ?? '—'}</div>
      {open && <Button onClick={() => open({action:'capacity'})}>调整并发</Button>}
    </div>}
    <h2>关联模型</h2>
    {!models.length && <Empty description="暂无关联模型" />}
    {models.map(m => <div className={s.row} key={m.id}><span>{m.id}</span>{published(m)}{admin && <span>→ {m.upstream_model || '—'}</span>}</div>)}
  </section>
}

export default function Catalog({ user, view, label }: Props) {
  const client = useQueryClient()
  const query = useQuery({ queryKey:['catalog', user.id, user.tenant_id, user.role, user.directory_open], queryFn:({signal}) => api<Directory>(endpoint,undefined,{signal}) })
  const [draft, setDraft] = useState<{data: Directory; change: Change}>()
  const [notice, setNotice] = useState('')
  const admin = user.role === 'super_admin'
  const data = query.data
  const open: Open | undefined = admin && data?.writable ? change => { setNotice(''); setDraft({data, change}) } : undefined
  function refresh() {
    setDraft(undefined)
    void client.invalidateQueries({queryKey:['operations']})
    void client.invalidateQueries({queryKey:['catalog']})
  }
  return <div className={s.page}>
    <div className={s.bar}><h1>{label}</h1>
      {data && !query.isError && <small>修订 {data.revision}{!open && ' · 只读'}</small>}
      <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={refresh}>刷新目录</Button>
    </div>
    {user.directory_open && <Alert type="info" showIcon message="本租户测试目录 · 仅供本机假上游核价。发布不会为企业自动授权。" />}
    {notice && <Alert showIcon type="success" message={notice} />}
    {query.isPending ? <Spin tip="加载目录"><div /></Spin> : query.isError || !data ?
      <Alert type="error" showIcon message="无法读取配置，请刷新目录重试。" /> : <>
        {admin && !data.writable && <Alert type="info" message={user.directory_open ? "当前配置只读，请核对采购许可。" : "当前配置只读，切换到数据库管理后才能修改。"} />}
        {view !== 'channels' && (!data.channel.enabled || !data.channel.ready) && <Alert type="warning" message="渠道不可用，已上架模型暂不能调用。" />}
        {view === 'models' && <Models models={data.models} open={open} admin={admin} />}
        {view === 'prices' && <Pricing models={data.models} open={open} dual={admin || user.role === 'finance'} />}
        {view === 'channels' && <Channel data={data} open={open} admin={admin} />}
      </>}
    {draft && open && !query.isError && <CatalogEditor exercise={user.directory_open} {...draft} endpoint={endpoint} close={() => setDraft(undefined)}
      done={message => { setNotice(message); refresh() }} />}
  </div>
}
