"""Replay artifact handoffs and publication against the fake Pages/gh transport."""
import hashlib
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import thor_yaml
import pytest

from tests.ci.desktop_release_roles import (
    CANARY_TAG as TAG, NATIVE_TARGETS, SHA, native_builds, needs_of, phase_result, selection_gates,
    smoke_callers, stage_step, termux_builder, universal_assembler, updater_publishers,
)
from tests.ci.test_commit_build_staging import ROOT, shell_step
from tests.ci.test_desktop_release_tag_admission import _child_env, _workflow
from tests.scripts.release_fakes import release_transport as release_transport  # noqa: PLC0414 -- self-alias suppresses F811 for the fixture parameter


def smoke_workflow():
    return thor_yaml.safe_load((ROOT / '.github/workflows/desktop-bundle-smoke.yml').read_text(encoding='utf-8-sig'))


def smoke_fetch_script():
    """The public artifact fetch every smoke runner shares."""
    scripts = {step['run'] for job in smoke_workflow()['jobs'].values()
               for step in job.get('steps', []) if step.get('id') == 'artifact'}
    (script,) = scripts
    return script
















def transport_env(tmp_path, server, *, commit=False):
    return dict(THOR_PAYLOAD_TAG='' if commit else TAG, THOR_BUILD_COMMIT=SHA if commit else '',
                RELEASE_TAG='' if commit else TAG, RELEASE_COMMIT=SHA, COMMIT_BUILD=str(commit).lower(),
                PUBLIC_BASE=server.base,
                THOR_PAGES_PUBLIC_URL=server.base,
                RELEASE_PHASE='', SMOKE_ROOT=str(tmp_path / 'smoke'), GITHUB_OUTPUT=str(tmp_path / 'output'))


@pytest.mark.parametrize('commit', [False, True])
@pytest.mark.parametrize('platform,fmt,arch', [
    ('darwin', 'dmg', 'arm64'), ('darwin', 'zip', 'arm64'),
    ('win32', 'msix', 'arm64'), ('win32', 'msix', 'x64'),
    ('win32', 'msixbundle', 'arm64'), ('win32', 'msixbundle', 'x64')])
def test_public_smoke_fetches_the_receipt_bound_native_format(tmp_path, release_transport, commit, platform, fmt, arch):
    env = transport_env(tmp_path, release_transport, commit=commit)
    release = tmp_path / 'apps/desktop/release'
    release.mkdir(parents=True)
    suffix = f'mac-{arch}.{fmt}' if platform == 'darwin' else ('win.msixbundle' if fmt == 'msixbundle' else f'win-{arch}.msix')
    filename = f'ThorBundled-0.28.0-{suffix}'
    payload = b'transport fixture only: not a deployable package'
    (release / filename).write_bytes(payload)
    (release / ('Store-' + filename)).write_bytes(b'not eligible')
    universal = fmt == 'msixbundle'
    jobs = _workflow()['jobs']
    producer = universal_assembler(jobs) if universal else native_builds(jobs)[(f'{platform}-{arch}', 'commit')]
    if platform == 'darwin':
        # The producer stages all of its formats together; smoke selects one.
        for ext in ('dmg', 'zip', 'zip.blockmap'):
            (release / f'ThorBundled-0.28.0-mac-{arch}.{ext}').write_bytes(payload)
        (release / f'{arch}-canary-mac.yml').write_bytes(payload)
    staged = shell_step(tmp_path, release_transport, '', '', {**env, 'TARGET': f'{platform}-{arch}'},
                        script=stage_step(jobs[producer])['run'])
    assert staged.returncode == 0, staged.stdout + staged.stderr
    assert all('/canary/' not in key for key in release_transport.store)
    script = smoke_fetch_script()
    # Deliberately remove every storage credential before executing public fetch.
    public_env = {key: '' if key in ('THOR_ARCHIVE_RELEASE', 'PAGES_REPO_DIR', 'THOR_FAKE_GH_STATE') else value for key, value in env.items()}
    public_env.update(PLATFORM=platform, ARCH=arch, FORMAT=fmt)
    release_transport.origin.requests.clear()
    result = shell_step(tmp_path, release_transport, '', '', public_env, script=script)
    assert result.returncode == 0, result.stdout + result.stderr
    selected = Path(dict(line.split('=', 1) for line in
                         (tmp_path / 'output').read_text(encoding='utf-8-sig').splitlines()
                         if '=' in line)['path'])
    assert selected.name == filename and selected.read_bytes() == payload
    witness = json.loads((tmp_path / 'smoke/out/download.json').read_text(encoding='utf-8-sig'))
    assert witness['commit'] == SHA and witness['artifact']['sha256'] == hashlib.sha256(payload).hexdigest()
    assert not any(file.name.startswith('Store-') for file in selected.parent.iterdir())
    assert all(method == 'GET' and 'Authorization' not in headers for method, _, headers in release_transport.origin.requests)


