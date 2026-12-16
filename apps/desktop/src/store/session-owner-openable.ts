import { ambientOwnerConnectionId } from '@/api/client'

import { normalizeProfileKey } from './profile'
import {
  $activeSessionId,
  $selectedStoredSessionId,
  getSessionOwnerHint,
  knownSessionOwner,
  ownerLookupSessionRows,
  sessionMatchesStoredId
} from './session'
import { isSessionOwnerRoute, type SessionProfileRoute } from './session-request-router'
import { $sessionTiles, runtimeSessionOwner } from './session-states'
import { $sessionListSpansProfiles } from './shell-policy'

/** Pane/runtime caches use bare stored IDs: never retarget an open surface to another gateway's
 *  same-ID session. Only the redesign's cross-profile list asks; classic opens as main does. A
 *  verdict only: the internal open paths refuse quietly, the user's open says why. */
export function sessionOwnerOpenable(storedSessionId: string, owner?: SessionProfileRoute): boolean {
  if (!owner?.connectionId || !$sessionListSpansProfiles.get()) {
    return true
  }

  const tile = $sessionTiles.get().find(candidate => candidate.storedSessionId === storedSessionId)
  const main = $selectedStoredSessionId.get() === storedSessionId

  if (!tile && !main) {
    return true
  }

  let current = tile
    ? (tile.ownerRoute ?? runtimeSessionOwner(tile.runtimeId))
    : runtimeSessionOwner($activeSessionId.get())

  current ??= getSessionOwnerHint(storedSessionId)

  if (!isSessionOwnerRoute(current)) {
    const rows = ownerLookupSessionRows().filter(row => sessionMatchesStoredId(row, storedSessionId))
    const owners = new Set(rows.map(row => JSON.stringify([row.connection_id || '', normalizeProfileKey(row.profile)])))

    if (owners.size === 1) {
      current = knownSessionOwner(rows, storedSessionId) ?? current
    }
  }

  // A bare profile can retain the native-primary compatibility route, but it
  // is not proof that a newly selected remote gateway owns this open surface.
  const route =
    typeof current === 'string'
      ? { connectionId: ambientOwnerConnectionId() === 'local' ? 'local' : undefined, profile: current }
      : current

  return (
    route?.connectionId === owner.connectionId &&
    normalizeProfileKey(route.profile) === normalizeProfileKey(owner.profile)
  )
}

