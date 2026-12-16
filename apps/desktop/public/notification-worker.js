/* global self */
/**
 * The Webapp's notification worker: shows nothing itself (the page calls
 * registration.showNotification), it routes a click back to the tab that
 * showed the notification and asks that tab to open the session.
 *
 * A tab is known three ways, strongest first: the WindowClient.id captured
 * when the notification was shown, the tab's sessionStorage notifier id
 * recorded here (survives reload and this worker's cold restart, via
 * IndexedDB), and asking every open tab for its notifier id. When none of
 * them names exactly one live tab, the click opens the Webapp on the
 * notification's gateway and profile instead of guessing a tab.
 */

const FOCUS_SESSION_MESSAGE = 'thor:focus-session'
const TAB_QUERY = 'thor:tab-query'
const CLIENT_ID_QUERY = 'thor:client-id'
const TAB_QUERY_TIMEOUT_MS = 250
const MAX_TRACKED_NOTIFIERS = 32
const DB_NAME = 'thor-notification-worker'
const STORE_NAME = 'notifiers'

/** tab id -> { clientIds: string[], updated: number }, mirrored in IndexedDB. */
const notifiers = new Map()
let notifiersLoaded = null
let writeQueue = Promise.resolve()

function scopeUrl() {
  return new URL(self.registration.scope)
}

/** A Webapp tab: the app itself at its base path, not a sign-in or launch page under it. */
function isWebappTab(client) {
  try {
    const url = new URL(client.url)
    const scope = scopeUrl()

    if (url.origin !== scope.origin) {
      return false
    }

    const base = scope.pathname.replace(/\/$/, '')

    return url.pathname === base || url.pathname === `${base}/` || url.pathname === `${base}/index.html`
  } catch {
    return false
  }
}

async function liveWebappClients() {
  const clients = await self.clients.matchAll({ includeUncontrolled: true, type: 'window' })

  return clients.filter(isWebappTab)
}

function openDb() {
  return new Promise((resolve, reject) => {
    const request = self.indexedDB.open(DB_NAME, 1)

    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(STORE_NAME)) {
        request.result.createObjectStore(STORE_NAME)
      }
    }
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
  })
}

function idb(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
  })
}

/** Load the persisted notifier records once per worker lifetime. */
function loadNotifiers() {
  notifiersLoaded ??= (async () => {
    if (!self.indexedDB) {
      return
    }

    try {
      const db = await openDb()
      const store = db.transaction(STORE_NAME).objectStore(STORE_NAME)
      const keys = await idb(store.getAllKeys())

      for (const key of keys) {
        const record = await idb(db.transaction(STORE_NAME).objectStore(STORE_NAME).get(key))

        if (record && Array.isArray(record.clientIds)) {
          const known = notifiers.get(key)
          const merged = new Set([...record.clientIds, ...(known?.clientIds ?? [])])
          notifiers.set(key, { clientIds: [...merged], updated: Math.max(record.updated ?? 0, known?.updated ?? 0) })
        }
      }
    } catch {
      // Records are a routing hint; clicks still work by query or openWindow.
    }
  })()

  return notifiersLoaded
}

async function persistNotifiers() {
  if (!self.indexedDB) {
    return
  }

  try {
    const db = await openDb()
    const store = db.transaction(STORE_NAME, 'readwrite').objectStore(STORE_NAME)
    const keys = await idb(store.getAllKeys())

    for (const key of keys) {
      if (!notifiers.has(key)) {
        await idb(db.transaction(STORE_NAME, 'readwrite').objectStore(STORE_NAME).delete(key))
      }
    }

    for (const [tab, record] of notifiers) {
      await idb(db.transaction(STORE_NAME, 'readwrite').objectStore(STORE_NAME).put(record, tab))
    }
  } catch {
    // Best effort, as above.
  }
}

/** Drop records whose tabs are all gone, then evict oldest past the cap. */
async function pruneNotifiers(keepTab) {
  for (const [tab, record] of [...notifiers]) {
    if (tab === keepTab) {
      continue
    }

    let live = false

    for (const clientId of record.clientIds) {
      const client = await self.clients.get(clientId)

      if (client && isWebappTab(client)) {
        live = true
        break
      }
    }

    if (!live) {
      notifiers.delete(tab)
    }
  }

  while (notifiers.size > MAX_TRACKED_NOTIFIERS) {
    let oldestTab = null
    let oldest = Infinity

    for (const [tab, record] of notifiers) {
      if (tab !== keepTab && record.updated < oldest) {
        oldest = record.updated
        oldestTab = tab
      }
    }

    if (oldestTab === null) {
      break
    }

    notifiers.delete(oldestTab)
  }
}

/**
 * Record that *tab* currently lives in WindowClient *clientId*. The in-memory
 * record lands synchronously, before any await, so a concurrent announcement
 * of the same tab (a duplicated tab) is never overwritten by this one.
 */
