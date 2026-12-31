"""Behavior contract for the `jobs` input parser (no workflow YAML is read)."""
import pytest

from scripts.releases.job_groups import (
    ALL_JOBS, JOB_GROUPS, excuse_canary_starved_jobs, excuse_starved_phase_smoke,
    parse_jobs, phase_jobs, selects_all,
)


def test_the_default_selects_every_group():
    for raw in (None, ALL_JOBS):
        selected = parse_jobs(raw)
        assert set(selected) == set(JOB_GROUPS)
        assert all(selected.values())


def test_one_group_selects_only_itself():
    selected = parse_jobs("termux")
    assert selected["termux"] is True
    assert all(value is False for group, value in selected.items() if group != "termux")
    selected = parse_jobs("darwin-arm64, win32-bundle")
    assert selected == {**{group: False for group in JOB_GROUPS},
                        "darwin-arm64": True, "win32-bundle": True}


def test_duplicates_unknown_names_and_empty_are_refused():
    with pytest.raises(ValueError, match="duplicate"):
        parse_jobs("darwin-arm64,darwin-arm64")
    with pytest.raises(ValueError, match="unknown job group: mac"):
        parse_jobs("mac")
    with pytest.raises(ValueError, match="at least one group"):
        parse_jobs("")
    with pytest.raises(ValueError, match="empty group name"):
        parse_jobs("termux,")
    with pytest.raises(ValueError, match="unknown job group"):
        parse_jobs("termux,smoke-win32")


def test_selects_all_refuses_partial_selections():
    assert selects_all(None) is True
    assert selects_all(ALL_JOBS) is True
    assert selects_all("termux") is False
    assert selects_all("darwin-arm64,win32-arm64,win32-x64") is False
    # Intel macOS is not a job group: no caller can select a darwin-x64 build.
    with pytest.raises(ValueError, match="unknown job group: darwin-x64"):
        selects_all("darwin-arm64,darwin-x64")
    with pytest.raises(ValueError):
        selects_all("bogus")


def test_phase_jobs_judge_only_the_selected_groups():
    every = {group: True for group in JOB_GROUPS}
    candidate = phase_jobs(every, "candidate")
    assert candidate == ["validate", "build-darwin-arm64", "smoke-darwin-arm64",
                         "build-win32-arm64", "smoke-win32-arm64",
                         "build-win32-x64", "smoke-win32-x64",
                         "assemble-win32-bundle", "termux-deb"]
    termux_only = {**{group: False for group in JOB_GROUPS}, "termux": True}
    assert phase_jobs(termux_only, "candidate") == ["validate", "termux-deb"]
    # B4 moved candidate-manifest into stable-release.yml; the desktop phase
    # result judges only the group jobs themselves.
    assert "candidate-manifest" not in candidate
    partial = {**{group: False for group in JOB_GROUPS}, "darwin-arm64": True}
    assert phase_jobs(partial, "candidate") == ["validate", "build-darwin-arm64", "smoke-darwin-arm64"]
    # A claim that skipped tests still judges every build, and no smoke.
    untested = phase_jobs(every, "candidate", skip_tests=True)
    assert untested == [job for job in candidate if not job.startswith("smoke-")]
    # A claim without the signed Windows lane builds the Store packages but smokes only the other groups.
    unsigned = phase_jobs(every, "candidate", skip_signed=True)
    assert unsigned == [job for job in candidate if not job.startswith("smoke-win32-")]
    assert "build-win32-x64" in unsigned and "assemble-win32-bundle" in unsigned
    assert phase_jobs(every, "publish") == ["validate", "stable-publish"]
    with pytest.raises(ValueError, match="Unknown release phase"):
        phase_jobs(every, "promote")


def test_windows_smokes_with_bundle_move_the_msix_smokes_to_the_bundle_call():
    """Stable's per-arch calls then only build, and its bundle call fails on either MSIX smoke."""
    none = {group: False for group in JOB_GROUPS}
    per_arch = phase_jobs({**none, "win32-x64": True}, "candidate", windows_smokes_with_bundle=True)
    assert per_arch == ["validate", "build-win32-x64"]
    bundle = {**none, "win32-bundle": True}
    assert phase_jobs(bundle, "candidate", windows_smokes_with_bundle=True) == [
        "validate", "assemble-win32-bundle", "smoke-win32-arm64", "smoke-win32-x64"]
    # Without the signed lane, or with tests off, the bundle call smokes nothing.
    for skip in ({"skip_signed": True}, {"skip_tests": True}):
        assert phase_jobs(bundle, "candidate", windows_smokes_with_bundle=True, **skip) == [
            "validate", "assemble-win32-bundle"], skip
    # Callers that build everything in one call keep the smokes on the per-arch groups.
    assert phase_jobs(bundle, "candidate") == ["validate", "assemble-win32-bundle"]


