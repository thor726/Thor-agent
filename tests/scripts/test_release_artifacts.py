"""Native metadata and artifact publication use the same verified bytes."""
import hashlib
import copy
import json
import os
import shlex
import shutil
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import thor_yaml
import pytest

from scripts.bundles.release_artifacts import materialize, record, stamp_matches
from tests.scripts.release_fakes import page_bytes, page_keys, release_transport as release_transport  # noqa: PLC0414 -- the self-alias is load-bearing: it suppresses F811 for the pytest fixture parameter shadowing this import
from tests.scripts.test_stable_release import https_origin as https_origin  # noqa: PLC0414 -- same self-alias, for the https_origin fixture
from tests.scripts.test_release_darwin import _inputs
from scripts.bundles import release_artifacts as artifacts
from scripts.releases import lanes as lane_set

class RecordedPuts(list):
    """pages.put keys in call order, with the unwrapped original attached."""

    original = None


@pytest.fixture
def recorded_apt(monkeypatch):
    """publish_flat_apt calls in order: (channel, deb_only, sorted file names)."""
    from scripts.termux import publish_flat_apt as flat_apt

    calls = []

    def recording(apt_dir, channel, **kwargs):
        calls.append((channel, kwargs.get("deb_only", False),
                      sorted(p.name for p in Path(apt_dir).glob("*") if p.is_file())))
        return flat_apt.public_base("thor726/Thor-agent", channel)

    monkeypatch.setattr(flat_apt, "publish_flat_apt", recording)
    return calls


@pytest.fixture
def recorded_puts(monkeypatch):
    from scripts.releases import pages

    puts = RecordedPuts()
    puts.original = pages.put

    def recording(**kwargs):
        key = kwargs["key"] if kwargs.get("key_is_full") else pages.staging_key_for(kwargs.get("tag", ""), kwargs["key"])
        puts.append(key)
        return puts.original(**kwargs)

    puts.recording = recording
    monkeypatch.setattr(pages, "put", recording)
    return puts


def store_snapshot(transport, store):
    keys = set(page_keys(transport.worktree)) | set(transport.gh.all_keys())
    return {key: store.get(key) for key in sorted(keys)}


ROOT = Path(__file__).resolve().parents[2]
SMOKE_RESULTS = {name: {'result': 'success'} for name in (
    'smoke-darwin-arm64', 'smoke-win32-arm64', 'smoke-win32-x64')}
RELEASE_EPOCH = 1_787_965_323
WINDOWS_VERSION = '2026.5761.123.0'


def test_windows_metadata_is_read_from_package_and_stale_stamp_is_rejected(tmp_path):
    tag, commit = 'v1.2.3', 'a' * 40
    root = tmp_path / 'release'
    root.mkdir()
    package = root / 'Product-1.2.3-win-x64.msix'
    manifest = '<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"><Identity Name="Product" Publisher="CN=Test" Version="1.2.3.0" ProcessorArchitecture="x64"/><Applications><Application Id="App"/></Applications></Package>'

    def write_package(sha, receiver=None):
        with zipfile.ZipFile(package, 'w') as archive:
            archive.writestr('AppxManifest.xml', manifest)
            archive.writestr('app/resources/install-stamp.json', json.dumps({
                'tag': tag, 'commit': sha, 'baseVersion': tag[1:],
                'receiverProtocol': receiver,
            }))

    write_package(commit)
    out = root / 'metadata-windows-x64.json'
    original = package.read_bytes()
    record('windows', 'x64', root, tag, commit, out)
    metadata = json.loads(out.read_text(encoding='utf-8-sig'))
    assert metadata['identity'] == 'Product'
    assert metadata['version'] == '1.2.3.0'
    assert metadata['publisher'] == 'CN=Test'
    assert metadata['applicationId'] == 'App'
    assert package.read_bytes() == original
    assert 'receiverProtocol' not in metadata
    write_package(commit, receiver=1)
    record('windows', 'x64', root, tag, commit, out)
    assert json.loads(out.read_text())['receiverProtocol'] == 1
    write_package('b' * 40)
    with pytest.raises(ValueError, match='provenance'):
        record('windows', 'x64', root, tag, commit, tmp_path / 'bad.json')
    with pytest.raises(ValueError, match='provenance'):
        stamp_matches({}, tag, commit)


