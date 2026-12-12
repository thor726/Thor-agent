// @vitest-environment jsdom
import { expect, it } from 'vitest'

import { captureIaRecorder, recordIaAction } from './ia-metrics'
import { IA_ACTION_IDS, themeModePick } from './ia-metrics-contract'

// The IA counters are not in Thor's desktop-metrics contract yet (frontend ids,
// backend schema and the Settings toggle land together at flip time), so the
// recording sink is a deliberate no-op: these tests pin the contract mapping
// and that recording stores nothing, instead of upstream's stored-aggregate
// assertions, which return with the contract.

it('maps every color-mode pick, including Auto, onto its published counter', () => {
  expect(themeModePick('system')).toBe('ia.theme_pick.mode_auto')
  expect(themeModePick('light')).toBe('ia.theme_pick.mode_light')
  expect(themeModePick('dark')).toBe('ia.theme_pick.mode_dark')
  expect(themeModePick('sepia')).toBeNull()
  // Re-picking the mode already on screen (the Settings segment fires onChange) emits nothing.
  expect(themeModePick('dark', 'dark')).toBeNull()
  expect(themeModePick('system', 'system')).toBeNull()
  expect(themeModePick('light', 'dark')).toBe('ia.theme_pick.mode_light')
  expect(IA_ACTION_IDS).toContain('ia.theme_pick.mode_auto')
  expect(IA_ACTION_IDS).toContain('ia.theme_pick.art_default')
  expect(IA_ACTION_IDS).toContain('ia.interface_mode.simple')
  expect(new Set(IA_ACTION_IDS).size).toBe(IA_ACTION_IDS.length)
})

it('records nothing until the metrics contract lands', () => {
  window.localStorage.clear()
  recordIaAction('ia.rail.capabilities')
  captureIaRecorder()('ia.pin.pinned')
  expect(window.localStorage.length).toBe(0)
})
