"""The desktop-bundled-release `jobs` input: one parser for the job groups.

The workflow's admission step is the only place that reads the raw input; it
emits one `<group>=true|false` output per group and every job gates on its own
group output. Channel callers use `selects_all` where they refused
`TERMUX_ONLY=true` before, and the stable phase result uses `phase_jobs` to
judge only the selected groups.
"""
from __future__ import annotations

import os

JOB_GROUPS = ("darwin-arm64", "win32-arm64", "win32-x64",
              "win32-bundle", "linux-x64", "linux-arm64", "termux")
ALL_JOBS = ",".join(JOB_GROUPS)

# The workflow jobs each group runs, in the names desktop-bundled-release.yml
# declares. `phase_jobs` turns a selection into the list the stable phase
# result requires.
GROUP_JOBS = {
    "darwin-arm64": ("build-darwin-arm64",),
    "win32-arm64": ("build-win32-arm64",),
    "win32-x64": ("build-win32-x64",),
    "win32-bundle": ("assemble-win32-bundle",),
    "termux": ("termux-deb",),
}
# The native smoke each group runs after its build. A claim that skipped
# tests runs none of them.
GROUP_SMOKES = {
    "darwin-arm64": ("smoke-darwin-arm64",),
    "win32-arm64": ("smoke-win32-arm64",),
    "win32-x64": ("smoke-win32-x64",),
}
# The per-arch groups whose smoke installs the signed MSIX.
SIGNED_WINDOWS_GROUPS = frozenset({"win32-arm64", "win32-x64"})
# Stable splits the Windows groups across calls. Its bundle call runs both MSIX smokes from the
# staged handoffs so assembly does not wait for them after each build.
BUNDLE_WINDOWS_SMOKES = ("smoke-win32-arm64", "smoke-win32-x64")


def parse_jobs(raw: str | None) -> dict[str, bool]:
    """Select job groups from a comma-separated list. ``None`` is the default.

    An unknown name, a duplicate, an empty entry and an explicitly empty list
    are refused; admission then fails before any build starts.
    """
    if raw is None:
        return {group: True for group in JOB_GROUPS}
    names = [name.strip() for name in raw.split(",")]
    if not any(names):
        raise ValueError(f"jobs must name at least one group: {ALL_JOBS}")
    selected = {group: False for group in JOB_GROUPS}
    for name in names:
        if not name:
            raise ValueError("jobs contains an empty group name")
        if name not in selected:
            raise ValueError(f"unknown job group: {name}")
        if selected[name]:
            raise ValueError(f"duplicate job group: {name}")
        selected[name] = True
    return selected


def selects_all(raw: str | None) -> bool:
    """True only when the input selects every group."""
    return all(parse_jobs(raw).values())


def phase_jobs(selected: dict[str, bool], phase: str, *, skip_tests: bool = False,
               skip_signed: bool = False, windows_smokes_with_bundle: bool = False) -> list[str]:
    """Jobs the stable phase result judges: an unselected group never fails it.

    B4 moved candidate-manifest into stable-release.yml, so the desktop
    workflow no longer owns it and the phase result never names it. A claim
    that skipped tests runs no smoke, so the smokes are not judged. A claim without the signed
    Windows packages smokes none of them (the Store bundle is not install-smoked).
    With ``windows_smokes_with_bundle`` the MSIX smokes belong to the win32-bundle group, not
    to the per-arch build groups.
    """
    required = ["validate"]
    if phase == "publish":
        # stable-store is not required: a Store failure never blocks publication.
        return required + ["stable-publish"]
    if phase != "candidate":
        raise ValueError(f"Unknown release phase: {phase}")
    smokes: dict[str, tuple[str, ...]] = dict(GROUP_SMOKES)
    if windows_smokes_with_bundle:
        for group in SIGNED_WINDOWS_GROUPS:
            del smokes[group]
        smokes["win32-bundle"] = BUNDLE_WINDOWS_SMOKES
    for group, jobs in GROUP_JOBS.items():
        if selected.get(group):
            required.extend(jobs)
            windows = group in SIGNED_WINDOWS_GROUPS or group == "win32-bundle"
            if not skip_tests and not (skip_signed and windows):
                required.extend(smokes.get(group, ()))
    return required