@pytest.fixture
def staged_candidate(tmp_path, release_transport, https_origin, recorded_puts):
    from scripts.bundles.release_artifacts import assemble
    from scripts.releases import handoff

    tag, commit, base = 'v1.2.3', 'a' * 40, https_origin.base
    attempt = 'rc.2-v1.2.3'
    legs, mac_bytes = _inputs('1.2.3')
    built = tmp_path / 'built'
    built.mkdir()
    for platform, arches in [('windows', ('x64', 'arm64')), ('macos', ('arm64',)), ('termux', ('aarch64',))]:
        for arch in arches:
            row = {
                # Exactly the keys record() writes: a row is metadata, not a stamp (no baseVersion).
                'platform': platform, 'arch': arch, 'tag': tag, 'commit': commit,
                'identity': 'Product',
            }
            if platform == 'windows':
                row.update(version=WINDOWS_VERSION, executableVersion=WINDOWS_VERSION,
                           publisher='CN=Test', applicationId='App')
                package = f'ThorBundled-1.2.3-win-{arch}.msix'
                handoff_name = f'win32-{arch}'
            elif platform == 'macos':
                package = f'ThorBundled-1.2.3-mac-{arch}.zip'
                row.update(version='1.2.3', teamId='ABCDEFGHIJ', filename=package)
                handoff_name = f'darwin-{arch}'
            else:
                package = 'deb/product.deb'
                row.update(version='1.2.3-1', filename=package)
                handoff_name = 'termux'
            file = built / package
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(mac_bytes.get(f'releases/tag/{tag}/{package}', b'package transport fixture'))
            metadata = built / f'metadata-{platform}-{arch}.json'
            metadata.write_text(json.dumps(row), encoding='utf-8')
            includes = [package, metadata.name]
            if platform == 'macos':
                feed = f'{arch}-stable-mac.yml'
                (built / feed).write_text(legs[feed], encoding='utf-8')
                includes.append(feed)
            if platform == 'termux':
                for name in ('package.deb', 'InRelease', 'Release', 'Packages', 'Packages.gz', 'key.asc'):
                    path = built / 'apt' / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(f'index transport fixture: {name}'.encode())
                includes.append('apt/**/*')
            handoff.stage(attempt, commit, handoff_name, built, includes)
    bundle = built / 'Product-win.msixbundle'
    with zipfile.ZipFile(bundle, 'w') as archive:
        archive.writestr('AppxMetadata/AppxBundleManifest.xml', f'<Bundle><Identity Name="Product" Publisher="CN=Test" Version="{WINDOWS_VERSION}"/><Packages><Package Type="application" Architecture="arm64"/><Package Type="application" Architecture="x64"/></Packages></Bundle>')
    (built / 'Store-Product-win.msixbundle').write_bytes(b'Store bundle transport fixture')
    handoff.stage(attempt, commit, 'windows-universal', built, ['*.msixbundle'])
    fetched = tmp_path / 'fetched'
    names = ['win32-x64', 'win32-arm64', 'darwin-arm64', 'termux', 'windows-universal']
    handoff.fetch(attempt, commit, names, fetched, ['metadata-*.json', '*.msixbundle'])
    recorded_puts.clear()
    manifest = assemble(fetched, tag, commit, base, tmp_path / 'release-candidates.json',
                        smoke_results=SMOKE_RESULTS, release_epoch=RELEASE_EPOCH, archive=attempt,
                        lanes=lane_set.NAMES)
    assert manifest['archive'] == attempt and manifest['tag'] == tag
    assert {row['platform'] + '/' + row['arch'] for row in manifest['packages']} == {
        'windows/x64', 'windows/arm64', 'macos/arm64', 'termux/aarch64'}
    assert all(not file['path'].startswith(('handoff-', 'metadata-')) for file in manifest['files'])
    assert all(file['url'].startswith(f'{base}/releases/tag/{attempt}/') for file in manifest['files'])
    assert recorded_puts == [f'releases/tag/{attempt}/release-candidates.json']
    assert all(key.startswith(f'releases/tag/{attempt}/') for key in release_transport.gh.keys())
    assert not any(key.startswith(f'releases/tag/{tag}/') for key in release_transport.gh.keys())
    assert not any(key.startswith(f'releases/tag/{tag}/') for key in page_keys(release_transport.worktree))
    # The build legs publish their binaries into the Pages worktree under the
    # attempt ref (what `pages.put` does in the real workflow); this fixture
    # only staged them into the fake gh archive, so the render step's
    # worktree listing found no table-shaped names and never wrote the
    # channel page (KeyError 'releases/stable/index.html'). Stage the same
    # bytes the handoff receipts bind. Direct worktree writes, not put():
    # the fixture's recorded_puts assertions above must not see them.
    for item in manifest['files']:
        target = release_transport.worktree / 'releases' / 'tag' / attempt / item['path']
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((built / item['path']).read_bytes())
    return manifest, fetched, base


