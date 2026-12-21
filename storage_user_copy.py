"""Plain-language copy for "session storage could not be written" notices."""

from __future__ import annotations

from thor_constants import display_thor_home, profile_cli_selector


def unsaved_reply_notice(cause: str) -> str:
    """A reply the user saw but the session store did not take (*cause*: ``classify_persistence_error``).
    Its rows stay pending in the running session, so the next message that saves carries them."""
    lost = "This reply was not saved, so resuming this session later would not bring it back."
    if cause == "disk":  # the bucket also holds read-only and permission refusals
        home = display_thor_home()
        return (f"{lost} The disk holding {home} is probably full: free some space "
                f"(`thor {profile_cli_selector()}worktree prune --emergency` reclaims what old Thor worktrees hold) "
                f"or fix the permissions on {home}/state.db.")
    return f"{lost} Thor could not write to the session history ({cause}). Run `thor {profile_cli_selector()}doctor`."


def unsaved_exit_notice(cause: str) -> str:
    """The exit summary's line in place of the resume command when the last reply was not saved."""
    why, fix = ("the disk was full", "") if cause == "disk" else (cause, f" Run `thor {profile_cli_selector()}doctor`.")
    return f"No resume command this time: a reply in this session was not saved ({why}), so resuming would come back without it.{fix}"