function recordNotifier(tab, clientId) {
  const known = notifiers.get(tab)
  const clientIds = new Set(known?.clientIds ?? [])
  clientIds.add(clientId)
  notifiers.set(tab, { clientIds: [...clientIds], updated: Date.now() })

  writeQueue = writeQueue.then(async () => {
    await loadNotifiers()
    // The announcing tab may have closed before this queued write ran; its
    // record must not push a live tab out of the cap.
    const client = await self.clients.get(clientId)

    if (!client || !isWebappTab(client)) {
      const record = notifiers.get(tab)

      if (record) {
        record.clientIds = record.clientIds.filter(id => id !== clientId)

        if (record.clientIds.length === 0) {
          notifiers.delete(tab)
        }
      }
    }

    await pruneNotifiers(tab)
    await persistNotifiers()
  })

  return writeQueue
}

function askTabId(client) {
  return new Promise(resolve => {
    const channel = new MessageChannel()
    const timer = setTimeout(() => resolve(null), TAB_QUERY_TIMEOUT_MS)

    channel.port1.onmessage = event => {
      clearTimeout(timer)
      resolve(typeof event.data === 'string' && event.data ? event.data : null)
    }

    try {
      client.postMessage({ type: TAB_QUERY }, [channel.port2])
    } catch {
      clearTimeout(timer)
      resolve(null)
    }
  })
}

function ownerOf(data) {
  const focusOwner = data.focusOwner && typeof data.focusOwner === 'object' ? data.focusOwner : null
  const connectionId = data.connectionId ?? focusOwner?.connectionId ?? null
  const profile = data.profile ?? focusOwner?.profile ?? null

  return { connectionId, focusOwner, profile }
}

function openUrl(data) {
  const { connectionId, profile } = ownerOf(data)
  const url = scopeUrl()
  const relayed = connectionId && connectionId !== 'local'

  if (relayed) {
    url.searchParams.set('win', 'secondary')
    url.searchParams.set('connectionId', connectionId)
  }

  if (profile) {
    url.searchParams.set('profile', profile)
  }

  if (data.focusSessionId) {
    url.hash = `/${encodeURIComponent(data.focusSessionId)}`
  }

  return url.toString()
}

async function focusTab(client, data) {
  await client.focus()

  if (!data.focusSessionId) {
    return
  }

  const { connectionId, focusOwner, profile } = ownerOf(data)
  const message = { sessionId: data.focusSessionId, type: FOCUS_SESSION_MESSAGE }

  if (focusOwner || connectionId) {
    message.owner = { connectionId: connectionId ?? null, profile: profile ?? null }
  }

  client.postMessage(message)
}

async function routeClick(data) {
  const tabs = await liveWebappClients()

  // The exact tab captured when the notification was shown.
  if (data.clientId) {
    const exact = await self.clients.get(data.clientId)

    if (exact && isWebappTab(exact)) {
      await focusTab(exact, data)

      return
    }
  }

  if (data.tab) {
    await loadNotifiers()
    const recorded = notifiers.get(data.tab)?.clientIds ?? []
    const liveRecorded = []

    for (const clientId of recorded) {
      const client = await self.clients.get(clientId)

      if (client && isWebappTab(client) && !liveRecorded.includes(client)) {
        liveRecorded.push(client)
      }
    }

    if (liveRecorded.length === 1) {
      await focusTab(liveRecorded[0], data)

      return
    }

    if (liveRecorded.length > 1) {
      // Duplicated tabs share the notifier id: never guess between them for
      // a session; a session-less click only needs a tab brought forward.
      if (data.focusSessionId) {
        await self.clients.openWindow(openUrl(data))
      } else {
        await focusTab(liveRecorded[0], data)
      }

      return
    }

    const answers = await Promise.all(tabs.map(async client => ({ client, id: await askTabId(client) })))
    const matches = answers.filter(answer => answer.id === data.tab).map(answer => answer.client)

    if (matches.length === 1) {
      await focusTab(matches[0], data)

      return
    }

    if (matches.length > 1 && data.focusSessionId) {
      await self.clients.openWindow(openUrl(data))

      return
    }

    if (data.focusSessionId) {
      // The notifying tab is gone or silent: open its session on its own
      // gateway and profile rather than in an unrelated tab.
      await self.clients.openWindow(openUrl(data))

      return
    }

    if (tabs.length > 0) {
      await focusTab(matches[0] ?? tabs[0], data)

      return
    }

    await self.clients.openWindow(openUrl(data))

    return
  }

  if (tabs.length > 0) {
    await focusTab(tabs[0], data)

    return
  }

  await self.clients.openWindow(openUrl(data))
}

self.addEventListener('install', () => {
  void self.skipWaiting?.()
})

self.addEventListener('activate', event => {
  event.waitUntil?.(self.clients.claim?.())
})

self.addEventListener('message', event => {
  const data = event.data ?? {}

  if (data.type !== CLIENT_ID_QUERY) {
    return
  }

  const clientId = event.source?.id ?? null

  event.ports?.[0]?.postMessage(clientId)

  if (clientId && typeof data.tab === 'string' && data.tab) {
    event.waitUntil?.(recordNotifier(data.tab, clientId))
  }
})

self.addEventListener('notificationclick', event => {
  event.notification.close()
  event.waitUntil(routeClick(event.notification.data ?? {}))
})