def _without_windows(manifest):
    """The rc.14 cut shape (--without windows --without windows-store): darwin + Termux rows,
    the Windows smokes recorded skipped, and no Windows bytes at all."""
    cut = copy.deepcopy(manifest)
    cut["packages"] = [row for row in cut["packages"] if row["platform"] != "windows"]
    cut["files"] = [item for item in cut["files"]
                    if not (item["path"].endswith((".msix", ".msixbundle"))
                            or item["path"].startswith("Store-"))]
    cut["smoke_results"] = {**cut["smoke_results"],
                            "smoke-win32-x64": {"result": "skipped"},
                            "smoke-win32-arm64": {"result": "skipped"}}
    return cut


def test_publish_without_a_windows_row_publishes_only_termux(tmp_path, release_transport, staged_candidate, recorded_puts, recorded_apt, https_origin):
    """publish() already guards the bundle check with `if windows:`; a Windows-less
    manifest must put only the Termux .deb on the apt-stable release."""
    manifest, _, base = staged_candidate
    recorded_puts.clear()
    artifacts.publish(_without_windows(manifest), tmp_path / "publish", base)
    assert recorded_puts == []
    assert recorded_apt == [("stable", True, [
        "InRelease", "Packages", "Packages.gz", "Release", "key.asc", "package.deb"])]


def test_materialize_downloads_candidate_files_from_the_archive_release(
        tmp_path, monkeypatch, release_transport, staged_candidate):
    """materialize() must fetch candidate bytes from the GitHub archive release
    (gh_assets.download), never from the Pages URLs in the manifest: the
    binaries live in the archive release, not in the Pages repo (rc.17:
    materialize 404'd on the .dmg Pages URL while the same bytes sat in
    archive-rc.17-v0.23.6)."""
    import urllib.request

    from scripts.releases import gh_assets

    manifest, _, base = staged_candidate
    calls = []
    original_download = gh_assets.download

    def recording_download(key, path, **kwargs):
        calls.append((key, kwargs))
        return original_download(key, path, **kwargs)

    monkeypatch.setattr(gh_assets, "download", recording_download)

    def refuse_urlopen(*args, **kwargs):
        raise AssertionError("materialize must not download candidate files over HTTPS from Pages URLs")

    monkeypatch.setattr(urllib.request, "urlopen", refuse_urlopen)
    root = tmp_path / "materialized"
    materialize(manifest, root, public_base=base)
    assert {key for key, _ in calls} == {
        f"releases/tag/{manifest['archive']}/{item['path']}" for item in manifest["files"]}
    for key, kwargs in calls:
        item = next(item for item in manifest["files"]
                    if f"releases/tag/{manifest['archive']}/{item['path']}" == key)
        assert kwargs["expected_size"] == item["size"]
        assert kwargs["expected_sha256"] == item["sha256"]
    for item in manifest["files"]:
        assert (root / item["path"]).read_bytes() == release_transport.gh.get_bytes(
            f"releases/tag/{manifest['archive']}/{item['path']}")


def test_promote_without_a_windows_row_leaves_the_windows_channel_on_the_previous_release(
        tmp_path, monkeypatch, release_transport, staged_candidate, recorded_puts, recorded_apt, https_origin):
    """promote() must not crash on a Windows-less manifest: the macOS feed and the
    flat APT repo still publish, and no stable.appinstaller is written."""
    import urllib.request

    manifest, _, base = staged_candidate
    monkeypatch.setattr(urllib.request, "urlopen", https_origin.opener)
    recorded_puts.clear()
    artifacts.promote(_without_windows(manifest), tmp_path / "promote", base)
    assert page_bytes(release_transport.worktree, "releases/darwin/stable/stable-mac.yml") is not None
    assert recorded_puts == []
    assert recorded_apt == [("stable", False, [
        "InRelease", "Packages", "Packages.gz", "Release", "key.asc", "package.deb"])]
    assert "releases/win32/stable/stable.appinstaller" not in https_origin.store


