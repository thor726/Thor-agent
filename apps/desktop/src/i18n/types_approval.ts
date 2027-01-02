export interface ApprovalCopy {
  gatewayDisconnected: string
  sendFailed: string
  reconnect: string
  timedOutSystemLine: string
  openSafetySettings: string
  /** Countdown on the card, e.g. "Expires in 4:32". */
  expiresIn: (remaining: string) => string
  run: string
  command: string
  commandDetails: string
  moreOptions: string
  allowSession: string
  alwaysAllowMenu: string
  jumpToApproval: string
  reject: string
  alwaysTitle: string
  alwaysDescription: (pattern: string) => string
  alwaysAllow: string
  deny: string
  allow: string
  allowHint: string
  denyReason: string
  denyReasonPlaceholder: string
  access: {
    title: string
    readOnly: string
    readWrite: string
    timedOut: (folder: string) => string
    alwaysTitle: string
    alwaysDescription: string
  }
  network: {
    title: string
    timedOut: (site: string) => string
    alwaysTitle: string
    alwaysDescription: string
  }
  /** A write to a guarded file (`ApprovalRequest.fileDiff`): the card shows the diff. */
  fileEdit: {
    title: string
    partial: string
  }
  /** The card a remote agent's `device.authorize` raises in Ask every time mode, and the tool row badge. */
  device: DeviceConsentCopy
}

export interface DeviceConsentCopy {
  title: string
  allowOnce: string
  allowSession: string
  deny: string
  /** On a tool row whose call ran on the user's computer (`device: "user"`). */
  badge: string
  badgeHint: string
  sendFailed: string
}
