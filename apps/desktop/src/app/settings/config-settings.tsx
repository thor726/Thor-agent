import { useStore } from '@nanostores/react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import type { ChangeEvent, ReactNode } from 'react'
import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { SegmentedControl } from '@/components/ui/segmented-control'
import { useI18n } from '@/i18n'
import { triggerHaptic } from '@/lib/haptics'
import { isSubmitEnter } from '@/lib/ime'
import { asText } from '@/lib/text'
import { confirm } from '@/store/confirm'
import { $activeConnectionId } from '@/store/connections'
import {
  $dataUrlReadMaxMb,
  clampDataUrlReadMaxMb,
  DATA_URL_READ_DEFAULT_MAX_MB,
  DATA_URL_READ_MAX_MAX_MB,
  DATA_URL_READ_MIN_MAX_MB,
  refreshDataUrlReadMaxMb,
  setDataUrlReadMaxMb
} from '@/store/data-url-read-max'
import { recordSettingsSaved } from '@/store/desktop-metrics'
import { $disableF12, setDisableF12 } from '@/store/disable-f12'
import { $alwaysExternalLinks, setAlwaysExternalLinks } from '@/store/external-links'
import { $keepAwakeMode, type KeepAwakeMode, setKeepAwakeMode } from '@/store/keep-awake'
import { refreshMemoryStatus } from '@/store/memory-status'
import { notify, notifyError } from '@/store/notifications'
import { normalizeProfileKey } from '@/store/profile'
import { repoDiscoveryPolicyFromConfig, repoDiscoveryPolicySignature, scanAndRecordRepos } from '@/store/projects'
import { $settingsRequestProfile } from '@/store/settings-scope'
import { $autoSpeakReplies, setAutoSpeakReplies } from '@/store/voice-prefs'
import { getElevenLabsVoices, getThorConfigSchema } from '@/thor'
import type { ConfigFieldSchema, ThorConfigRecord } from '@/types/thor'

import { thorConfigCacheWriter, thorConfigKey, useThorConfigRecord } from '../hooks/use-config-record'
import { useOnProfileSwitch } from '../hooks/use-on-profile-switch'
import { PanelEmpty } from '../overlays/panel'

import {
  adoptLoadedConfig,
  type ConfigSettingsDraft,
  ConfigSettingsDraftContext,
  saveDraftSnapshot,
  seedConfigDraft
} from './config-draft'
import { ConfigField } from './config-field'
import { configSubpageForField } from './config-subpages'
import { DELEGATION_ROUTE_COMPANION_KEY, DelegationRouteRow } from './delegation-route-row'
import { DelegationRoutingSlot } from './delegation/routing-section'
import { SubagentModelGate } from './delegation/subagent-model-gate'
import {
  clearsEnabledToolsets,
  configFieldValue,
  enumOptionsFor,
  getNested,
  isExternalMemoryProvider,
  sectionFieldEntries,
  setConfigField,
  voiceFieldVisible
} from './helpers'
import { MemoryConnect } from './memory/connect'
import { MemoryLayersSlot } from './memory/memory-layers'
import { ProviderConfigPanel } from './memory/provider-config-panel'
import { ModelSettings, ModelSettingsSkeleton } from './model-settings'
import { OnboardingSettings } from './onboarding-settings'
import { EmptyState, ListRow, SettingsContent, SettingsSkeleton, ToggleRow } from './primitives'
import { SettingsProfileScope, useSettingsOwner, useSettingsRequestScope } from './profile-scope'
import { QuickEntrySettings } from './quick-entry-settings'
import { SETTING_IDS, settingElementId } from './settings-manifest'
import { SharedMetricsSettings } from './shared-metrics-settings'
import { useSettingDeepLink } from './use-setting-deep-link'