def test_assemble_accepts_a_starved_macos_leg_and_still_rejects_an_unexcused_one(
        staged_candidate, tmp_path, monkeypatch):
    from scripts.bundles.release_artifacts import assemble
    from scripts.releases import pages

    # The fixture already published this attempt's manifest (immutable), so
    # these assembles must not publish again; the returned manifest is the
    # assertion, not the put.
    monkeypatch.setattr(pages, "put", lambda **kwargs: None)

    _, fetched, base = staged_candidate
    tag, commit, attempt = 'v1.2.3', 'a' * 40, 'rc.2-v1.2.3'
    # The darwin build never got a runner, so it staged nothing.
    for name in ('handoff-darwin-arm64.json', 'metadata-macos-arm64.json',
                 'ThorBundled-1.2.3-mac-arm64.zip', 'arm64-stable-mac.yml'):
        (fetched / name).unlink(missing_ok=True)
    smoke = {**SMOKE_RESULTS, 'smoke-darwin-arm64': {'result': 'skipped'}}
    # Without the excuse the starved shape is refused (here at the smoke
    # check, which runs before the handoff loop).
    with pytest.raises(ValueError, match='smoke-darwin-arm64=skipped'):
        assemble(fetched, tag, commit, base, tmp_path / 'missing.json',
                 smoke_results=smoke, release_epoch=RELEASE_EPOCH, archive=attempt,
                 lanes=lane_set.NAMES)
    # With a passing smoke the refusal moves to the missing handoff: the
    # excuse must cover the handoff too, not just the smoke.
    with pytest.raises(ValueError, match='Missing candidate handoff: darwin-arm64'):
        assemble(fetched, tag, commit, base, tmp_path / 'missing.json',
                 smoke_results=SMOKE_RESULTS, release_epoch=RELEASE_EPOCH, archive=attempt,
                 lanes=lane_set.NAMES)
    manifest = assemble(fetched, tag, commit, base, tmp_path / 'release-candidates.json',
                        smoke_results=smoke, release_epoch=RELEASE_EPOCH, archive=attempt,
                        lanes=lane_set.NAMES, starved_targets={'macos/arm64'})
    assert {row['platform'] + '/' + row['arch'] for row in manifest['packages']} == {
        'windows/x64', 'windows/arm64', 'termux/aarch64'}
    assert manifest['smoke_results']['smoke-darwin-arm64'] == {'result': 'skipped'}


def test_bootstrap_reuses_published_candidate_and_rejects_substitution(staged_candidate, release_transport, monkeypatch, https_origin):
    from scripts.releases import channel_releases
    candidate, _, base = staged_candidate
    request = {'releaseTag': candidate['tag'], 'commit': candidate['commit'], 'publicBase': base,
               'identity': {'token': 'a' * 16, 'appNamePascal': 'App'}}
    packages = []
    for row in candidate['packages']:
        if row['platform'] == 'termux':
            continue
        packages.append({**row, 'platform': 'darwin' if row['platform'] == 'macos' else 'win32',
                         'artifact': {'key': row['artifact']['url'].removeprefix(base + '/'),
                                      'sha256': row['artifact']['sha256']}})
    manifest = {'request': request, 'packages': packages}
    monkeypatch.setattr(channel_releases, 'product_identity', lambda tag: request['identity'])
    published = {'draft': False, 'prerelease': False, 'published_at': 'fixture-published'}
    monkeypatch.setattr(channel_releases.stable, 'output', lambda args: candidate['commit']
                        if '/commits/' in args[2] else json.dumps(published))
    https_origin.store['releases/stable/release-candidates.json'] = https_origin.store[f"releases/tag/{candidate['archive']}/release-candidates.json"]
    assert channel_releases.verify_bootstrap(request, manifest, base, 'fixture/repo')
    substituted = copy.deepcopy(manifest)
    substituted['packages'][0]['artifact']['sha256'] = 'f' * 64
    with pytest.raises(ValueError, match='accepted'):
        channel_releases.verify_bootstrap(request, substituted, base, 'fixture/repo')
    published['draft'] = True
    with pytest.raises(ValueError, match='published'):
        channel_releases.verify_bootstrap(request, manifest, base, 'fixture/repo')


def test_assemble_rejects_missing_and_changed_receipts(tmp_path, staged_candidate):
    from scripts.bundles.release_artifacts import assemble

    manifest, fetched, base = staged_candidate
    tag, commit = manifest['tag'], manifest['commit']
    receipt = fetched / 'handoff-darwin-arm64.json'
    original = receipt.read_bytes()
    receipt.unlink()
    with pytest.raises(ValueError, match='handoff'):
        assemble(fetched, tag, commit, base, tmp_path / 'missing.json',
                 smoke_results=SMOKE_RESULTS, release_epoch=RELEASE_EPOCH, archive=manifest['archive'],
                 lanes=lane_set.NAMES)
    receipt.write_bytes(original)
    (fetched / 'metadata-windows-x64.json').write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='digest'):
        assemble(fetched, tag, commit, base, tmp_path / 'changed.json',
                 smoke_results=SMOKE_RESULTS, release_epoch=RELEASE_EPOCH, archive=manifest['archive'],
                 lanes=lane_set.NAMES)


