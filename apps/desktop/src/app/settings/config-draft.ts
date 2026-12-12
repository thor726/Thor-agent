import { createContext, type RefObject } from 'react'

import { type ProfileScope, saveThorConfig } from '@/thor'
import type { ThorConfigRecord } from '@/types/thor'

import { diffConfig } from './helpers'

/** An entry the user removed (Delete), stamped with the draft version that removed it. */
export interface DraftRemoval {
  path: readonly string[]
  version: number
}

export interface ConfigSettingsDraft {
  config: ThorConfigRecord
  baseline: ThorConfigRecord
  writeScope: ProfileScope | undefined
  version: number
  savedVersion: number
  /** Explicit removals not yet saved. Only these become `unset`: a key a snapshot merely lacks
   *  (an import that leaves a block out) stays on disk, as the merge keeps it. */
  removals: DraftRemoval[]
  queue: Promise<void>
}

/** The owner route retains one editor draft when its presentation changes. */
export const ConfigSettingsDraftContext = createContext<RefObject<ConfigSettingsDraft | null> | null>(null)

/** The entry at *path* in *config*, read by segment (a name like `constructor` is data). */
function entryAt(config: ThorConfigRecord, path: readonly string[]): { value: unknown } | undefined {
  let node: unknown = config

  for (const key of path) {
    if (typeof node !== 'object' || node === null || !Object.prototype.hasOwnProperty.call(node, key)) {
      return undefined
    }

    node = (node as Record<string, unknown>)[key]
  }

  return { value: node }
}

/** *patch* with *value* at *path*, copying each object on the way. */
function withEntry(patch: ThorConfigRecord, path: readonly string[], value: unknown): ThorConfigRecord {
  const [key, ...rest] = path
  const child = patch[key]
  const nested = typeof child === 'object' && child !== null && !Array.isArray(child) ? child : {}

  return { ...patch, [key]: rest.length === 0 ? value : withEntry(nested as ThorConfigRecord, rest, value) }
}

/** Write draft version *v* (*snapshot*) and advance the baseline; returns the patch it sent and
 *  throws (draft untouched, so the next save retries) when the backend refuses.
 *
 *  The backend merges the patch over the file, so a removal travels as `unset`, which it applies
 *  BEFORE the merge: every removal the user made up to *v*. An entry *snapshot* holds again (a
 *  Delete, then a new one under the same name) goes in whole, so it replaces the deleted one
 *  instead of a diff merged over its old fields. The baseline is not consulted: after an import
 *  that left a block out, the file can hold entries the baseline lacks, and unsetting a missing
 *  key is a no-op. Stamping removals by version keeps a delete, re-create, delete queued behind a
 *  slow save from losing its last removal. */
export async function saveDraftSnapshot(
  pending: ConfigSettingsDraft,
  v: number,
  snapshot: ThorConfigRecord,
  failedMessage: string
): Promise<ThorConfigRecord> {
  const asked = pending.removals.filter(removal => removal.version <= v)
  const unset = [...new Map(asked.map(removal => [JSON.stringify(removal.path), [...removal.path]])).values()]

  const patch = unset.reduce(
    (next, path) => {
      const recreated = entryAt(snapshot, path)

      return recreated ? withEntry(next, path, recreated.value) : next
    },
    diffConfig(pending.baseline, snapshot)
  )

  const result = await saveThorConfig(patch, pending.writeScope, { unset })

  if (!result.ok) {
    throw new Error(failedMessage)
  }

  // The saved snapshot becomes the new baseline, so the next autosave diffs against what's
  // actually on disk instead of the page-load (or last-baseline) copy — otherwise reverting a
  // field to its pre-save value diffs to nothing and the revert never reaches disk.
  pending.baseline = snapshot
  pending.savedVersion = v
  pending.removals = pending.removals.filter(removal => removal.version > v)

  return patch
}

/** Seed a draft from the first loaded record, pinning its write owner. */
export function seedConfigDraft(
  loadedConfig: ThorConfigRecord,
  writeScope: ProfileScope | undefined
): ConfigSettingsDraft {
  return {
    config: loadedConfig,
    baseline: loadedConfig,
    writeScope,
    version: 0,
    savedVersion: 0,
    removals: [],
    queue: Promise.resolve()
  }
}

/** Adopt a record another surface saved into a clean retained draft; unsaved
 *  edits and pending removals are left alone. True when adopted. */
export function adoptLoadedConfig(
  pending: ConfigSettingsDraft | null,
  loadedConfig: ThorConfigRecord | undefined
): boolean {
  if (!loadedConfig || !pending || pending.version !== pending.savedVersion || pending.removals.length > 0) {
    return false
  }

  if (loadedConfig === pending.baseline) {
    return false
  }

  pending.config = loadedConfig
  pending.baseline = loadedConfig

  return true
}
