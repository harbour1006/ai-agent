import { lazy, Suspense, useLayoutEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Brand, name } from '../Brand'
import type { PublicPage } from '../Router'
import s from './Site.module.css'

const Home = lazy(() => import('./Home'))
const Guide = lazy(() => import('./Guide'))
const Models = lazy(() => import('./Models'))
const titles = {
  '/': ['首页', '了解企业模型 API、模型授权与企业用量管理。'],
  '/models': ['模型广场', '按名称、系列和用途浏览模型展示清单。'],
  '/pricing': ['模型与计费', '了解计价单位、预扣与实际消费的区别。'],
  '/docs': ['快速开始', '从企业邀请到核对首次调用用量。'],
  '/docs/access': ['如何开通', '了解邀请激活与企业密钥管理。'],
  '/docs/api': ['API 参考', '查看模型列表、对话请求、流式响应和错误码。'],
}
const nav = [['/', '首页'], ['/#features', '产品能力'], ['/#scenes', '应用场景'], ['/models', '模型广场'], ['/pricing', '模型与计费'], ['/docs', '接入文档']]

export default function Site({ page }: { page: PublicPage }) {
  const [open, toggle] = useState(false)
  const menu = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => {
    document.title = `${titles[page][0]} · ${name}`
    const meta = document.createElement('meta')
    meta.name = 'description'
    meta.content = titles[page][1]
    document.head.append(meta)
    return () => { document.title = name; meta.remove() }
  }, [page])
  return <div className={s.site}>
    <a className={s.skip} href="#main">跳到正文</a>
    <header onKeyDown={e => { if (e.key === 'Escape' && open) { toggle(false); menu.current?.focus() } }}
      onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) toggle(false) }}>
      <div className={s.wrap}>
        <Link to="/" onClick={() => window.scrollTo(0, 0)}><Brand /></Link>
        <button ref={menu} className={s.menu} aria-expanded={open} aria-controls="menu" aria-label="导航菜单" onClick={() => toggle(!open)}>{open ? '×' : '☰'}</button>
        <nav id="menu" className={open ? s.open : ''} aria-label="主导航">
          {nav.map(([to, text]) => <Link key={to} to={to} onClick={() => { toggle(false); if (to === page) window.scrollTo(0, 0) }} aria-current={(to === page || (to === '/docs' && page.startsWith('/docs/'))) ? 'page' : undefined}>{text}</Link>)}
        </nav>
        <Link className={s.primary} to="/workspace">登录控制台</Link>
      </div>
    </header>
    <main id="main" tabIndex={-1}><Suspense fallback={<p role="status">正在加载…</p>}>
      {page === '/' ? <Home /> : page === '/models' ? <Models /> : <Guide page={page} title={titles[page][0]} />}
    </Suspense></main>
    <footer><div className={s.wrap}><Brand /><Link to="/docs/access">如何开通</Link><Link to="/pricing">模型与计费</Link><Link to="/docs/api">API 参考</Link><span>本机演示 · 暂不对外销售</span></div></footer>
  </div>
}
