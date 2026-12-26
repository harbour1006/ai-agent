import { useState } from 'react'
import { Link } from 'react-router-dom'
import Gateway from './Gateway'
import { useAnchor } from './useAnchor'
import s from './Site.module.css'

const tasks = [
  ['企业开通', '从获取邀请到激活企业账号', '/docs/access', 'M5 28V7h16v21M9 12h8m-8 5h8m-13 11h25m-8-14h6v14M11 28v-6h4v6'],
  ['开发者接入', '用 curl 或 Python 发起首次调用', '/docs', 'M10 9 3 16l7 7m12-14 7 7-7 7M19 5l-6 22'],
  ['费用核对', '了解用量、预扣与实际消费', '/pricing', 'M6 4h20v24l-5-3-5 3-5-3-5 3ZM11 9l5 5 5-5m-10 6h10m-10 4h10m-5-5v8'],
]
const features = [
  ['统一 API 接入', '通过同一个对话接口获取完整回复，或按事件接收流式输出。'],
  ['模型与密钥授权', '查看企业已获授权的模型，按权限为不同应用签发或吊销虚拟 Key。'],
  ['企业共享限额', '同一企业的多把 Key 共享企业调用限额，便于团队管理使用规模。'],
  ['用量与消费查询', '按请求核对输入、缓存命中和输出用量，查看企业余额及资金流水。'],
]
const scenes = [
  ['客服辅助', '为客服人员起草答复', '工单摘要', '回复草稿', '将脱敏后的问题和已核实的业务规则交给模型，生成可供客服修改的答复。', '发送前，由客服确认政策、订单状态和具体承诺。'],
  ['内容创作', '把零散素材整理成初稿', '素材要点', '文章提纲', '在内容系统中提交已授权的素材要点、目标读者与格式要求，按段接收生成的提纲。', '发布前，编辑需核对事实、引用和版权。'],
  ['代码辅助', '为开发团队解释代码', '代码片段', '逻辑说明', '从开发工具的服务端提交允许分享的最小代码片段，获取逻辑说明和测试建议。', '先移除密钥与敏感数据，结果需经过代码评审和测试。'],
]

function Scenarios() {
  const [current, select] = useState(0)
  const [label, title, input, output, detail, caution] = scenes[current]
  return <section id="scenes" tabIndex={-1} className={s.band}>
    <div className={s.wrap}>
      <h2>应用场景</h2>
      <div className={s.tabs} role="tablist" aria-label="应用场景">
        {scenes.map(([text], i) => <button key={text} id={`scene-${i}`} role="tab" aria-selected={current === i} tabIndex={current === i ? 0 : -1} aria-controls="example" onClick={() => select(i)} onKeyDown={e => {
          const next = ({ ArrowRight: (i+1)%scenes.length, ArrowLeft: (i+scenes.length-1)%scenes.length, Home: 0, End: scenes.length-1 } as Record<string, number>)[e.key]
          if (next !== undefined) { e.preventDefault(); select(next); document.getElementById(`scene-${next}`)?.focus() }
        }}>{text}</button>)}
      </div>
      <div className={s.example} id="example" role="tabpanel" tabIndex={0} aria-labelledby={`scene-${current}`}>
        <div className={s.diagram} aria-hidden="true"><strong>{input}</strong><span>→</span><b>API</b><span>→</span><strong>{output}</strong></div>
        <div><small>{label} · 应用构想</small><h3>{title}</h3><p>{detail}</p><p>{caution}</p><Link to="/docs/api">查看对话接口 →</Link></div>
      </div>
    </div>
  </section>
}

export default function Home() {
  useAnchor()
  return <>
    <section className={s.hero}>
      <Gateway />
      <h1>企业模型 API <span>接入与用量管理</span></h1>
      <p>通过统一 API 调用授权模型，团队共享企业余额，<wbr />每笔用量与消费都可核对。</p>
      <div className={s.actions}><Link className={s.primary} to="/docs">快速接入 →</Link><Link className={s.outline} to="/workspace">登录控制台</Link><Link to="/pricing">模型与计费 ›</Link></div>
    </section>
    <div className={`${s.wrap} ${s.tasks}`}>
      {tasks.map(([title, info, to, path]) => <Link key={to} to={to}>
        <svg width="34" height="34" viewBox="0 0 32 32" aria-hidden="true"><path d={path} stroke="currentColor" fill="none" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>
        <div><h3>{title}</h3><p>{info}</p></div><span aria-hidden="true">→</span>
      </Link>)}
    </div>
    <section className={s.wrap} id="features" tabIndex={-1}><h2>产品能力</h2>
      <div className={s.features}>{features.map(([title, info], i) => <div key={title}><b>0{i+1}</b><h3>{title}</h3><p>{info}</p></div>)}</div>
    </section>
    <Scenarios />
    <section className={s.wrap}><h2>接入流程</h2>
      <ol className={s.steps}>{['获得邀请','激活账号','获取 Key','调用模型','查询用量'].map((step,i) => <li key={step}><b>{i+1}</b>{step}</li>)}</ol>
      <div className={s.actions}><Link to="/docs" className={s.primary}>查看快速开始 →</Link></div>
    </section>
    <section className={s.band}><div className={s.wrap}><h2>常见问题</h2>
      <details><summary>还没有账号，如何开通？</summary>目前采用邀请制，请联系所属服务方或单位经办人。<Link to="/docs/access">查看开通流程</Link></details>
      <details><summary>在哪里查看模型售价？</summary>服务方独立定价。企业账号登录后在「模型与售价」查看本企业授权与价格。<Link to="/pricing">了解计费规则</Link></details>
      <details><summary>Key 泄露了怎么办？</summary>立即吊销或联系管理员吊销，核对异常用量，再安全替换应用中的凭据。</details>
      <details><summary>余额不足或请求失败怎么办？</summary>先检查企业可用余额、模型授权和错误码。<Link to="/docs/api#errors">查看排查建议</Link></details>
    </div></section>
  </>
}
