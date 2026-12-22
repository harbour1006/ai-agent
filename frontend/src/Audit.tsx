import { useEffect, useState, type FormEvent } from 'react'
import { Alert, Button, Empty, Pagination, Result, Spin, Tag } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'
import { api, type User } from './api'
import {
  actionLabels, auditResultLabels, auditSourceLabels, DetailEntries, errorText,
  isFinancial, label, RangeControls, time, useRange,
} from './insightUi'
import s from './Insights.module.css'

type AuditItem = {
  id: string; created_at: string; operator: string; action: string; object_type: string
  object_id: string; result: string; source: 'web' | 'cli' | null; details: Record<string, unknown>
}
type AuditPage = {
  items: AuditItem[]; total: number; page: number; page_size: number; date_from: string; date_to: string
}
const pageSize = 20
const resultColors: Record<string, string> = { success: 'green', completed: 'green', failure: 'red', failed: 'red', incomplete: 'orange' }

function AuditView({ user }: { user: User }) {
  const range = useRange('近 7 天')
  const [page, setPage] = useState(1)
  const [filters, setFilters] = useState<Record<string, string>>({})
  useEffect(() => { setPage(1) }, [range.from, range.to])
  const query = new URLSearchParams({ date_from: range.from, date_to: range.to, page: String(page), page_size: String(pageSize) })
  for (const [key, value] of Object.entries(filters)) if (value) query.set(key, value)
  const list = useQuery({
    queryKey: ['operations', 'audit', user.id, user.role, range.from, range.to, page, filters],
    queryFn: () => api<AuditPage>(`/api/admin/audit?${query}`),
    enabled: !range.invalid, retry: false,
  })
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values: Record<string, string> = {}
    new FormData(event.currentTarget).forEach((value, key) => {
      const text = String(value).trim()
      if (text) values[key] = text
    })
    setFilters(values)
    setPage(1)
  }
  return <div className={s.page}>
    <div className={s.between}>
      <div><h1>审计查询</h1>
        <p>查询只追加的审计记录。网页与 CLI 来源分开标识；无来源的旧记录标为“未知/历史”，不推断来源。日期按北京时间自然日。</p>
      </div>
      <Button icon={<ReloadOutlined />} loading={list.isFetching} onClick={() => void list.refetch()}>刷新</Button>
    </div>
    <Alert showIcon type="info" message={user.role === 'finance'
      ? '财务管理员仅可查看财务相关审计动作（资金、订单/回调摘要、对账/复核、余额快照等）；未知动作不显示。'
      : '超级管理员可查看全部管理审计动作；详情仅返回白名单字段，不包含请求体、Cookie、Authorization 或密钥。'} />
    <section className={s.panel}>
      <div className={s.stack}>
        <RangeControls range={range} />
        <form className={s.filters} onSubmit={submit} onReset={() => { setFilters({}); setPage(1) }}>
          <label>动作<input name="action" maxLength={64} aria-label="动作" placeholder="如 reconcile.review" /></label>
          <label>对象类型<input name="object_type" maxLength={64} aria-label="对象类型" placeholder="如 finding / ledger_entry" /></label>
          <label>对象 ID<input name="object_id" maxLength={200} aria-label="对象 ID" placeholder="对象标识" /></label>
          <label>操作人<input name="operator" maxLength={200} aria-label="操作人" placeholder="操作人标识" /></label>
          <label>结果<input name="result" maxLength={32} aria-label="结果" placeholder="success / failure / completed" /></label>
          <Button htmlType="submit" type="primary" loading={list.isFetching}>查询</Button>
          <Button htmlType="reset">重置</Button>
        </form>
        {list.isSuccess && <small>{list.data.date_from} 至 {list.data.date_to} · 共 {list.data.total} 条 · 北京时间</small>}
      </div>
    </section>
    <section className={s.panel}>
      {range.invalid ? <Result status="warning" title="日期范围无效" subTitle="请选择截至今天的有效日期区间，最长 90 天（含首尾）。" />
        : list.isError ? <Result status="error" title="审计列表加载失败" subTitle={errorText(list.error)}
          extra={<Button onClick={() => void list.refetch()}>重试</Button>} />
        : list.isPending ? <div className={s.placeholder}><Spin /></div> : <>
          {!list.data.items.length ? <Empty className={s.placeholder} image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={Object.keys(filters).length ? '没有符合条件的审计记录' : '所选范围暂无审计记录'} /> :
            <div className={s.scroll} tabIndex={0}>
              <table className={s.wide} aria-label="审计列表">
                <thead><tr><th>时间（北京时间）</th><th>操作人</th><th>动作</th><th>对象类型 / ID</th><th>结果</th><th>来源</th><th>详情</th></tr></thead>
                <tbody>{list.data.items.map(item => <tr key={item.id}>
                  <td>{time(item.created_at)}</td>
                  <td><span className={s.mono}>{item.operator}</span></td>
                  <td>{actionLabels[item.action] || item.action}<small className={s.mono}>{item.action}</small></td>
                  <td>{item.object_type}<small className={s.mono}>{item.object_id}</small></td>
                  <td><Tag color={resultColors[item.result] ?? 'default'}>{label(auditResultLabels, item.result)}</Tag></td>
                  <td>{item.source ? label(auditSourceLabels, item.source) : <Tag>未知/历史</Tag>}</td>
                  <td><DetailEntries data={item.details} /></td>
                </tr>)}</tbody>
              </table>
            </div>}
          <div className={s.footer}>
            <span>共 {list.data.total} 条 · 只追加审计 · 不返回敏感原文或密钥</span>
            <Pagination current={list.data.page} pageSize={list.data.page_size} total={list.data.total}
              onChange={setPage} showSizeChanger={false} size="small" hideOnSinglePage showLessItems />
          </div>
        </>}
    </section>
  </div>
}

export default function Audit({ user }: { user: User }) {
  if (!isFinancial(user)) return <Result status="403" title="无访问权限" subTitle="仅超级管理员与财务管理员可查看审计记录。" />
  return <AuditView key={`${user.id}:${user.role}`} user={user} />
}
