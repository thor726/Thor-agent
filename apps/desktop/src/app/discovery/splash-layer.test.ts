// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { $apiRequestScope } from '@/api/client'
import {
  bindDesktopMetrics,
  captureDesktopMetricsGate,
  DESKTOP_METRICS_STATE_KEY,
  persistDesktopMetricsForTests,
  resetDesktopMetricsForTests
} from '@/store/desktop-metrics'
import { immediateMetricsLocks, setMetricsGate, settleMetrics } from '@/store/desktop-metrics-test-locks'
import { $firstTimeSplash, considerFirstTimeSplash } from '@/store/first-time-splash'
import { $guidanceLedger } from '@/store/guidance-ledger'
import { resetIaStatesForTests } from '@/store/ia-metrics'
import { $renameSplash, considerRenameSplash, dismissRenameSplash } from '@/store/rename-splash'
import { $shellChoice } from '@/store/shell-variant'

import { observeSplashesShown } from './splash-layer'

function recorded(): string {
  persistDesktopMetricsForTests()

  return Array.from({ length: window.localStorage.length }, (_, i) => window.localStorage.key(i) ?? '')
    .filter(key => key.startsWith(DESKTOP_METRICS_STATE_KEY))
    .map(key => window.localStorage.getItem(key))
    .join('')
}

/** What the shell does when the verdict settles: both splashes consider it, rename first. */
function settle(verdict: 'existing' | 'fresh') {
  considerRenameSplash(verdict)
  considerFirstTimeSplash(verdict)
}

function freshWindow() {
  window.localStorage.clear()
  resetDesktopMetricsForTests()
  resetIaStatesForTests()
  bindDesktopMetrics(null, 'gateway|default')
  $guidanceLedger.set({})
  $renameSplash.set(null)
  $firstTimeSplash.set(null)
}

let stop: () => void = () => undefined

beforeEach(() => {
  immediateMetricsLocks()
  $apiRequestScope.set({ connectionId: 'gateway', profile: 'default' })
  $shellChoice.set(true)
  freshWindow()
  stop = observeSplashesShown()
})

afterEach(() => {
  stop()
  resetDesktopMetricsForTests()
})

describe('a boot splash counts as shown from the splash on screen', () => {
  it('counts a first-time showing that came before the consent answer once, and never with it off', async () => {
    settle('fresh')
    await setMetricsGate(captureDesktopMetricsGate, 'on')
    await settleMetrics()
    // A later re-read of the answer (window focus) is not a second showing.
    await setMetricsGate(captureDesktopMetricsGate, 'on')
    await settleMetrics()
    expect(recorded()).toContain('"ia.splash.first_time_shown|state":1')

    stop()
    freshWindow()
    stop = observeSplashesShown()

    await setMetricsGate(captureDesktopMetricsGate, 'off')
    settle('fresh')
    await settleMetrics()
    expect(recorded()).not.toContain('first_time_shown')
  })

  it('counts a rename showing once the answer is on; one closed first never', async () => {
    settle('existing')
    await setMetricsGate(captureDesktopMetricsGate, 'on')
    await settleMetrics()
    expect(recorded()).toContain('"ia.splash.rename_shown|state":1')

    stop()
    freshWindow()
    stop = observeSplashesShown()

    settle('existing')
    dismissRenameSplash('nav')
    await setMetricsGate(captureDesktopMetricsGate, 'on')
    await settleMetrics()
    expect(recorded()).not.toContain('rename_shown')
  })

  it('counts a showing once though the layer remounts or another splash covers it for a while', async () => {
    settle('fresh')
    await setMetricsGate(captureDesktopMetricsGate, 'on')
    await settleMetrics()

    // The workspace pane unmounts (another tab) and mounts again with the welcome still up.
    stop()
    stop = observeSplashesShown()
    await setMetricsGate(captureDesktopMetricsGate, 'on')
    await settleMetrics()

    expect($firstTimeSplash.get()).toBe('shown')
    expect(recorded()).toContain('"ia.splash.first_time_shown|state":1')
  })
})
