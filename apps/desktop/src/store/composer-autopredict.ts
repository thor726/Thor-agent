/**
 * Whether the composer predicts what you are about to type.
 *
 * On by default: an empty composer shows the gateway's next-message
 * suggestion as dim ghost text (Tab / right arrow takes it as a draft). Off
 * paints nothing and leaves those keys to the editor, so the composer stays
 * quiet while the user types.
 */

import { Codecs, persistentAtom } from '@/lib/persisted'

const KEY = 'thor.desktop.composerAutopredict.v1'

export const $composerAutopredict = persistentAtom(KEY, true, Codecs.bool)

export function setComposerAutopredict(enabled: boolean): void {
  $composerAutopredict.set(enabled)
}
