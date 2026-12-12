/**
 * Release kill switch for the redesigned (Portal) desktop shell.
 *
 * While this is `false` the redesign is not released: the renderer defaults
 * to classic, ignores persisted opt-in values, and hides the Settings toggle
 * and its search entry from users. Flip it to `true` only once the redesign
 * is complete; flipping it back to `false` ships a patch without the
 * redesign (Electron main window chrome included).
 *
 * Developers can still preview the redesign locally with `?shell=redesign`.
 */
export const PORTAL_SHELL_RELEASE_ENABLED: boolean = false
