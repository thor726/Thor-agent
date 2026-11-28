"""Execute commit staging and summary steps against a disposable object store."""
import html
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from urllib.request import urlopen
from urllib.parse import quote, unquote

import pytest

from tests.ci.desktop_release_roles import (
    commit_summary, native_builds, needs_of, selection_gates, stage_step, termux_builder, universal_assembler,
)
from tests.ci.test_desktop_release_tag_admission import _BASH, _child_env, _workflow
from tests.scripts.release_fakes import release_transport as release_transport  # noqa: PLC0414 -- self-alias suppresses F811 for the fixture parameter


ROOT = Path(__file__).resolve().parents[2]


def step_script(job, name):
    return next(step['run'] for step in _workflow()['jobs'][job]['steps'] if step.get('name') == name)


def shell_step(tmp_path, release_transport, job, name, env, *, script=None):
    helper = tmp_path / 'bin'
    helper.mkdir(exist_ok=True)
    driver = helper / 'python-driver.py'
    driver.write_text(
        'import runpy,sys\n'
        f'sys.path.insert(0, {str(ROOT)!r})\n'
        'from tests.scripts.release_fakes import install_fake_gh_driver\n'
        'install_fake_gh_driver()\n'
        'args=sys.argv[1:]\n'
        'assert args[:2] == ["-m", "scripts.releases.handoff"] or args[:2] == ["-m", "scripts.releases.upload_summary"] or '
        'args[:1] in (["scripts/render-builds-table.py"], ["-"]), args\n'
        'if args[:1] == ["-m"]:\n'
        '    sys.argv=args[1:]\n'
        '    runpy.run_module(args[1],run_name="__main__")\n'
        'elif args[:1] == ["-"]:\n'
        '    sys.argv=args\n'
        '    exec(compile(sys.stdin.read(), "workflow-inline", "exec"))\n'
        'else:\n'
        '    sys.argv=args\n'
        f'    runpy.run_path({str(ROOT / "scripts/render-builds-table.py")!r},run_name="__main__")\n',
        encoding='utf-8',
    )
    for name_ in ['python', 'python3']:
        command = helper / name_
        command.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(driver))} "$@"\n',
                           encoding='utf-8', newline='\n')
        command.chmod(0o755)
    script_file = tmp_path / 'step.sh'
    script_file.write_text(script if script is not None else step_script(job, name), encoding='utf-8', newline='\n')
    environment = _child_env(**{**release_transport.env, **env})
    environment['PATH'] = str(helper) + os.pathsep + environment['PATH']
    return subprocess.run([_BASH, '-e', '-o', 'pipefail', str(script_file)], cwd=tmp_path,
                          env=environment, capture_output=True, text=True, encoding='utf-8', timeout=60, check=False)


