import { useState } from 'react'
import { Link } from 'react-router-dom'
import s from './Guide.module.css'

const models = `curl '<BASE_URL>/models' \\
  -H 'Authorization: Bearer <API_KEY>'`

function request(python: boolean, stream: boolean) {
  if (!python) return `curl ${stream ? '-N ' : ''}'<BASE_URL>/chat/completions' \\
  -H 'Authorization: Bearer <API_KEY>' \\
  -H 'Content-Type: application/json' \\
  -d '{
    "model": "<MODEL_ID>",
    "messages": [{"role": "user", "content": "<MESSAGE>"}],
    "max_tokens": 512,
    "stream": ${stream}
  }'`
  return `from openai import OpenAI

client = OpenAI(base_url="<BASE_URL>", api_key="<API_KEY>", max_retries=0)
response = client.chat.completions.create(
    model="<MODEL_ID>",
    messages=[{"role": "user", "content": "<MESSAGE>"}],
    max_tokens=512,
    stream=${stream ? 'True' : 'False'},
)
${stream ? `usage = None
parts = []
for chunk in response:
    if chunk.usage is not None:
        usage = chunk.usage
    for choice in chunk.choices:
        if choice.delta.content:
            parts.append(choice.delta.content)
text = "".join(parts)` : `text = response.choices[0].message.content
usage = response.usage`}`
}

function Snippet({ text, label }: { text: string; label: string }) {
  const [status, set] = useState('')
  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
      set('已复制')
    } catch {
      set('复制失败，请手动选择代码')
    }
  }
  return <div className={s.snippet}>
    <div><span>{label}</span><span role="status">{status}</span><button onClick={copy} aria-label={`复制${label}`}>复制</button></div>
    <pre tabIndex={0} aria-label={label}><code>{text}</code></pre>
  </div>
}

const errors = [
  ['400', '请求格式或参数错误', '检查 JSON、messages 和 max_tokens。'],
  ['401', '凭据无效或已失效', '检查 Bearer 格式与虚拟 Key 状态，不要使用网页登录密码。'],
  ['402', '可用余额不足（insufficient_quota）', '核对可用余额、冻结和输出上限，联系所属服务方。'],
  ['403', '权限不足', '检查模型白名单或对应操作的独立授权。'],
  ['404', '路径或模型不存在', '检查 /v1 是否重复，重新查询模型 ID。'],
  ['429', '频率、并发或排队受限', '减少并发，检查 Key 及企业共享限额；若有 Retry-After，至少等待指定秒数。'],
  ['500', '服务内部错误', '保留网关请求编号，先核对用量再联系服务方。'],
  ['502', '连接或响应异常', '检查调用结果，持续出现时联系服务方。'],
  ['503', '服务暂不可用', '向服务方确认服务状态，无需反复更换 Key。'],
  ['504', '服务响应超时', '先核对用量，评估是否可缩短输入或输出。'],
]

export default function ApiReference() {
  const [python, language] = useState(false)
  const [stream, mode] = useState(false)
  const example = request(python, stream)
  return <>
    <p>仅介绍已验证的 OpenAI 兼容接口。示例为占位模板，复制不会执行请求。使用服务方提供的 <code>{'<BASE_URL>'}</code>，其中已包含 <code>/v1</code>，末尾不带斜杠。</p>
    <p className={s.note}>在服务端安全注入虚拟 Key 替代 <code>{'<API_KEY>'}</code>。不要将真实凭据粘贴到网页、源码或命令历史中。消息内容应由应用安全编码，避免直接拼接字符串。</p>
    <h2 id="models" tabIndex={-1}>查询可用模型</h2>
    <p><code>GET {'<BASE_URL>'}/models</code> · 使用同一把 Key，读取返回的 <code>data</code> 列表中允许调用的 <code>id</code>，用于替换 <code>{'<MODEL_ID>'}</code>。列表为空时请核实授权。</p>
    <Snippet text={models} label="模型列表" />
    <h2 id="chat" tabIndex={-1}>对话请求</h2>
    <p><code>POST {'<BASE_URL>'}/chat/completions</code> · 使用 Bearer 鉴权，正文为 JSON。Python 示例使用 OpenAI SDK 3.60.0，关闭自动重试。</p>
    <div className={s.switches}>
      <div role="group" aria-label="示例语言"><button aria-pressed={!python} onClick={() => language(false)}>curl</button><button aria-pressed={python} onClick={() => language(true)}>Python</button></div>
      <div role="group" aria-label="响应方式"><button aria-pressed={!stream} onClick={() => mode(false)}>非流式</button><button aria-pressed={stream} onClick={() => mode(true)}>流式</button></div>
    </div>
    <Snippet key={example} text={example} label="对话示例" />
    <dl>
      <dt>model</dt><dd>从当前 Key 的可用模型中选择，不根据响应名称猜测。</dd>
      <dt>messages</dt><dd>非空消息数组。建议仅首条使用可选的 system 角色，最后一条为 user。将 {'<MESSAGE>'} 替换为消息文本。</dd>
      <dt>max_tokens</dt><dd>正整数，限制输出（含思考），也影响预扣。示例值并非默认值，省略时采用模型配置的默认上限。</dd>
      <dt>stream</dt><dd>false 获取完整 JSON；true 按 SSE 事件读取，curl 使用 -N 关闭输出缓冲。</dd>
    </dl>
    <h2 id="response" tabIndex={-1}>解析响应</h2>
    <p><strong>非流式：</strong>读取 <code>choices[0].message.content</code> 和 <code>usage</code>。如果 <code>finish_reason</code> 为 length，输出可能在思考阶段达到上限，正文可能为空。</p>
    <p><strong>流式：</strong>按空行分隔事件，逐个处理 <code>data:</code> 中的 JSON，读取 <code>choices[].delta.content</code>。即使已有结束原因，该块仍可能有正文。继续读取到 <code>data: [DONE]</code>，遇错误或提前结束按中断处理。</p>
    <p>用量可能逐块累计，也可能仅在末尾的 <code>choices: []</code> 事件中出现。只保留最后一个带 usage 的块，切勿相加或直接访问空数组首项。</p>
    <p><code>prompt_tokens</code> 包含缓存命中量，<code>completion_tokens</code> 已含思考量。思考内容可能在 <code>reasoning_content</code> 中，与正文分开。<Link to="/pricing">查看计费规则</Link></p>
    <h2 id="errors" tabIndex={-1}>错误码与重试</h2>
    <p>读取 <code>error.message</code>、<code>error.type</code> 和 <code>error.code</code>。排查时提供时间、状态码与网关响应头 <code>x-request-id</code>（如有），不要发送密钥或消息正文。</p>
    <div className={s.table} role="region" aria-label="状态码说明" tabIndex={0}><table>
      <thead><tr><th>HTTP</th><th>含义</th><th>处理建议</th></tr></thead>
      <tbody>{errors.map(([code, meaning, fix]) => <tr key={code}><th scope="row">{code}</th><td>{meaning}</td><td>{fix}</td></tr>)}</tbody>
    </table></div>
    <p>仅在尚未收到输出、确认可以重发时，对临时错误限次退避重试。已经收到流式输出后不要自动重试，重新请求可能产生新的费用。<Link to="/pricing#interrupt">中断费用说明 →</Link></p>
  </>
}