@pytest.mark.parametrize('fault', ['missing', 'ambiguous', 'wrong-commit', 'corrupt'])
def test_download_faults_never_export_an_accepted_artifact(tmp_path, release_transport, fault):
    env = transport_env(tmp_path, release_transport, commit=True)
    filename = 'ThorBundled-0.28.0-win-x64.msix'
    payload = b'inert integrity fixture'
    row = {'path': filename, 'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
    receipt = {'schema': 2, 'commit': 'b' * 40 if fault == 'wrong-commit' else SHA,
               'name': 'win32-x64', 'files': [row]}
    prefix = f'releases/commit/{SHA}/'
    release_transport.store[prefix + filename] = (b'corrupted' if fault == 'corrupt' else payload, '"e"')
    if fault == 'missing':
        receipt['files'] = [{**row, 'path': 'Store-' + filename}]
    elif fault == 'ambiguous':
        second = 'ThorBundled-0.29.0-win-x64.msix'
        receipt['files'].append({**row, 'path': second})
        release_transport.store[prefix + second] = (payload, '"e"')
    release_transport.store[prefix + 'handoff-win32-x64.json'] = (json.dumps(receipt).encode(), '"e"')
    script = smoke_fetch_script()
    result = shell_step(tmp_path, release_transport, '', '', {**env, 'PLATFORM': 'win32', 'ARCH': 'x64', 'FORMAT': 'msix'}, script=script)
    assert result.returncode != 0
    assert not (tmp_path / 'output').exists()
    assert not (tmp_path / 'smoke/out/download.json').exists()


def test_stable_phase_result_requires_smoke_but_preserves_other_phases(tmp_path, release_transport):
    jobs = _workflow()['jobs']
    gates, smokes = selection_gates(jobs), smoke_callers(jobs)
    group_jobs = {target: [gates[target], smokes[target]] for target in NATIVE_TARGETS}
    group_jobs['win32-bundle'] = [universal_assembler(jobs)]
    group_jobs['termux'] = [termux_builder(jobs)]
    verdict = phase_result(jobs)
    members = {member for group in group_jobs.values() for member in group}
    # Beyond admission and the build groups, the verdict needs the file publication
    # and the Store submission; both run off validate, and only the Store is advisory.
    publication = [name for name in needs_of(jobs[verdict]) if name not in members | {'validate'}
                   and not set(needs_of(jobs[name])) - {'validate'}]
    (store,) = [name for name in publication if jobs[name].get('continue-on-error') is True]
    (publish,) = [name for name in publication if name != store]

    def run_phase(phase, selected, failed=None, skip_tests=False, skip_signed=False):
        needs = {name: {'result': 'success'} for name in needs_of(jobs[verdict])}
        needs['validate']['outputs'] = {group: ('true' if group in selected else 'false')
                                        for group in group_jobs}
        for group, group_members in group_jobs.items():
            if group not in selected:
                for member in group_members:
                    needs[member]['result'] = 'skipped'
        if skip_tests:
            for smoke in smokes.values():
                needs[smoke]['result'] = 'skipped'
        if skip_signed:
            for target in ('win32-arm64', 'win32-x64'):
                needs[smokes[target]]['result'] = 'skipped'
        if failed:
            needs[failed]['result'] = 'cancelled'
        (step,) = [step for step in jobs[verdict]['steps'] if 'SKIP_TESTS' in (step.get('env') or {})]
        return shell_step(tmp_path, release_transport, '', '',
                          {'RELEASE_NEEDS': json.dumps(needs), 'RELEASE_PHASE': phase,
                           'SKIP_TESTS': 'true' if skip_tests else 'false',
                           'SKIP_SIGNED': 'true' if skip_signed else 'false'}, script=step['run'])

    every = set(group_jobs)
    assert run_phase('candidate', every).returncode == 0
    # A claim that skipped tests runs no smoke, and every build still counts.
    assert run_phase('candidate', every, skip_tests=True).returncode == 0
    assert run_phase('candidate', every, failed=gates['win32-x64'], skip_tests=True).returncode != 0
    # A Store-only Windows claim smokes no Windows package, but its builds and the Mac smoke still count.
    assert run_phase('candidate', every, skip_signed=True).returncode == 0
    assert run_phase('candidate', every, failed=gates['win32-x64'], skip_signed=True).returncode != 0
    assert run_phase('candidate', every, failed=smokes['darwin-arm64'], skip_signed=True).returncode != 0
    assert run_phase('publish', every).returncode == 0
    assert run_phase('publish', every - {'termux'}).returncode == 0
    for group in group_jobs:
        # A group that was not selected is not a failure of the phase.
        assert run_phase('candidate', every - {group}).returncode == 0, group
    for failed in (smokes['darwin-arm64'], gates['win32-x64'], termux_builder(jobs)):
        assert run_phase('candidate', every, failed=failed).returncode != 0, failed
    assert run_phase('candidate', every, failed=publish).returncode == 0
    # A partial selection still judges the groups it selected.
    assert run_phase('candidate', {'darwin-arm64'}).returncode == 0
    assert run_phase('candidate', {'darwin-arm64'}, failed=smokes['darwin-arm64']).returncode != 0
    # The Store is not a release gate: a failed submission leaves the publish phase green
    # (the job names the package for a manual upload), while stable-publish still gates it.
    assert run_phase('publish', set(), failed=store).returncode == 0
    assert run_phase('publish', set(), failed=publish).returncode != 0
    assert jobs[store].get('continue-on-error') is True



def test_canary_publisher_consumes_staged_bytes_and_writes_pointer_last(tmp_path, release_transport):
    tag = 'v0.28.1+canary.20260818T101010Z'
    env = {**transport_env(tmp_path, release_transport), 'THOR_DESKTOP_VARIANT': 'bundled',
           'THOR_PAYLOAD_TAG': tag, 'RELEASE_TAG': tag}
    # Use the real assembly identity derivation with a stable base available.
    for file in ['scripts/msix-shared.mjs', 'scripts/release-content-types.json',
                 'apps/desktop/product-identity.cjs', 'apps/desktop/package.json']:
        target = tmp_path / file
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / file, target)

    def git(*args, date='2026-08-18T08:10:10Z'):
        subprocess.run(['git', *args], cwd=tmp_path, check=True, capture_output=True,
                       env=_child_env(GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                                      GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid',
                                      GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date,
                                      GIT_CONFIG_GLOBAL=str(tmp_path / 'no-git-config'), GIT_CONFIG_NOSYSTEM='1'))

    def assembly_identity():
        result = subprocess.run(['node', '--input-type=module', '-e',
                                 'import {appIdentity} from "./scripts/msix-shared.mjs";'
                                 'console.log(JSON.stringify(appIdentity(process.cwd()+"/apps/desktop")));'],
                                cwd=tmp_path, env=_child_env(**env), check=True, capture_output=True, text=True)
        return json.loads(result.stdout)

    git('init', '-q')
    git('-c', 'commit.gpgsign=false', 'commit', '--allow-empty', '-qm', 'stable base')
    git('tag', 'v0.28.0')
    assembled = assembly_identity()
    version = assembled['version']
    release = tmp_path / 'apps/desktop/release'
    release.mkdir(parents=True)
    filename = f"{assembled['name']}-{version}-win.msixbundle"
    bundle = release / filename
    with zipfile.ZipFile(bundle, 'w') as archive:
        archive.writestr('AppxMetadata/AppxBundleManifest.xml',
                         '<Bundle><Identity Name="thor726.ThorBundledCanary" '
                         'Publisher="CN=Thor Labs Inc., O=Thor Labs Inc., L=Austin, S=Texas, C=US" '
                         f'Version="{version}"/></Bundle>')
    tested_bytes = bundle.read_bytes()
    jobs = _workflow()['jobs']
    publisher = updater_publishers(jobs)['win32']
    staged = shell_step(tmp_path, release_transport, '', '', env, script=stage_step(jobs[universal_assembler(jobs)])['run'])
    assert staged.returncode == 0, staged.stdout + staged.stderr
    assert all(key.startswith(f'releases/tag/{tag}/') for key in release_transport.store)
    # A newer stable becomes visible after assembly but cannot alter the
    # timestamp-derived canary identity.
    git('-c', 'commit.gpgsign=false', 'commit', '--allow-empty', '-qm', 'new stable', date='2026-08-18T11:10:10Z')
    git('tag', 'v0.28.1')
    assert assembly_identity()['version'] == version
    for name in ('Retrieve the tested universal bundle', 'Publish identical tested bytes without rebuilding'):
        result = shell_step(tmp_path, release_transport, publisher, name, env)
        assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / 'staged' / filename).read_bytes() == tested_bytes
    assert release_transport.store[f'releases/win32/canary/{filename}'][0] == tested_bytes
    published = dict(release_transport.store)
    descriptor = ET.fromstring(release_transport.store['releases/win32/canary/canary.appinstaller'][0])
    main_bundle = descriptor.find('{*}MainBundle')
    assert main_bundle is not None
    assert descriptor.get('Version') == main_bundle.get('Version') == version

    # The publication job must refuse an ambiguous envelope, even when a
    # caller accidentally broadens the receipt selector in future.
    (tmp_path / 'staged/ThorBundled-0.29.0.0-win.msixbundle').write_bytes(tested_bytes)
    refused = shell_step(tmp_path, release_transport, publisher,
                         'Publish identical tested bytes without rebuilding', env)
    assert refused.returncode != 0
    assert dict(release_transport.store) == published
    (tmp_path / 'staged/ThorBundled-0.29.0.0-win.msixbundle').unlink()

    # Filename, tag base, and baked identity must still agree. Reading the
    # accepted assembly version is not permission to trust arbitrary metadata.
    staged_bundle = tmp_path / 'staged' / filename
    for field, wrong in [('Version', '0.28.1.0'), ('Name', 'thor726.Other'), ('Publisher', 'CN=Other')]:
        with zipfile.ZipFile(bundle) as archive:
            manifest = ET.fromstring(archive.read('AppxMetadata/AppxBundleManifest.xml'))
        native = manifest.find('Identity')
        assert native is not None
        native.set(field, wrong)
        with zipfile.ZipFile(staged_bundle, 'w') as archive:
            archive.writestr('AppxMetadata/AppxBundleManifest.xml', ET.tostring(manifest))
        refused = shell_step(tmp_path, release_transport, publisher,
                             'Publish identical tested bytes without rebuilding', env)
        assert refused.returncode != 0, field
        assert dict(release_transport.store) == published
    staged_bundle.write_bytes(tested_bytes)
    for wrong in ['ThorBundled-0.29.0.0-win.msixbundle', 'ThorBundled-0.28.1.65536-win.msixbundle',
                  'ThorBundled-0.28.1-canary.20260818101010-win.msixbundle']:
        renamed = staged_bundle.rename(staged_bundle.with_name(wrong))
        refused = shell_step(tmp_path, release_transport, publisher,
                             'Publish identical tested bytes without rebuilding', env)
        assert refused.returncode != 0, wrong
        assert dict(release_transport.store) == published
        renamed.rename(staged_bundle)

