import { afterEach, describe, expect, it , vi } from 'vitest'

// The redesign only renders while the shell resolves to it. The release kill
// switch is off until the redesign ships, so pin the released resolution here;
// the unreleased default is covered by store/shell-variant.test.ts.
vi.mock('@thor/shared', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PORTAL_SHELL_RELEASE_ENABLED: true
}))


import { setInterfaceMode } from './interface-mode'
import { $portalStatusBarOpen, setPortalStatusBarOpen } from './portal-status-bar'
import { setPortalPreferred } from './shell-variant'

describe('the redesign’s status bar', () => {
  afterEach(() => {
    setInterfaceMode('advanced')
    setPortalStatusBarOpen(true)
    setPortalPreferred(false)
  })

  it('is open in the redesigned shell with developer chrome, until collapsed', () => {
    setInterfaceMode('advanced')
    setPortalPreferred(false)
    expect($portalStatusBarOpen.get()).toBe(false)

    setPortalPreferred(true)
    expect($portalStatusBarOpen.get()).toBe(true)

    setPortalStatusBarOpen(false)
    expect($portalStatusBarOpen.get()).toBe(false)
  })

  it('rests collapsed in Simple, where opening it never rewrites the advanced choice', () => {
    setPortalPreferred(true)
    setPortalStatusBarOpen(false)
    setInterfaceMode('simple')
    expect($portalStatusBarOpen.get()).toBe(false)

    setPortalStatusBarOpen(true)
    expect($portalStatusBarOpen.get()).toBe(true)

    setInterfaceMode('advanced')
    expect($portalStatusBarOpen.get()).toBe(false)
  })
})