export function ConfigSettings({
  activeSectionId,
  agentLayout,
  agentModel,
  subpage,
  onConfigSaved,
  onMainModelChanged,
  importInputRef
}: ConfigSettingsProps) {
  // Shared "Applies to" scope (null → the app's active profile). Remount the
  // inner page per scope so every draft/seed/autosave ref resets wholesale
  // when the target profile changes — the same guarantee useOnProfileSwitch
  // provides for app-wide switches, without hand-clearing each piece.
  const selectedProfile = useStore($settingsRequestProfile)
  const activeConnection = useStore($activeConnectionId)
  // An embedded agent page pins its owner: its config sections edit that
  // agent, never the window's active profile or the global scope chip.
  const owner = useSettingsOwner()
  const scopeProfile = owner?.profile ?? selectedProfile
  const connectionId = owner ? (owner.connectionId ?? 'local') : activeConnection

  return (
    <ConfigSettingsInner
      activeSectionId={activeSectionId}
      agentLayout={agentLayout}
      agentModel={agentModel}
      importInputRef={importInputRef}
      key={JSON.stringify([connectionId, scopeProfile ?? '__active__'])}
      onConfigSaved={onConfigSaved}
      onMainModelChanged={onMainModelChanged}
      scopeProfile={scopeProfile}
      subpage={subpage}
    />
  )
}

interface ConfigSettingsProps {
  activeSectionId: string
  /** The agent page's Model section: every model subpage on one page. */
  agentModel?: boolean
  /** Inside an agent page's editor (its layout owns the page chrome). */
  agentLayout?: boolean
  /** Undefined preserves the full section for existing embedded consumers. */
  subpage?: string
  onConfigSaved?: () => void
  onMainModelChanged?: (provider: string, model: string) => void
  importInputRef: React.RefObject<HTMLInputElement | null>
}

/** Schema cache key: owner-pinned, else base (active) or scope-suffixed. */
function configSchemaKey(
  owner: { connectionId?: string; profile: string } | undefined,
  scopeProfile: string | undefined
): string[] {
  if (owner) {
    return ['thor-config-schema', owner.connectionId ?? '', owner.profile]
  }

  return scopeProfile == null ? ['thor-config-schema'] : ['thor-config-schema', normalizeProfileKey(scopeProfile)]
}

/** True while mounted; a queued autosave checks it before mirroring cache. */
/** Keep-awake choices with their labels. */
function keepAwakeOptionsFor(c: { keepAwakeAlways: string; keepAwakeOff: string; keepAwakeWhileWorking: string }) {
  return [
    { id: 'off', label: c.keepAwakeOff },
    { id: 'while-working', label: c.keepAwakeWhileWorking },
    { id: 'always', label: c.keepAwakeAlways }
  ] as const satisfies readonly { id: KeepAwakeMode; label: string }[]
}

/** Which fields and embedded panels a config section/subpage shows. */
function configPageVisibility(
  sectionFields: Map<string, [string, ConfigFieldSchema][]>,
  activeSectionId: string,
  subpage: string | undefined,
  agentModel: boolean | undefined
) {
  return {
    fields: (sectionFields.get(activeSectionId) ?? []).filter(
      ([key]) => agentModel || subpage === undefined || configSubpageForField(activeSectionId, key) === subpage
    ),
    showAttachments: activeSectionId === 'chat' && (subpage === undefined || subpage === 'attachments'),
    showDesktopSettings: activeSectionId === 'advanced' && (subpage === undefined || subpage === 'desktop'),
    showModelSettings:
      activeSectionId === 'model' &&
      (agentModel || subpage === undefined || ['main', 'auxiliary', 'moa'].includes(subpage)),
    showSharedMetrics: activeSectionId === 'safety' && subpage === 'privacy'
  }
}

function useMountedRef() {
  const mounted = useRef(true)

  useLayoutEffect(() => {
    mounted.current = true

    return () => {
      mounted.current = false
    }
  }, [])

  return mounted
}