def test_excuse_starved_phase_smoke_drops_only_a_skipped_darwin_smoke():
    every = {group: True for group in JOB_GROUPS}
    required = phase_jobs(every, "candidate")
    skipped = {"smoke-darwin-arm64": {"result": "skipped"}}
    for starved in ({"build_starved": True}, {"smoke_starved": True},
                    {"build_starved": True, "smoke_starved": True}):
        excused = excuse_starved_phase_smoke(required, skipped, **starved)
        assert excused == [job for job in required if job != "smoke-darwin-arm64"], starved
    # rc.4: the starved smoke call reported ``abandoned`` in needs, not ``skipped``.
    for result in ("abandoned", "cancelled"):
        excused = excuse_starved_phase_smoke(
            required, {"smoke-darwin-arm64": {"result": result}}, smoke_starved=True)
        assert excused == [job for job in required if job != "smoke-darwin-arm64"], result
    # Without starvation, or with a smoke that ran and failed, nothing is excused.
    assert excuse_starved_phase_smoke(required, skipped) == required
    with pytest.raises(ValueError, match="smoke-darwin-arm64 did not skip"):
        excuse_starved_phase_smoke(required, {"smoke-darwin-arm64": {"result": "failure"}},
                                   build_starved=True)
    # Other jobs are untouched by the excuse.
    assert "build-darwin-arm64" in excuse_starved_phase_smoke(required, skipped, build_starved=True)


@pytest.mark.parametrize("jobs, expected", [(None, "true"), ("termux", "false"),
                                            ("darwin-arm64,win32-x64", "false")])
def test_admission_emits_all_jobs_only_for_a_full_selection(monkeypatch, capsys, jobs, expected):
    from scripts.releases import job_groups

    if jobs is None:
        monkeypatch.delenv("JOBS", raising=False)
    else:
        monkeypatch.setenv("JOBS", jobs)
    job_groups.main()
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert lines["all-jobs"] == expected
    assert set(lines) == {*job_groups.JOB_GROUPS, "all-jobs"}


def _canary_needs(**overrides):
    needs = {name: {"result": "success", "outputs": {}} for name in (
        "validate", "build-darwin-arm64", "smoke-darwin-arm64",
        "publish-darwin-updater", "classify-darwin-smoke", "termux-deb")}
    needs["build-darwin-arm64"]["outputs"] = {"darwin-arm64-starved": "false"}
    needs["classify-darwin-smoke"]["outputs"] = {"smoke-starved": "false"}
    for name, row in overrides.items():
        needs[name] = {**needs[name], **row}
    return needs


def test_excuse_canary_starved_jobs_smoke_starved_needs_the_feed_published():
    required = list(_canary_needs())
    # dmg passed, zip starved: the smoke call reports abandoned, the
    # classifier proves starvation, and the feed published the built bytes.
    starved = _canary_needs(**{
        "smoke-darwin-arm64": {"result": "abandoned"},
        "classify-darwin-smoke": {"outputs": {"smoke-starved": "true"}},
    })
    assert excuse_canary_starved_jobs(required, starved) == [
        job for job in required if job != "smoke-darwin-arm64"]
    # Without the classifier's proof, or with the feed unpublished, strict.
    unproven = _canary_needs(**{"smoke-darwin-arm64": {"result": "abandoned"}})
    assert excuse_canary_starved_jobs(required, unproven) == required
    unpublished = _canary_needs(**{
        "smoke-darwin-arm64": {"result": "cancelled"},
        "publish-darwin-updater": {"result": "skipped"},
        "classify-darwin-smoke": {"outputs": {"smoke-starved": "true"}},
    })
    assert excuse_canary_starved_jobs(required, unpublished) == required
    # A smoke that ran and failed is never excused, verdict or not.
    failed = _canary_needs(**{
        "smoke-darwin-arm64": {"result": "failure"},
        "classify-darwin-smoke": {"outputs": {"smoke-starved": "true"}},
    })
    assert excuse_canary_starved_jobs(required, failed) == required


def test_excuse_canary_starved_jobs_build_starved_excuses_smoke_and_feed():
    required = list(_canary_needs())
    # The build leg never got a runner: smoke and feed skip, and the gate
    # excuses exactly those two (plus the read-only classifier).
    starved = _canary_needs(**{
        "build-darwin-arm64": {"outputs": {"darwin-arm64-starved": "true"}},
        "smoke-darwin-arm64": {"result": "skipped"},
        "publish-darwin-updater": {"result": "skipped"},
    })
    assert excuse_canary_starved_jobs(required, starved) == [
        "validate", "build-darwin-arm64", "termux-deb"]
    # The renderer keeps a build-starved tag incomplete: no macOS artifact
    # exists, so the channel download page must not advance.
    assert excuse_canary_starved_jobs(
        required, starved, excuse_build_starved=False, warn=False) == required
    # Any other shape stays strict: a feed that ran, a smoke that failed.
    for override in ({"publish-darwin-updater": {"result": "failure"}},
                     {"smoke-darwin-arm64": {"result": "failure"}}):
        shaped = _canary_needs(**{
            "build-darwin-arm64": {"outputs": {"darwin-arm64-starved": "true"}},
            "smoke-darwin-arm64": {"result": "skipped"},
            "publish-darwin-updater": {"result": "skipped"},
            **override,
        })
        assert excuse_canary_starved_jobs(required, shaped) == required, override


def test_excuse_canary_starved_jobs_classifier_failure_never_blocks_a_passed_smoke():
    required = list(_canary_needs())
    needs = _canary_needs(**{"classify-darwin-smoke": {"result": "failure"}})
    assert excuse_canary_starved_jobs(required, needs) == [
        job for job in required if job != "classify-darwin-smoke"]
    # Everything green: only the classifier is droppable, nothing else moves.
    assert excuse_canary_starved_jobs(required, _canary_needs()) == [
        job for job in required if job != "classify-darwin-smoke"]
