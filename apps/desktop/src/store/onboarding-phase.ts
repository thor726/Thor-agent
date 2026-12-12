import { atom } from 'nanostores'

/** Where first-run onboarding is: `shown` while it runs, then how it ended. Funnel telemetry reads it. */
export type OnboardingPhase = 'done' | 'failed' | 'idle' | 'shown' | 'skipped'

export const $onboardingPhase = atom<OnboardingPhase>('idle')

/** The redesign setup guide's phase, beside classic onboarding's. `shown` while the guide runs;
 *  discovery's splash triggers wait for it the way they wait for onboarding. */
export const $setupGuidePhase = atom<OnboardingPhase>('idle')
