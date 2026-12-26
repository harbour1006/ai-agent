import { lazy, Suspense, useState } from 'react'
import { useLocation } from 'react-router-dom'

const Workspace = lazy(() => import('./Workspace'))
const Site = lazy(() => import('./site/Site'))
const pages = ['/', '/models', '/pricing', '/docs', '/docs/access', '/docs/api'] as const
export type PublicPage = typeof pages[number]

export default function Router({ initialToken }: { initialToken?: string }) {
  const { pathname } = useLocation()
  const [token, clear] = useState(initialToken)
  if (token && pathname !== '/activate' && pathname !== '/reset-password') clear(undefined)
  const page = pages.find(path => path === pathname)
  return <Suspense key={page ?? 'private'} fallback={<p role="status">正在加载…</p>}>
    {page ? <Site key={page} page={page} /> : <Workspace initialToken={token} />}
  </Suspense>
}
