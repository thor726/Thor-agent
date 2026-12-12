import { $apiRequestScope } from '@/api/client'
import type { NewAgentOwner } from '@/store/agent-sidebar-preferences'
import { $activeConnectionId } from '@/store/connections'
import { machineOrderKey } from '@/store/portal-agent-order'
import { $activeGatewayProfile } from '@/store/profile'

/** A new agent's home: the given owner's machine and profile, else the window's own.
 *  (The Agents page button lands with agent-settings; the target rule lives here
 *  so the sidebar's New agent entry and its tests share it.) */
export const newAgentTarget = (owner?: NewAgentOwner) => ({
  kind: 'create' as const,
  owner: {
    connectionId: machineOrderKey(owner?.connectionId ?? $apiRequestScope.get().connectionId ?? $activeConnectionId.get()),
    profile: owner?.profile ?? $activeGatewayProfile.get()
  }
})
