import { useStore } from '@nanostores/react'
import { useNavigate } from 'react-router'

import { agentSettingsFullHref } from '@/app/agent-settings/settings-routes'
import { Button } from '@/components/ui/button'
import { Codicon } from '@/components/ui/codicon'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  dropdownMenuRow,
  DropdownMenuSeparator,
  DropdownMenuTrigger
} from '@/components/ui/dropdown-menu'
import { Tip } from '@/components/ui/tooltip'
import { useI18n } from '@/i18n'
import { cn } from '@/lib/utils'
import { $activeConnectionId } from '@/store/connections'
import { $activeGatewayProfile } from '@/store/profile'
import { $wakeWord, toggleWakeWord } from '@/store/wake-word'

import { GHOST_ICON_BTN } from '../control-classes'

import { PORTAL_TIP_DELAY } from './tip'

/** The hint copy echoes the configured phrase: "hey thor" reads as "Hey Thor". */
function titleCasePhrase(phrase: string) {
  return phrase.replace(/\b\p{L}/gu, letter => letter.toUpperCase())
}

interface PortalVoiceOptionsMenuProps {
  autoSpeak: boolean
  disabled: boolean
  onToggleAutoSpeak: () => void
  profile?: null | string
}

/**
 * The split `▾` beside the mic: wake word and read-aloud toggles, then the way to the agent's
 * Voice settings. The engine picker and its missing-key banner live THERE now, not in this tray —
 * a quick toggle should not become a configuration surface.
 */
export function PortalVoiceOptionsMenu({ autoSpeak, disabled, onToggleAutoSpeak, profile }: PortalVoiceOptionsMenuProps) {
  const { t } = useI18n()
  const c = t.composer
  const navigate = useNavigate()
  const wake = useStore($wakeWord)
  const activeProfile = useStore($activeGatewayProfile)
  const connectionId = useStore($activeConnectionId)
  const phrase = wake.phrase || 'hey thor'
  const wakeOn = wake.listening || wake.enabled

  return (
    <DropdownMenu
    >
      <Tip delayDuration={PORTAL_TIP_DELAY} hoverable label={c.voiceOptions} placement="control">
        <DropdownMenuTrigger asChild>
          <Button
            aria-label={c.voiceOptions}
            className={cn(GHOST_ICON_BTN, 'portal-composer-voice-toggle')}
            disabled={disabled}
            size="icon"
            type="button"
            variant="ghost"
          >
            <Codicon name="chevron-down" size="0.75rem" />
          </Button>
        </DropdownMenuTrigger>
      </Tip>
      <DropdownMenuContent align="end" className="min-w-56">
        <DropdownMenuItem
          aria-checked={wakeOn}
          className={cn(dropdownMenuRow, 'portal-composer-voice-row')}
          disabled={disabled || wake.pending}
          onSelect={event => {
            event.preventDefault()
            const next = !wakeOn

            void toggleWakeWord()
          }}
          role="menuitemcheckbox"
        >
          <span aria-hidden className="sw portal-composer-switch" />
          <span className="min-w-0 flex-1">
            <span className="block">{c.wakeWordLabel}</span>
            <span className="portal-composer-voice-hint">{c.wakeWordHint(titleCasePhrase(phrase))}</span>
          </span>
        </DropdownMenuItem>
        <DropdownMenuItem
          aria-checked={autoSpeak}
          className={cn(dropdownMenuRow, 'portal-composer-voice-row')}
          disabled={disabled}
          onSelect={event => {
            event.preventDefault()
            onToggleAutoSpeak()
          }}
          role="menuitemcheckbox"
        >
          <span aria-hidden className="sw portal-composer-switch" />
          <span className="min-w-0 flex-1">{c.speakReplies}</span>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          className={dropdownMenuRow}
          onSelect={() => {
            void navigate(
              agentSettingsFullHref(
                { connectionId, profile: (profile || activeProfile || 'default').trim() || 'default' },
                'voice'
              )
            )
          }}
        >
          <span>{c.voiceSettings}</span>
          <span aria-hidden className="ms-auto text-(--ui-text-tertiary)">
            ›
          </span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
