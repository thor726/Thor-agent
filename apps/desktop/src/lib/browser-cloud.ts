import type {
  DesktopCloudAgentSignInResult,
  DesktopCloudDiscoverResult,
  DesktopCloudStatus,
  ThorApiRequest
} from '@/global'
import { signInSavedConnection } from '@/lib/browser-saved-connection-oauth'
import type { BrowserSavedConnections } from '@/lib/browser-saved-connections'
import { createCloudMachinesClient } from '@/lib/cloud-machines-client'

type Api = <T>(request: ThorApiRequest) => Promise<T>

/**
 * Thor Cloud for the Webapp. Native Desktop lists cloud agents through its own portal browser
 * session; a browser tab has none, so the gateway serving it asks Thor Portal with its own sign-in
 * (`GET /api/cloud/agents`). Signing in to one agent is the serving gateway's saved-connection
 * OAuth, the flow Settings ▸ Gateway already runs here.
 */
export function createBrowserCloudBridge({
  api,
  relays
}: {
  api: Api
  relays: BrowserSavedConnections | null
}): Window['thorDesktop']['cloud'] {
  const status = async (): Promise<DesktopCloudStatus> => {
    // `/api/portal` is retired: the ThorHub status comes from the `thor` card of
    // `/api/providers/oauth` (logged_in + source_label, the portal base URL).
    const { providers } = await api<{
      providers: Array<{ id: string; status: { logged_in?: boolean; source_label?: string | null } }>
    }>({ path: '/api/providers/oauth' })

    const thor = providers.find(p => p.id === 'thor')

    const portalUrl =
      thor?.status.source_label && thor.status.source_label.startsWith('http') ? thor.status.source_label : ''

    return { portalBaseUrl: portalUrl, signedIn: Boolean(thor?.status.logged_in) }
  }

  return {
    // The Machines page's account list, read from the serving gateway (it
    // holds the ThorHub login); no connection pin, this tab's gateway is it.
    machines: createCloudMachinesClient({ api }),
    status,
    // The install signs in to Thor Portal from Settings ▸ Providers; a browser tab cannot run it here.
    login: async () => ({ ...(await status()), ok: false }),
    logout: async () => ({ ...(await status()), ok: false }),
    cancelLogin: async () => ({ cancelled: false }),
    loginUrl: async () => ({ url: null }),
    discover: (org?: string) =>
      api<DesktopCloudDiscoverResult>({
        path: `/api/cloud/agents${org ? `?org=${encodeURIComponent(org)}` : ''}`,
        timeoutMs: 30_000
      }),
    agentSignIn: async (dashboardUrl: string): Promise<DesktopCloudAgentSignInResult> => {
      if (!relays) {
        return { baseUrl: dashboardUrl, connected: false }
      }

      const label = new URL(dashboardUrl).hostname.split('.')[0] || 'Thor Cloud'
      const result = await signInSavedConnection(api, relays, dashboardUrl, { kind: 'cloud', label })

      return { baseUrl: dashboardUrl, connected: result.connected, connectionId: result.connectionId }
    }
  }
}
