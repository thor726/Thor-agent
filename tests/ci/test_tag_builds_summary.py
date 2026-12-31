"""Run the tagged-build summary step against a disposable Pages/gh transport."""
import json
import shlex
import sys

import pytest

from scripts.releases import pages
from tests.ci.desktop_release_roles import (
    CANARY_TAG, DOWNLOADABLE_DISPATCHES, admitted, canary_publisher, gate, needs_of, selection_gates,
    smoke_callers, tag_summary, termux_builder, updater_publishers,
)
from tests.ci.test_commit_build_staging import shell_step
from tests.ci.test_desktop_release_tag_admission import _workflow
from tests.scripts.release_fakes import release_transport as release_transport  # noqa: PLC0414 -- self-alias suppresses F811 for the fixture parameter


@pytest.mark.parametrize("gh_available", [False, True])
def test_admitted_failure_publishes_tag_info_without_promoting_channel(tmp_path, release_transport, gh_available):
    jobs = _workflow()["jobs"]
    table = tag_summary(jobs)
    job = jobs[table]
    gates = selection_gates(jobs)
    windows_publisher = updater_publishers(jobs)["win32"]
    termux = termux_builder(jobs)
    # This signing-context observer must survive failed needs without admitting
    # rejected tags, commit builds, dry runs, or stable release phases.
    tag = DOWNLOADABLE_DISPATCHES["tag"]

    def observes(inputs, **validate):
        needs = admitted(needs_of(job))
        needs["validate"]["outputs"]["all-jobs"] = "true"
        needs["validate"].update(validate)
        for name in needs:
            if name != "validate":
                needs[name]["result"] = "failure"
        return gate(job["if"], inputs, needs)

    assert observes(tag)
    assert not observes(tag, result="failure")
    assert not observes(tag, outputs={"all-jobs": "true", "sha": ""})
    for rejected in ({"build_commit": "a" * 40}, {"upload_release": False}, {"release-phase": "candidate"},
                     {"release-phase": "publish"}, {"channel": "preview"}):
        assert not observes({**tag, **rejected}), rejected
    render = next(step for step in job["steps"] if step.get("name") == "Render")
    assert render["env"]["RELEASE_NEEDS"] == "${{ toJSON(needs) }}"

    tag = CANARY_TAG
    run_url = "https://github.example/o/r/actions/runs/12345"
    base = release_transport.base
    channel_key = "releases/canary/index.html"
    previous = b'<meta name="thor-build" content="v0.27.0+canary.20260817T101010Z">'
    release_transport.store[channel_key] = (previous, "text/html")
    helper = tmp_path / "bin"
    helper.mkdir()
    gh = helper / "gh"
    gh.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"sys.exit(1) if not {gh_available!r} else None\n"
        "if sys.argv[1:3] == ['release', 'view']:\n"
        "    print(json.dumps({'body': '<!-- THOR_BUILDS_TABLE -->'}))\n"
        "elif sys.argv[1:3] == ['release', 'edit']:\n"
        "    assert 'Build incomplete' in sys.stdin.read()\n"
        "else: raise AssertionError(sys.argv)\n",
        encoding="utf-8",
    )
    # Use a shell trampoline for interpreters whose full Nix path exceeds
    # the host's shebang limit.
    driver = helper / "gh-driver.py"
    gh.rename(driver)
    gh.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(driver))} "$@"\n')
    gh.chmod(0o755)
    needs = {name: {"result": "success"} for name in job["needs"]}
    for name in [*gates.values(), termux]:
        needs[name]["result"] = "failure"
    needs[windows_publisher]["result"] = "skipped"
    result = shell_step(tmp_path, release_transport, table, "Render", {
        "THOR_PAYLOAD_TAG": tag, "GITHUB_REPOSITORY": "o/r",
        "RUN_URL": run_url,
        "RELEASE_NEEDS": json.dumps(needs), "THOR_PAGES_PUBLIC_URL": base,
    })
    assert (result.returncode == 0) is gh_available, result.stdout + result.stderr
    key = f"releases/tag/{tag}/index.html"
    assert key in release_transport.store, result.stdout + result.stderr
    page = release_transport.store[key][0].decode()
    release_url = pages.public_url_for("https://github.com/o/r/releases/tag", tag)
    assert f'href="{release_url}"' in page
    assert "Build incomplete" in page
    assert f"{gates['win32-x64']} (failure)" in page and f"{windows_publisher} (skipped)" in page
    assert "No downloadable artifacts" in page
    for name, info in needs.items():
        if info["result"] != "success":
            assert f'<td>{name} ({info["result"]})</td><td><a href="{run_url}">View build run</a>' in page
    assert base not in page
    assert render["env"]["RUN_URL"] == "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}"
    assert pages.public_url_for(base, key) in result.stdout
    assert release_transport.store[channel_key][0] == previous
    assert set(release_transport.store) == {channel_key, key}

    # publish-canary depends on this job's success; rendering diagnostics must
    # not turn a failed Termux prerequisite into permission to publish a draft.
    needs = {name: {"result": "success"} for name in job["needs"]}
    for state in ("failure", "skipped", "success"):
        needs[termux]["result"] = state
        checked = shell_step(tmp_path, release_transport, table, "Preserve release success gate", {
            "RELEASE_NEEDS": json.dumps(needs),
        })
        assert (checked.returncode == 0) is (state == "success"), checked.stdout + checked.stderr


def test_canary_starved_macos_gates_publish_feed_and_head_but_not_a_starved_build():
    jobs = _workflow()["jobs"]
    inputs = DOWNLOADABLE_DISPATCHES["tag"]
    darwin_feed = jobs[updater_publishers(jobs)["darwin"]]
    canary = jobs[canary_publisher(jobs)]
    smoke = smoke_callers(jobs)["darwin-arm64"]
    classifier = next(name for name in needs_of(darwin_feed)
                      if "smoke-starved" in (jobs[name].get("outputs") or {}))
    build = next(name for name in needs_of(darwin_feed)
                 if "darwin-arm64-starved" in (jobs[name].get("outputs") or {}))

    def shaped(job, *, smoke_result, smoke_starved, build_starved):
        needs = admitted(needs_of(job))
        needs[smoke]["result"] = smoke_result
        needs[classifier] = {"result": "success",
                             "outputs": {"smoke-starved": smoke_starved}}
        needs[build] = {"result": "success",
                        "outputs": {"darwin-arm64-starved": build_starved}}
        return gate(job["if"], inputs, needs)

    for job in (darwin_feed, canary):
        # Smoke passed: both publish, classifier verdict irrelevant.
        assert shaped(job, smoke_result="success", smoke_starved="false",
                      build_starved="false"), job["name"]
        # Smoke starved with proof: feed and head still publish.
        assert shaped(job, smoke_result="abandoned", smoke_starved="true",
                      build_starved="false"), job["name"]
        # No proof, or a smoke that ran and failed: neither publishes.
        assert not shaped(job, smoke_result="abandoned", smoke_starved="false",
                          build_starved="false"), job["name"]
        assert not shaped(job, smoke_result="failure", smoke_starved="true",
                          build_starved="false"), job["name"]
        # Build starved: no macOS artifact, feed and head stay unpublished.
        assert not shaped(job, smoke_result="skipped", smoke_starved="true",
                          build_starved="true"), job["name"]
