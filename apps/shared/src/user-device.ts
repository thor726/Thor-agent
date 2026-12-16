// The Desktop's "Execution on this computer" bridge: what Electron main and the
// renderer exchange over IPC. The backend device tool is not in core yet, so
// the device.* shapes live here until its sender lands.
import type { UserDeviceDescriptor, UserDeviceOff } from './gateway-contract.generated.js'

export type { UserDeviceDescriptor, UserDeviceOff }

export interface DeviceAuthorizeRequestParams {
  session_id: string
  device_id: string
  tool: string
  summary: string
  detail?: string | null
  tool_call_id?: string | null
}

export interface DeviceAuthorizeResult {
  grant?: string | null
  scope?: 'once' | 'session' | null
  expires_in_s?: number | null
  denied?: boolean | null
  reason?: string | null
}

export interface DeviceExecRequestParams {
  session_id: string
  device_id: string
  exec_id: string
  grant: string
  command: string
  login?: boolean
  timeout_s?: number
  stdin?: string | null
  cwd?: string | null
}

export interface DeviceExecResult {
  output: string
  exit_code: number
  truncated?: boolean
}

export interface DeviceCancelRequestParams {
  session_id: string
  device_id: string
  exec_id: string
}

export interface DeviceCancelResult {
  cancelled: boolean
}

export interface DeviceReleaseRequestParams {
  session_id: string
  device_id: string
  grant: string
}

export interface DeviceReleaseResult {
  released?: boolean
}

/** The setting. `off` is the default: every request is refused. */
export type UserDeviceMode = 'always' | 'ask' | 'off'

/**
 * What a connection to another machine is told: the full descriptor while the setting is on; while
 * it is Off only the install id and `off` (a backend that reconnects learns "turned off", never the
 * computer's hostname, user, home or OS).
 */
export type UserDeviceDeclaration = UserDeviceDescriptor | UserDeviceOff

export const USER_DEVICE_MODES: readonly UserDeviceMode[] = ['off', 'ask', 'always']

export const isUserDeviceMode = (value: unknown): value is UserDeviceMode =>
  typeof value === 'string' && (USER_DEVICE_MODES as readonly string[]).includes(value)

/** JSON-RPC error codes the device.* requests answer with (tui_gateway/contracts/server_requests.py). */
export const DEVICE_REFUSED = 4403
export const DEVICE_NOT_THIS = 4404
export const DEVICE_CANNOT_RUN = 4500

export type DeviceGrantScope = 'once' | 'session'

/** A main-process answer: the result, or the JSON-RPC error the renderer relays. */
export type UserDeviceAnswer<T> = { ok: false; code: number; message: string } | { ok: true; result: T }

/** `device.authorize` as main sees it: `ask` means the renderer must show the consent card. */
export type UserDeviceAuthorizeAnswer = UserDeviceAnswer<DeviceAuthorizeResult | { ask: true }>

/** Everything the Settings row and the declaration need, in one read. */
export interface UserDeviceState {
  mode: UserDeviceMode
  /** The descriptor this window declares when mode is not `off` (its `mode` mirrors the setting). */
  descriptor: Omit<UserDeviceDescriptor, 'mode'>
}

/** The declaration for *state*: nothing about the machine leaves the app while the setting is Off. */
export function userDeviceDeclaration(state: UserDeviceState): UserDeviceDeclaration {
  return state.mode === 'off'
    ? { device_id: state.descriptor.device_id, mode: 'off' }
    : { ...state.descriptor, mode: state.mode }
}
