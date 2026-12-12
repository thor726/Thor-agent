import { renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { $apiRequestScope } from '@/api/client'
import { en } from '@/i18n/en'
import { bindDesktopMetrics, resetDesktopMetricsForTests } from '@/store/desktop-metrics'
import { $shellChoice } from '@/store/shell-variant'

import { useOldNameRows } from './old-name-rows'

const go = (path: string) => () => void path

beforeEach(() => {
  window.localStorage.clear()
  resetDesktopMetricsForTests()
  $apiRequestScope.set({ connectionId: 'gateway', profile: 'default' })
  bindDesktopMetrics(null, 'gateway|default')
  $shellChoice.set(true)
})

afterEach(() => {
  resetDesktopMetricsForTests()
  vi.unstubAllGlobals()
})

it('offers the renamed place for a classic word, named as the rail names it', () => {
  const { result } = renderHook(() => useOldNameRows('sessions', true, go))

  expect(result.current[0]?.items.map(({ description, label }) => [label, description])).toEqual([
    [en.simplifiedAgents.chats, 'Formerly Sessions']
  ])
})

it('offers nothing outside the redesign or for an ordinary query', () => {
  expect(renderHook(() => useOldNameRows('sessions', false, go)).result.current).toEqual([])
  expect(renderHook(() => useOldNameRows('quarterly', true, go)).result.current).toEqual([])
})