/** ElevenLabs voice options for the config page's owner scope. */
function useElevenLabsVoices(requestScope: ReturnType<typeof useSettingsRequestScope>) {
  const [elevenLabsVoiceOptions, setElevenLabsVoiceOptions] = useState<string[] | null>(null)
  const [elevenLabsVoiceLabels, setElevenLabsVoiceLabels] = useState<Record<string, string>>({})

  useEffect(() => {
    let cancelled = false

    getElevenLabsVoices(requestScope)
      .then(result => {
        if (cancelled || !result.available) {
          return
        }

        setElevenLabsVoiceOptions(result.voices.map(voice => voice.voice_id))
        setElevenLabsVoiceLabels(Object.fromEntries(result.voices.map(voice => [voice.voice_id, voice.label])))
      })
      .catch(() => {
        if (!cancelled) {
          setElevenLabsVoiceOptions(null)
          setElevenLabsVoiceLabels({})
        }
      })

    return () => void (cancelled = true)
    // requestScope is constant per mount (the inner component is keyed on it).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return { elevenLabsVoiceLabels, elevenLabsVoiceOptions }
}

/** Seed the draft once from the loaded record, then adopt clean records
 *  another surface saved. Refetches never replace unsaved fields or redirect
 *  their eventual write to another profile. */
function useConfigDraftSync({
  draft,
  loadedConfig,
  owner,
  savedDiscoverySignatureRef,
  scopeProfile,
  setConfig,
  writeScope
}: {
  draft: { current: ConfigSettingsDraft | null }
  loadedConfig: ThorConfigRecord | undefined
  owner: ReturnType<typeof useSettingsOwner>
  savedDiscoverySignatureRef: { current: string | undefined }
  scopeProfile: string | undefined
  setConfig: (config: ThorConfigRecord) => void
  writeScope: ReturnType<typeof useThorConfigRecord>['writeScope']
}) {
  // eslint-disable-next-line no-restricted-syntax -- scoped editor draft, not an atom mirror
  useEffect(() => {
    if (loadedConfig && !draft.current) {
      draft.current = seedConfigDraft(loadedConfig, owner ?? writeScope ?? scopeProfile)
      savedDiscoverySignatureRef.current = repoDiscoveryPolicySignature(repoDiscoveryPolicyFromConfig(loadedConfig))
      setConfig(loadedConfig)
    }
  }, [loadedConfig, draft, owner, writeScope, scopeProfile, savedDiscoverySignatureRef, setConfig])

  // eslint-disable-next-line no-restricted-syntax -- scoped editor draft, not an atom mirror
  useEffect(() => {
    if (loadedConfig && adoptLoadedConfig(draft.current, loadedConfig)) {
      savedDiscoverySignatureRef.current = repoDiscoveryPolicySignature(repoDiscoveryPolicyFromConfig(loadedConfig))
      setConfig(loadedConfig)
    }
  }, [loadedConfig, draft, savedDiscoverySignatureRef, setConfig])
}

function ConfigSettingsInner({
  activeSectionId,
  agentLayout,
  agentModel,
  subpage,
  onConfigSaved,
  onMainModelChanged,
  importInputRef,
  scopeProfile
}: ConfigSettingsProps & { scopeProfile: string | undefined }) {
  const owner = useSettingsOwner()
  const requestScope = useSettingsRequestScope(scopeProfile)
  const queryClient = useQueryClient()
  const { t } = useI18n()
  const c = t.settings.config
  const keepAwakeMode = useStore($keepAwakeMode)

  const keepAwakeOptions = keepAwakeOptionsFor(c)

  const disableF12 = useStore($disableF12)
  const alwaysExternalLinks = useStore($alwaysExternalLinks)
  // The editable draft is local (debounced autosave watches it), but it's seeded
  // from — and saved back through — the shared config cache, so edits are visible
  // in the MCP/model surfaces and reopening the page doesn't reload-flash.
  // The owner route retains one editor draft across section/presentation
  // changes; the global page keeps a local one.
  const retainedDraft = useContext(ConfigSettingsDraftContext)
  const localDraft = useRef<ConfigSettingsDraft | null>(null)
  const draft = retainedDraft ?? localDraft
  const [config, setConfig] = useState<ThorConfigRecord | null>(() => draft.current?.config ?? null)

  const {
    data: loadedConfig,
    isError: configLoadFailed,
    refetch: refetchConfig,
    writeScope
  } = useThorConfigRecord(requestScope)

  const desktopReadAloud = useStore($autoSpeakReplies)

  // Writes land on the same cache key the query above reads (base key when
  // following the active profile, suffixed when a scope override is set).
  const writeConfigCache = useMemo(() => thorConfigCacheWriter(requestScope), [requestScope])

  const {
    data: schemaResponse,
    isError: schemaFailed,
    refetch: refetchSchema
  } = useQuery({
    // Base key when following the active profile (matches every pre-existing
    // consumer); suffixed only for an explicit scope override.
    queryKey: configSchemaKey(owner, scopeProfile),
    queryFn: () => getThorConfigSchema(requestScope),
    staleTime: 5 * 60 * 1000
  })

  const schema = schemaResponse?.fields ?? null
  const { elevenLabsVoiceLabels, elevenLabsVoiceOptions } = useElevenLabsVoices(requestScope)
  const savedDiscoverySignatureRef = useRef<string | undefined>(undefined)

  const [saveVersion, setSaveVersion] = useState(() =>
    draft.current && draft.current.version > draft.current.savedVersion ? draft.current.version : 0
  )

  const mounted = useMountedRef()

  useConfigDraftSync({ draft, loadedConfig, owner, savedDiscoverySignatureRef, scopeProfile, setConfig, writeScope })

  // A profile switch invalidates (but doesn't clear) the shared config query,
  // so a local draft would otherwise keep profile A's data and autosave it
  // into B. An owner-pinned draft is not the window's to drop.
  useOnProfileSwitch(() => {
    if (owner) {
      return
    }

    draft.current = null
    savedDiscoverySignatureRef.current = undefined
    setConfig(null)
    setSaveVersion(0)
  })


  // eslint-disable-next-line no-restricted-syntax -- autosave bookkeeping refs, not an atom mirror
  useEffect(() => {
    const pending = draft.current

    if (!config || !pending || saveVersion === 0) {
      return
    }

    const v = saveVersion
    const snapshot = config

    const timer = window.setTimeout(() => {
      // Chained onto the queue (not fired directly) so an older save that's
      // still awaiting its response can't land after this one and undo its
      // baseline advance — each save's diff is computed once its predecessor
      // has fully resolved. A queued save still runs after the page closes:
      // only a newer save of the same draft supersedes it.
      pending.queue = pending.queue.then(async () => {
        if (pending.savedVersion >= v) {
          return
        }

        try {
          const patch = await saveDraftSnapshot(pending, v, snapshot, c.autosaveFailed)

          // A background GET that started before this PUT can resolve
          // afterwards and paint the pre-save record over the draft.
          await queryClient.cancelQueries({ queryKey: thorConfigKey(pending.writeScope), exact: true })
          thorConfigCacheWriter(pending.writeScope)(snapshot)
          const savedScope = pending.writeScope

          recordSettingsSaved(patch, schema ?? {}, typeof savedScope === 'string' ? savedScope : savedScope?.profile)

          if ('memory' in patch) {
            refreshMemoryStatus()
          }

          if (pending.version === v) {
            // The repo-discovery scan reads the ACTIVE profile's workspace
            // policy; skip it when this page edits another agent.
            if (!owner && scopeProfile == null) {
              const discoverySignature = repoDiscoveryPolicySignature(repoDiscoveryPolicyFromConfig(snapshot))

              if (savedDiscoverySignatureRef.current !== discoverySignature) {
                savedDiscoverySignatureRef.current = discoverySignature
                await scanAndRecordRepos(true)
              }
            }

            if (!owner || mounted.current) {
              onConfigSaved?.()
            }
          }
        } catch (err) {
          if (pending.version === v) {
            notifyError(err, c.autosaveFailed)
          }
        }
      })
    }, 550)

    return () => window.clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- copy/schema are stable per mount
  }, [config, draft, onConfigSaved, owner, queryClient, saveVersion, scopeProfile])

  /** *removed*: entries the user deleted in this edit (saved as `unset`). */
  const applyConfig = (next: ThorConfigRecord, removed: readonly string[][] = []) => {
    if (!draft.current) {
      return
    }

    const version = draft.current.version + 1
    draft.current.removals.push(...removed.map(path => ({ path, version })))
    draft.current.config = next
    draft.current.version = version
    setConfig(next)
    setSaveVersion(version)
  }

  const updateConfig = (next: ThorConfigRecord) => {
    // Guard the single most destructive config edit: clearing the entire
    // "Enabled Toolsets" list silently disables memory, terminal, web search,
    // delegation, and most tools, and a stray select-all + Backspace can do it.
    // Auto-save is debounced with no undo, so confirm a non-empty → empty
    // transition before applying it. Every other edit passes through untouched.
    if (config && clearsEnabledToolsets(config, next)) {
      void confirm({ destructive: true, title: c.toolsetsWipeConfirm }).then(ok => {
        if (ok) {
          applyConfig(next)
        }
      })

      return
    }

    applyConfig(next)
  }

  const sectionFields = useMemo(() => {
    if (!schema || !config) {
      return new Map<string, [string, ConfigFieldSchema][]>()
    }

    return sectionFieldEntries(schema, config)
  }, [schema, config])

  const { fields, showAttachments, showDesktopSettings, showModelSettings, showSharedMetrics } = configPageVisibility(
    sectionFields,
    activeSectionId,
    subpage,
    agentModel
  )

  // Deep-link target from the command palette (?field=<key>): scroll the row
  // into view and flash it, then drop the param so it doesn't re-fire.
  const [searchParams, setSearchParams] = useSearchParams()
  const targetField = searchParams.get('field')

  useSettingDeepLink(`config:${activeSectionId}`, page => subpage === undefined || page === subpage)

  useEffect(() => {
    if (!targetField || !config || !schema) {
      return
    }

    const element = document.getElementById(
      `setting-field-${targetField === DELEGATION_ROUTE_COMPANION_KEY ? 'delegation.model' : targetField}`
    )

    if (!element) {
      return
    }

    element.scrollIntoView({ behavior: 'smooth', block: 'center' })

    if (!element.hasAttribute('tabindex')) {
      element.tabIndex = -1
    }

    element.focus({ preventScroll: true })
    element.classList.add('setting-field-highlight')

    const timeout = window.setTimeout(() => element.classList.remove('setting-field-highlight'), 1600)

    setSearchParams(
      previous => {
        const next = new URLSearchParams(previous)
        next.delete('field')

        return next
      },
      { replace: true }
    )

    return () => window.clearTimeout(timeout)
  }, [activeSectionId, config, schema, setSearchParams, subpage, targetField])

  function handleImport(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0]

    if (!file) {
      return
    }

    const reader = new FileReader()

    reader.onload = () => {
      try {
        updateConfig(JSON.parse(String(reader.result)))
        notify({ kind: 'success', title: c.imported, message: t.common.saving })
      } catch (err) {
        notifyError(err, c.invalidJson)
      }
    }

    reader.readAsText(file)
    e.target.value = ''
  }

  // Keep the model controller and pending MoA saves at a stable position when
  // selecting siblings or returning to the first page through the parent.
  const renderPage = (children: ReactNode) => (
    <SettingsContent bare={agentLayout}>
      <SettingsProfileScope className="mb-5" />
      {activeSectionId === 'model' && (
        <div className={showModelSettings ? 'mb-6' : undefined}>
          <ModelSettings
            onMainModelChanged={onMainModelChanged}
            scopeProfile={scopeProfile}
            subpage={agentModel ? undefined : subpage}
          />
        </div>
      )}
      {children}
      <input
        accept=".json,application/json"
        className="hidden"
        onChange={handleImport}
        ref={importInputRef}
        type="file"
      />
    </SettingsContent>
  )

  if (!config || !schema) {
    // A failed config/schema fetch must surface a retry, not spin forever.
    if ((configLoadFailed && !config) || (schemaFailed && !schema)) {
      return (
        <div className="flex h-full min-h-0 flex-1">
          <PanelEmpty
            action={
              <Button
                onClick={() => {
                  void refetchConfig()
                  void refetchSchema()
                }}
                size="sm"
              >
                {t.skills.refresh}
              </Button>
            }
            icon="error"
            title={c.failedLoad}
          />
        </div>
      )
    }

    // Every section keeps its shape via a skeleton; model gets its bespoke one
    // (its catalog fetch is the slow part), the rest the shared field rhythm.
    if (showModelSettings) {
      return (
        <SettingsContent>
          <SettingsProfileScope className="mb-5" />
          <div className="mb-6">
            <ModelSettingsSkeleton subpage={subpage} />
          </div>
        </SettingsContent>
      )
    }

    return <SettingsSkeleton sections={[{ rows: 6 }]} />
  }

  const visibleFields = (
    activeSectionId === 'voice' ? fields.filter(([key]) => voiceFieldVisible(key, config)) : fields
  ).filter(([key]) => key !== DELEGATION_ROUTE_COMPANION_KEY)

  const showEmptyState =
    visibleFields.length === 0 &&
    (subpage === undefined
      ? activeSectionId !== 'chat'
      : !showModelSettings && !showDesktopSettings && !showAttachments && !showSharedMetrics)

  return renderPage(
    <>
      {/* Device-local desktop prefs (not config.yaml) — they live here since
          keeping the machine awake and the global Quick Entry chord are both
          power-user, this-computer-only knobs. */}
      {showDesktopSettings && (
        <>
          <ListRow
            action={
              <SegmentedControl
                onChange={mode => {
                  triggerHaptic('selection')
                  setKeepAwakeMode(mode)
                }}
                options={keepAwakeOptions}
                value={keepAwakeMode}
              />
            }
            description={c.keepAwakeDesc}
            id={settingElementId(SETTING_IDS.advanced.keepAwake)}
            title={c.keepAwakeTitle}
          />
          <ToggleRow
            checked={disableF12}
            description={c.disableF12Desc}
            id={settingElementId(SETTING_IDS.advanced.disableF12)}
            label={c.disableF12Title}
            onChange={setDisableF12}
          />
          <ToggleRow
            checked={alwaysExternalLinks}
            description={c.alwaysExternalLinksDesc}
            label={c.alwaysExternalLinksTitle}
            onChange={setAlwaysExternalLinks}
          />
          <QuickEntrySettings />
          <OnboardingSettings />
        </>
      )}
      {/* Device-local attach/preview byte cap (main-process IPC guard). Chat is
          where image-attachment behavior already lives, so this sits above the
          schema fields for that section. */}
      {showAttachments ? <AttachmentSizeSetting /> : null}
      {/* Shared metrics are two coupled opt-ins with a consent side effect, so they
          go through their own RPC rather than the generic field autosave. */}
      {showSharedMetrics ? <SharedMetricsSettings /> : null}
      <MemoryLayersSlot
        builtin={{
          memory: getNested(config, 'memory.memory_enabled') !== false,
          user: getNested(config, 'memory.user_profile_enabled') !== false
        }}
        profile={scopeProfile}
        provider={asText(getNested(config, 'memory.provider'))}
        sectionId={activeSectionId}
        subpage={subpage}
      />
      {/* Routing picks the strategy and owns its routes; the subagent model row below is the
          Default strategy's route and goes inert while another strategy decides. */}
      <DelegationRoutingSlot
        readScope={scopeProfile}
        sectionId={activeSectionId}
        subpage={subpage}
        writeScope={writeScope}
      />
      {activeSectionId === 'voice' ? (
        <>
          {/* Desktop's own read-aloud switch: the same preference as the composer's toggle, for
              every window and profile. voice.auto_tts below stays the messaging/CLI setting of
              the profile being edited (#119885). */}
          <ToggleRow
            checked={desktopReadAloud}
            description={c.desktopReadAloudDesc}
            label={c.desktopReadAloudTitle}
            onChange={on => void setAutoSpeakReplies(on)}
          />
          <ListRow description={c.voiceShortcutHintDesc} title={c.voiceShortcutHintTitle} />
        </>
      ) : null}
      {showEmptyState ? (
        <EmptyState description={c.emptyDesc} title={c.emptyTitle} />
      ) : visibleFields.length === 0 ? null : (
        <div className="grid gap-1">
          {visibleFields.map(([key, field]) => (
            <div className="scroll-mt-6 rounded-lg" id={`setting-field-${key}`} key={key}>
              {key === 'delegation.model' ? (
                <SubagentModelGate scope={writeScope ?? scopeProfile}>
                  <DelegationRouteRow
                    config={config}
                    onConfigChange={updateConfig}
                    scope={writeScope ?? scopeProfile}
                  />
                </SubagentModelGate>
              ) : (
                <ConfigField
                  descriptionExtra={
                    key === 'memory.provider' && isExternalMemoryProvider(getNested(config, key)) ? (
                      <MemoryConnect profile={scopeProfile} provider={String(getNested(config, key))} />
                    ) : undefined
                  }
                  enumOptions={
                    key === 'tts.elevenlabs.voice_id'
                      ? enumOptionsFor(key, getNested(config, key), config, elevenLabsVoiceOptions ?? undefined)
                      : enumOptionsFor(key, getNested(config, key), config)
                  }
                  onChange={value => updateConfig(setConfigField(config, key, value))}
                  optionLabels={key === 'tts.elevenlabs.voice_id' ? elevenLabsVoiceLabels : undefined}
                  schema={field}
                  schemaKey={key}
                  value={configFieldValue(config, key)}
                />
              )}
              {key === 'memory.provider' && isExternalMemoryProvider(getNested(config, key)) ? (
                <ProviderConfigPanel
                  key={String(getNested(config, key))}
                  profile={scopeProfile}
                  provider={String(getNested(config, key))}
                />
              ) : null}
            </div>
          ))}
        </div>
      )}
    </>
  )
}

/** Free-form MB cap for Desktop's data-URL attach/preview path (main-process). */
function AttachmentSizeSetting() {
  const { t } = useI18n()
  const c = t.settings.config
  const stored = useStore($dataUrlReadMaxMb)
  const [draft, setDraft] = useState(String(stored))

  useEffect(() => {
    void refreshDataUrlReadMaxMb()
  }, [])

  useEffect(() => {
    setDraft(String(stored))
  }, [stored])

  const commit = () => {
    // An empty draft means "reset to the default", not the 1 MB floor
    // (Number('') === 0 would otherwise clamp down to the floor).
    const applied = draft.trim() === '' ? DATA_URL_READ_DEFAULT_MAX_MB : clampDataUrlReadMaxMb(draft)

    // Unchanged: snap the draft back to the stored value and skip the
    // pointless IPC write + haptic.
    if (applied === stored) {
      setDraft(String(stored))

      return
    }

    void setDataUrlReadMaxMb(applied).then(next => {
      setDraft(String(next))

      // On a bridge write failure the store keeps the old value; only
      // celebrate when the new cap actually landed.
      if (next === applied) {
        triggerHaptic('selection')
      }
    })
  }

  return (
    <ListRow
      action={
        <div className="flex items-center gap-2">
          <Input
            aria-label={c.attachmentSizeLabel}
            className="w-20"
            inputMode="numeric"
            max={DATA_URL_READ_MAX_MAX_MB}
            min={DATA_URL_READ_MIN_MAX_MB}
            onBlur={commit}
            onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {
              if (isSubmitEnter(event)) {
                event.currentTarget.blur()
              }
            }}
            type="number"
            value={draft}
          />
          <span className="text-[length:var(--conversation-caption-font-size)] text-(--ui-text-tertiary)">
            {c.attachmentSizeUnit}
          </span>
        </div>
      }
      description={c.attachmentSizeDesc}
      id={settingElementId(SETTING_IDS.chat.attachmentSize)}
      title={c.attachmentSizeTitle}
    />
  )
}
