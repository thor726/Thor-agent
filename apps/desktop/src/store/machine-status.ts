import { useStore } from '@nanostores/react'

import { $activeConnectionId } from '@/store/connections'
import { $fleetRoster } from '@/store/fleet-roster'
import { $primaryGatewayRoute } from '@/store/gateway-primary-route'
import { machineOrderKey } from '@/store/portal-agent-order'
import { $gatewayState } from '@/store/session'

/**
 * A machine's status, the ONE source every place that shows it reads (sidebar row, its details
 * popover, pickers), so no two places say different things about the same machine. Thor has no
 * cloud machines, so a machine is simply its gateway state (the window's own) or the roster's
 * reach for it (another machine).
 */
export type MachineState = 'open' | 'connecting' | 'idle' | 'closed' | 'error'

interface RosterSourceReach {
  connectionId: null | string
  error?: string
  kind?: string
  needsSignIn?: boolean
  reachable?: boolean
}

/** What a machine's saved row adds to its state. Kept for call-site parity with
 *  the surfaces that pass row facts; Thor rows carry neither fact. */
export interface MachineRowFacts {
  cloud: boolean
  failed: boolean
}

const NO_ROW_FACTS: MachineRowFacts = { cloud: false, failed: false }

export function machineRowFacts(
  connectionId: null | string,
  registry: null | { connections: readonly { id: string }[] },
  failures: Readonly<Record<string, string>>
): MachineRowFacts {
  void registry

  return { cloud: false, failed: Boolean(connectionId && failures[connectionId]) }
}

export function machineState(
  connectionId: null | string,
  selected: boolean,
  gatewayState: MachineState,
  roster: null | { sources: readonly RosterSourceReach[] },
  { cloud, failed }: MachineRowFacts = NO_ROW_FACTS
): MachineState {
  const machineKey = machineOrderKey(connectionId)
  const source = roster?.sources.find(source => machineOrderKey(source.connectionId) === machineKey)

  if (failed && !selected) {
    return 'error'
  }

  if (selected) {
    // A saved machine row that is reachable on demand (or parked on a sign-in
    // prompt) reads available while its socket is idle/closed; a live dial
    // still shows as connecting.
    if (
      (gatewayState === 'idle' || gatewayState === 'closed') &&
      (cloud || (source?.needsSignIn && source.reachable))
    ) {
      return 'open'
    }

    return gatewayState
  }

  return source ? (source.reachable ? 'open' : 'closed') : 'idle'
}

/** `machineState` for one machine, from the stores every surface shares. A null id is the window's
 *  own machine, keyed on its primary route when no live connection names it. */
export function useMachineState(connectionId: null | string): MachineState {
  const roster = useStore($fleetRoster)
  const active = useStore($activeConnectionId)
  const primaryRoute = useStore($primaryGatewayRoute)
  const gatewayState = useStore($gatewayState)
  const windowRow = active ?? primaryRoute.connectionId
  const row = connectionId ?? windowRow
  const selected = machineOrderKey(row) === machineOrderKey(windowRow)

  return machineState(row, selected, gatewayState, roster)
}
