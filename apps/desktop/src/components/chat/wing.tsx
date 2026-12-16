import { type RefObject, useEffect, useRef } from 'react'

import { BrandMark } from '@/components/brand-mark'
import { cn } from '@/lib/utils'

// How far the pointer can pull the bolt layers, as a share of the hero's width.
const PULL = 0.006

/** Leans the lightning layers toward the pointer: its offset from the hero's centre, over
 *  half the window, sets `--bolt-pull-x/-y` for `.brand-wing` to apply. The hero sits in
 *  click-through chrome, so this listens on the window. */
function usePointerPull(ref: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const hero = ref.current

    if (!hero) {
      return
    }

    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')
    let frame = 0

    const rest = () => {
      cancelAnimationFrame(frame)
      delete hero.dataset.pulled
      hero.style.removeProperty('--bolt-pull-x')
      hero.style.removeProperty('--bolt-pull-y')
    }

    const move = ({ clientX, clientY }: PointerEvent) => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        const box = hero.getBoundingClientRect()
        const reach = box.width * PULL
        const lean = (offset: number, span: number) => Math.max(-1, Math.min(1, offset / (span / 2))) * reach

        hero.dataset.pulled = ''
        hero.style.setProperty(
          '--bolt-pull-x',
          `${lean(clientX - box.left - box.width / 2, window.innerWidth).toFixed(2)}px`
        )
        hero.style.setProperty(
          '--bolt-pull-y',
          `${lean(clientY - box.top - box.height / 2, window.innerHeight).toFixed(2)}px`
        )
      })
    }

    const follow = () => {
      if (reduced?.matches) {
        window.removeEventListener('pointermove', move)
        rest()
      } else {
        window.addEventListener('pointermove', move, { passive: true })
      }
    }

    follow()
    reduced?.addEventListener('change', follow)
    document.documentElement.addEventListener('pointerleave', rest)

    return () => {
      reduced?.removeEventListener('change', follow)
      window.removeEventListener('pointermove', move)
      document.documentElement.removeEventListener('pointerleave', rest)
      rest()
    }
  }, [ref])
}

/**
 * Thor's empty-chat hero: the hammer mark over gold lightning geometry on forge
 * black. The drawing lives in `.brand-wing` (styles.css); the bolt layers lean
 * with the pointer. The export name stays for its callers.
 */
export function Wing({ className }: { className?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  usePointerPull(ref)

  return (
    <div aria-label="Thor Agent" className={cn('brand-wing', className)} ref={ref} role="img">
      <span aria-hidden className="brand-bolt brand-bolt-back" />
      <span aria-hidden className="brand-bolt brand-bolt-front" />
      <BrandMark aria-hidden className="brand-wing-mark" />
    </div>
  )
}