def excuse_starved_phase_smoke(required: list[str], needs: dict, *,
                               build_starved: bool = False, smoke_starved: bool = False) -> list[str]:
    """Drop the darwin smoke from the phase requirements when it never ran.

    ``build_starved`` (the darwin build leg never got a runner, so the smoke
    had nothing to install) or ``smoke_starved`` (the build passed but the
    smoke legs never got a runner) excuses ``smoke-darwin-arm64`` — but only
    when its recorded result proves it never ran: ``skipped``, or the
    ``abandoned``/``cancelled`` a starved reusable-workflow call reports in
    ``needs.*.result`` (rc.4: smoke starved, result ``abandoned``). A smoke
    that ran and failed still blocks, and any other job is untouched.
    """
    if not (build_starved or smoke_starved) or "smoke-darwin-arm64" not in required:
        return required
    if (needs.get("smoke-darwin-arm64") or {}).get("result") not in ("skipped", "abandoned", "cancelled"):
        raise ValueError("Release blocked: smoke-darwin-arm64 did not skip after starvation")
    print("::warning::smoke-darwin-arm64 excused in the phase result: the macOS legs "
          "starved (no runner); the release proceeds without a tested macOS artifact")
    return [job for job in required if job != "smoke-darwin-arm64"]


# The canary gate jobs a starved macOS leg may excuse. The classifier job
# only reads the run's jobs list, so its own failure never blocks a smoke
# that passed; it only matters when its verdict is the excuse.
CLASSIFY_DARWIN_SMOKE = "classify-darwin-smoke"
_STARVED_RESULTS = ("skipped", "abandoned", "cancelled")


def _needs_result(needs: dict, name: str) -> str | None:
    row = needs.get(name)
    return row.get("result") if isinstance(row, dict) else None


def _needs_output(needs: dict, name: str, key: str) -> str | None:
    row = needs.get(name)
    outputs = row.get("outputs") if isinstance(row, dict) else None
    return outputs.get(key) if isinstance(outputs, dict) else None


def _warn_starved(message: str, *, warn: bool) -> None:
    if not warn:
        return
    print(f"::warning::{message}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"> **Warning:** {message}\n")


def excuse_canary_starved_jobs(required: list[str], needs: dict, *,
                               excuse_build_starved: bool = True,
                               warn: bool = True) -> list[str]:
    """Drop the canary gate jobs a proven-starved macOS leg never ran.

    The stable phase result already excuses a starved darwin smoke; the
    canary gate (builds-table, publish-canary) read every need strictly, so
    a starved macOS pool reddened the whole run even when Windows and
    Termux published fine. Two shapes, both fail-closed:

    - Build starved (the build result job proved the leg never got a
      runner): no macOS artifact exists, so the smoke and the macOS feed
      publish are excused only in their exact skipped shapes. The canary
      head itself does not advance — publish-canary stays skipped because
      there is no macOS package to put in its manifest.
    - Smoke starved (the build passed, the classifier proved the smoke
      legs never ran, e.g. dmg passed and zip starved): the smoke is
      excused only when the macOS feed really published, so the canary
      ships the built macOS bytes without a native smoke, with a warning.

    Anything else — a smoke that ran and failed, a feed that did not
    publish, a missing verdict — keeps the strict list. The renderer
    passes ``excuse_build_starved=False``: a build-starved tag page stays
    incomplete and never advances the channel download page.
    """
    excused: set[str] = set()
    smoke = _needs_result(needs, "smoke-darwin-arm64")
    build_starved = (_needs_result(needs, "build-darwin-arm64") == "success"
                     and _needs_output(needs, "build-darwin-arm64",
                                       "darwin-arm64-starved") == "true")
    smoke_starved = (_needs_result(needs, CLASSIFY_DARWIN_SMOKE) == "success"
                     and _needs_output(needs, CLASSIFY_DARWIN_SMOKE,
                                       "smoke-starved") == "true")
    if excuse_build_starved and build_starved:
        if smoke in _STARVED_RESULTS and _needs_result(needs, "publish-darwin-updater") == "skipped":
            excused.update({"smoke-darwin-arm64", "publish-darwin-updater",
                            CLASSIFY_DARWIN_SMOKE})
            _warn_starved(
                "the macOS build starved (no runner): the canary ships without "
                "a macOS artifact and its head does not advance; Windows and "
                "Termux still publish", warn=warn)
    elif smoke_starved and not build_starved:
        if (smoke in _STARVED_RESULTS
                and _needs_result(needs, "build-darwin-arm64") == "success"
                and _needs_result(needs, "publish-darwin-updater") == "success"):
            excused.update({"smoke-darwin-arm64"})
            _warn_starved(
                "the macOS smoke starved (no runner): the canary ships the "
                "built macOS artifact without a native smoke", warn=warn)
    elif smoke == "success":
        excused.add(CLASSIFY_DARWIN_SMOKE)
    return [job for job in required if job not in excused]


def main() -> None:
    """Emit one `<group>=true|false` line per group, and `all-jobs`, for `$GITHUB_OUTPUT`."""
    selected = parse_jobs(os.environ.get("JOBS"))
    for group in JOB_GROUPS:
        print(f"{group}={'true' if selected[group] else 'false'}")
    print(f"all-jobs={'true' if all(selected.values()) else 'false'}")


if __name__ == "__main__":
    main()
