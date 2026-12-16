// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { $apiRequestScope } from '@/api/client'

import { bindDesktopMetrics, captureDesktopMetricsGate, resetDesktopMetricsForTests } from './desktop-metrics'
import {
  immediateMetricsLocks,
  setMetricsGate,
  settleMetrics,
  storedMetricsRecords
} from './desktop-metrics-test-locks'
import { observeIaFlows } from './ia-flow-metrics'
import { $newVersionReady } from './new-version'
import { $shellChoice } from './shell-variant'
import { $backendUpdateApply, $updateApply, type UpdateApplyState } from './updates'

/** Today's recorded counts of `prefix` actions, by action|via. */
async function recorded(prefix: string): Promise<Record<string, number>> {
  await settleMetrics()

  return Object.fromEntries(
    storedMetricsRecords()
      .flatMap(record => Object.entries(record.today?.actions ?? {}))
      .filter(([key]) => key.startsWith(prefix))
  )
}

const IDLE_APPLY: UpdateApplyState = {
  applying: false,
  command: null,
  error: null,
  log: [],
  message: '',
  percent: null,
  stage: 'idle'
}

const apply = (over: Partial<UpdateApplyState>): UpdateApplyState => ({ ...IDLE_APPLY, ...over })

let stop: () => void = () => undefined

beforeEach(() => {
  immediateMetricsLocks()
  window.localStorage.clear()
  resetDesktopMetricsForTests()
  $apiRequestScope.set({ connectionId: 'gateway', profile: 'default' })
  bindDesktopMetrics(null, 'gateway|default')
  $shellChoice.set(true)
  $updateApply.set(IDLE_APPLY)
  $backendUpdateApply.set(IDLE_APPLY)
  $newVersionReady.set(false)
  stop = observeIaFlows()
})

afterEach(() => {
  stop()
  resetDesktopMetricsForTests()
  vi.unstubAllGlobals()
})

describe('the update', () => {
  it('counts each machine’s apply start and how it ended, and the Webapp’s newer build once', async () => {
    await setMetricsGate(captureDesktopMetricsGate, 'on')

    $updateApply.set(apply({ applying: true, stage: 'prepare' }))
    $updateApply.set(apply({ applying: true, stage: 'pull' }))
    $updateApply.set(apply({ error: 'apply-failed', stage: 'error' }))
    // Closing the failed overlay resets it: not another outcome.
    $updateApply.set(IDLE_APPLY)
    $backendUpdateApply.set(apply({ applying: true, stage: 'prepare' }))
    $backendUpdateApply.set(apply({ applying: true, stage: 'restart' }))
    $backendUpdateApply.set(IDLE_APPLY)
    $newVersionReady.set(true)
    $newVersionReady.set(true)

    expect(await recorded('ia.update.')).toEqual({
      'ia.update.failed|state': 1,
      'ia.update.finished|state': 1,
      'ia.update.started|state': 2,
      'ia.update.web_offered|state': 1
    })
  })

  it('counts a refused restart hand-off as failed, never as finished', async () => {
    await setMetricsGate(captureDesktopMetricsGate, 'on')

    // The checkout updater announces `restart`, then its hand-off check fails.
    $updateApply.set(apply({ applying: true, stage: 'prepare' }))
    $updateApply.set(apply({ stage: 'restart' }))
    $updateApply.set(apply({ error: 'updater-spawn-failed', stage: 'error' }))

    expect(await recorded('ia.update.')).toEqual({ 'ia.update.failed|state': 1, 'ia.update.started|state': 1 })
  })

  it('counts a restart hand-off as finished when the updater closes the window', async () => {
    await setMetricsGate(captureDesktopMetricsGate, 'on')
    await settleMetrics()

    $updateApply.set(apply({ applying: true, stage: 'prepare' }))
    $updateApply.set(apply({ stage: 'restart' }))
    window.dispatchEvent(new Event('pagehide'))

    expect(await recorded('ia.update.')).toEqual({ 'ia.update.finished|state': 1, 'ia.update.started|state': 1 })
  })

  it('records nothing while consent is off', async () => {
    await setMetricsGate(captureDesktopMetricsGate, 'off')

    $updateApply.set(apply({ applying: true, stage: 'prepare' }))
    $updateApply.set(apply({ stage: 'manual' }))
    $newVersionReady.set(true)

    expect(await recorded('ia.')).toEqual({})
  })
})
