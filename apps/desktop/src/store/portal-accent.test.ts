// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { isSharedPreferenceKey } from '@/lib/ui-preferences/keys'

import { $shellChoice } from './shell-variant'

/** One page load: the store reads what this browser kept. */
async function load() {
  vi.resetModules()

  return import('./portal-accent')
}

beforeEach(() => {
  window.localStorage.clear()
  $shellChoice.set(true)
})

afterEach(() => {
  delete document.documentElement.dataset.portalAccent
})

describe('the redesign’s accent', () => {
  it('starts on the blue, paints a pick on <html> at once, and keeps it for the next visit', async () => {
    const first = await load()
    const stop = first.installPortalAccentAttribute()
    expect(document.documentElement.dataset.portalAccent).toBeUndefined()

    first.pickPortalAccent('violet')
    expect(document.documentElement.dataset.portalAccent).toBe('violet')
    stop()

    const second = await load()
    second.installPortalAccentAttribute()
    expect(second.$portalAccent.get()).toBe('violet')

    second.pickPortalAccent('blue')
    expect(document.documentElement.dataset.portalAccent).toBeUndefined()
  })

  it('is saved where the light / dark mode is: a machine-level preference that moves with the account', async () => {
    const { PORTAL_ACCENT_KEY } = await load()

    expect(isSharedPreferenceKey(PORTAL_ACCENT_KEY)).toBe(true)
    expect(isSharedPreferenceKey('thor-desktop-mode-v1')).toBe(true)
  })

  it('reads a damaged stored value as the blue', async () => {
    window.localStorage.setItem('thor.desktop.portalAccent.v1', 'chartreuse')

    expect((await load()).$portalAccent.get()).toBe('blue')
  })

})