AZURE_SIGN_VARS = {
    'AZURE_SIGN_ENDPOINT': 'https://example.invalid',
    'AZURE_SIGN_ACCOUNT': 'signing-account',
    'AZURE_SIGN_PROFILE': 'signing-profile',
}


def _stage_and_fetch_win32_x64(tmp_path, release_transport, *, signing_vars):
    """Stage a win32-x64 commit receipt with the real stage step, then run the
    shared smoke fetch step; returns (download.json, step outputs)."""
    env = transport_env(tmp_path, release_transport, commit=True)
    release = tmp_path / 'apps/desktop/release'
    release.mkdir(parents=True)
    filename = 'ThorBundled-0.28.0-win-x64.msix'
    payload = b'signing-state transport fixture'
    (release / filename).write_bytes(payload)
    jobs = _workflow()['jobs']
    producer = native_builds(jobs)[('win32-x64', 'commit')]
    staged = shell_step(tmp_path, release_transport, '', '',
                        {**env, 'TARGET': 'win32-x64', **signing_vars},
                        script=stage_step(jobs[producer])['run'])
    assert staged.returncode == 0, staged.stdout + staged.stderr
    script = smoke_fetch_script()
    public_env = {key: '' if key in ('THOR_ARCHIVE_RELEASE', 'PAGES_REPO_DIR', 'THOR_FAKE_GH_STATE')
                  else value for key, value in env.items()}
    public_env.update(PLATFORM='win32', ARCH='x64', FORMAT='msix')
    release_transport.origin.requests.clear()
    result = shell_step(tmp_path, release_transport, '', '', public_env, script=script)
    assert result.returncode == 0, result.stdout + result.stderr
    witness = json.loads((tmp_path / 'smoke/out/download.json').read_text(encoding='utf-8-sig'))
    outputs = dict(line.split('=', 1) for line in
                   (tmp_path / 'output').read_text(encoding='utf-8-sig').splitlines() if '=' in line)
    return witness, outputs


