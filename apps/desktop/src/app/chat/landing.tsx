import { useStore } from '@nanostores/react'
import { type ReactNode, useMemo } from 'react'

import { LandingGreeting } from '@/app/discovery/starter-ideas'
import { $introHoldsThread } from '@/components/onboarding/first-run/intro'
import { useStoreSelector } from '@/lib/use-session-slice'
import { $introSplash } from '@/store/intro-splash'
import { $introView } from '@/store/onboarding-intro'
import { $freshDraftReady, $introPersonality, $introSeed } from '@/store/session'
import { $setupGuideOnboarding } from '@/store/shell-policy'
import { usePortalShell } from '@/store/shell-variant'
import { isAuxiliaryWindow, isMainWindow } from '@/store/windows'

import type { ComposerTarget } from './composer/focus'
import { shouldShowIntro } from './intro-visibility'

/** Classic's first-run intro on the main window's primary chat; the redesign's setup guide
 *  replaces it, so none of it holds the thread or marks the guide as arrived there. */
export function useClassicIntro(isPrimary: boolean) {
  const setupGuide = useStore($setupGuideOnboarding)
  const classicPrimary = !setupGuide && isPrimary && isMainWindow()
  const introHoldsThread = useStore($introHoldsThread) && classicPrimary
  const guideStarted = useStoreSelector($introView, view => view === 'intro' || view === 'ended') && !setupGuide

  return { classicPrimary, guideStarted, introHoldsThread }
}

export function useChatLanding(
  showIntro: boolean,
  onboarding: boolean,
  setup: boolean,
  personality?: string,
  seed?: number
) {
  const enabled = usePortalShell()
  const centered = enabled && showIntro && !onboarding && !setup

  return { centered, intro: showIntro && !centered ? { personality, seed } : undefined }
}

interface ComposerLanding {
  /** What the landing lays above the composer: a newcomer's greeting. */
  around?: { above: ReactNode }
  /** The composer waits for a connection. */
  disabled: boolean
}

/** The composer's part in the primary chat's centred landing. */
export function useComposerLanding(
  centered: boolean,
  primary: boolean,
  target: ComposerTarget,
  gatewayOpen: boolean
): ComposerLanding {
  const landing = centered && primary

  const around = useMemo(
    () => (landing ? { above: <LandingGreeting target={target} /> } : undefined),
    [landing, target]
  )

  return { around, disabled: !gatewayOpen }
}

interface EmptyChatLandingOptions {
  activeSessionId: null | string
  gatewayOpen: boolean
  introHoldsThread: boolean
  isPrimary: boolean
  messagesEmpty: boolean
  routedSessionView: boolean
  selectedSessionId: null | string
  setupChat: boolean
  target: ComposerTarget
}

/** The empty chat's landing, whole: whether the intro shows at all, classic's intro or the
 *  redesign's centred greeting above the composer. */
export function useEmptyChatLanding(options: EmptyChatLandingOptions) {
  const freshDraftReady = useStore($freshDraftReady)
  const introPersonality = useStore($introPersonality)
  const introSeed = useStore($introSeed)
  const introSplash = useStore($introSplash)

  const showIntro = shouldShowIntro({
    activeSessionId: options.activeSessionId,
    auxiliaryWindow: isAuxiliaryWindow(),
    enabled: introSplash,
    freshDraftReady,
    messagesEmpty: options.messagesEmpty,
    primary: options.isPrimary,
    routedSessionView: options.routedSessionView,
    selectedSessionId: options.selectedSessionId
  })

  const landing = useChatLanding(showIntro, options.introHoldsThread, options.setupChat, introPersonality, introSeed)

  const composerLanding = useComposerLanding(landing.centered, options.isPrimary, options.target, options.gatewayOpen)

  return { composerLanding, landing }
}
