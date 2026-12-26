import { Link } from 'react-router-dom'
import type { PublicPage } from '../Router'
import { useAnchor } from './useAnchor'
import ApiReference from './ApiReference'
import s from './Guide.module.css'

const contents = [
  ['/docs', '快速开始'], ['/docs/access', '如何开通'], ['/pricing', '模型与计费'], ['/docs/api', 'API 参考'],
  ['/docs/api#models', '查询可用模型'], ['/docs/api#chat', '对话请求'], ['/docs/api#response', '解析响应'], ['/docs/api#errors', '错误码与重试'],
]

function Pricing() {
  return <>
    <p className={s.note}>不同服务方独立定价，请登录查看本企业授权与售价。公开页面不提供统一报价，未列出价格不代表免费。</p>
    <h2>先确认模型与售价</h2>
    <p><Link to="/models">浏览模型广场</Link>可按名称查找版本。展示清单不代表已接入或可调用。</p>
    <p>用企业账号进入<Link to="/workspace">控制台</Link>，打开「模型与售价」。同一服务方对其企业采用统一售价，不同服务方即使模型名称相同，售价也可能不同。实际可调用范围还取决于所用 Key。</p>
    <h2>如何计算一次调用的费用？</h2>
    <p>单价单位为元 / 百万 Token。一次请求分三项计价，相加后再取整。</p>
    <dl>
      <dt>未命中输入</dt><dd>输入总量减去缓存命中量，按输入单价计费。</dd>
      <dt>缓存命中输入</dt><dd>命中量是输入的一部分，按缓存命中单价计费，不再按普通输入单价收费。</dd>
      <dt>输出</dt><dd>按输出单价计费。输出已包含思考 Token，不另加思考费。总 Token 仅用于统计。</dd>
    </dl>
    <p>请求预扣前锁定本次价格，后续调价不影响该笔。用量金额保留小数点后 8 位，实际入账逐笔四舍五入一次到微元（1 元 = 1,000,000 微元）。</p>
    <h2>为什么余额足够却提示可用余额不足？</h2>
    <p>企业向所属服务方预付，预付不等于消费。同一企业的多个账号共享余额，其他企业的余额相互独立。本机演示不支持真实收款。</p>
    <p>可用余额 = 账户余额 − 冻结金额。请求开始前，系统根据输入和输出上限估算所需金额，向上取整到微元后冻结。其他进行中的请求也可能占用余额。结算时释放对应冻结并按本次用量扣款，缺少用量时可能按估算结算并复核。</p>
    <h2 id="interrupt" tabIndex={-1}>中断是否收费？</h2>
    <ul><li>服务端流中断：本次不向企业收费。服务返回错误且没有用量时也不扣费。</li>
      <li>客户端收到任何输出前断开：本次不收费。</li>
      <li>客户端在流式输出中途断开：按已收到的用量计费；尚无用量时按估算计费，进入复核。</li></ul>
    <p>遇到中断请核对用量和资金流水，保留网关请求编号联系所属服务方。<Link to="/docs/api#errors">查看错误处理建议 →</Link></p>
  </>
}

function Access() {
  return <>
    <p className={s.note}>目前仅支持邀请开通。没有邀请时，请联系已有服务方或单位经办人，官网不接受注册申请。</p>
    <h2>谁负责开通？</h2>
    <p>平台管理服务方。所属服务方负责企业开户、模型授权、定价和企业服务。企业经办人确认使用范围与账号，按需申请登录邀请。</p>
    <h2>收到邀请后</h2>
    <p>核实来源后，通过一次性链接进入激活页并设置密码。普通企业邀请不需要首管核验码。服务方首位管理员需同时使用邀请链接和独立渠道交付的核验码。</p>
    <p>链接失效或需要重置密码时，联系所属管理员重新签发。不要转发链接、截图或核验码，不在公共文档中输入任何凭据。</p>
    <h2 id="key" tabIndex={-1}>获取与吊销虚拟 Key</h2>
    <ol><li>登录企业控制台，确认企业授权模型和限额。允许自助创建时，为应用选择必要的模型；没有权限时请联系所属管理员签发。</li>
      <li>创建时明文只显示一次。立即存入服务端密钥管理系统，禁止写入浏览器、源码、终端历史、日志或工单。</li>
      <li>遗失或泄露时，及时吊销旧 Key 或联系管理员处理，检查近期用量，并在应用服务端安全更换。</li></ol>
    <h2>能登录就能调用吗？</h2>
    <p>不能。网页使用登录会话，模型接口使用虚拟 Key，两者不能互换。企业和 Key 的模型授权都要满足，多发 Key 不会扩大企业共享限额。</p>
    <p>模型调用、Key 查询余额、Key 操作模拟订单分别授权。网页可查看企业余额，不代表 Key 有资金权限。模拟订单不构成正式支付服务。</p>
    <Link to="/docs">下一步：快速开始 →</Link>
  </>
}

function Start() {
  return <>
    <p>从获得邀请到首次调用，按以下顺序准备。示例仅说明接入方式，本页不会发送模型请求。</p>
    <ol className={s.steps}>
      <li><strong>获得邀请</strong>联系所属服务方或单位经办人。<Link to="/docs/access">了解开通条件</Link></li>
      <li><strong>激活企业账号</strong>使用一次性邀请链接设置密码，然后<Link to="/workspace">登录控制台</Link>。</li>
      <li><strong>查看模型</strong>在「模型与售价」核对企业授权与价格，向服务方确认接入地址。</li>
      <li><strong>获取虚拟 Key</strong>按权限创建或申请 Key，在应用服务端安全保管。<Link to="/docs/access#key">密钥管理建议</Link></li>
      <li><strong>核对可用余额</strong>确认余额扣除冻结后足以覆盖本次请求的预扣。<Link to="/pricing">了解计费规则</Link></li>
      <li><strong>发起请求</strong>先<Link to="/docs/api#models">查询 Key 可用模型</Link>，再使用返回的模型 ID 构建<Link to="/docs/api#chat">对话请求</Link>。</li>
      <li><strong>查询用量</strong>在企业工作区核对请求用量及资金流水。请求被准入检查拒绝时可能没有用量记录。<Link to="/docs/api#errors">排查错误</Link></li>
    </ol>
  </>
}

export default function Guide({ title, page }: { title: string; page: Exclude<PublicPage, '/' | '/models'> }) {
  useAnchor()
  return <div className={s.guide}>
    <nav aria-label="文档目录"><strong>接入文档</strong>{contents.map(([to, text]) => <Link key={to} to={to} aria-current={page === to ? 'page' : undefined}>{text}</Link>)}</nav>
    <article><h1>{title}</h1>
      {page === '/pricing' ? <Pricing /> : page === '/docs' ? <Start /> : page === '/docs/access' ? <Access /> : <ApiReference />}
    </article>
  </div>
}
