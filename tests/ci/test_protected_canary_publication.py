"""Execute protected canary workflow/controller with local Git and HTTP only.

The packages and codesign/GitHub executables are transport fixtures, not native
qualification. No admission, metadata recorder or channel publisher is mocked.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import sys
import zipfile

import thor_yaml
import pytest

from thor_cli.release_channels import ChannelReader
from scripts.releases import channel_releases, desktop_targets, handoff
from tests.ci.desktop_release_roles import canary_publisher, native_builds, stage_step
from tests.ci.test_desktop_release_tag_admission import _git, _seed_repo
from tests.scripts.release_fakes import release_transport as release_transport  # noqa: PLC0414 -- self-alias suppresses F811 for the fixture parameter

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.platforms("posix")


def workflow_jobs():
    return thor_yaml.safe_load((ROOT / ".github/workflows/desktop-bundled-release.yml").read_text())["jobs"]


def canary_job():
    jobs = workflow_jobs()
    return jobs[canary_publisher(jobs)]


def stage_script(target, mode):
    """The tag/commit receipt stage of the native build leg for *target*."""
    jobs = workflow_jobs()
    return stage_step(jobs[native_builds(jobs)[(target, mode)]])["run"]


def step_script(job, name):
    return next(step["run"] for step in job["steps"] if step.get("name") == name)


@pytest.fixture
def canary(tmp_path, release_transport, monkeypatch):
    _, clone = _seed_repo(tmp_path)
    commit = _git("rev-parse", "HEAD", cwd=clone)
    tag = "v0.1.2+canary.20260913T001000Z"
    _git("tag", "-a", tag, "-m", '{"schema":1}', cwd=clone)
    tag_object = _git("rev-parse", f"{tag}^{{tag}}", cwd=clone)
    _git("push", "origin", tag, cwd=clone)
    desktop = clone / "apps/desktop"
    desktop.mkdir(parents=True)
    (desktop / "product-identity.cjs").symlink_to(ROOT / "apps/desktop/product-identity.cjs")
    monkeypatch.chdir(clone)
    identity = channel_releases.product_identity(tag)
    windows_version = subprocess.check_output([
        "node", "--input-type=module", "-e",
        f"import {{nativeQuad}} from {json.dumps((ROOT / 'scripts/msix-shared.mjs').as_uri())};"
        f"console.log(nativeQuad({json.dumps(tag)}, Date.parse('2026-09-13T00:10:00Z') / 1000))",
    ], text=True).strip()
    assert windows_version == "26.913.0.1000"
    tools = tmp_path / "tools"
    tools.mkdir()
    driver = tools / "driver.py"
    driver.write_text(
        "import runpy,sys\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from tests.scripts.release_fakes import install_fake_gh_driver\n"
        "install_fake_gh_driver()\n"
        "args=sys.argv[1:]\nsys.argv=args[1:]\n"
        "assert args[0]=='-m', args\nrunpy.run_module(args[1],run_name='__main__')\n"
    )
    python = tools / "python"
    python.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(driver))} \"$@\"\n")
    python.chmod(0o755)
    release_state = tmp_path / "github-release.json"
    release_state.write_text(json.dumps({"tagName": tag, "isDraft": False, "isPrerelease": True}))
    gh = tools / "gh"
    gh.write_text(
        f"#!{sys.executable}\nimport json,os,sys\nfrom pathlib import Path\n"
        "args=sys.argv[1:]\nstate=Path(os.environ['FIXTURE_RELEASE'])\n"
        "if args[:1]==['api']: print('main')\n"
        "elif args[:2]==['release','view']: print(state.read_text())\n"
        "elif args[:2]==['release','edit']:\n"
        " data=json.loads(state.read_text());data['isDraft']=False;state.write_text(json.dumps(data))\n"
        "else: raise SystemExit('unexpected gh call: '+repr(args))\n"
    )
    gh.chmod(0o755)
    # Only the signing command is a fixture boundary; real macOS CI owns its proof.
    codesign = tools / "codesign"
    codesign.write_text('#!/bin/sh\nprintf "TeamIdentifier=ABCDEFGHIJ\\n" >&2\n')
    codesign.chmod(0o755)
    base = release_transport.base
    env = {**os.environ, **release_transport.env, "PATH": str(tools) + os.pathsep + os.environ["PATH"],
           "FIXTURE_RELEASE": str(release_state), "FIXTURE_WINDOWS_VERSION": windows_version, "GITHUB_ACTIONS": "true",
           "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": "thor726/thor-agent",
           "GITHUB_WORKFLOW_REF": "thor726/thor-agent/.github/workflows/desktop-bundled-release.yml@refs/heads/main",
           "RELEASE_TAG": tag, "TAG": tag, "THOR_PAYLOAD_TAG": tag,
           "RELEASE_TAG_OBJECT": tag_object,
           "RELEASE_COMMIT": commit, "RELEASE_PHASE": "", "THOR_DESKTOP_VARIANT": "bundled",
           "THOR_BUILD_COMMIT": "", "CHANNEL_BUILD": "", "PAGES_DISPOSABLE_RUN": "",
           "THOR_PAGES_PUBLIC_URL": base,
           # The bundled workflow stages tag builds under archive-<tag>.
           "THOR_ARCHIVE_RELEASE": f"archive-{tag}",
           "GITHUB_WORKSPACE": str(tmp_path), "GITHUB_ENV": str(tmp_path / "github-env"),
           "RELEASE_NEEDS": json.dumps({name: {"result": "success"} for name in canary_job()["needs"]})}

    def run(script, **overrides):
        return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=clone,
                              env={**env, **overrides}, capture_output=True, text=True, timeout=60, check=False)

    return clone, identity, env, run


def native_leg(root, identity, env, platform, arch):
    root.mkdir(parents=True, exist_ok=True)
    version = env["RELEASE_TAG"][1:]
    stamp = {
        "tag": env["RELEASE_TAG"], "commit": env["RELEASE_COMMIT"],
        "baseVersion": env["RELEASE_TAG"][1:],
    }
    artifact = identity["artifactNamePascal"]
    if platform == "win32":
        (root / f"version-info-{arch}.json").write_text(json.dumps({
            "productVersion": env["FIXTURE_WINDOWS_VERSION"],
        }))
        with zipfile.ZipFile(root / f"{artifact}-{version}-win-{arch}.msix", "w") as package:
            package.writestr("AppxManifest.xml", f'<Package><Identity Name="{identity["msixAppIdWithOrg"]}" Publisher="CN=Fixture" Version="{env["FIXTURE_WINDOWS_VERSION"]}" ProcessorArchitecture="{arch}"/><Applications><Application Id="{identity["appNamePascal"]}"/><Application Id="CLI"><VisualElements AppListEntry="none"/></Application></Applications></Package>')
            package.writestr("app/resources/install-stamp.json", json.dumps(stamp))
    else:
        name = f"{artifact}-{version}-mac-{arch}"
        (root / f"mac-{arch}/{artifact}.app").mkdir(parents=True)
        with zipfile.ZipFile(root / f"{name}.zip", "w") as package:
            package.writestr(f"{artifact}.app/Contents/Info.plist", plistlib.dumps({"CFBundleIdentifier": identity["appId"], "CFBundleShortVersionString": version}))
            package.writestr(f"{artifact}.app/Contents/Resources/install-stamp.json", json.dumps(stamp))
        (root / "canary-mac.yml").write_text(json.dumps({"version": version}))
        for suffix in ("dmg", "dmg.blockmap", "zip.blockmap"):
            (root / f"{name}.{suffix}").write_bytes(b"unsigned transport fixture")


@pytest.mark.parametrize("platform", ["win32", "darwin"])
@pytest.mark.parametrize("variant,phase,commit_build", [
    ("bundled", "", False), ("bundled", "candidate", False),
    ("light", "", False), ("bundled", "", True),
])
def test_canary_metadata_is_recorded_and_receipt_bound(canary, release_transport, platform, variant, phase, commit_build):
    clone, identity, original_env, run = canary
    env = {**original_env, "THOR_DESKTOP_VARIANT": variant, "RELEASE_PHASE": phase}
    if phase == "candidate":
        env["RELEASE_TAG"] = env["THOR_PAYLOAD_TAG"] = "v0.1.2"
        env["FIXTURE_WINDOWS_VERSION"] = "0.1.2.0"
    if commit_build:
        env["RELEASE_TAG"] = env["THOR_PAYLOAD_TAG"] = ""
        env["THOR_BUILD_COMMIT"] = env["RELEASE_COMMIT"]
    root = clone / "apps/desktop/release"
    arch = "x64" if platform == "win32" else "arm64"
    native_leg(root, identity, env, platform, arch)
    script = stage_script(f"{platform}-{arch}", "commit" if commit_build else "release")
    result = run(script, **env, TARGET=f"{platform}-{arch}")
    assert result.returncode == 0, result.stdout + result.stderr
    prefix = f"releases/commit/{env['RELEASE_COMMIT']}/" if commit_build else f"releases/tag/{env['RELEASE_TAG']}/"
    receipt = json.loads(release_transport.store[prefix + handoff.receipt_name(f"{platform}-{arch}")][0])
    metadata_name = f"metadata-{'windows' if platform == 'win32' else 'macos'}-{arch}.json"
    if variant == "light" or commit_build:
        assert not any(row["path"].startswith("metadata-") for row in receipt["files"])
        return
    entry = next(row for row in receipt["files"] if row["path"] == metadata_name)
    body = release_transport.store[prefix + metadata_name][0]
    metadata = json.loads(body)
    assert entry["sha256"] == hashlib.sha256(body).hexdigest()
    assert metadata["commit"] == env["RELEASE_COMMIT"] and metadata["tag"] == env["RELEASE_TAG"]
    assert metadata["version"] == (env["FIXTURE_WINDOWS_VERSION"] if platform == "win32" else env["RELEASE_TAG"][1:])


def stage_canary(clone, identity, env, run):
    root = clone / "apps/desktop/release"
    # Stage independent per-architecture job workspaces through the actual shell.
    import shutil
    for platform, arch in desktop_targets.TARGETS:
        if root.exists():
            shutil.rmtree(root)
        native_leg(root, identity, env, platform, arch)
        result = run(stage_script(f"{platform}-{arch}", "release"), **env, TARGET=f"{platform}-{arch}")
        assert result.returncode == 0, result.stdout + result.stderr
    bundle = root / f"{identity['artifactNamePascal']}-{env['FIXTURE_WINDOWS_VERSION']}-win.msixbundle"
    with zipfile.ZipFile(bundle, "w") as package:
        package.writestr("AppxMetadata/AppxBundleManifest.xml", f'<Bundle><Identity Name="{identity["msixAppIdWithOrg"]}" Publisher="CN=Fixture" Version="{env["FIXTURE_WINDOWS_VERSION"]}"/><Packages><Package Type="application" Architecture="arm64"/><Package Type="application" Architecture="x64"/></Packages></Bundle>')
    result = run('python -m scripts.releases.handoff stage --tag "$RELEASE_TAG" --commit "$RELEASE_COMMIT" --name windows-universal --root apps/desktop/release --include "*.msixbundle"', **env)
    assert result.returncode == 0, result.stdout + result.stderr
    return bundle


def test_published_canary_workflow_advances_only_after_every_gate(canary, release_transport, monkeypatch, tmp_path):
    clone, identity, env, run = canary
    bundle = stage_canary(clone, identity, env, run)
    publisher = canary_job()
    script = step_script(publisher, "Publish the admitted canary and advance its protected head")
    before = dict(release_transport.store)
    jobs = workflow_jobs()
    # The read-only starvation classifier is advisory when the smoke passed:
    # its failure alone never blocks the head (job_groups covers the excuse).
    classifier = next(name for name in publisher["needs"]
                      if "smoke-starved" in (jobs[name].get("outputs") or {}))
    for job in publisher["needs"]:
        if job == classifier:
            continue
        for outcome in ("failure", "skipped", "cancelled", None):
            needs = json.loads(env["RELEASE_NEEDS"])
            if outcome is None:
                del needs[job]
            else:
                needs[job] = {"result": outcome}
            result = run(script, RELEASE_NEEDS=json.dumps(needs))
            assert result.returncode != 0 and job in result.stderr
            assert release_transport.store == before
    release = Path(env["FIXTURE_RELEASE"])
    published = json.loads(release.read_text())
    for bad in ({**published, "isPrerelease": False},):
        release.write_text(json.dumps(bad))
        result = run(script)
        assert result.returncode != 0 and "prerelease" in result.stderr
        assert release_transport.store == before
    release.write_text(json.dumps({**published, "isDraft": True}))
    result = run(script, RELEASE_TAG_OBJECT="b" * 40)
    assert result.returncode != 0 and "moved" in result.stderr
    assert json.loads(release.read_text())["isDraft"] is True
    assert release_transport.store == before
    release.write_text(json.dumps(published))
    prefix = f"releases/tag/{env['RELEASE_TAG']}/"
    for key in (prefix + "metadata-windows-arm64.json", prefix + bundle.name):
        saved = release_transport.store.pop(key)
        missing = dict(release_transport.store)
        result = run(script)
        assert result.returncode != 0
        assert release_transport.store == missing
        release_transport.store[key] = (b"corrupt", '"corrupt"')
        # Canary handoffs are fetched from the archive, so corrupt that copy.
        release_transport.gh.put_bytes(key, b"corrupt", tag=env["THOR_ARCHIVE_RELEASE"])
        corrupted = dict(release_transport.store)
        result = run(script)
        assert result.returncode != 0 and "mismatch" in result.stderr
        assert release_transport.store == corrupted
        release_transport.store[key] = saved
        release_transport.gh.put_bytes(key, saved[0], tag=env["THOR_ARCHIVE_RELEASE"])
    assert release_transport.store == before
    # The controller owns the draft flip and its independent custody read-back.
    release.write_text(json.dumps({**published, "isDraft": True}))
    for step in publisher["steps"]:
        if "run" in step:
            result = run(step["run"])
            assert result.returncode == 0, result.stdout + result.stderr
    resolved = ChannelReader(env["THOR_PAGES_PUBLIC_URL"], repository=env["GITHUB_REPOSITORY"]).resolve("canary")
    assert resolved.manifest is not None
    assert resolved.manifest["request"]["windowsVersion"] == "26.913.0.1000"
    assert resolved.manifest["request"]["commit"] == env["RELEASE_COMMIT"]
    assert {(row["platform"], row["arch"]) for row in resolved.manifest["packages"]} == set(desktop_targets.TARGETS)
    # Bootstrap reads actual receipt-bound artifacts and the promoted native feeds,
    # rather than asking canary for a stable-only candidate manifest.
    from scripts.bundles.release_artifacts import write_appinstaller
    from scripts.releases import stable
    from thor_cli.release_channels import canonical_json
    mac = resolved.manifest["packages"][0]
    mac_feed = json.loads(release_transport.store[mac["feed"]["key"]][0])
    for entry in mac_feed["files"]:
        entry["url"] = entry["url"].removeprefix(env["THOR_PAGES_PUBLIC_URL"])
    mac_feed["path"] = mac_feed["path"].removeprefix(env["THOR_PAGES_PUBLIC_URL"])
    release_transport.store["releases/darwin/canary/canary-mac.yml"] = (canonical_json(mac_feed), '"feed"')
    win = next(p for p in resolved.manifest["packages"] if p["platform"] == "win32")
    descriptor = tmp_path / "canary.appinstaller"
    write_appinstaller(descriptor, identity=win["identity"], publisher=win["publisher"], version=win["version"],
                       self_uri=env["THOR_PAGES_PUBLIC_URL"] + "/releases/win32/canary/canary.appinstaller",
                       artifact_uri=win["artifact"]["url"])
    release_transport.store["releases/win32/canary/canary.appinstaller"] = (descriptor.read_bytes(), '"feed"')
    monkeypatch.setattr(stable, "output", lambda args: env["RELEASE_COMMIT"] if "/commits/" in args[2]
                        else json.dumps({"draft": False, "prerelease": True, "published_at": "fixture-published"}))
    assert channel_releases.verify_bootstrap(resolved.manifest["request"], resolved.manifest,
                                            env["THOR_PAGES_PUBLIC_URL"], env["GITHUB_REPOSITORY"])
    saved_feed = release_transport.store["releases/darwin/canary/canary-mac.yml"]
    bad = json.loads(saved_feed[0]); bad["version"] = "9.0.0"
    release_transport.store["releases/darwin/canary/canary-mac.yml"] = (canonical_json(bad), '"bad"')
    with pytest.raises(ValueError, match="promoted"):
        channel_releases.verify_bootstrap(resolved.manifest["request"], resolved.manifest,
                                         env["THOR_PAGES_PUBLIC_URL"], env["GITHUB_REPOSITORY"])
    release_transport.store["releases/darwin/canary/canary-mac.yml"] = saved_feed
    after = dict(release_transport.store)
    assert run(script).returncode == 0
    assert release_transport.store == after
    # A later canary really advances the existing head and native quad, rather
    # than merely succeeding at the empty-channel bootstrap case.
    newer_tag = "v0.1.2+canary.20260913T001100Z"
    _git("tag", "-a", newer_tag, "-m", '{"schema":1}', cwd=clone)
    newer_object = _git("rev-parse", f"{newer_tag}^{{tag}}", cwd=clone)
    _git("push", "origin", newer_tag, cwd=clone)
    newer = {**env, "RELEASE_TAG": newer_tag, "THOR_PAYLOAD_TAG": newer_tag,
             "RELEASE_TAG_OBJECT": newer_object,
             "THOR_ARCHIVE_RELEASE": f"archive-{newer_tag}",
             "FIXTURE_WINDOWS_VERSION": "26.913.0.1100"}
    stage_canary(clone, identity, newer, run)
    release.write_text(json.dumps({**published, "tagName": newer_tag}))
    result = run(script, **newer)
    assert result.returncode == 0, result.stdout + result.stderr
    advanced = ChannelReader(env["THOR_PAGES_PUBLIC_URL"], repository=env["GITHUB_REPOSITORY"]).resolve("canary")
    assert advanced.manifest is not None
    assert advanced.manifest["request"]["windowsVersion"] == "26.913.0.1100"
    assert advanced.terminal["head"]["sequence"] > resolved.terminal["head"]["sequence"]
    after = dict(release_transport.store)
    release.write_text(json.dumps(published))
    result = run(script)
    assert result.returncode != 0 and "stale" in result.stderr
    assert release_transport.store == after
    # A moved published tag must not retarget the accepted release, even on retry.
    _git("commit", "--allow-empty", "-m", "new source", cwd=clone)
    _git("tag", "-f", "-a", env["RELEASE_TAG"], "-m", '{"schema":1}', cwd=clone)
    _git("push", "--force", "origin", env["RELEASE_TAG"], cwd=clone)
    result = run(script)
    assert result.returncode != 0 and "moved" in result.stderr
    assert release_transport.store == after


def test_windows_canary_publish_expects_the_bundle_publisher():
    """Unsigned bundles carry the Unsigned Publisher OID; the publish step
    must expect outOfStorePublisher(), not the bare signing subject."""
    jobs = workflow_jobs()
    script = step_script(jobs["publish-win32-updater"],
                         "Publish identical tested bytes without rebuilding")
    assert "outOfStorePublisher()" in script
    assert "publisher: OUT_OF_STORE_PUBLISHER" not in script
