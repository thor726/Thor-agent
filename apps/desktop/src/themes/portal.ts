import { EMOJI_FALLBACK, THAI_SANS_FALLBACK } from './font-stacks'
import type { DesktopTheme } from './types'

// Thor Forge: black #07070d and gold #FFD700, the ThorHub/ThorUI identity.
// Dark mode's primary is the gold itself; light mode deepens it to AA ink.
export const portalTheme: DesktopTheme = {
  name: 'portal',
  label: 'Thor Forge',
  description: 'Black and gold Thor surfaces, hammer and lightning',
  colors: {
    background: '#f7f3e8',
    foreground: '#171410',
    card: '#fffdf5',
    cardForeground: '#171410',
    muted: '#ece5d3',
    mutedForeground: '#5c5546',
    popover: '#fffdf5',
    popoverForeground: '#171410',
    primary: '#8a6d00',
    primaryForeground: '#fffdf5',
    secondary: '#ece5d3',
    secondaryForeground: '#2e2a20',
    accent: '#f3ead2',
    accentForeground: '#171410',
    border: '#ddd3ba',
    input: '#c9bb96',
    ring: '#8a6d00',
    destructive: '#b3293d',
    destructiveForeground: '#ffffff',
    sidebarBackground: '#f1ead9',
    sidebarBorder: '#ddd3ba',
    userBubble: '#f3ead2',
    userBubbleBorder: '#ddd3ba'
  },
  darkColors: {
    background: '#07070d',
    foreground: '#f5efdd',
    card: '#12121c',
    cardForeground: '#f5efdd',
    muted: '#1a1a24',
    mutedForeground: '#b3ab97',
    popover: '#0d0d16',
    popoverForeground: '#f5efdd',
    primary: '#ffd700',
    primaryForeground: '#171410',
    secondary: '#1e1e28',
    secondaryForeground: '#f5efdd',
    accent: '#26221a',
    accentForeground: '#f5efdd',
    border: '#2c2a33',
    input: '#3d3a2e',
    ring: '#ffd700',
    destructive: '#f0949e',
    destructiveForeground: '#0e0e10',
    sidebarBackground: '#0a0a12',
    sidebarBorder: '#1c1a26',
    userBubble: '#1a180f',
    userBubbleBorder: '#3d3413'
  },
  typography: {
    fontSans: `"Mona Sans", ${THAI_SANS_FALLBACK}, system-ui, sans-serif, ${EMOJI_FALLBACK}`,
    fontUrl: '',
    lineHeight: '1.5',
    letterSpacing: '0'
  },
  // Palette surfaces only; brand marks and the flat-overlay look belong to the redesigned shell
  // (app/redesign/tokens/color.css), so they follow the shell rather than this skin.
  // `--portal-skin-window` is the redesigned shell's window canvas (rails and band): dark is the pages'
  // and Variation 1's navy #0a0a1a (895/856, 147:7470), light Brand rev's #ededed. The panels are
  // derived from it and from the background above (#07071a, the stage). Nothing outside the
  // redesign reads it.
  customCSS: `
    :root {
      --ui-bg-chrome: var(--theme-background-seed);
      --ui-bg-elevated: var(--theme-elevated-seed);
      --portal-skin-window: #f1ead9;
    }
    :root.dark {
      --portal-skin-window: #07070d;
    }
  `
}