@pytest.mark.parametrize('signing_vars,signed', [
    ({}, False),
    (AZURE_SIGN_VARS, True),
])
def test_smoke_fetch_reports_receipt_signing_state(tmp_path, release_transport, signing_vars, signed):
    """The fetch step carries the receipt's signing claim into download.json
    and the step outputs, so the Windows smoke can relax the Authenticode
    check for exactly the unsigned candidates the build recorded — and keep
    it strict for signed ones."""
    witness, outputs = _stage_and_fetch_win32_x64(tmp_path, release_transport, signing_vars=signing_vars)
    assert witness['signed'] is signed
    assert outputs['signed'] == ('true' if signed else 'false')


def test_smoke_fetch_defaults_receipts_without_signing_claim_to_signed(tmp_path, release_transport):
    """A receipt staged before the signing claim existed must keep the strict
    smoke: fetch reports signed=true when the field is absent."""
    env = transport_env(tmp_path, release_transport, commit=True)
    release = tmp_path / 'apps/desktop/release'
    release.mkdir(parents=True)
    (release / 'ThorBundled-0.28.0-win-x64.msix').write_bytes(b'pre-claim transport fixture')
    jobs = _workflow()['jobs']
    producer = native_builds(jobs)[('win32-x64', 'commit')]
    staged = shell_step(tmp_path, release_transport, '', '',
                        {**env, 'TARGET': 'win32-x64'},
                        script=stage_step(jobs[producer])['run'])
    assert staged.returncode == 0, staged.stdout + staged.stderr
    key = f'releases/commit/{SHA}/handoff-win32-x64.json'
    stored = json.loads(release_transport.gh.get_bytes(key))
    del stored['signed']
    release_transport.gh.put_bytes(key, json.dumps(stored).encode())
    script = smoke_fetch_script()
    public_env = {k: '' if k in ('THOR_ARCHIVE_RELEASE', 'PAGES_REPO_DIR', 'THOR_FAKE_GH_STATE')
                  else v for k, v in env.items()}
    public_env.update(PLATFORM='win32', ARCH='x64', FORMAT='msix')
    result = shell_step(tmp_path, release_transport, '', '', public_env, script=script)
    assert result.returncode == 0, result.stdout + result.stderr
    witness = json.loads((tmp_path / 'smoke/out/download.json').read_text(encoding='utf-8-sig'))
    outputs = dict(line.split('=', 1) for line in
                   (tmp_path / 'output').read_text(encoding='utf-8-sig').splitlines() if '=' in line)
    assert witness['signed'] is True
    assert outputs['signed'] == 'true'