def test_publish_rejects_a_universal_bundle_whose_identity_differs_from_its_packages(
        tmp_path, release_transport, staged_candidate, recorded_puts, https_origin):
    """Candidate staging binds the bundle by digest only; publish opens it before anything goes live."""
    manifest, _, base = staged_candidate
    key = f"releases/tag/{manifest['archive']}/Product-win.msixbundle"
    forged = tmp_path / 'forged.msixbundle'
    with zipfile.ZipFile(forged, 'w') as archive:
        archive.writestr('AppxMetadata/AppxBundleManifest.xml', f'<Bundle><Identity Name="Other" Publisher="CN=Test" Version="{WINDOWS_VERSION}"/><Packages><Package Type="application" Architecture="arm64"/><Package Type="application" Architecture="x64"/></Packages></Bundle>')
    body = forged.read_bytes()
    # materialize now downloads from the archive release, not the Pages
    # origin: forge the archived bytes, not the published copy.
    release_transport.gh.put_bytes(key, body)
    tampered = copy.deepcopy(manifest)
    digest = hashlib.sha256(body).hexdigest()
    for item in tampered['files']:
        if item['path'] == 'Product-win.msixbundle':
            item['sha256'], item['size'] = digest, len(body)
    for row in tampered['packages']:
        if row['platform'] == 'windows':
            row['artifact']['sha256'] = digest
    recorded_puts.clear()
    with pytest.raises(ValueError, match='Universal bundle identity'):
        artifacts.publish(tampered, tmp_path / 'publish', base)
    assert recorded_puts == []


def test_candidate_publication_and_store_selection(tmp_path, monkeypatch, release_transport, staged_candidate, recorded_puts, recorded_apt, https_origin):
    manifest, _, base = staged_candidate
    tag, commit = manifest['tag'], manifest['commit']
    raw = https_origin.store[f"releases/tag/{manifest['archive']}/release-candidates.json"][0]
    args = ['--tag', tag, '--archive', manifest['archive'], '--commit', commit, '--public-base', base]
    monkeypatch.setenv('CANDIDATE_MANIFEST_SHA256', hashlib.sha256(raw).hexdigest())
    artifacts.main(['materialize', *args, '--root', str(tmp_path / 'store'), '--store-only'])
    assert [p.name for p in (tmp_path / 'store').iterdir()] == ['Store-Product-win.msixbundle']
    assert (tmp_path / 'store/Store-Product-win.msixbundle').read_bytes() == b'Store bundle transport fixture'
    monkeypatch.setenv('CANDIDATE_MANIFEST_SHA256', 'f' * 64)
    with pytest.raises(ValueError, match='digest mismatch'):
        artifacts.main(['materialize', *args, '--root', str(tmp_path / 'wrong')])
    assert not (tmp_path / 'wrong').exists()
    missing = copy.deepcopy(manifest)
    missing['files'] = [f for f in missing['files'] if not f['path'].startswith('Store-')]
    with pytest.raises(ValueError, match='one Store candidate'):
        materialize(missing, tmp_path / 'missing-store', public_base=base, store_only=True)
    changed = copy.deepcopy(manifest)
    changed['files'][0]['sha256'] = 'b' * 64
    with pytest.raises(ValueError, match='receipts differ'):
        materialize(changed, tmp_path / 'bad', public_base=base)

    recorded_puts.clear()
    artifacts.publish(manifest, tmp_path / 'publish', base)
    # Candidate publish puts only the .deb on apt-stable; indexes wait.
    assert recorded_puts == []
    assert recorded_apt == [("stable", True, [
        "InRelease", "Packages", "Packages.gz", "Release", "key.asc", "package.deb"])]
    recorded_puts.clear()
    recorded_apt.clear()
    artifacts.promote(manifest, tmp_path / 'promote', base)
    # The mac feed lands in the worktree via darwin.finalize; the Windows
    # pointer goes through pages.put and the flat APT repo through
    # publish_flat_apt, in that order.
    assert page_bytes(release_transport.worktree, 'releases/darwin/stable/stable-mac.yml') is not None
    assert recorded_puts == ['releases/win32/stable/stable.appinstaller']
    assert recorded_apt == [("stable", False, [
        "InRelease", "Packages", "Packages.gz", "Release", "key.asc", "package.deb"])]
    # Promotion materializes only feed legs, indexes and the flat APT .deb;
    # other packages stay receipt-bound in the archive.
    for item in manifest['files']:
        local = tmp_path / 'promote' / item['path']
        if item['path'].endswith(artifacts.PACKAGE_SUFFIXES) and not item['path'].startswith('apt/'):
            assert not local.exists(), item['path']
        else:
            assert local.read_bytes() == https_origin.store[f"releases/tag/{manifest['archive']}/{item['path']}"][0]
    descriptor = ET.fromstring(https_origin.store['releases/win32/stable/stable.appinstaller'][0])
    assert descriptor.attrib == {
        'Uri': base + '/releases/win32/stable/stable.appinstaller',
        'Version': WINDOWS_VERSION,
    }
    main_bundle = descriptor.find('{*}MainBundle').attrib
    assert main_bundle['Name'] == 'Product'
    assert main_bundle['Publisher'] == 'CN=Test'
    assert main_bundle['Version'] == WINDOWS_VERSION
    # Stable MainBundle Uri is the immutable hosted bundle bound to the
    # candidate receipt, never the Pages URL (which holds no bundle bytes).
    from scripts.releases import bundle_host

    repo, _revision, hosted_path = bundle_host.parse_hosted_url(main_bundle['Uri'])
    assert repo == bundle_host.DEFAULT_DATASET
    assert hosted_path == f"releases/tag/{manifest['archive']}/Product-win.msixbundle"
    receipt = next(item for item in manifest['files'] if item['path'] == 'Product-win.msixbundle')
    found = release_transport.bundle_host.lookup(hosted_path)
    assert found['size'] == receipt['size']
    assert found['sha256'] == receipt['sha256']
    assert main_bundle['Uri'] in release_transport.bundle_host.probes
    pointer = 'releases/win32/stable/stable.appinstaller'
    original = https_origin.store[pointer]
    from scripts.releases import pages as pages_module

    def corrupt_put(**kwargs):
        recorded_puts.append(kwargs["key"])
        if kwargs["key"] == pointer:
            path = release_transport.worktree.joinpath(*pointer.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'corrupt')
            return
        return recorded_puts.original(**kwargs)

    monkeypatch.setattr(pages_module, "put", corrupt_put)
    recorded_puts.clear()
    with pytest.raises(ValueError, match='Channel read-back differs'):
        artifacts.promote(manifest, tmp_path / 'bad-readback', base)
    assert recorded_puts == [pointer]
    monkeypatch.setattr(pages_module, "put", recorded_puts.recording)
    https_origin.store[pointer] = original
    before = store_snapshot(release_transport, https_origin.store)
    # Packages are receipt-bound and never re-downloaded here; a corrupt file that
    # promotion does materialize (a feed leg) is still refused before any write.
    feed_key = f"releases/tag/{manifest['archive']}/arm64-stable-mac.yml"
    feed_original = release_transport.gh.get_bytes(feed_key)
    # materialize now downloads from the archive release: corrupt the
    # archived feed (same length, so the refusal is the digest check).
    release_transport.gh.put_bytes(feed_key, b'X' * len(feed_original))
    recorded_puts.clear()
    with pytest.raises(ValueError, match='digest mismatch'):
        artifacts.promote(manifest, tmp_path / 'broken', base)
    assert recorded_puts == []
    assert all(value == https_origin.store[key] for key, value in before.items() if not key.startswith('releases/tag/'))


