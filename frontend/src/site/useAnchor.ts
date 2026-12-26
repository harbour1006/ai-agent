import { useLayoutEffect } from 'react'
import { useLocation } from 'react-router-dom'

// Run after the lazy page (and therefore its heading) has mounted.
export function useAnchor() {
  const { hash, key } = useLocation()
  useLayoutEffect(() => {
    const section = /^#[a-z-]+$/.test(hash) && document.getElementById(hash.slice(1))
    if (section) {
      section.focus({ preventScroll: true })
      section.scrollIntoView()
    } else if (window.scrollY) window.scrollTo(0, 0)
  }, [hash, key])
}