def test_windows_smoke_passes_allow_unsigned_only_for_unsigned_artifacts():
    """The Windows chat step hands -AllowUnsigned to the smoke script exactly
    when the fetch reported the receipt unsigned. The script's own unsigned
    branch (loud warning + -AllowUnsigned install) needs a real Windows
    runner; this pins the wiring that selects it."""
    jobs = smoke_workflow()['jobs']
    (step,) = [step for step in jobs['windows']['steps'] if step.get('id') == 'windows-chat']
    run = step['run']
    assert "steps.artifact.outputs.signed" in run
    # The flag reaches the script only through the conditional splat: it is
    # built when the fetch reported signed=false, and splatted into the call.
    assert "$unsignedArgs = @('-AllowUnsigned')" in run
    assert "'${{ steps.artifact.outputs.signed }}' -eq 'false'" in run
    invocation = next(line for line in run.splitlines() if line.strip().startswith('powershell '))
    assert '@unsignedArgs' in invocation


def test_windows_stage_steps_receive_signing_vars():
    """The Windows build legs hand the Azure signing vars to the receipt stage
    step, so the staged receipt can record whether the leg signed its
    packages. Without this the receipt cannot tell smoke the candidate is
    unsigned, and the strict check would fail every unsigned candidate."""
    jobs = _workflow()['jobs']
    leg = jobs[native_builds(jobs)[('win32-x64', 'commit')]]
    for channel in (False, True):
        step = stage_step(leg, channel=channel)
        env = step.get('env') or {}
        for var in ('AZURE_SIGN_ENDPOINT', 'AZURE_SIGN_ACCOUNT', 'AZURE_SIGN_PROFILE'):
            assert f'vars.{var}' in env.get(var, '') and 'skip-signed' in env[var]