def test_promote_writes_the_stable_mac_feed_from_the_attempt_archive(tmp_path, monkeypatch, release_transport, https_origin, staged_candidate, recorded_puts):
    import urllib.request

    manifest, _, base = staged_candidate
    # urlopen caches one global opener; use the fixture's per-test context so
    # this test is order-independent against the per-test self-signed CA.
    monkeypatch.setattr(urllib.request, 'urlopen', https_origin.opener)
    artifacts.promote(manifest, tmp_path / 'promote', base)
    feed = thor_yaml.safe_load(https_origin.store['releases/darwin/stable/stable-mac.yml'][0].decode())
    # The feed version is the plain package version, never the attempt ref.
    assert feed['version'] == '1.2.3'
    assert feed['version'] != manifest['archive']
    urls = [entry['url'] for entry in feed['files']]
    assert urls and all(url.startswith(f"/releases/tag/{manifest['archive']}/") for url in urls)
    assert f"/releases/tag/{manifest['archive']}/ThorBundled-1.2.3-mac-arm64.zip" in urls
    assert not any('-mac-x64' in url for url in urls)

    # A release that did not opt into Termux promotes the Mac feed and leaves
    # the APT channel untouched.
    default = copy.deepcopy(manifest)
    default['packages'] = [row for row in default['packages'] if row['platform'] != 'termux']
    default['files'] = [f for f in default['files'] if not f['path'].startswith(('apt/', 'deb/'))]
    del https_origin.store['releases/darwin/stable/stable-mac.yml']
    recorded_puts.clear()
    artifacts.promote(default, tmp_path / 'promote-default', base)
    assert page_bytes(release_transport.worktree, 'releases/darwin/stable/stable-mac.yml') is not None
    assert recorded_puts == ['releases/win32/stable/stable.appinstaller']
    feed = thor_yaml.safe_load(https_origin.store['releases/darwin/stable/stable-mac.yml'][0].decode())
    assert [entry['url'].rsplit('/', 1)[1] for entry in feed['files']] == ['ThorBundled-1.2.3-mac-arm64.zip']


