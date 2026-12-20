"""Startup update offer for interactive ``thor`` launches.

When the passive background check (``thor_cli.banner.prefetch_update_check``)
finds a newer Thor, an interactive launch offers three choices in English:
``Update now`` / ``Later`` / ``Don't show again until the next version``.
``Later`` stores nothing, so the offer returns on every launch until the
update is taken. The third choice stores only this version's identity in
``updates.skipped_version``; a newer version (or, on the main channel, a
newer target commit) is offered again.

The offer never blocks automation: non-interactive launches, one-shot
queries, package-managed installs, offline/failed checks, and up-to-date
installs all go straight to chat exactly as before.
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from typing import Any, Callable, Optional

CHOICES = ["Update now", "Later", "Don't show again until the next version"]
_LATER = 1
_SKIP = 2
_DONE_ENV = "THOR_UPDATE_PROMPT_DONE"
_WAIT_SECONDS = 3.0


def _quiet(fn: Callable[[], Any], default: Any = None) -> Any:
    try:
        return fn()
    except Exception:
        return default


def update_identity(result: dict) -> Optional[str]:
    """The identity a skip applies to: release version, else target commit."""
    version = result.get("sourceVersion")
    if isinstance(version, str) and version.strip():
        return version.strip()
    target = result.get("targetSha")
    if isinstance(target, str) and target.strip():
        return target.strip()
    return None


def _skipped_identity(config: dict) -> str:
    updates = config.get("updates") if isinstance(config, dict) else None
    value = updates.get("skipped_version") if isinstance(updates, dict) else None
    return value.strip() if isinstance(value, str) else ""


def should_offer(result: Optional[dict], config: dict) -> bool:
    """True when ``result`` is a newer Thor the user has not skipped."""
    if not isinstance(result, dict) or result.get("error"):
        return False
    if not result.get("updateAvailable") or not result.get("behind"):
        return False
    # A rollback / ahead-of-release checkout is not a new version to offer.
    if result.get("rollback") or result.get("aheadOfRelease"):
        return False
    identity = update_identity(result)
    if identity is None:
        return False
    return identity != _skipped_identity(config)


def _is_interactive(args: Any) -> bool:
    if os.environ.get(_DONE_ENV) == "1":
        return False
    if os.environ.get("THOR_NONINTERACTIVE", "").strip().lower() in {"1", "true", "yes", "on"}:
        return False
    if getattr(args, "query", None) or getattr(args, "oneshot_exit", False):
        return False
    if getattr(args, "output_format", "text") not in (None, "text"):
        return False
    return bool(_quiet(lambda: sys.stdin.isatty() and sys.stdout.isatty(), False))


def _title(result: dict) -> str:
    version = result.get("sourceVersion")
    if isinstance(version, str) and version.strip():
        from thor_cli.banner import get_version_info

        current = _quiet(lambda: get_version_info().derived_version, "")
        suffix = f" (you have v{current})" if current else ""
        return f"A new version of Thor is available: v{version.strip()}{suffix}"
    behind = result.get("behind")
    if isinstance(behind, int) and behind > 0:
        noun = "commit" if behind == 1 else "commits"
        return f"A new version of Thor is available ({behind} {noun} behind)"
    return "A new version of Thor is available"


def _prompt(result: dict) -> int:
    """Arrow/number menu like setup; Escape and Ctrl+C mean Later."""
    from thor_cli.curses_ui import curses_radiolist

    try:
        idx = curses_radiolist(_title(result), CHOICES, selected=_LATER, cancel_returns=_LATER)
    except (KeyboardInterrupt, EOFError):
        return _LATER
    return idx if idx in (0, _LATER, _SKIP) else _LATER


def _save_skipped(identity: str) -> None:
    from thor_cli.config import set_config_value

    _quiet(lambda: set_config_value("updates.skipped_version", identity))


def clear_skipped_version() -> None:
    """Forget any skipped version (after a successful update). Never raises."""
    def _clear() -> None:
        from thor_cli.config import load_config, unset_config_value

        if _skipped_identity(load_config()):
            unset_config_value("updates.skipped_version")

    _quiet(_clear)


def _update_now() -> bool:
    """Run the same update as ``thor update``; True on success."""
    from thor_cli.main import cmd_update

    # Defaults mirror the update parser; prompts inside the update stay
    # interactive because the user is sitting at this terminal.
    args = SimpleNamespace(
        gateway=False, check=False, plan=False, list_venv_holders=False,
        no_backup=False, backup=False, yes=False, keep_stash=False,
        branch=None, switch_branch=False, force=False, force_venv=False,
        set_channel=None, install_id=False, channel=None,
        no_gateway_restart=False,
    )
    try:
        cmd_update(args)
    except SystemExit as exc:
        return exc.code in (None, 0)
    except Exception as exc:  # cmd_update reports most failures itself
        print(f"Update failed: {exc}")
        return False
    return True


def maybe_offer_update(args: Any, *, provider_configured: bool, prefetch_enabled: bool) -> None:
    """Offer the startup update menu when appropriate. Never raises.

    ``prefetch_enabled`` is False where the background check deliberately
    does not run (Termux without opt-in): waiting for it would stall every
    launch, so those launches keep the previous behavior.
    """
    try:
        if not provider_configured or not prefetch_enabled or not _is_interactive(args):
            return
        from thor_cli.banner import get_update_check_result, suppress_update_notice
        from thor_cli.config import get_managed_update_command, load_config

        result = get_update_check_result(timeout=_WAIT_SECONDS)
        if not isinstance(result, dict):
            return  # check still running or failed: banner notice path stays
        config = load_config()
        if not should_offer(result, config):
            # This exact version was skipped: keep the banner quiet too.
            if result.get("updateAvailable") and update_identity(result) == _skipped_identity(config):
                suppress_update_notice()
            return
        if get_managed_update_command():
            return  # package-managed: banner names the real update command
        suppress_update_notice()
        choice = _prompt(result)
        if choice == _SKIP:
            identity = update_identity(result)
            if identity:
                _save_skipped(identity)
            return
        if choice != 0:
            return  # Later: store nothing, offer again next launch
        os.environ[_DONE_ENV] = "1"
        if not _update_now():
            print("Continuing with the current version. "
                  "You can try again with 'thor update'.")
            return
        clear_skipped_version()
        print("Thor is up to date. Starting chat...")
        from thor_cli.relaunch import relaunch

        relaunch([])
    except SystemExit:
        raise
    except Exception:
        return  # never break startup over an update offer
