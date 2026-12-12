// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'

// Cold launches must re-evaluate persisted state; a static import would reuse
// the first launch's singleton and cannot exercise this module-loading boundary.
//
// The release kill switch (PORTAL_SHELL_RELEASE_ENABLED) is off until the
// redesign is complete, so these launches pin the unreleased behaviour:
// classic by default, stored opt-in ignored, `?shell=redesign` as the local
// preview escape hatch. The released resolution is covered through the pure
// resolvePortalPreferred/rendersPortalShell helpers with `enabled` explicit.

const shellKey = 'thor.desktop.agentShell.v1'
const paintedShell = () => document.documentElement.getAttribute('data-shell')

let uninstall: (() => void) | undefined

async function launch(search = '') {
  uninstall?.()
  vi.resetModules()
  window.history.replaceState(null, '', `/${search}`)
  const shell = await import('./shell-variant')
  uninstall = shell.installShellAttribute()

  return shell
}

afterEach(() => {
  uninstall?.()
  uninstall = undefined
  localStorage.removeItem(shellKey)
  window.history.replaceState(null, '', '/')
  delete document.documentElement.dataset.shell
  vi.resetModules()
})

it('boots classic with no stored choice while the kill switch is off', async () => {
  const { $portalPreferred, $portalShell, PORTAL_SHELL_RELEASE_ENABLED } = await launch()
  expect(PORTAL_SHELL_RELEASE_ENABLED).toBe(false)
  expect($portalPreferred.get()).toBe(false)
  expect($portalShell.get()).toBe(false)
  expect(paintedShell()).toBeNull()
})

it('ignores a stored opt-in while the kill switch is off, but keeps it stored', async () => {
  localStorage.setItem(shellKey, 'true')
  const { $portalPreferred, $portalShell } = await launch()
  expect($portalPreferred.get()).toBe(false)
  expect($portalShell.get()).toBe(false)
  expect(paintedShell()).toBeNull()
  expect(localStorage.getItem(shellKey)).toBe('true')
})

it('persists an explicit choice across launches without releasing the shell', async () => {
  const first = await launch()
  first.setPortalPreferred(true)
  expect(localStorage.getItem(shellKey)).toBe('true')
  expect(first.$portalShell.get()).toBe(false)

  const next = await launch()
  expect(next.$shellChoice.get()).toBe(true)
  next.setPortalPreferred(false)
  expect(localStorage.getItem(shellKey)).toBe('false')

  const restored = await launch()
  expect(restored.$shellChoice.get()).toBe(false)
})

it('forces classic for this load with ?shell=classic without overwriting the stored choice', async () => {
  localStorage.setItem(shellKey, 'true')
  const forced = await launch('?shell=classic')
  expect(forced.$portalPreferred.get()).toBe(false)
  expect(forced.$portalShell.get()).toBe(false)
  expect(paintedShell()).toBeNull()
  expect(localStorage.getItem(shellKey)).toBe('true')
})

it('previews the redesign with ?shell=redesign without overwriting a stored rollback', async () => {
  localStorage.setItem(shellKey, 'false')
  const forced = await launch('?shell=redesign')
  expect(forced.$portalPreferred.get()).toBe(true)
  expect(forced.$portalShell.get()).toBe(true)
  expect(paintedShell()).toBe('portal')
  expect(localStorage.getItem(shellKey)).toBe('false')
})

it('lets an explicit choice turn off a forced redesign preview', async () => {
  localStorage.setItem(shellKey, 'false')
  const forced = await launch('?shell=redesign')
  expect(forced.$portalPreferred.get()).toBe(true)

  forced.setPortalPreferred(false)
  expect(forced.$portalPreferred.get()).toBe(false)
  expect(forced.$portalShell.get()).toBe(false)
  expect(paintedShell()).toBeNull()
  expect(localStorage.getItem(shellKey)).toBe('false')
})

it('keeps the popped-out Browser window classic even in a redesign preview', async () => {
  const browser = await launch('?win=browser&tab=t1&shell=redesign')
  expect(browser.$portalPreferred.get()).toBe(true)
  expect(browser.$portalShell.get()).toBe(false)
  expect(paintedShell()).toBeNull()
})

it('renders the redesign in the chromeless HUD window during a preview', async () => {
  const hud = await launch('?win=hud&shell=redesign')
  expect(hud.$portalShell.get()).toBe(true)
  expect(paintedShell()).toBe('portal')

  hud.setPortalPreferred(false)
  expect(hud.$portalShell.get()).toBe(false)
  expect(paintedShell()).toBeNull()
})

it('resolves the released shell from choice and override once enabled', async () => {
  const { resolvePortalPreferred, rendersPortalShell } = await launch()

  // Enabled: redesign is the default, an explicit classic choice rolls back,
  // and a one-load override outranks the stored choice both ways.
  expect(resolvePortalPreferred(null, null, true)).toBe(true)
  expect(resolvePortalPreferred(true, null, true)).toBe(true)
  expect(resolvePortalPreferred(false, null, true)).toBe(false)
  expect(resolvePortalPreferred(true, false, true)).toBe(false)
  expect(resolvePortalPreferred(false, true, true)).toBe(true)
  expect(rendersPortalShell(null, true)).toBe(true)
  expect(rendersPortalShell(false, true)).toBe(false)

  // Disabled: classic regardless of stored choice; only the preview forces it.
  expect(resolvePortalPreferred(null, null, false)).toBe(false)
  expect(resolvePortalPreferred(true, null, false)).toBe(false)
  expect(resolvePortalPreferred(false, null, false)).toBe(false)
  expect(resolvePortalPreferred(null, true, false)).toBe(true)
  expect(rendersPortalShell(null, false)).toBe(false)
  expect(rendersPortalShell(true, false)).toBe(false)

  const preview = await launch('?shell=redesign')

  expect(preview.rendersPortalShell(null, false)).toBe(true)
})