APPLE_SIGNING_VARS = {
    'CSC_LINK': 'x',
    'CSC_KEY_PASSWORD': 'x',
    'APPLE_API_KEY_P8': 'x',
    'APPLE_API_KEY_ID': 'x',
    'APPLE_API_ISSUER': 'x',
}


def _stage_and_fetch_darwin_arm64(tmp_path, release_transport, *, signing_vars):
    """Stage a darwin-arm64 commit receipt with the real stage step, then run
    the shared smoke fetch step; returns (download.json, step outputs)."""
    env = transport_env(tmp_path, release_transport, commit=True)
    release = tmp_path / 'apps/desktop/release'
    release.mkdir(parents=True)
    payload = b'signing-state transport fixture'
    for ext in ('dmg', 'zip', 'zip.blockmap'):
        (release / f'ThorBundled-0.28.0-mac-arm64.{ext}').write_bytes(payload)
    (release / 'arm64-canary-mac.yml').write_bytes(payload)
    jobs = _workflow()['jobs']
    producer = native_builds(jobs)[('darwin-arm64', 'commit')]
    staged = shell_step(tmp_path, release_transport, '', '',
                        {**env, 'TARGET': 'darwin-arm64', **signing_vars},
                        script=stage_step(jobs[producer])['run'])
    assert staged.returncode == 0, staged.stdout + staged.stderr
    script = smoke_fetch_script()
    public_env = {key: '' if key in ('THOR_ARCHIVE_RELEASE', 'PAGES_REPO_DIR', 'THOR_FAKE_GH_STATE')
                  else value for key, value in env.items()}
    public_env.update(PLATFORM='darwin', ARCH='arm64', FORMAT='dmg')
    release_transport.origin.requests.clear()
    result = shell_step(tmp_path, release_transport, '', '', public_env, script=script)
    assert result.returncode == 0, result.stdout + result.stderr
    witness = json.loads((tmp_path / 'smoke/out/download.json').read_text(encoding='utf-8-sig'))
    outputs = dict(line.split('=', 1) for line in
                   (tmp_path / 'output').read_text(encoding='utf-8-sig').splitlines() if '=' in line)
    return witness, outputs