def test_promote_refuses_when_the_macos_feed_is_missing(tmp_path, monkeypatch, release_transport, https_origin, staged_candidate, recorded_puts):
    import urllib.request

    manifest, _, base = staged_candidate
    monkeypatch.setattr(urllib.request, 'urlopen', https_origin.opener)
    broken = copy.deepcopy(manifest)
    broken['files'] = [f for f in broken['files'] if f['path'] != 'arm64-stable-mac.yml']
    recorded_puts.clear()
    with pytest.raises(ValueError, match='one ARM64 macOS feed'):
        artifacts.promote(broken, tmp_path / 'broken-arch', base)
    # The refusal happens before any channel pointer moves.
    assert not [key for key in recorded_puts if '/releases/win32/stable/' in key]


@pytest.fixture
def candidate_workflow_step(tmp_path, release_transport, staged_candidate):
    """Run real workflow shell/CLIs; replace only service endpoints and tool setup."""
    manifest, fetched, base = staged_candidate
    jobs = thor_yaml.safe_load((ROOT / '.github/workflows/desktop-bundled-release.yml').read_text(encoding='utf-8-sig'))['jobs']
    stable_jobs = thor_yaml.safe_load(
        (ROOT / '.github/workflows/stable-release.yml').read_text(encoding='utf-8-sig'))['jobs']
    render = next(step for step in stable_jobs['complete']['steps']
                  if step.get('name', '').startswith('Render the admitted'))
    jobs['controller-promote'] = {
        'env': jobs['stable-publish']['env'],
        'steps': [
            {'run': 'python -m scripts.bundles.release_artifacts promote --root verified'},
            render,
        ],
    }
    shutil.copytree(fetched, tmp_path / 'candidates')
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    driver = bin_dir / 'python-driver.py'
    driver.write_text(
        'import runpy,sys\n'
        f'sys.path.insert(0, {str(ROOT)!r})\n'
        'from tests.scripts.release_fakes import install_fake_gh_driver\n'
        'install_fake_gh_driver()\n'
        'args=sys.argv[1:]\n'
        'if args[:2] == ["-m", "scripts.ci.python_packages"]:\n'
        '    import ruamel.yaml  # already provided by the test environment\n'
        '    args=args[args.index("--")+1:]\n'
        'sys.argv=args[1:] if args[0] == "-m" else args\n'
        'if args[0] == "-m":\n'
        '    runpy.run_module(args[1],run_name="__main__")\n'
        'else:\n'
        f'    runpy.run_path(str({str(ROOT)!r}+"/"+args[0]),run_name="__main__")\n',
        encoding='utf-8')
    body_file = tmp_path / 'release-body'
    body_file.write_text('<!-- THOR_BUILDS_TABLE -->', encoding='utf-8')
    gh = bin_dir / 'gh'
    gh.write_text(
        f'#!{sys.executable}\nimport json,sys\nfrom pathlib import Path\n'
        f'body=Path({str(body_file)!r})\n'
        'if sys.argv[1:3] == ["release", "view"]:\n'
        '    print(json.dumps({"body":body.read_text(encoding="utf-8-sig")}))\n'
        'else:\n'
        '    assert sys.argv[1:3] == ["release", "edit"], sys.argv\n'
        '    body.write_text(sys.stdin.read(), encoding="utf-8")\n', encoding='utf-8')
    gh.chmod(0o755)
    for name in ('python', 'python3'):
        command = bin_dir / name
        command.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(driver))} "$@"\n', encoding='utf-8')
        command.chmod(0o755)
    digest = artifacts.sha256_file(tmp_path / 'release-candidates.json')

    def run(job_name, step, needs, *, pinned=digest, ambient_needs=None):
        expressions = {
            '${{ inputs.tag }}': manifest['tag'], '${{ inputs.claim-tag }}': manifest['archive'],
            '${{ inputs.manifest-sha256 }}': pinned,
            '${{ needs.validate.outputs.sha }}': manifest['commit'], '${{ github.token }}': 'inert', '${{ secrets.HF_TOKEN }}': 'inert',
            '${{ needs.validate.outputs.release-epoch }}': str(manifest['releaseEpoch']),
            '${{ needs.admit.outputs.tag }}': manifest['tag'],
            '${{ needs.admit.outputs.claim-tag }}': manifest['archive'],
            '${{ needs.admit.outputs.commit }}': manifest['commit'],
            "${{ fromJSON(needs.admit.outputs.lanes)['desktop-channel'] }}": 'true',
            '${{ needs.validate.outputs.archive-tag }}': manifest['archive'],
            '${{ needs.candidates.outputs.manifest-sha256 }}': pinned,
            '${{ needs.candidate-manifest.outputs.manifest-sha256 }}': pinned,
            "${{ vars.THOR_PAGES_PUBLIC_URL || 'https://thor726.github.io/thor-agent-releases' }}": base,
            '${{ toJSON(needs) }}': json.dumps(needs),
        }
        env = {**os.environ, **release_transport.env, 'GITHUB_SHA': manifest['commit'], 'GITHUB_REPOSITORY': 'fixture/release',
               'RELEASE_CLAIM_TAG': manifest['archive'],
               'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'], 'GITHUB_OUTPUT': str(tmp_path / 'outputs')}
        env.pop('RELEASE_NEEDS', None)
        if ambient_needs is not None:
            env['RELEASE_NEEDS'] = json.dumps(ambient_needs)
        for key, value in {**jobs[job_name].get('env', {}), **step.get('env', {})}.items():
            env[key] = expressions.get(value, value)
            assert '${{' not in env[key], (key, value)
        return subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', step['run']], cwd=tmp_path,
                              env=env, capture_output=True, text=True, encoding='utf-8', timeout=60, check=False)

    return jobs, run, body_file


