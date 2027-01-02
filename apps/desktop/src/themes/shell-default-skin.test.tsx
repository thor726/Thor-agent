import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, expect, it } from 'vitest'

import { $shellChoice } from '@/store/shell-variant'

import { type ThemeContextValue, ThemeProvider, useTheme } from './context'

const SKIN_KEY = 'thor-desktop-theme-v2'

let seen: ThemeContextValue | null = null

function Probe() {
  seen = useTheme()

  return null
}

const mount = () =>
  render(
    <ThemeProvider>
      <Probe />
    </ThemeProvider>
  )

beforeEach(() => {
  window.localStorage.clear()
  $shellChoice.set(null)
})

afterEach(() => {
  cleanup()
  $shellChoice.set(null)
  seen = null
})

it('paints Thor Forge in both shells until the user picks a skin, without saving one', () => {
  mount()
  expect(seen?.themeName).toBe('portal')
  expect(seen?.defaultThemeName).toBe('portal')

  act(() => $shellChoice.set(false))
  expect(seen?.themeName).toBe('portal')
  expect(seen?.defaultThemeName).toBe('portal')

  act(() => $shellChoice.set(true))
  expect(seen?.themeName).toBe('portal')
  expect(window.localStorage.getItem(SKIN_KEY)).toBeNull()
})

it('keeps an explicit pick in both shells', () => {
  mount()
  act(() => seen?.setTheme('everforest'))
  expect(seen?.themeName).toBe('everforest')

  act(() => $shellChoice.set(false))
  expect(seen?.themeName).toBe('everforest')
  expect(seen?.defaultThemeName).toBe('portal')
})

it('lists the same skins, Thor Forge first, in both shells', () => {
  mount()
  expect(seen?.availableThemes[0]?.name).toBe('portal')

  act(() => $shellChoice.set(false))
  expect(seen?.availableThemes.map(theme => theme.name)).toEqual([
    'portal',
    'nous',
    'github',
    'catppuccin',
    'everforest',
    'solarized',
    'nous-alt',
    'classic',
    'midnight',
    'ember',
    'mono',
    'noir',
    'slate',
    'cyberpunk'
  ])
})

it('keeps a Thor Forge pick in classic and in the redesign', () => {
  mount()
  act(() => seen?.setTheme('portal'))
  const stored = window.localStorage.getItem(SKIN_KEY)

  act(() => $shellChoice.set(false))
  expect(seen?.themeName).toBe('portal')
  expect(window.localStorage.getItem(SKIN_KEY)).toBe(stored)

  act(() => $shellChoice.set(true))
  expect(seen?.themeName).toBe('portal')
})

it('accepts the Thor Forge skin as an explicit classic pick', () => {
  $shellChoice.set(false)
  mount()
  act(() => seen?.setTheme('portal'))
  expect(seen?.themeName).toBe('portal')
})
