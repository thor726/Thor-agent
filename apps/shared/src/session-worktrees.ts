// `session.worktrees` result shapes. The backend method is not in core yet (the
// result classes live in `tui_gateway/contracts/canonical_sessions.py` unregistered),
// so the shapes live here until its handler lands; the Desktop poll fails soft and
// the folder row stays single-checkout meanwhile.

/** One checkout a lane of the conversation worked in. */
export interface SessionWorktree {
  path: string
  /** The branch checked out there now; null when HEAD is detached. */
  branch?: string | null
  /** The main checkout `path` is a linked worktree of (`path` itself for a main checkout). */
  repo: string
  /** The delegated child that worked there; null for the conversation itself. */
  subagent_id?: string | null
  goal?: string | null
}

export interface SessionWorktreesResult {
  worktrees: SessionWorktree[]
}