@pytest.mark.parametrize('signing_vars,signed', [
    ({}, False),
    (APPLE_SIGNING_VARS, True),
])
def test_smoke_fetch_reports_darwin_receipt_signing_state(tmp_path, release_transport, signing_vars, signed):
    """The fetch step carries the darwin receipt's signing claim into
    download.json and the step outputs, so the macOS smoke can relax the
    codesign/Gatekeeper checks for exactly the unsigned candidates the
    build recorded — and keep them strict for signed ones."""
    witness, outputs = _stage_and_fetch_darwin_arm64(tmp_path, release_transport, signing_vars=signing_vars)
    assert witness['signed'] is signed
    assert outputs['signed'] == ('true' if signed else 'false')


def test_macos_smoke_passes_allow_unsigned_only_for_unsigned_artifacts():
    """The macOS chat step hands --unsigned to the smoke script exactly
    when the fetch reported the receipt unsigned. The script's own unsigned
    branch (loud warning, no codesign/stapler/spctl checks) needs a real
    macOS runner; this pins the wiring that selects it."""
    jobs = smoke_workflow()['jobs']
    (step,) = [step for step in jobs['macos']['steps'] if step.get('id') == 'macos-chat']
    run = step['run']
    assert "steps.artifact.outputs.signed" in run
    # The flag reaches the script only through the conditional: it is built
    # when the fetch reported signed=false, and splatted into the call.
    assert "--unsigned" in run
    assert "'${{ steps.artifact.outputs.signed }}' = 'false'" in run
    invocation = next(line for line in run.splitlines()
                      if 'macos-bundle-smoke.sh' in line)
    assert '--unsigned' in invocation or '"${unsigned_args[@]}"' in invocation


def test_darwin_stage_steps_receive_signing_vars():
    """The darwin build legs hand the Apple signing vars to the receipt stage
    step, so the staged receipt can record whether the leg signed its
    packages. Without this the receipt cannot tell smoke the candidate is
    unsigned, and the strict check would fail every unsigned candidate."""
    jobs = _workflow()['jobs']
    leg = jobs[native_builds(jobs)[('darwin-arm64', 'commit')]]
    for channel in (False, True):
        step = stage_step(leg, channel=channel)
        env = step.get('env') or {}
        for var in ('CSC_LINK', 'CSC_KEY_PASSWORD', 'APPLE_API_KEY_P8',
                    'APPLE_API_KEY_ID', 'APPLE_API_ISSUER'):
            assert f'secrets.{var}' in env.get(var, ''), (channel, var)
