import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { names } from './modelNames'
import { useAnchor } from './useAnchor'
import site from './Site.module.css'
import s from './Models.module.css'

const families = ['DeepSeek', 'Qwen', 'GLM', 'MiniMax', 'Kimi', 'Hy', 'JIUTIAN', 'HappyWan', 'HappyHorse', 'Fun-ASR', 'CosyVoice', 'BGE']
const uses: [RegExp, string][] = [
  [/-ASR\b/, '语音识别'], [/-TTS\b/, '语音合成'], [/-Image\b/, '图像'],
  [/-(Video|[IRT]2V)\b/, '视频'], [/-(LiveTranslate|MT)\b/, '翻译'],
  [/-reranker-/, '重排'], [/-chat\b/i, '对话'],
]
const models = names.map(name => {
  const stem = name.replace(/^AITC-/, '').toLowerCase()
  const family = families.find(f => stem.startsWith(f.toLowerCase())) ?? '其他'
  const usage = uses.find(([pattern]) => pattern.test(name))?.[1] ?? '未分类'
  return { name, family, usage }
})
const pageSize = 12
const all = '全部'

function Filter({ label, options, value, change }: {
  label: string; options: string[]; value: string; change: (option: string) => void
}) {
  const choices = [all, ...options]
  return <div className={s.filter} role="group" aria-label={label}>
    <span>{label}</span>
    <div>{choices.map(option => <button key={option} aria-pressed={option === value}
      onClick={() => change(option)}>{option}</button>)}</div>
    <select aria-label={label} value={value} onChange={e => change(e.target.value)}>
      {choices.map(option => <option key={option}>{option}</option>)}
    </select>
  </div>
}

function Card({ model: { name, family, usage } }: { model: typeof models[number] }) {
  const [feedback, setFeedback] = useState('')
  async function copy() {
    setFeedback('')
    try {
      await navigator.clipboard.writeText(name)
      setFeedback('已复制')
    } catch { setFeedback('复制失败，请手动选择名称') }
  }
  const index = families.indexOf(family) + 1
  const petals = 3 + index % 5
  return <article>
    <div className={s.identity}>
      <svg aria-hidden="true" viewBox="-24 -24 48 48" style={{ color: `hsl(${[208,218,258,191,343,232,170][index % 7]} 78% 47%)` }}>
        {Array.from({ length: petals }, (_, i) => <rect key={i} transform={`rotate(${360 * i / petals})`}
          x="-2" y="-20" width="12" height="20" rx={index % 2 ? 6 : 2} fill="currentColor" opacity=".78" />)}
      </svg>
      <h2>{name}</h2>
    </div>
    <div className={s.meta}><span>{family}</span>{usage !== '未分类' && <span>{usage}</span>}
      <button aria-label={`复制名称 ${name}`} onClick={copy}>
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
          <rect x="5" y="5" width="9" height="9" rx="2"/><path d="M2 10V4Q2 2 4 2H10"/>
        </svg>复制名称
      </button>
    </div>
    <small role="status">{feedback}</small>
  </article>
}

export default function Models() {
  useAnchor()
  const [query, setQuery] = useState('')
  const [family, setFamily] = useState(all)
  const [usage, setUsage] = useState(all)
  const [page, setPage] = useState(1)
  const search = useRef<HTMLInputElement>(null)
  const results = useRef<HTMLDivElement>(null)
  const term = query.trim().toLowerCase()
  const matches = models.filter(m => m.name.toLowerCase().includes(term)
    && (family === all || family === m.family) && (usage === all || usage === m.usage))
  const pages = Math.ceil(matches.length / pageSize)
  function reset() {
    setQuery(''); setFamily(all); setUsage(all); setPage(1)
    search.current?.focus()
  }
  function turn(next: number) {
    setPage(next)
    results.current?.focus({ preventScroll: true })
    results.current?.scrollIntoView()
  }
  return <div className={s.square}><div className={site.wrap}>
    <h1>模型广场</h1>
    <p>以下为模型展示清单，不代表已接入或可调用。实际授权与售价请<Link to="/workspace">登录企业控制台</Link>查看。</p>
    <div className={s.panel}>
      <div className={s.search}>
        <label htmlFor="model-search">模型名称</label>
        <div><svg aria-hidden="true" width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6"><circle cx="8" cy="8" r="6"/><path d="m13 13 5 5"/></svg>
          <input ref={search} id="model-search" type="search" placeholder="搜索模型名称或版本" spellCheck={false} autoComplete="off"
            value={query} onChange={e => { setQuery(e.target.value); setPage(1) }} />
          {query && <button aria-label="清空搜索" onClick={() => { setQuery(''); setPage(1); search.current?.focus() }}>×</button>}
        </div>
      </div>
      <Filter label="模型系列" options={[...families, '其他']} value={family} change={v => { setFamily(v); setPage(1) }} />
      <Filter label="模型用途" options={[...uses.map(([, label]) => label), '未分类']} value={usage} change={v => { setUsage(v); setPage(1) }} />
    </div>
    <div ref={results} tabIndex={-1} className={s.results}>
      <span role="status">共 <b>{matches.length}</b> 个模型{pages > 1 && ` · 第 ${page} / ${pages} 页`}</span>
      <button onClick={reset}>重置筛选</button>
    </div>
    {matches.length ? <div className={s.grid}>
      {matches.slice((page - 1) * pageSize, page * pageSize).map(model => <Card key={model.name} model={model} />)}
    </div> : <div className={s.empty}>没有找到匹配的模型</div>}
    {pages > 1 && <nav aria-label="模型分页" className={s.pages}>
      <button disabled={page === 1} onClick={() => turn(page - 1)}>上一页</button>
      {Array.from({ length: pages }, (_, i) => <button key={i} aria-label={`第 ${i+1} 页`} aria-current={page === i+1 ? 'page' : undefined} onClick={() => turn(i+1)}>{i+1}</button>)}
      <button disabled={page === pages} onClick={() => turn(page + 1)}>下一页</button>
    </nav>}
  </div></div>
}
