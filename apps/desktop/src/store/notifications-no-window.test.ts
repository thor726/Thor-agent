// @vitest-environment node
import { afterEach, beforeEach, expect, test } from 'vitest'

import { $notifications, clearNotifications, dismissNotification, notify } from './notifications'

// rc.12 (run 47161995973): `check:test:ui` failed with a vitest unhandled
// error `ReferenceError: window is not defined`, attributed to
// plugins-tab.test.tsx. The stack was a notification auto-dismiss timer
// firing after the jsdom environment was torn down:
//   dismissNotification src/store/notifications.ts:419
//   Timeout._onTimeout src/store/notifications.ts:372
// A success toast schedules its dismiss on `window.setTimeout`, and the
// callback reads bare `window` — gone once the environment is gone. The
// store's timer paths must not require `window` at all: in the Electron
// renderer globalThis timers are the same functions, and in Node there is no
// `window` to read. These tests run without a DOM on purpose.
beforeEach(() => {
  clearNotifications()
})

afterEach(() => {
  clearNotifications()
})

test('a success toast auto-dismisses after its duration without window', async () => {
  const id = notify({ message: 'Saved', kind: 'success', durationMs: 25 })

  expect($notifications.get().some(n => n.id === id)).toBe(true)

  await new Promise(resolve => setTimeout(resolve, 100))

  expect($notifications.get().some(n => n.id === id)).toBe(false)
})

test('dismissNotification and clearNotifications do not need window', () => {
  const id = notify({ message: 'Saved', kind: 'success', durationMs: 60_000 })

  expect(() => dismissNotification(id)).not.toThrow()
  expect($notifications.get().some(n => n.id === id)).toBe(false)

  const kept = notify({ message: 'Still here', kind: 'success', durationMs: 60_000 })
  expect(() => clearNotifications()).not.toThrow()
  expect($notifications.get().some(n => n.id === kept)).toBe(false)
})