@pytest.mark.parametrize("has_download", [True, False])
def test_failed_commit_summary_publishes_downloads_or_run_links(tmp_path, release_transport, has_download):
    sha = 'a' * 40
    run_url = 'https://github.example/o/r/actions/runs/12345'
    base = release_transport.base
    summary = tmp_path / 'summary.md'
    jobs = _workflow()['jobs']
    summary_job = commit_summary(jobs)
    bundle_env = {'THOR_HOME': None, 'THOR_DESKTOP_USER_DATA_DIR': '',
                  'THOR_SHARED_AUTH_DIR': '<script>\n"café" & value</script>'}
    env = dict(THOR_BUILD_COMMIT=sha, THOR_PAYLOAD_TAG='', RELEASE_COMMIT=sha,
               GITHUB_REPOSITORY='fixture-owner/fixture-repo',
               THOR_BUNDLE_ENV_JSON=json.dumps(bundle_env), CI_SECRET='must-not-appear',
               RELEASE_PHASE='', TARGET='win32-x64', RUN_URL=run_url,
               GITHUB_STEP_SUMMARY=str(summary), THOR_PAGES_PUBLIC_URL=base,
               RELEASE_NEEDS=json.dumps({name: {'result': 'success' if name == 'validate' else 'failure'}
                                         for name in needs_of(jobs[summary_job])}))
    if has_download:
        artifact = tmp_path / 'apps/desktop/release/ThorBundled-0.33.0-win-x64.msix'
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b'inert downloadable fixture')
        producer = jobs[native_builds(jobs)[('win32-x64', 'commit')]]
        staged = shell_step(tmp_path, release_transport, '', '', env, script=stage_step(producer)['run'])
        assert staged.returncode == 0, staged.stdout + staged.stderr
    materialized = shell_step(tmp_path, release_transport, summary_job,
                              'Materialize staged commit artifacts onto the Pages host', env)
    assert materialized.returncode == 0, materialized.stdout + materialized.stderr
    result = shell_step(tmp_path, release_transport, summary_job,
                        'Render the full expected-binary matrix', env)
    assert result.returncode == 0, result.stdout + result.stderr
    text = summary.read_text(encoding='utf-8-sig')
    page_key = f'releases/commit/{sha}/index.html'
    with urlopen(f'{base}/{page_key}', timeout=5) as response:
        page = response.read().decode()
    assert f'href="https://github.com/fixture-owner/fixture-repo/commit/{sha}"' in page
    assert 'Bundle environment' in page and 'THOR_HOME' in page and 'Unset' in page
    assert '<code>THOR_DESKTOP_USER_DATA_DIR</code></td><td><code>&quot;&quot;</code>' in page
    assert html.escape(json.dumps(bundle_env['THOR_SHARED_AUTH_DIR'], ensure_ascii=False)) in page
    assert '<script>' not in page and 'must-not-appear' not in page and 'CI_SECRET' not in page
    links = re.findall(r'\]\((https?://[^)]+)\)', text)
    download_links = [url for url in links if url.endswith('.msix')]
    assert run_url in links
    assert text.count('✅ Built') == page.count('✅ Built') == int(has_download)
    for url in download_links:
            assert url.startswith(base + '/')
            with urlopen(url, timeout=5) as response:
                assert response.read() == b'inert downloadable fixture'
    for line in text.splitlines():
        if 'Not built' in line:
            assert f'[View build run]({run_url})' in line and base not in line
        elif line.startswith('| Linux'):
            assert 'Disabled' in line and '](' not in line
    assert all(key.startswith(f'releases/commit/{sha}/') for key in release_transport.store)
    # One failed arch must not cancel its siblings: the summary above only
    # has downloads to offer for the legs that were allowed to finish.
    for name in native_builds(jobs).values():
        assert jobs[name]['strategy']['fail-fast'] is False, name
    step = next(step for step in jobs[summary_job]['steps']
                if step.get('name') == 'Render the full expected-binary matrix')
    assert step['env']['RUN_URL'] == '${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}'
    assert step['env']['THOR_BUNDLE_ENV_JSON'] == '${{ inputs.bundle_env }}'


