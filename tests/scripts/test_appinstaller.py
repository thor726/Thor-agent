"""App Installer descriptors bind explicit package facts to explicit feed URLs."""
import xml.etree.ElementTree as ET

import pytest

from scripts.bundles import release_artifacts as artifacts
from scripts.releases import bundle_host, gh_assets, pages
from tests.scripts.release_fakes import page_bytes, release_transport


@pytest.mark.parametrize('variant', ['bundled', 'light'])
def test_canary_publication_verifies_native_identity_and_uploads_bundle_before_pointer(tmp_path, release_transport, monkeypatch, variant):
    import zipfile

    worktree = release_transport.worktree
    tag, version = 'v1.2.4+canary.20260902T000000Z', '1.2.4.1440'
    identity, publisher = f'Fixture.{variant}.Canary', 'CN=Fixture & Team'
    bundle = tmp_path / 'app.msixbundle'
    manifest = ET.Element('Bundle')
    ET.SubElement(manifest, 'Identity', {'Name': identity, 'Publisher': publisher, 'Version': version})
    with zipfile.ZipFile(bundle, 'w') as archive:
        archive.writestr('AppxMetadata/AppxBundleManifest.xml', ET.tostring(manifest))
    base = 'https://releases.example'
    directory = f"releases/win32/{'light/' if variant == 'light' else ''}canary"
    pointer = f'{directory}/canary.appinstaller'
    args = ['publish-appinstaller', '--root', str(tmp_path), '--tag', tag, '--variant', variant,
            '--bundle', str(bundle), '--identity', identity, '--publisher', publisher, '--version', version,
            '--public-base', base]
    puts = []
    original_put = pages.put
    def recording_put(**kwargs):
        puts.append(kwargs["key"])
        return original_put(**kwargs)
    monkeypatch.setattr(pages, "put", recording_put)
    original_archive_put = gh_assets.put
    def recording_archive_put(key, file, **kwargs):
        puts.append(key)
        return original_archive_put(key, file, **kwargs)
    monkeypatch.setattr(gh_assets, "put", recording_archive_put)
    artifacts.main(args)
    # Bundle bytes live in the archive release and on the bundle host, never
    # in the Pages worktree (the real bundle is far over the git host's
    # 100 MB file limit and fits no GitHub surface as one file).
    assert release_transport.store[f'{directory}/{bundle.name}'][0] == bundle.read_bytes()
    assert page_bytes(worktree, f'{directory}/{bundle.name}') is None
    hosted_path = f"releases/tag/{tag}/{bundle.name}" if variant == 'bundled' else f'{directory}/{bundle.name}'
    assert release_transport.bundle_host.uploads == [hosted_path]
    descriptor = ET.fromstring(page_bytes(worktree, pointer))
    assert descriptor.attrib == {'Uri': f'{base}/{pointer}', 'Version': version}
    main_bundle = descriptor.find('{*}MainBundle').attrib
    assert main_bundle['Name'] == identity
    assert main_bundle['Publisher'] == publisher
    assert main_bundle['Version'] == version
    # MainBundle Uri is the immutable hosted URL, never the Pages URL.
    repo, revision, path = bundle_host.parse_hosted_url(main_bundle['Uri'])
    assert repo == bundle_host.DEFAULT_DATASET
    assert path == hosted_path
    assert main_bundle['Uri'] == bundle_host.hosted_url(hosted_path, revision)
    assert release_transport.bundle_host.probes == [main_bundle['Uri']]
    # The bundle lands before the pointer that names it.
    assert puts.index(f'{directory}/{bundle.name}') < puts.index(pointer)
    previous = page_bytes(worktree, pointer)
    for option, bad in [('--identity', 'Wrong'), ('--publisher', 'CN=Wrong'), ('--version', '9.9.9.0'),
                        ('--tag', 'v1.2.4'), ('--tag', 'a' * 40), ('--variant', 'store')]:
        invalid = list(args)
        invalid[invalid.index(option) + 1] = bad
        puts.clear()
        with pytest.raises((ValueError, SystemExit)):
            artifacts.main(invalid)
        assert not puts
        assert page_bytes(worktree, pointer) == previous

    # Fail a real immutable upload by occupying its name with different bytes.
    release_transport.gh.put_bytes(f'{directory}/{bundle.name}', b'other bundle')
    gh_assets._assets_cache.clear()
    puts.clear()
    with pytest.raises(ValueError, match='immutable'):
        artifacts.main(args)
    assert pointer not in puts
    assert page_bytes(worktree, pointer) == previous

    # A failed bundle-host upload or a read-back mismatch must not move the
    # pointer either: use a fresh bundle name so the host path is unoccupied.
    other = tmp_path / 'other.msixbundle'
    other.write_bytes(bundle.read_bytes())
    other_args = list(args)
    other_args[other_args.index('--bundle') + 1] = str(other)
    release_transport.bundle_host.fail_upload = True
    puts.clear()
    with pytest.raises(ValueError, match='upload failure'):
        artifacts.main(other_args)
    assert pointer not in puts
    assert page_bytes(worktree, pointer) == previous
    release_transport.bundle_host.fail_upload = False
    release_transport.bundle_host.corrupt_probe = True
    puts.clear()
    with pytest.raises(ValueError, match='sha256 mismatch'):
        artifacts.main(other_args)
    assert pointer not in puts
    assert page_bytes(worktree, pointer) == previous
    release_transport.bundle_host.corrupt_probe = False
