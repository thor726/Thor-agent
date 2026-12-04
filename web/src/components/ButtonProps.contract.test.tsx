// @vitest-environment jsdom

// Contract for the @thor/ui Button props the dashboard pages rely on.
//
// rc.13 Release CI (run 47231143019) failed `tsc -b` with 277 errors because
// the type tsc resolved for Button had lost the variant props — `size` x147,
// `ghost` x96, `outlined` x16, `destructive` x3 — while ~40 call sites still
// pass them. The committed dist type at the rc.13 tag already carries those
// props, so the tree itself was green; this file pins the contract in the
// program `tsc -b` checks, so a future drift of the resolved Button type
// fails the typecheck here first, loudly, instead of across 40+ pages.
// The runtime assertions below pin the same variants' rendered output.
// Deliberately NOT mocked: mocking the button module (as other web tests do)
// would hide exactly the drift this guards against.

import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, describe, expect, it } from 'vitest'

import { Button } from '@thor/ui/ui/components/button'

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let root: Root | null = null
let container: HTMLDivElement | null = null

function cleanup(): void {
  if (root) {
    act(() => {
      root?.unmount()
    })
    root = null
  }
  container?.remove()
  container = null
}

function renderButton(node: React.ReactNode): HTMLButtonElement {
  cleanup()
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
  act(() => {
    root?.render(node)
  })
  const button = container.querySelector('button')
  if (!button) throw new Error('Button did not render a <button>')
  return button
}

afterEach(() => {
  cleanup()
})

describe('Button variant contract (rc.13 tsc regression)', () => {
  it('keeps the boolean variant props the pages rely on', () => {
    const ghost = renderButton(<Button ghost>Ghost</Button>)
    expect(ghost.className).toContain('bg-transparent')
    expect(ghost.querySelector('.arc-border')).toBeNull()

    const outlined = renderButton(
      <Button outlined className="probe-outlined">
        Outlined
      </Button>
    )
    expect(outlined.className).toContain('bg-transparent')
    expect(outlined.className).toContain('text-midground')
    expect(outlined.className).toContain('probe-outlined')
    expect(outlined.querySelector('.arc-border')).not.toBeNull()

    const destructive = renderButton(<Button destructive>Delete</Button>)
    expect(destructive.className).toContain('bg-destructive')

    const ghostDestructive = renderButton(
      <Button ghost destructive>
        Remove
      </Button>
    )
    expect(ghostDestructive.className).toContain('bg-transparent')
    expect(ghostDestructive.className).toContain('text-destructive')

    const inverted = renderButton(<Button invert>Inverse</Button>)
    expect(inverted.className).toContain('bg-midground/15')
  })

  it('keeps the size scale and icon slots the pages rely on', () => {
    const sm = renderButton(<Button size="sm">Small</Button>)
    expect(sm.className).toContain('px-3')

    const icon = renderButton(
      <Button size="icon" aria-label="Close">
        X
      </Button>
    )
    expect(icon.className).toContain('aspect-square')

    const xs = renderButton(<Button size="xs" aria-label="Tiny">T</Button>)
    expect(xs.className).toContain('aspect-square')

    const slotted = renderButton(
      <Button
        prefix={<span data-testid="prefix-icon">+</span>}
        suffix={<span data-testid="suffix-icon">-</span>}
      >
        Slotted
      </Button>
    )
    expect(slotted.querySelector('[data-testid="prefix-icon"]')).not.toBeNull()
    expect(slotted.querySelector('[data-testid="suffix-icon"]')).not.toBeNull()

    const disabled = renderButton(<Button disabled>Off</Button>)
    expect(disabled.disabled).toBe(true)
  })
})