@pytest.mark.parametrize('ambient_needs', [None, {job: {'result': 'skipped'} for job in SMOKE_RESULTS}])
@pytest.mark.platforms('posix')
def test_candidate_smoke_survives_real_promotion_and_renderer(tmp_path, release_transport, staged_candidate,
                                                           candidate_workflow_step, ambient_needs, https_origin):
    manifest, _, base = staged_candidate
    jobs, run, body_file = candidate_workflow_step
    stored = json.loads(https_origin.store[f"releases/tag/{manifest['archive']}/release-candidates.json"][0])
    assert stored['smoke_results'] == SMOKE_RESULTS
    # An unrelated orphan object must not acquire the candidate's Passed label.
    orphan = f"releases/tag/{manifest['archive']}/ThorBundled-1.2.3-linux-x64.AppImage"
    https_origin.store[orphan] = (b'orphan transport fixture', '"e"')
    for step in jobs['controller-promote']['steps']:
        if 'run' in step:
            result = run('controller-promote', step, {'validate': {'result': 'success'}},
                         ambient_needs=ambient_needs)
            assert result.returncode == 0, result.stdout + result.stderr
    assert 'releases/win32/stable/stable.appinstaller' in https_origin.store
    page = https_origin.store['releases/stable/index.html'][0].decode()
    for output in (page, body_file.read_text(encoding='utf-8-sig')):
        assert output.count('Passed') == len(SMOKE_RESULTS)
        assert 'Not run' not in output and 'Build incomplete' not in output
        assert orphan not in output
        assert base + f"/releases/tag/{manifest['archive']}/ThorBundled-1.2.3-win-x64.msix" in output
    with https_origin.opener(base + '/releases/stable/index.html', timeout=5) as response:
        assert response.read().decode() == page


@pytest.mark.platforms('posix')
def test_candidate_smoke_admission_fails_before_publication(tmp_path, release_transport, staged_candidate, candidate_workflow_step, https_origin):
    manifest, _, _ = staged_candidate
    jobs, run, body_file = candidate_workflow_step
    key = f"releases/tag/{manifest['archive']}/release-candidates.json"
    raw = https_origin.store[key][0]
    for fault, message in [('legacy', 'Candidate manifest'), ('missing', 'Candidate smoke results'),
                           ('failed', 'smoke-win32-x64=failure'), ('identity', 'release identity'),
                           ('tampered', 'digest mismatch')]:
        invalid = copy.deepcopy(manifest)
        if fault == 'legacy':
            invalid['schema'] = 1
            invalid.pop('smoke_results', None)
        elif fault == 'missing':
            invalid.pop('smoke_results', None)
        elif fault == 'failed':
            invalid['smoke_results'] = {**SMOKE_RESULTS, 'smoke-win32-x64': {'result': 'failure'}}
        else:
            invalid['commit'] = 'b' * 40
        data = json.dumps(invalid).encode()
        https_origin.store[key] = (data, '"fault"')
        digest = hashlib.sha256(raw if fault == 'tampered' else data).hexdigest()
        before = store_snapshot(release_transport, https_origin.store), body_file.read_bytes()
        # Exercise both commands independently, not just shell short-circuiting.
        for step in jobs['controller-promote']['steps']:
            if 'run' not in step:
                continue
            result = run('controller-promote', step, {}, pinned=digest)
            assert result.returncode != 0, (fault, step, result.stdout, result.stderr)
            assert message in result.stderr, result.stdout + result.stderr
            assert (store_snapshot(release_transport, https_origin.store), body_file.read_bytes()) == before
    https_origin.store[key] = (raw, '"original"')