def test_commit_staging_and_summary_bind_every_produced_file_without_channels(tmp_path, release_transport):
    sha = 'a' * 40
    base = release_transport.base
    env = dict(THOR_BUILD_COMMIT=sha, THOR_PAYLOAD_TAG='', RELEASE_COMMIT=sha,
               GITHUB_REPOSITORY='o/r',
               RELEASE_PHASE='', GITHUB_SHA='b' * 40, THOR_PAGES_PUBLIC_URL=base)
    release = tmp_path / 'apps/desktop/release'
    release.mkdir(parents=True)
    jobs = _workflow()['jobs']
    legs = native_builds(jobs)
    gates = selection_gates(jobs)
    summary_job = commit_summary(jobs)
    producers = [
        (legs[('win32-x64', 'commit')], 'win32-x64', ['ThorBundled-0.33.0-win-x64.msix']),
        (legs[('win32-arm64', 'commit')], 'win32-arm64', ['ThorBundled-0.33.0-win-arm64.msix']),
        (legs[('darwin-arm64', 'commit')], 'darwin-arm64', [
            'ThorBundled-0.33.0-mac-arm64.dmg', 'ThorBundled-0.33.0-mac-arm64.zip',
            'ThorBundled-0.33.0-mac-arm64.zip.blockmap']),
        (universal_assembler(jobs), 'windows-universal', ['ThorBundled-0.33.0.0-win.msixbundle']),
    ]
    artifact_keys = set()
    for job, target, names in producers:
        for file in release.iterdir():
            file.unlink()
        for filename in names:
            (release / filename).write_bytes(f'transport fixture: {filename}'.encode())
        result = shell_step(tmp_path, release_transport, '', '', {**env, 'TARGET': target},
                            script=stage_step(jobs[job])['run'])
        assert result.returncode == 0, result.stdout + result.stderr
        receipt_key = f'releases/commit/{sha}/handoff-{target}.json'
        receipt = json.loads(release_transport.store[receipt_key][0])
        assert receipt['schema'] == 2 and receipt['commit'] == sha and 'tag' not in receipt
        assert {row['path'] for row in receipt['files']} == set(names)
        artifact_keys.update(f'releases/commit/{sha}/{filename}' for filename in names)

    termux_stage = stage_step(jobs[termux_builder(jobs)])['run']
    before = dict(release_transport.store)
    missing = shell_step(tmp_path, release_transport, '', '', env, script=termux_stage)
    assert missing.returncode != 0
    assert release_transport.store == before
    deb = tmp_path / 'termux-build/deb/thor agent_0.33.0~commit.aaaaaaaaaaaa_aarch64.deb'
    deb.parent.mkdir(parents=True)
    deb.write_bytes(b'transport fixture, not a native Debian package')
    staged = shell_step(tmp_path, release_transport, '', '', env, script=termux_stage)
    assert staged.returncode == 0, staged.stdout + staged.stderr
    artifact_keys.add(f'releases/commit/{sha}/deb/{deb.name}')
    receipt = json.loads(release_transport.store[f'releases/commit/{sha}/handoff-termux.json'][0])
    assert {row['path'] for row in receipt['files']} == {f'deb/{deb.name}'}

    summary = tmp_path / 'summary.md'
    summary_env = {**env, 'GITHUB_STEP_SUMMARY': str(summary), 'RELEASE_NEEDS': json.dumps({
        name: {'result': 'success'} for name in needs_of(jobs[summary_job])})}
    materialized = shell_step(tmp_path, release_transport, summary_job,
                              'Materialize staged commit artifacts onto the Pages host', summary_env)
    assert materialized.returncode == 0, materialized.stdout + materialized.stderr
    result = shell_step(tmp_path, release_transport, summary_job,
                        'Render the full expected-binary matrix', summary_env)
    assert result.returncode == 0, result.stdout + result.stderr
    text = summary.read_text(encoding='utf-8-sig')
    links = re.findall(r'\]\((http[^)]+)\)', text)
    # Blockmaps are receipt inputs; every other staged product has a download row.
    expected = {f'{base}/{quote(key, safe="/")}' for key in artifact_keys if not key.endswith('.blockmap')}
    page_url = f'{base}/{quote(f"releases/commit/{sha}/index.html", safe="/")}'
    assert set(links) == expected | {page_url}
    assert len(links) == len(expected) + 1
    for url in expected:
        with urlopen(url, timeout=5) as response:
            key = unquote(url.removeprefix(base + '/'))
            assert response.read() == release_transport.store[key][0]
    page_key = f'releases/commit/{sha}/index.html'
    page = release_transport.store[page_key][0].decode()
    assert all(f'href="{url}"' in page for url in expected)
    assert 'Store-' not in page and 'Linux x64' in page and 'Linux ARM64' in page
    assert all(key.startswith(f'releases/commit/{sha}/') for key in release_transport.store)

    receipt_key = f'releases/commit/{sha}/handoff-win32-x64.json'
    original = release_transport.store[receipt_key]
    # The render reads receipts from the archive, not the Pages worktree, so
    # corrupt the archive copy: corrupting only the worktree copy would be
    # invisible to it and the render would wrongly succeed.
    release_transport.gh.put_bytes(receipt_key, b'not-json')
    failed = shell_step(tmp_path, release_transport, summary_job,
                        'Render the full expected-binary matrix', summary_env)
    assert failed.returncode != 0
    assert summary.read_text(encoding='utf-8-sig') == text
    assert release_transport.store[page_key][0].decode() == page
    release_transport.gh.put_bytes(receipt_key, original[0])

    # The actual summary command remains useful after an admitted matrix failure.
    release_transport.store.pop(f'releases/commit/{sha}/handoff-darwin-arm64.json')
    summary.unlink()
    summary_env['RELEASE_NEEDS'] = json.dumps({'validate': {'result': 'success'},
                                             gates['darwin-arm64']: {'result': 'failure'}})
    incomplete = shell_step(tmp_path, release_transport, summary_job,
                            'Render the full expected-binary matrix', summary_env)
    assert incomplete.returncode == 0, incomplete.stdout + incomplete.stderr
    assert f"failed: {gates['darwin-arm64']}" in summary.read_text(encoding='utf-8-sig')
