import { LOCAL_CONNECTION_ID } from '@thor/shared'

import { dropAgentSidebarPreferences, migrateAgentSidebarPreferences } from './agent-sidebar-preferences'
import { dropPortalAgentProjects, rekeyPortalAgentProjects } from './portal-projects'
import { normalizeProfileKey } from './profile'

/** The redesign sidebar's profile-keyed families (agent preferences and portal
 *  projects), dropped/migrated with the profile like every other family in
 *  session-states. Kept here so that module stays under its line cap. */
export function dropPortalProfileFamilies(owner: { connectionId: null | string; profile: string }): void {
  dropAgentSidebarPreferences(owner)
  dropPortalAgentProjects(owner)
}

export function migratePortalProfileFamilies(from: string, to: string): void {
  migrateAgentSidebarPreferences({ connectionId: null, profile: from }, to)
  // Redesign projects live under the same agent key: a rename carries them, or the
  // renamed profile opens with an empty project list while the old name keeps them.
  rekeyPortalAgentProjects({ connectionId: null, profile: from }, { connectionId: null, profile: to })
}

export interface ProfileDropRoute {
  ambientConnection: string
  name: string
  routeConnection: string
  routeProfile: string
  routeTarget: string
}

/** Does a tile owner route belong to the profile being dropped? Source-scoped
 *  deletes require the route's desktop profile name, backend target, and
 *  connection to all agree; an ambient delete only matches the active
 *  connection (legacy id-less routes match local, never a guessed remote). */
export function profileDropOwnerMatcher(
  drop: ProfileDropRoute
): (owner: { connectionId?: string; profile?: string; targetProfile?: string } | undefined) => boolean {
  return owner => {
    if (!owner) {
      return false
    }

    const ownerProfile = normalizeProfileKey(owner.profile)
    const ownerTarget = normalizeProfileKey(owner.targetProfile)
    const ownerConnection = String(owner.connectionId ?? '').trim()

    if (drop.routeProfile) {
      if (ownerProfile !== drop.routeProfile) {
        return false
      }

      if (drop.routeTarget && ownerTarget !== drop.routeTarget) {
        return false
      }

      return !drop.routeConnection || ownerConnection === drop.routeConnection
    }

    return (
      (ownerProfile === drop.name || ownerTarget === drop.name) &&
      (ownerConnection || LOCAL_CONNECTION_ID) === drop.ambientConnection
    )
  }
}

/** Drop the redesign families for a profile delete, resolving the owner the
 *  same way dropTilesForProfile scopes its buckets. */
export function dropPortalProfileFamiliesForRoute(drop: {
  ambientConnection: string
  name: string
  route?: { connectionId?: string }
  routeConnection: string
  routeProfile: string
  routeTarget: string
}): void {
  dropPortalProfileFamilies({
    connectionId: drop.route ? drop.routeConnection || null : drop.ambientConnection,
    profile: drop.routeTarget || drop.routeProfile || drop.name
  })
}

/** Remove owned tiles from a shared bucket, deleting the bucket when emptied. */
export function pruneTileBucket<T extends { ownerRoute?: unknown }>(
  buckets: Record<string, T[]>,
  bucket: string,
  ownerMatches: (owner: T['ownerRoute']) => boolean
): void {
  const remaining = buckets[bucket]?.filter(tile => !ownerMatches(tile.ownerRoute))

  if (remaining?.length) {
    buckets[bucket] = remaining
  } else if (remaining) {
    delete buckets[bucket]
  }
}
