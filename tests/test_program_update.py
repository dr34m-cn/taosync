import asyncio
import hashlib
import io
import json
import os
import runpy
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from tornado.testing import AsyncHTTPTestCase
from tornado.web import Application

from apiServer.trust import snapshot as trust_snapshot
from apiServer.trust_manifest import (
    build_downloads_catalog,
    compare_versions,
    encode_manifest,
    is_newer_version,
    load_download_sources,
    parse_builds,
    parse_latest,
    parse_latest_details,
    parse_manifest,
    parse_version,
)
from controller.updateController import (
    AndroidInstallTrigger,
    OnlineUpdate,
    OnlineUpdatePackage,
    ProgramUpload,
    UpdateCheck,
    UpdateInfo,
    UpdateReleases,
)
from service.syncJob import jobClient
from service.system import androidUpdater, programUpdate as update, updateLauncher as launcher

PAYLOAD = b'trusted test fixture, never executed'
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
HEADERS = {'Content-Type': 'application/octet-stream', 'X-TaoSync-Update': '1'}


def release_archive(kind, *files):
    output = io.BytesIO()
    if kind == 'zip':
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, content in files:
                archive.writestr(name, content)
    else:
        with tarfile.open(fileobj=output, mode='w:gz') as archive:
            for name, content in files:
                entry = tarfile.TarInfo(name)
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
    return output.getvalue()


class UploadTest(AsyncHTTPTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = root / 'slots'
        self.channel = root
        self.enterContext(patch.dict(os.environ, TAO_UPDATE_CHANNEL=str(root),
                                     TAO_UPDATE_DIR=str(self.directory), TAO_UPDATE_SHA256=DIGEST))
        self.enterContext(patch.object(update.sys, 'frozen', True, create=True))
        self.mirrors = self.enterContext(patch.object(
            update, 'fetch_manifest_bytes',
            return_value=encode_manifest([('v1', update.platform_target(), DIGEST)], version='v1'),
        ))
        self.auth = self.enterContext(patch.object(ProgramUpload, 'authenticated', return_value=True))
        self.restart = Mock()
        self.addCleanup(jobClient.cancelProgramUpdate)
        super().setUp()

    def get_app(self):
        return Application([('/update', ProgramUpload), ('/check', UpdateCheck)], restart_for_update=self.restart)

    def upload(self, headers=HEADERS, body=PAYLOAD):
        return self.fetch('/update', method='POST', headers=headers, body=body)

    def assert_installed(self, res):
        self.assertEqual(res.code, 200, res.body)
        slot = launcher.slot(self.directory, DIGEST)
        self.assertEqual(list(self.directory.iterdir()), [slot])
        self.assertEqual(slot.read_bytes(), PAYLOAD)
        self.assertEqual(launcher.read_json(self.channel / 'request'),
                         {'id': json.loads(res.body)['data']['id'], 'digest': DIGEST})
        self.restart.assert_called_once()
        self.assertFalse(jobClient.acquireRun(threading.Lock()))

    def test_stages_only_the_verified_bytes_and_requests_restart(self):
        self.assert_installed(self.upload())
        self.mirrors.assert_awaited()

    def test_zip_installs_registered_nested_executable(self):
        body = release_archive('zip', ('release/taoSync.exe', PAYLOAD), ('release/notes.txt', b'notes'))
        self.assert_installed(self.upload(body=body))
        self.mirrors.assert_awaited()

    def test_tar_gz_installs_program_registered_for_current_platform(self):
        body = release_archive('tar.gz', ('notes.txt', b'notes'), ('./taoSync', PAYLOAD))
        self.mirrors.side_effect = None
        self.mirrors.return_value = encode_manifest([('v1', update.platform_target(), DIGEST)], version='v1')
        with patch.dict(os.environ, TAO_UPDATE_SHA256=''):
            self.assert_installed(self.upload(body=body))
        self.mirrors.assert_awaited()

    def test_archive_hash_and_other_platform_executable_do_not_authorize_update(self):
        self.mirrors.side_effect = None
        for kind in ('tar.gz', 'zip'):
            with self.subTest(kind=kind):
                body = release_archive(kind, ('taoSync', PAYLOAD))
                outer = hashlib.sha256(body).hexdigest()
                self.mirrors.return_value = encode_manifest(
                    [('v1', 'other', DIGEST), ('v1', update.platform_target(), outer)], version='v1'
                )
                with patch.dict(os.environ, TAO_UPDATE_SHA256=outer):
                    res = self.upload(body=body)
                self.assertEqual(res.code, 400)
                self.assertEqual(json.loads(res.body)['msg'],
                                 f'架构错误，本系统架构为{update.platform_target()}，更新包架构为other，请上传正确架构的更新包')
                self.assertEqual(list(self.directory.iterdir()), [])
        self.assertFalse((self.channel / 'request').exists())
        self.restart.assert_not_called()

    def test_rejects_missing_ambiguous_corrupt_and_oversized_archive_contents(self):
        for kind in ('tar.gz', 'zip'):
            valid = release_archive(kind, ('taoSync', PAYLOAD))
            for reason, body, code, message in (
                ('missing', release_archive(kind, ('notes', PAYLOAD)), 400, 'not trusted'),
                ('ambiguous', release_archive(kind, ('taoSync', PAYLOAD), ('bin/taoSync.exe', PAYLOAD)), 400, 'not trusted'),
                ('truncated', valid[:-16], 400, 'not trusted'),
                ('oversize', release_archive(kind, ('taoSync', bytes(2048))), 413, 'size limit'),
            ):
                with self.subTest(kind=kind, reason=reason), patch.object(update, 'MAX_BYTES', 1024):
                    self.assertLess(len(body), update.MAX_BYTES)
                    res = self.upload(headers={**HEADERS, 'Accept-Language': 'en'}, body=body)
                    self.assertEqual(res.code, code, res.body)
                    self.assertIn(message, json.loads(res.body)['msg'])
                    self.assertEqual(list(self.directory.iterdir()), [])
        self.assertFalse((self.channel / 'request').exists())
        self.restart.assert_not_called()

    def test_online_file_is_accepted_with_a_different_pin(self):
        self.mirrors.side_effect = None
        self.mirrors.return_value = encode_manifest([('v1-dev', update.platform_target(), DIGEST)])
        with patch.dict(os.environ, TAO_UPDATE_SHA256='a' * 64):
            self.assertEqual(self.upload().code, 200)
        self.restart.assert_called_once()

    def test_offline_even_matching_pin_never_stages_or_restarts(self):
        self.mirrors.side_effect = ValueError('offline')
        res = self.upload(headers={**HEADERS, 'Accept-Language': 'en'})
        self.assertEqual(res.code, 400)
        self.assertIn('Neither trust source', json.loads(res.body)['msg'])
        self.assertEqual(self.mirrors.await_count, 2)
        self.assertEqual(list(self.directory.iterdir()), [])
        self.restart.assert_not_called()

    def test_unlisted_file_and_registered_apk(self):
        self.mirrors.return_value = encode_manifest([])
        self.assertEqual(json.loads(self.upload().body)['msg'], '文件不可信，请仅在可信位置下载更新包')
        apk = release_archive('zip', ('AndroidManifest.xml', b'test'))
        self.mirrors.return_value = encode_manifest([('v1', 'android-arm64', hashlib.sha256(apk).hexdigest())], version='v1')
        response = self.upload(headers={**HEADERS, 'Accept-Language': 'en'}, body=apk)
        self.assertIn('Architecture mismatch', json.loads(response.body)['msg'])
        self.assertIn('android-arm64', json.loads(response.body)['msg'])
        self.restart.assert_not_called()

    def test_update_check_endpoint_requires_auth_and_compares_versions(self):
        with patch.object(UpdateCheck, 'authenticated_user', return_value=None):
            res = self.fetch('/check', headers={'Authorization': 't-' + '0' * 64})
            self.assertEqual(res.code, 401)
        with patch.object(UpdateCheck, 'authenticated_user', return_value={'id': 1, 'userName': 'admin'}), \
                patch.object(update, 'current_version', return_value='v0.5.1'):
            self.mirrors.side_effect = None
            self.mirrors.return_value = encode_manifest([('v0.5.2', 'linux-amd64', DIGEST)], version='v0.5.2')
            res = self.fetch('/check')
            self.assertEqual(res.code, 200)
            self.assertEqual(json.loads(res.body)['data'], {
                'currentVersion': 'v0.5.1', 'latestVersion': 'v0.5.2', 'hasUpdate': True, 'checked': True,
            })
            self.mirrors.return_value = encode_manifest([('v0.5.1', 'linux-amd64', DIGEST)], version='v0.5.1')
            same = json.loads(self.fetch('/check').body)['data']
            self.assertEqual(same['hasUpdate'], False)
            self.assertEqual(same['latestVersion'], 'v0.5.1')
            self.mirrors.side_effect = ValueError('offline')
            offline = json.loads(self.fetch('/check').body)['data']
            self.assertEqual(offline, {
                'currentVersion': 'v0.5.1', 'latestVersion': None, 'hasUpdate': False, 'checked': False,
            })

    def test_authentication_and_non_simple_request_required_before_staging(self):
        self.auth.return_value = False
        self.assertEqual(self.upload().code, 401)
        self.auth.return_value = True
        self.assertEqual(self.upload(headers={'Content-Type': 'text/plain'}).code, 403)
        with patch.object(update.sys, 'frozen', False):
            self.assertEqual(self.upload().code, 409)
        self.assertFalse(self.directory.exists())

    def test_size_hash_busy_and_failed_commit_do_not_restart(self):
        with patch.object(update, 'MAX_BYTES', 2):
            self.assertEqual(self.upload().code, 413)
        self.assertEqual(self.upload(body=b'wrong').code, 400)
        run = threading.Lock()
        self.assertTrue(jobClient.acquireRun(run))
        self.assertEqual(self.upload().code, 400)
        run.release()
        with patch.object(launcher, 'write_json', side_effect=OSError('disk full')):
            self.assertEqual(self.upload().code, 507)
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertTrue(jobClient.acquireRun(run))
        run.release()
        self.restart.assert_not_called()


class ReleaseTest(unittest.TestCase):
    def test_manifest_hashes_extracted_artifact_for_each_archive_format(self):
        manifest = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/release-checksums.py'))['manifest']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for target, name in [('windows-amd64', 'taoSync.exe'), ('linux-StaticX-arm32', 'taoSync')]:
                with zipfile.ZipFile(root / f'taoSync-v1-{target}.zip', 'w') as archive:
                    archive.writestr(name, PAYLOAD)
            for target, name in [('darwin-arm64', './taoSync'), ('linux-arm-v7', 'taoSync')]:
                with tarfile.open(root / f'taoSync-v1-{target}.tar.gz', 'w:gz') as archive:
                    entry = tarfile.TarInfo(name)
                    entry.size = len(PAYLOAD)
                    archive.addfile(entry, io.BytesIO(PAYLOAD))
            self.assertCountEqual(list(manifest(root, 'v1')), [(DIGEST, target) for target in
                             ('darwin-arm64', 'linux-StaticX-arm32', 'linux-arm-v7', 'windows-amd64')])

            (root / 'taoSync-v1-android-debug.apk').write_bytes(PAYLOAD)
            self.assertIn((DIGEST, 'android-arm64-v8a+armeabi-v7a'), list(manifest(root, 'v1', True)))

    def test_split_migrates_mixed_manifest_into_stable_dev_and_latest(self):
        import subprocess
        import sys
        script = Path(__file__).resolve().parents[1] / 'scripts/release-checksums.py'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / 'legacy.json'
            delta = root / 'delta.json'
            stable_out = root / 'auth.json'
            dev_out = root / 'auth-dev.json'
            latest_out = root / 'latest.json'
            receipts_dir = root / 'receipts'
            receipts_dir.mkdir()
            (receipts_dir / 'receipt-github.json').write_text(
                json.dumps({'source': 'github', 'version': 'v0.5.2'}), encoding='utf-8'
            )
            (receipts_dir / 'receipt-r2.json').write_text(
                json.dumps({
                    'source': 'r2',
                    'version': 'v0.5.2',
                    'presentVersions': ['v0.5.2', 'v0.5.1-pre-build0'],
                }),
                encoding='utf-8',
            )
            legacy.write_bytes(encode_manifest([
                ('v0.5.1-dev-test-build3', 'linux-amd64', '1' * 64, '2026-11-20T01:00:00Z'),
                ('v0.5.1-pre-build0', 'linux-amd64', '2' * 64, '2026-11-21T01:00:00Z'),
                ('v0.5.0', 'linux-amd64', '3' * 64, '2026-11-18T01:00:00Z'),
                ('v0.5.1', 'linux-amd64', '4' * 64, '2026-11-22T01:00:00Z'),
            ], version_sources={
                'v0.5.1': ['github'],
                'v0.5.0': ['github'],
                'v0.5.1-pre-build0': ['r2'],
                'v0.5.1-dev-test-build3': ['r2'],
            }))
            delta.write_bytes(encode_manifest([
                ('v0.5.2', 'linux-amd64', '5' * 64, '2026-11-27T01:00:00Z'),
                ('v0.5.2', 'windows-amd64', '6' * 64, '2026-11-27T01:00:00Z'),
            ]))
            subprocess.run([sys.executable, str(script), 'split', '--receipts', str(receipts_dir),
                            str(stable_out), str(dev_out), str(latest_out), str(legacy), str(delta)], check=True)
            self.assertEqual(parse_manifest(stable_out.read_bytes()), [
                ('v0.5.0', 'linux-amd64', '3' * 64),
                ('v0.5.1', 'linux-amd64', '4' * 64),
                ('v0.5.2', 'linux-amd64', '5' * 64),
                ('v0.5.2', 'windows-amd64', '6' * 64),
            ])
            self.assertEqual(parse_manifest(dev_out.read_bytes()), [
                ('v0.5.1-dev-test-build3', 'linux-amd64', '1' * 64),
                ('v0.5.1-pre-build0', 'linux-amd64', '2' * 64),
            ])
            self.assertEqual(parse_latest(latest_out.read_bytes()), ('v0.5.2', [
                ('v0.5.2', 'linux-amd64', '5' * 64),
                ('v0.5.2', 'windows-amd64', '6' * 64),
            ]))

            # Verify apiServer /latest.json matches GitHub Pages static latest.json byte-for-byte.
            db_path = root / 'trust.db'
            trust_snapshot(db_path, stable_out.read_bytes())
            trust_snapshot(db_path, dev_out.read_bytes())
            self.assertEqual(trust_snapshot(db_path, kind='latest'), latest_out.read_bytes())
            ver, _, downloads = parse_latest_details(latest_out.read_bytes())
            self.assertEqual(ver, 'v0.5.2')
            # v0.5.1 and v0.5.0 were never uploaded to R2; v0.5.1-dev-test-build3 was pruned from R2.
            self.assertEqual(
                [(item['version'], item['channel'], [s['id'] for s in item['sources']]) for item in downloads['versions']],
                [
                    ('v0.5.2', 'stable', ['github', 'r2']),
                    ('v0.5.1', 'stable', ['github']),
                    ('v0.5.0', 'stable', ['github']),
                    ('v0.5.1-pre-build0', 'dev', ['r2']),
                ],
            )

    def test_resolve_version_sources_probes_live_availability_and_respects_receipts(self):
        mod = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/release-checksums.py'))
        sources = load_download_sources()
        stable_rows = [
            ('v0.5.1', 'linux-amd64', '1' * 64, '2026-11-12T00:00:00Z'),
            ('v0.5.2', 'linux-amd64', '2' * 64, '2026-11-28T00:00:00Z'),
        ]
        dev_rows = [
            ('v0.5.3-dev1', 'linux-amd64', '3' * 64, '2026-11-27T00:00:00Z'),
            ('v0.5.3-dev2', 'linux-amd64', '4' * 64, '2026-11-28T00:00:00Z'),
        ]
        probed_urls = []

        def fake_probe(url):
            probed_urls.append(url)
            if 'github.com' in url and '/v0.5.1/' in url:
                return True
            if 'cdn.20240303.xyz' in url and '/v0.5.1/' in url:
                return False
            if 'cdn.20240303.xyz' in url and '/v0.5.3-dev2/' in url:
                return True
            if 'cdn.20240303.xyz' in url and '/v0.5.3-dev1/' in url:
                return False
            return None  # simulate transient timeout on v0.5.2 github without receipt

        # 1. Pure live probe (workflow_dispatch): detects v0.5.1 missing on R2, dev1 pruned on R2.
        probed = mod['resolve_version_sources'](
            stable_rows,
            dev_rows,
            sources,
            prior_version_sources={'v0.5.2': ['github', 'r2'], 'v0.5.3-dev1': ['r2']},
            probe=True,
            probe_fn=fake_probe,
        )
        self.assertEqual(probed['v0.5.1'], ['github'])
        self.assertEqual(probed['v0.5.2'], ['github', 'r2'])  # preserved on transient None
        self.assertEqual(probed['v0.5.3-dev2'], ['r2'])
        self.assertEqual(probed['v0.5.3-dev1'], [])
        self.assertTrue(any('cdn.20240303.xyz/taosync-release/v0.5.1/' in u for u in probed_urls))

        # 2. Authoritative R2 receipt overrides stale CDN cache without probing R2 URLs.
        probed_urls.clear()
        with_receipt = mod['resolve_version_sources'](
            stable_rows,
            dev_rows,
            sources,
            prior_version_sources={'v0.5.1': ['github', 'r2'], 'v0.5.3-dev1': ['r2']},
            receipts=[
                {'source': 'github', 'version': 'v0.5.2'},
                {'source': 'r2', 'version': 'v0.5.2', 'presentVersions': ['v0.5.2', 'v0.5.3-dev2']},
            ],
            probe=True,
            probe_fn=fake_probe,
        )
        self.assertEqual(with_receipt['v0.5.2'], ['github', 'r2'])
        self.assertEqual(with_receipt['v0.5.1'], ['github'])
        self.assertEqual(with_receipt['v0.5.3-dev2'], ['r2'])
        self.assertEqual(with_receipt['v0.5.3-dev1'], [])
        self.assertFalse(any('cdn.20240303.xyz' in u for u in probed_urls))

        # 3. Authoritative CNB and ESA receipts cover both stable and dev without probing those origins.
        probed_urls.clear()
        with_mirror_receipts = mod['resolve_version_sources'](
            stable_rows,
            dev_rows,
            sources,
            receipts=[
                {'source': 'github', 'version': 'v0.5.2'},
                {'source': 'r2', 'version': 'v0.5.2', 'presentVersions': ['v0.5.2', 'v0.5.3-dev2']},
                {'source': 'cnb', 'version': 'v0.5.2', 'presentVersions': ['v0.5.2', 'v0.5.3-dev2']},
                {'source': 'esa', 'version': 'v0.5.2', 'presentVersions': ['v0.5.2', 'v0.5.3-dev2']},
            ],
            probe=True,
            probe_fn=fake_probe,
        )
        self.assertEqual(with_mirror_receipts['v0.5.2'], ['cnb', 'esa', 'github', 'r2'])
        self.assertEqual(with_mirror_receipts['v0.5.1'], ['github'])
        self.assertEqual(with_mirror_receipts['v0.5.3-dev2'], ['cnb', 'esa', 'r2'])
        self.assertEqual(with_mirror_receipts['v0.5.3-dev1'], [])
        self.assertFalse(any('cnb.cool' in u or 'tao-release.dr34m.cn' in u for u in probed_urls))


class PublishR2Test(unittest.TestCase):
    def setUp(self):
        self.mod = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/publish-r2.py'))

    def test_version_classification_and_target_prefixes(self):
        self.assertEqual(self.mod['target_prefix']('v0.5.2'), 'taosync-release/v0.5.2/')
        self.assertEqual(self.mod['target_prefix']('v0.5.2-dev-test-build4'), 'taosync-release/dev/v0.5.2-dev-test-build4/')
        self.assertEqual(self.mod['target_prefix']('v0.5.2-pre-build0'), 'taosync-release/dev/v0.5.2-pre-build0/')
        self.assertEqual(self.mod['target_prefix']('v0.5.2-beta.1'), 'taosync-release/dev/v0.5.2-beta.1/')
        for invalid in ('dev', 'DEV', '../bad', 'a/b'):
            with self.assertRaises(ValueError):
                self.mod['target_prefix'](invalid)

    def test_retention_keeps_latest_3_stable_and_2_dev_only(self):
        objects = [
            {'Key': 'taosync-release/v0.5.0/taoSync-v0.5.0-linux-amd64.tar.gz', 'LastModified': '2026-11-01T00:00:00Z'},
            {'Key': 'taosync-release/v0.5.1/taoSync-v0.5.1-linux-amd64.tar.gz', 'LastModified': '2026-11-02T00:00:00Z'},
            {'Key': 'taosync-release/v0.5.2/taoSync-v0.5.2-linux-amd64.tar.gz', 'LastModified': '2026-11-03T00:00:00Z'},
            {'Key': 'taosync-release/v0.5.3/taoSync-v0.5.3-linux-amd64.tar.gz', 'LastModified': '2026-11-04T00:00:00Z'},
            {'Key': 'taosync-release/dev/v0.5.4-dev-build1/taoSync.tar.gz', 'LastModified': '2026-11-05T00:00:00Z'},
            {'Key': 'taosync-release/dev/v0.5.4-beta.1/taoSync.tar.gz', 'LastModified': '2026-11-06T00:00:00Z'},
            {'Key': 'taosync-release/dev/v0.5.4-pre-build2/taoSync.tar.gz', 'LastModified': '2026-11-07T00:00:00Z'},
            {'Key': 'other-folder/keep.txt', 'LastModified': '2026-11-01T00:00:00Z'},
        ]
        pruned = self.mod['select_pruned_prefixes'](objects, current_version='v0.5.4-pre-build2')
        self.assertEqual(pruned, ['taosync-release/v0.5.0/', 'taosync-release/dev/v0.5.4-dev-build1/'])

    def test_publish_to_r2_syncs_and_prunes_via_aws_cli(self):
        calls = []

        def fake_run(cmd, env=None, check=True, text=True, capture_output=False):
            calls.append((cmd, env))
            if 'list-objects-v2' in cmd:
                body = json.dumps({
                    'IsTruncated': False,
                    'Contents': [
                        {'Key': 'taosync-release/dev/v0.5.2-dev1/a.tar.gz', 'LastModified': '2026-11-01T00:00:00Z'},
                        {'Key': 'taosync-release/dev/v0.5.2-dev2/a.tar.gz', 'LastModified': '2026-11-02T00:00:00Z'},
                        {'Key': 'taosync-release/dev/v0.5.2-dev3/a.tar.gz', 'LastModified': '2026-11-03T00:00:00Z'},
                    ],
                })
                return Mock(stdout=body)
            return Mock(stdout='')

        with tempfile.TemporaryDirectory() as tmp, patch('subprocess.run', side_effect=fake_run):
            dist = Path(tmp) / 'dist'
            dist.mkdir()
            (dist / 'taoSync-v0.5.2-dev3-linux-amd64.tar.gz').write_bytes(b'data')
            receipt = Path(tmp) / 'receipt-r2.json'
            esa_receipt = Path(tmp) / 'receipt-esa.json'
            prefix, pruned = self.mod['publish_to_r2'](
                dist, 'v0.5.2-dev3',
                endpoint='https://example.r2.cloudflarestorage.com',
                bucket='my-bucket',
                access_key_id='key',
                secret_access_key='secret',
                receipt_path=receipt,
                mirror_receipts={'esa': esa_receipt},
            )
            receipt_data = json.loads(receipt.read_text(encoding='utf-8'))
            esa_receipt_data = json.loads(esa_receipt.read_text(encoding='utf-8'))
        self.assertEqual(prefix, 'taosync-release/dev/v0.5.2-dev3/')
        self.assertEqual(pruned, ['taosync-release/dev/v0.5.2-dev1/'])
        self.assertEqual(receipt_data, {
            'source': 'r2',
            'version': 'v0.5.2-dev3',
            'presentVersions': ['v0.5.2-dev3', 'v0.5.2-dev2'],
        })
        self.assertEqual(esa_receipt_data, {
            'source': 'esa',
            'version': 'v0.5.2-dev3',
            'presentVersions': ['v0.5.2-dev3', 'v0.5.2-dev2'],
        })
        self.assertEqual(calls[0][0][:3], ['aws', 's3', 'sync'])
        self.assertEqual(calls[0][0][4], 's3://my-bucket/taosync-release/dev/v0.5.2-dev3/')
        self.assertEqual(calls[0][1]['AWS_REQUEST_CHECKSUM_CALCULATION'], 'when_required')
        self.assertEqual(calls[2][0][:4], ['aws', 's3', 'rm', 's3://my-bucket/taosync-release/dev/v0.5.2-dev1/'])

    def test_main_cli_parses_mirror_receipt_flag(self):
        captured = {}

        def fake_publish(dist_dir, version, **kwargs):
            captured['dist_dir'] = dist_dir
            captured['version'] = version
            captured['kwargs'] = kwargs

        with patch.dict(self.mod['main'].__globals__, {'publish_to_r2': fake_publish}), \
                patch.dict(os.environ, {'R2_ENDPOINT': 'https://r2.example', 'R2_BUCKET': 'b',
                                        'R2_ACCESS_KEY_ID': 'k', 'R2_SECRET_ACCESS_KEY': 's'}):
            self.mod['main']([
                'dist', 'v0.5.3',
                '--receipt', '/tmp/r2.json',
                '--mirror-receipt', 'esa=/tmp/esa.json',
            ])
        self.assertEqual(captured['dist_dir'], 'dist')
        self.assertEqual(captured['version'], 'v0.5.3')
        self.assertEqual(captured['kwargs']['receipt_path'], '/tmp/r2.json')
        self.assertEqual(captured['kwargs']['mirror_receipts'], [('esa', '/tmp/esa.json')])


class _FakeHttpResponse:
    def __init__(self, status=200, body=b''):
        self.status = status
        self._body = body

    def getcode(self):
        return self.status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class PublishCnbTest(unittest.TestCase):
    def setUp(self):
        self.mod = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/publish-cnb.py'))

    def test_repo_slug_and_version_validation(self):
        self.assertEqual(self.mod['normalize_repo_slug']('dr34m/taosync'), 'dr34m/taosync')
        self.assertEqual(self.mod['normalize_repo_slug']('https://cnb.cool/dr34m/taosync.git'), 'dr34m/taosync')
        self.assertEqual(self.mod['normalize_repo_slug']('/dr34m/sub/taosync/'), 'dr34m/sub/taosync')
        for bad_repo in ('', 'single', 'dr34m/../evil', 'dr34m/bad repo'):
            with self.assertRaises(ValueError):
                self.mod['normalize_repo_slug'](bad_repo)

        self.assertEqual(self.mod['classify_version']('v0.5.2'), 'stable')
        self.assertEqual(self.mod['classify_version']('v0.5.3-dev-test-build6'), 'dev')
        self.assertEqual(self.mod['classify_version']('v0.5.3-pre-build0'), 'dev')
        for bad_ver in ('dev', 'DEV', '../bad', 'not-a-version'):
            with self.assertRaises(ValueError):
                self.mod['classify_version'](bad_ver)

    def test_verify_url_validation(self):
        build_verify = self.mod['_build_verify_url']
        self.assertEqual(
            build_verify('https://api.cnb.cool', '/dr34m/taosync/-/releases/1/asset-upload-confirmation/tok/a.zip'),
            'https://api.cnb.cool/dr34m/taosync/-/releases/1/asset-upload-confirmation/tok/a.zip?ttl=0',
        )
        self.assertEqual(
            build_verify('https://api.cnb.cool', 'https://cnb.cool/verify/tok?foo=1'),
            'https://cnb.cool/verify/tok?foo=1&ttl=0',
        )
        self.assertEqual(
            build_verify('https://api.cnb.cool', 'https://api.cnb.cool/verify/tok?ttl=0'),
            'https://api.cnb.cool/verify/tok?ttl=0',
        )
        for bad_url in ('http://api.cnb.cool/verify', 'https://evil.example/verify', ''):
            with self.assertRaises(ValueError):
                build_verify('https://api.cnb.cool', bad_url)

    def test_retention_keeps_latest_3_stable_and_2_dev_only(self):
        releases = [
            {'id': 's0', 'tag_name': 'v0.5.0', 'published_at': '2026-11-01T00:00:00Z', 'draft': False},
            {'id': 's1', 'tag_name': 'v0.5.1', 'published_at': '2026-11-02T00:00:00Z', 'draft': False},
            {'id': 's2', 'tag_name': 'v0.5.2', 'published_at': '2026-11-03T00:00:00Z', 'draft': False},
            {'id': 's3', 'tag_name': 'v0.5.3', 'published_at': '2026-11-04T00:00:00Z', 'draft': False},
            {'id': 'd1', 'tag_name': 'v0.5.4-dev-build1', 'published_at': '2026-11-05T00:00:00Z', 'draft': False},
            {'id': 'd2', 'tag_name': 'v0.5.4-beta.1', 'published_at': '2026-11-06T00:00:00Z', 'draft': False},
            {'id': 'd3', 'tag_name': 'v0.5.4-pre-build2', 'published_at': '2026-11-07T00:00:00Z', 'draft': False},
            {'id': 'dr', 'tag_name': 'v0.5.5', 'published_at': '2026-11-08T00:00:00Z', 'draft': True},
            {'id': 'nv', 'tag_name': 'manual-notes', 'published_at': '2026-11-01T00:00:00Z', 'draft': False},
        ]
        pruned, present = self.mod['select_retention_state'](releases, current_version='v0.5.4-pre-build2')
        self.assertEqual(
            pruned,
            [
                {'id': 's0', 'tag_name': 'v0.5.0', 'channel': 'stable'},
                {'id': 'd1', 'tag_name': 'v0.5.4-dev-build1', 'channel': 'dev'},
            ],
        )
        self.assertEqual(present, ['v0.5.3', 'v0.5.2', 'v0.5.1', 'v0.5.4-pre-build2', 'v0.5.4-beta.1'])

    def test_publish_to_cnb_creates_uploads_prunes_and_writes_receipt(self):
        import urllib.error

        recorded = []
        uploaded_bytes = {}
        transient_fired = {'upload_url': False}

        def fake_urlopen(req, timeout=None):
            method = req.get_method()
            url = req.full_url
            headers = {k.lower(): v for k, v in req.header_items()}
            raw_data = req.data
            if hasattr(raw_data, 'read'):
                body = raw_data.read()
            elif isinstance(raw_data, bytes):
                body = raw_data
            else:
                body = b''
            recorded.append((method, url, headers, body))

            if method == 'GET' and url.endswith('/-/releases/tags/v0.5.3-dev3'):
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO(b'not found'))
            if method == 'POST' and url.endswith('/-/releases'):
                return _FakeHttpResponse(201, json.dumps({'id': 'rel-dev3', 'tag_name': 'v0.5.3-dev3'}).encode('utf-8'))
            if method == 'POST' and url.endswith('/-/releases/rel-dev3/asset-upload-url'):
                if not transient_fired['upload_url']:
                    transient_fired['upload_url'] = True
                    raise urllib.error.HTTPError(url, 503, 'Busy', {}, io.BytesIO(b'retry'))
                payload = json.loads(body.decode('utf-8'))
                name = payload['asset_name']
                return _FakeHttpResponse(
                    201,
                    json.dumps({
                        'upload_url': f'https://cos.example.com/upload/{name}',
                        'verify_url': f'/dr34m/taosync/-/releases/rel-dev3/asset-upload-confirmation/tok/{name}',
                    }).encode('utf-8'),
                )
            if method == 'PUT' and url.startswith('https://cos.example.com/upload/'):
                self.assertNotIn('authorization', headers)
                uploaded_bytes[url.rsplit('/', 1)[-1]] = body
                return _FakeHttpResponse(200, b'')
            if method == 'POST' and '/asset-upload-confirmation/' in url:
                self.assertEqual(headers.get('authorization'), 'Bearer cnb-secret')
                self.assertIn('ttl=0', url)
                self.assertEqual(headers.get('content-length'), '0')
                return _FakeHttpResponse(200, b'')
            if method == 'GET' and '/-/releases?' in url:
                items = [
                    {'id': 's0', 'tag_name': 'v0.5.0', 'published_at': '2026-11-01T00:00:00Z'},
                    {'id': 's1', 'tag_name': 'v0.5.1', 'published_at': '2026-11-02T00:00:00Z'},
                    {'id': 's2', 'tag_name': 'v0.5.2', 'published_at': '2026-11-03T00:00:00Z'},
                    {'id': 's3', 'tag_name': 'v0.5.3', 'published_at': '2026-11-04T00:00:00Z'},
                    {'id': 'd1', 'tag_name': 'v0.5.3-dev1', 'published_at': '2026-11-05T00:00:00Z'},
                    {'id': 'd2', 'tag_name': 'v0.5.3-dev2', 'published_at': '2026-11-06T00:00:00Z'},
                    {'id': 'rel-dev3', 'tag_name': 'v0.5.3-dev3', 'published_at': '2026-11-07T00:00:00Z'},
                ]
                return _FakeHttpResponse(200, json.dumps(items).encode('utf-8'))
            if method == 'DELETE':
                return _FakeHttpResponse(204, b'')
            raise AssertionError(f'Unexpected CNB request: {method} {url}')

        client = self.mod['CnbClient']('dr34m/taosync', 'cnb-secret', urlopen=fake_urlopen, sleep_fn=lambda _s: None)
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / 'dist'
            dist.mkdir()
            (dist / 'taoSync-v0.5.3-dev3-linux-amd64.tar.gz').write_bytes(b'archive-payload')
            receipt = Path(tmp) / 'receipt-cnb.json'
            release_id, pruned = self.mod['publish_to_cnb'](
                dist,
                'v0.5.3-dev3',
                repo='dr34m/taosync',
                token='cnb-secret',
                target_commitish='abc1234',
                receipt_path=receipt,
                client=client,
            )
            receipt_data = json.loads(receipt.read_text(encoding='utf-8'))

        self.assertEqual(release_id, 'rel-dev3')
        self.assertEqual(pruned, ['v0.5.0', 'v0.5.3-dev1'])
        self.assertEqual(uploaded_bytes, {'taoSync-v0.5.3-dev3-linux-amd64.tar.gz': b'archive-payload'})
        self.assertEqual(receipt_data, {
            'source': 'cnb',
            'version': 'v0.5.3-dev3',
            'presentVersions': ['v0.5.3', 'v0.5.2', 'v0.5.1', 'v0.5.3-dev3', 'v0.5.3-dev2'],
        })
        create_call = next(item for item in recorded if item[0] == 'POST' and item[1].endswith('/-/releases'))
        create_body = json.loads(create_call[3].decode('utf-8'))
        self.assertTrue(create_body['prerelease'])
        self.assertEqual(create_body['make_latest'], 'false')
        self.assertEqual(create_body['target_commitish'], 'abc1234')
        self.assertEqual(create_call[2].get('accept'), 'application/vnd.cnb.api+json')

        delete_urls = [url for method, url, _h, _b in recorded if method == 'DELETE']
        self.assertIn('https://api.cnb.cool/dr34m/taosync/-/releases/s0', delete_urls)
        self.assertIn('https://api.cnb.cool/dr34m/taosync/-/releases/d1', delete_urls)
        self.assertIn('https://api.cnb.cool/dr34m/taosync/-/git/tags/v0.5.3-dev1', delete_urls)
        # Pruned stable release keeps its git tag in history.
        self.assertNotIn('https://api.cnb.cool/dr34m/taosync/-/git/tags/v0.5.0', delete_urls)

    def test_publish_to_cnb_updates_existing_release_and_removes_stale_assets(self):
        recorded = []

        def fake_urlopen(req, timeout=None):
            method = req.get_method()
            url = req.full_url
            raw_data = req.data
            body = raw_data.read() if hasattr(raw_data, 'read') else (raw_data or b'')
            recorded.append((method, url, body))

            if method == 'GET' and url.endswith('/-/releases/tags/v0.5.2'):
                return _FakeHttpResponse(200, json.dumps({
                    'id': 'rel-52',
                    'tag_name': 'v0.5.2',
                    'assets': [
                        {'id': 'asset-keep', 'name': 'taoSync-v0.5.2-linux-amd64.tar.gz'},
                        {'id': 'asset-stale', 'name': 'taoSync-v0.5.2-old.zip'},
                    ],
                }).encode('utf-8'))
            if method == 'PATCH' and url.endswith('/-/releases/rel-52'):
                return _FakeHttpResponse(200, b'')
            if method == 'POST' and url.endswith('/-/releases/rel-52/asset-upload-url'):
                return _FakeHttpResponse(201, json.dumps({
                    'upload_url': 'https://cos.example.com/upload/new',
                    'verify_url': 'https://api.cnb.cool/dr34m/taosync/-/releases/rel-52/asset-upload-confirmation/tok/new',
                }).encode('utf-8'))
            if method == 'PUT':
                return _FakeHttpResponse(200, b'')
            if method == 'POST' and '/asset-upload-confirmation/' in url:
                return _FakeHttpResponse(200, b'')
            if method == 'DELETE' and url.endswith('/-/releases/rel-52/assets/asset-stale'):
                return _FakeHttpResponse(200, b'')
            if method == 'GET' and '/-/releases?' in url:
                return _FakeHttpResponse(200, json.dumps([
                    {'id': 'rel-52', 'tag_name': 'v0.5.2', 'published_at': '2026-11-10T00:00:00Z'},
                ]).encode('utf-8'))
            raise AssertionError(f'Unexpected CNB request: {method} {url}')

        client = self.mod['CnbClient']('dr34m/taosync', 'cnb-secret', urlopen=fake_urlopen, sleep_fn=lambda _s: None)
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / 'dist'
            dist.mkdir()
            (dist / 'taoSync-v0.5.2-linux-amd64.tar.gz').write_bytes(b'fresh')
            release_id, pruned = self.mod['publish_to_cnb'](
                dist,
                'v0.5.2',
                repo='dr34m/taosync',
                token='cnb-secret',
                body='changelog text',
                client=client,
            )

        self.assertEqual(release_id, 'rel-52')
        self.assertEqual(pruned, [])
        patch_call = next(item for item in recorded if item[0] == 'PATCH')
        patch_body = json.loads(patch_call[2].decode('utf-8'))
        self.assertFalse(patch_body['prerelease'])
        self.assertEqual(patch_body['make_latest'], 'true')
        self.assertEqual(patch_body['body'], 'changelog text')
        self.assertTrue(any(m == 'DELETE' and u.endswith('/assets/asset-stale') for m, u, _ in recorded))

    def test_publish_client_retries_http_499(self):
        import urllib.error

        attempts = {'delete': 0}
        sleeps = []

        def fake_urlopen(req, timeout=None):
            attempts['delete'] += 1
            if attempts['delete'] == 1:
                raise urllib.error.HTTPError(
                    req.full_url,
                    499,
                    'status code 499',
                    {},
                    io.BytesIO(b'{"errcode":1,"errmsg":"The operation was canceled."}'),
                )
            return _FakeHttpResponse(204, b'')

        client = self.mod['CnbClient']('dr34m/taosync', 'cnb-secret', urlopen=fake_urlopen, sleep_fn=sleeps.append)
        client.delete_release('rel-old')
        self.assertEqual(attempts['delete'], 2)
        self.assertEqual(sleeps, [2])


class PruneCnbDockerTest(unittest.TestCase):
    def setUp(self):
        self.mod = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/prune-cnb-docker.py'))

    def test_tag_classification_keeps_stable_latest_and_non_version_tags(self):
        is_dev = self.mod['is_dev_docker_tag']
        for permanent in ('v0.5.0', 'v0.5.3', '1.2.3', 'latest', 'api-server', ''):
            self.assertFalse(is_dev(permanent), f'{permanent} must be kept permanently')
        for dev_tag in ('v0.5.3-dev-test-build7', 'v0.5.3-dev-build1', 'v0.5.3-pre-build0', 'v0.5.3-beta.1'):
            self.assertTrue(is_dev(dev_tag), f'{dev_tag} must be classified as DEV')

    def test_retention_keeps_all_stable_and_latest_3_dev_only(self):
        tags = [
            {'name': 'latest', 'last_pusher': {'push_at': '2026-11-01T00:00:00Z'}},
            {'name': 'api-server', 'last_pusher': {'push_at': '2026-11-01T00:00:00Z'}},
            {'name': 'v0.5.0', 'last_pusher': {'push_at': '2026-10-01T00:00:00Z'}},
            {'name': 'v0.5.1', 'last_pusher': {'push_at': '2026-10-10T00:00:00Z'}},
            {'name': 'v0.5.2', 'last_pusher': {'push_at': '2026-10-20T00:00:00Z'}},
            {'name': 'v0.5.3', 'last_pusher': {'push_at': '2026-10-30T00:00:00Z'}},
            {'name': 'v0.5.4-dev-build1', 'last_pusher': {'push_at': '2026-11-01T08:00:00+08:00'}},
            {'name': 'v0.5.4-dev-build2', 'last_pusher': {'push_at': '2026-11-02T00:00:00Z'}},
            {'name': 'v0.5.4-beta.1', 'last_pusher': {'push_at': '2026-11-03T00:00:00Z'}},
            {'name': 'v0.5.4-pre-build3', 'last_pusher': {'push_at': '2026-11-04T00:00:00Z'}},
            {'name': 'v0.5.4-dev-test-build4', 'last_pusher': {'push_at': '2026-11-05T08:00:00+08:00'}},
            {'name': 'v0.5.4-dev-guarded', 'guarded': True, 'last_pusher': {'push_at': '2026-10-01T00:00:00Z'}},
        ]
        pruned, kept_dev = self.mod['select_pruned_dev_tags'](
            tags,
            keep_dev=3,
            current_tags=['v0.5.4-dev-test-build4'],
        )
        self.assertEqual(kept_dev, ['v0.5.4-dev-test-build4', 'v0.5.4-pre-build3', 'v0.5.4-beta.1'])
        self.assertEqual(pruned, ['v0.5.4-dev-build2', 'v0.5.4-dev-build1'])

    def test_prune_cnb_docker_resolves_package_lists_tags_and_deletes_old_dev_only(self):
        import urllib.error

        recorded = []
        retried = {'tags': False}

        def fake_urlopen(req, timeout=None):
            method = req.get_method()
            url = req.full_url
            headers = {k.lower(): v for k, v in req.header_items()}
            recorded.append((method, url, headers))

            if method == 'GET' and '/-/packages?' in url:
                return _FakeHttpResponse(200, json.dumps([
                    {'name': 'taosync', 'package': 'taosync', 'package_type': 'docker', 'count': 6},
                ]).encode('utf-8'))
            if method == 'GET' and '/-/packages/docker/taosync/-/tags?' in url:
                if not retried['tags']:
                    retried['tags'] = True
                    raise urllib.error.HTTPError(url, 503, 'Busy', {}, io.BytesIO(b'retry'))
                return _FakeHttpResponse(200, json.dumps({
                    'package': 'taosync',
                    'docker': [
                        {'name': 'latest', 'last_pusher': {'push_at': '2026-11-01T00:00:00Z'}},
                        {'name': 'v0.5.1', 'last_pusher': {'push_at': '2026-11-01T00:00:00Z'}},
                        {'name': 'v0.5.2', 'last_pusher': {'push_at': '2026-11-02T00:00:00Z'}},
                        {'name': 'v0.5.3-dev-test-build4', 'last_pusher': {'push_at': '2026-11-03T00:00:00Z'}},
                        {'name': 'v0.5.3-dev-test-build5', 'last_pusher': {'push_at': '2026-11-04T00:00:00Z'}},
                        {'name': 'v0.5.3-dev-test-build6', 'last_pusher': {'push_at': '2026-11-05T00:00:00Z'}},
                        {'name': 'v0.5.3-dev-test-build7', 'last_pusher': {'push_at': '2026-11-06T00:00:00Z'}},
                    ],
                }).encode('utf-8'))
            if method == 'DELETE' and '/-/packages/docker/taosync/-/tag/' in url:
                return _FakeHttpResponse(200, b'')
            raise AssertionError(f'Unexpected CNB Docker request: {method} {url}')

        client = self.mod['CnbDockerClient']('dr34m/taosync', 'cnb-secret', urlopen=fake_urlopen, sleep_fn=lambda _s: None)
        pkg, pruned, kept = self.mod['prune_cnb_docker_dev_tags'](
            repo='dr34m/taosync',
            token='cnb-secret',
            keep_dev=3,
            current_tags=['v0.5.3-dev-test-build7'],
            client=client,
        )
        self.assertEqual(pkg, 'taosync')
        self.assertEqual(kept, ['v0.5.3-dev-test-build7', 'v0.5.3-dev-test-build6', 'v0.5.3-dev-test-build5'])
        self.assertEqual(pruned, ['v0.5.3-dev-test-build4'])
        delete_urls = [url for method, url, _h in recorded if method == 'DELETE']
        self.assertEqual(
            delete_urls,
            ['https://api.cnb.cool/dr34m/taosync/-/packages/docker/taosync/-/tag/v0.5.3-dev-test-build4'],
        )
        for _method, _url, headers in recorded:
            self.assertEqual(headers.get('authorization'), 'Bearer cnb-secret')
            self.assertEqual(headers.get('accept'), 'application/vnd.cnb.api+json')

    def test_delete_403_includes_permission_hint(self):
        import urllib.error

        def fake_urlopen(req, timeout=None):
            method = req.get_method()
            url = req.full_url
            if method == 'GET' and '/-/packages?' in url:
                return _FakeHttpResponse(200, json.dumps([{'name': 'taosync', 'package_type': 'docker'}]).encode('utf-8'))
            if method == 'GET' and '/-/tags?' in url:
                return _FakeHttpResponse(200, json.dumps({
                    'docker': [
                        {'name': 'v0.5.3-dev1', 'last_pusher': {'push_at': '2026-11-01T00:00:00Z'}},
                        {'name': 'v0.5.3-dev2', 'last_pusher': {'push_at': '2026-11-02T00:00:00Z'}},
                        {'name': 'v0.5.3-dev3', 'last_pusher': {'push_at': '2026-11-03T00:00:00Z'}},
                        {'name': 'v0.5.3-dev4', 'last_pusher': {'push_at': '2026-11-04T00:00:00Z'}},
                    ],
                }).encode('utf-8'))
            if method == 'DELETE':
                raise urllib.error.HTTPError(url, 403, 'Forbidden', {}, io.BytesIO(b'denied'))
            raise AssertionError(f'Unexpected request: {method} {url}')

        client = self.mod['CnbDockerClient']('dr34m/taosync', 'cnb-secret', urlopen=fake_urlopen, sleep_fn=lambda _s: None)
        with self.assertRaises(RuntimeError) as ctx:
            self.mod['prune_cnb_docker_dev_tags'](repo='dr34m/taosync', token='cnb-secret', keep_dev=3, client=client)
        self.assertIn('registry-package-delete:rw', str(ctx.exception))

    def test_delete_retries_http_499_and_handles_idempotent_404(self):
        import urllib.error

        attempts = {}
        sleeps = []

        def fake_urlopen(req, timeout=None):
            method = req.get_method()
            url = req.full_url
            if method == 'GET' and '/-/packages?' in url:
                return _FakeHttpResponse(200, json.dumps([{'name': 'taosync', 'package_type': 'docker'}]).encode('utf-8'))
            if method == 'GET' and '/-/tags?' in url:
                return _FakeHttpResponse(200, json.dumps({
                    'docker': [
                        {'name': 'v0.5.4-dev-build1', 'last_pusher': {'push_at': '2026-11-01T00:00:00Z'}},
                        {'name': 'v0.5.4-dev-build2', 'last_pusher': {'push_at': '2026-11-02T00:00:00Z'}},
                        {'name': 'v0.5.4-dev-build3', 'last_pusher': {'push_at': '2026-11-03T00:00:00Z'}},
                        {'name': 'v0.5.4-dev-build4', 'last_pusher': {'push_at': '2026-11-04T00:00:00Z'}},
                        {'name': 'v0.5.4-dev-build5', 'last_pusher': {'push_at': '2026-11-05T00:00:00Z'}},
                    ],
                }).encode('utf-8'))
            if method == 'DELETE':
                tag = url.rsplit('/', 1)[-1]
                attempts[tag] = attempts.get(tag, 0) + 1
                if attempts[tag] == 1:
                    raise urllib.error.HTTPError(
                        url,
                        499,
                        'status code 499',
                        {},
                        io.BytesIO(b'{"errcode":1,"errmsg":"The operation was canceled."}'),
                    )
                if tag == 'v0.5.4-dev-build2':
                    return _FakeHttpResponse(200, b'')
                # Simulate backend having completed deletion before returning 499 on attempt 1.
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO(b'not found'))
            raise AssertionError(f'Unexpected request: {method} {url}')

        client = self.mod['CnbDockerClient']('dr34m/taosync', 'cnb-secret', urlopen=fake_urlopen, sleep_fn=sleeps.append)
        pkg, pruned, kept = self.mod['prune_cnb_docker_dev_tags'](
            repo='dr34m/taosync',
            token='cnb-secret',
            keep_dev=3,
            client=client,
        )
        self.assertEqual(pkg, 'taosync')
        self.assertEqual(pruned, ['v0.5.4-dev-build2', 'v0.5.4-dev-build1'])
        self.assertEqual(kept, ['v0.5.4-dev-build5', 'v0.5.4-dev-build4', 'v0.5.4-dev-build3'])
        self.assertEqual(attempts, {'v0.5.4-dev-build2': 2, 'v0.5.4-dev-build1': 2})
        self.assertEqual(sleeps, [2, 2])

    def test_delete_raises_after_exhausting_http_499_retries(self):
        import urllib.error

        attempts = {'delete': 0}
        sleeps = []

        def fake_urlopen(req, timeout=None):
            attempts['delete'] += 1
            raise urllib.error.HTTPError(
                req.full_url,
                499,
                'status code 499',
                {},
                io.BytesIO(b'{"errcode":1,"errmsg":"The operation was canceled."}'),
            )

        client = self.mod['CnbDockerClient']('dr34m/taosync', 'cnb-secret', urlopen=fake_urlopen, sleep_fn=sleeps.append)
        with self.assertRaises(RuntimeError) as ctx:
            client.delete_docker_tag('taosync', 'v0.5.4-dev-build8')
        self.assertEqual(attempts['delete'], self.mod['MAX_RETRIES'])
        self.assertEqual(sleeps, [2, 4, 8])
        self.assertIn('(499)', str(ctx.exception))

    def test_cli_parses_keep_dev_and_current_tags(self):
        captured = {}

        def fake_prune(**kwargs):
            captured.update(kwargs)

        with patch.dict(self.mod['main'].__globals__, {'prune_cnb_docker_dev_tags': fake_prune}), \
                patch.dict(os.environ, {'CNB_REPO': 'dr34m/taosync', 'CNB_TOKEN': 'tok'}):
            self.mod['main'](['--keep-dev', '3', '--current-tags', 'v0.5.3,latest'])
        self.assertEqual(captured['repo'], 'dr34m/taosync')
        self.assertEqual(captured['token'], 'tok')
        self.assertEqual(captured['keep_dev'], 3)
        self.assertEqual(captured['current_tags'], ['v0.5.3', 'latest'])


class OnlineUpdateTest(AsyncHTTPTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = root / 'slots'
        self.channel = root
        self.target = 'linux-amd64'
        self.stable_payload = b'stable-binary-v0.5.2'
        self.stable_digest = hashlib.sha256(self.stable_payload).hexdigest()
        self.dev_payload = b'dev-binary-v0.5.3-dev1'
        self.dev_digest = hashlib.sha256(self.dev_payload).hexdigest()
        self.old_payload = b'old-binary-v0.5.1'
        self.old_digest = hashlib.sha256(self.old_payload).hexdigest()
        self.enterContext(patch.dict(os.environ, TAO_UPDATE_CHANNEL=str(root), TAO_UPDATE_DIR=str(self.directory)))
        self.enterContext(patch.object(update.sys, 'frozen', True, create=True))
        self.enterContext(patch.object(update, 'platform_target', return_value=self.target))
        self.enterContext(patch.object(update, 'current_version', return_value='v0.5.1'))
        self.enterContext(patch.object(OnlineUpdate, 'restart_delay', 0))
        self.enterContext(patch.object(UpdateReleases, 'authenticated_user', return_value={'id': 1, 'userName': 'admin'}))
        self.enterContext(patch.object(OnlineUpdate, 'authenticated', return_value=True))
        self.restart = Mock()
        OnlineUpdate.reset()
        self.addCleanup(OnlineUpdate.reset)
        self.addCleanup(jobClient.cancelProgramUpdate)
        super().setUp()

    def get_app(self):
        return Application(
            [('/releases', UpdateReleases), ('/online', OnlineUpdate), ('/upload', ProgramUpload)],
            restart_for_update=self.restart,
        )

    def _manifest_fetcher(self, download_sources=None, version_sources=None):
        sources = download_sources or load_download_sources()
        stable_rows = [
            ('v0.5.1', self.target, self.old_digest, '2026-11-20T00:00:00Z'),
            ('v0.5.2', self.target, self.stable_digest, '2026-11-25T00:00:00Z'),
            ('v0.5.2', 'windows-amd64', 'f' * 64, '2026-11-25T00:00:00Z'),
        ]
        dev_rows = [
            ('v0.5.3-dev1', self.target, self.dev_digest, '2026-11-27T00:00:00Z'),
            ('v0.5.3-dev2', 'windows-amd64', 'e' * 64, '2026-11-28T00:00:00Z'),
        ]
        v_sources = {
            'v0.5.2': ['github', 'r2'],
            'v0.5.1': ['github'],
            'v0.5.3-dev1': ['r2'],
            'v0.5.3-dev2': ['r2'],
        } if version_sources is None else version_sources
        latest_rows = [row for row in stable_rows if row[0] == 'v0.5.2']
        downloads = build_downloads_catalog(stable_rows, dev_rows, sources, version_sources=v_sources)
        docs = {
            'latest.json': encode_manifest(latest_rows, version='v0.5.2', downloads=downloads),
            'auth.json': encode_manifest(stable_rows, download_sources=sources, version_sources=v_sources),
            'auth-dev.json': encode_manifest(dev_rows, download_sources=sources, version_sources=v_sources),
        }

        async def fetch(url):
            name = url.rsplit('/', 1)[-1]
            return docs[name]

        return fetch

    def _wait_online_done(self):
        async def wait_task():
            if OnlineUpdate.active_task is not None:
                await OnlineUpdate.active_task
        self.io_loop.run_sync(wait_task)

    def test_releases_endpoint_filters_by_platform_and_returns_channel_sources(self):
        with patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher()):
            res = self.fetch('/releases')
        self.assertEqual(res.code, 200, res.body)
        data = json.loads(res.body)['data']
        self.assertEqual(data['latestVersion'], 'v0.5.2')
        self.assertTrue(data['hasUpdate'])
        self.assertTrue(data['latestAvailable'])
        # v0.5.1 equals current_version and must be excluded from online releases.
        self.assertEqual([v['version'] for v in data['versions']], ['v0.5.2', 'v0.5.3-dev1'])
        self.assertEqual([s['id'] for s in data['versions'][0]['sources']], ['github', 'r2'])
        self.assertEqual(
            data['versions'][0]['sources'][1]['url'],
            'https://cdn.20240303.xyz/taosync-release/v0.5.2/taoSync-v0.5.2-linux-amd64.tar.gz',
        )
        self.assertEqual([s['id'] for s in data['versions'][1]['sources']], ['r2'])
        self.assertEqual(
            data['versions'][1]['sources'][0]['url'],
            'https://cdn.20240303.xyz/taosync-release/dev/v0.5.3-dev1/taoSync-v0.5.3-dev1-linux-amd64.tar.gz',
        )

        # When CNB and ESA are also recorded for stable and dev versions, their URLs resolve for both channels.
        with_mirrors = {
            'v0.5.2': ['github', 'r2', 'cnb', 'esa'],
            'v0.5.1': ['github'],
            'v0.5.3-dev1': ['r2', 'cnb', 'esa'],
            'v0.5.3-dev2': ['r2', 'cnb', 'esa'],
        }
        with patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher(version_sources=with_mirrors)):
            mirror_res = self.fetch('/releases')
        self.assertEqual(mirror_res.code, 200, mirror_res.body)
        mirror_data = json.loads(mirror_res.body)['data']
        self.assertEqual([s['id'] for s in mirror_data['versions'][0]['sources']], ['github', 'r2', 'cnb', 'esa'])
        self.assertEqual(
            mirror_data['versions'][0]['sources'][2]['url'],
            'https://cnb.cool/dr34m/taosync/-/releases/download/v0.5.2/taoSync-v0.5.2-linux-amd64.tar.gz',
        )
        self.assertEqual(
            mirror_data['versions'][0]['sources'][3]['url'],
            'https://tao-release.dr34m.cn/taosync-release/v0.5.2/taoSync-v0.5.2-linux-amd64.tar.gz',
        )
        self.assertEqual([s['id'] for s in mirror_data['versions'][1]['sources']], ['r2', 'cnb', 'esa'])
        self.assertEqual(
            mirror_data['versions'][1]['sources'][1]['url'],
            'https://cnb.cool/dr34m/taosync/-/releases/download/v0.5.3-dev1/taoSync-v0.5.3-dev1-linux-amd64.tar.gz',
        )
        self.assertEqual(
            mirror_data['versions'][1]['sources'][2]['url'],
            'https://tao-release.dr34m.cn/taosync-release/dev/v0.5.3-dev1/taoSync-v0.5.3-dev1-linux-amd64.tar.gz',
        )

    def test_releases_legacy_manifest_without_downloads_falls_back_to_github_only(self):
        legacy_latest = encode_manifest([('v0.5.2', self.target, self.stable_digest)], version='v0.5.2')

        async def fetch_legacy(_url):
            return legacy_latest

        with patch.object(update, 'fetch_manifest_bytes', fetch_legacy):
            res = self.fetch('/releases')
        self.assertEqual(res.code, 200, res.body)
        data = json.loads(res.body)['data']
        self.assertEqual(len(data['versions']), 1)
        self.assertEqual(data['versions'][0]['version'], 'v0.5.2')
        self.assertTrue(data['hasUpdate'])
        self.assertEqual([s['id'] for s in data['versions'][0]['sources']], ['github'])

        with patch.object(update, 'current_version', return_value='v0.5.2'), \
                patch.object(update, 'fetch_manifest_bytes', fetch_legacy):
            same = json.loads(self.fetch('/releases').body)['data']
        self.assertEqual(same['versions'], [])
        self.assertFalse(same['hasUpdate'])
        self.assertFalse(same['latestAvailable'])

    def test_online_releases_and_selection_enforce_strict_version_ordering(self):
        sources = load_download_sources()
        stable_rows = [
            ('v0.5.2', self.target, self.stable_digest, '2026-11-25T00:00:00Z'),
            ('v0.5.3', self.target, self.old_digest, '2026-11-28T00:00:00Z'),
        ]
        dev_rows = [
            ('v0.5.3-dev-build1', self.target, '1' * 64, '2026-11-26T00:00:00Z'),
            ('v0.5.3-dev-test-build2', self.target, '2' * 64, '2026-11-27T00:00:00Z'),
            ('v0.5.3-pre-build10', self.target, self.dev_digest, '2026-11-27T12:00:00Z'),
        ]
        v_sources = {
            'v0.5.2': ['github', 'r2'],
            'v0.5.3': ['github', 'r2'],
            'v0.5.3-dev-build1': ['r2'],
            'v0.5.3-dev-test-build2': ['r2'],
            'v0.5.3-pre-build10': ['r2'],
        }
        latest_rows = [row for row in stable_rows if row[0] == 'v0.5.3']
        downloads = build_downloads_catalog(stable_rows, dev_rows, sources, version_sources=v_sources)
        docs = {
            'latest.json': encode_manifest(latest_rows, version='v0.5.3', downloads=downloads),
            'auth.json': encode_manifest(stable_rows, download_sources=sources, version_sources=v_sources),
            'auth-dev.json': encode_manifest(dev_rows, download_sources=sources, version_sources=v_sources),
        }

        async def fetch(url):
            return docs[url.rsplit('/', 1)[-1]]

        # Running v0.5.3-dev-test-build2 sees v0.5.3 (stable > dev) and v0.5.3-pre-build10 (n=10 > 2),
        # but NOT v0.5.2 (older), v0.5.3-dev-build1 (n=1 < 2), or v0.5.3-dev-test-build2 (equal).
        with patch.object(update, 'current_version', return_value='v0.5.3-dev-test-build2'), \
                patch.object(update, 'fetch_manifest_bytes', fetch):
            res = self.fetch('/releases')
            self.assertEqual(res.code, 200, res.body)
            data = json.loads(res.body)['data']
            self.assertEqual([v['version'] for v in data['versions']], ['v0.5.3', 'v0.5.3-pre-build10'])
            self.assertTrue(data['latestAvailable'])

            # Direct POST requesting downgrade is rejected cleanly.
            downgrade = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json', 'Accept-Language': 'en'},
                body=json.dumps({'version': 'v0.5.2', 'source': 'r2'}),
            )
            self.assertEqual(downgrade.code, 400, downgrade.body)
            self.assertIn('newer than the current version', json.loads(downgrade.body)['msg'])

            downgrade_dev = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json', 'Accept-Language': 'en'},
                body=json.dumps({'version': 'v0.5.3-dev-build1', 'source': 'r2'}),
            )
            self.assertEqual(downgrade_dev.code, 400, downgrade_dev.body)
            self.assertIn('newer than the current version', json.loads(downgrade_dev.body)['msg'])

        # Running v0.5.3 (stable) excludes all v0.5.3-*-buildN dev builds and v0.5.2.
        with patch.object(update, 'current_version', return_value='v0.5.3'), \
                patch.object(update, 'fetch_manifest_bytes', fetch):
            data = json.loads(self.fetch('/releases').body)['data']
            self.assertEqual(data['versions'], [])
            self.assertFalse(data['latestAvailable'])

    def test_online_update_auto_source_races_cancels_slower_and_installs_latest(self):
        slow_started = asyncio.Event()
        slow_cancelled = asyncio.Event()
        downloaded_urls = []
        archive = release_archive('tar.gz', ('taoSync', self.stable_payload))

        async def fake_probe(source, **_kwargs):
            if source['id'] == 'github':
                slow_started.set()
                try:
                    await asyncio.Future()
                finally:
                    slow_cancelled.set()
            await slow_started.wait()
            return source, 42

        async def fake_download(url, destination, *, limit=update.MAX_BYTES, on_progress=None):
            downloaded_urls.append(url)
            Path(destination).write_bytes(archive)
            if on_progress:
                on_progress(len(archive), len(archive))
            return hashlib.sha256(archive).hexdigest()

        with patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher()), \
                patch.object(update, 'probe_source', fake_probe), \
                patch.object(update, 'download_package', fake_download):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json'},
                body=json.dumps({'version': 'latest', 'source': 'auto'}),
            )
            self.assertEqual(res.code, 200, res.body)
            started = json.loads(res.body)['data']
            self.assertEqual(started['version'], 'v0.5.2')
            self._wait_online_done()

        self.assertTrue(slow_cancelled.is_set())
        self.assertEqual(downloaded_urls, [
            'https://cdn.20240303.xyz/taosync-release/v0.5.2/taoSync-v0.5.2-linux-amd64.tar.gz',
        ])
        slot = launcher.slot(self.directory, self.stable_digest)
        self.assertEqual(slot.read_bytes(), self.stable_payload)
        self.assertEqual(launcher.read_json(self.channel / 'request'),
                         {'id': started['id'], 'digest': self.stable_digest})
        self.restart.assert_called_once()

    def test_online_update_dev_version_uses_r2_and_rejects_version_mismatch(self):
        dev_archive = release_archive('tar.gz', ('taoSync', self.dev_payload))
        latest_stable_archive = release_archive('tar.gz', ('taoSync', self.stable_payload))
        old_stable_archive = release_archive('tar.gz', ('taoSync', self.old_payload))
        base_fetch = self._manifest_fetcher()
        requested_manifests = []

        async def tracking_fetch(url):
            requested_manifests.append(url)
            return await base_fetch(url)

        async def download_latest_stable(url, destination, **_kwargs):
            Path(destination).write_bytes(latest_stable_archive)
            return hashlib.sha256(latest_stable_archive).hexdigest()

        with patch.object(update, 'fetch_manifest_bytes', tracking_fetch), \
                patch.object(update, 'download_package', download_latest_stable):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json'},
                body=json.dumps({'version': 'v0.5.3-dev1', 'source': 'r2'}),
            )
            self.assertEqual(res.code, 200)
            self._wait_online_done()
            status = json.loads(self.fetch('/online', headers={'Accept-Language': 'en'}).body)['data']
        self.assertEqual(status['phase'], 'error')
        self.assertIn('does not match the selected version', status['message'])
        self.assertFalse(any(url.endswith('/auth.json') for url in requested_manifests), requested_manifests)
        self.restart.assert_not_called()

        requested_manifests.clear()

        async def download_old_stable(url, destination, **_kwargs):
            Path(destination).write_bytes(old_stable_archive)
            return hashlib.sha256(old_stable_archive).hexdigest()

        with patch.object(update, 'fetch_manifest_bytes', tracking_fetch), \
                patch.object(update, 'download_package', download_old_stable):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json'},
                body=json.dumps({'version': 'v0.5.3-dev1', 'source': 'r2'}),
            )
            self.assertEqual(res.code, 200)
            self._wait_online_done()
            status = json.loads(self.fetch('/online', headers={'Accept-Language': 'en'}).body)['data']
        self.assertEqual(status['phase'], 'error')
        self.assertIn('not trusted', status['message'])
        self.assertFalse(any(url.endswith('/auth.json') for url in requested_manifests), requested_manifests)
        self.restart.assert_not_called()

        requested_manifests.clear()

        async def download_dev(url, destination, **_kwargs):
            self.assertIn('/taosync-release/dev/v0.5.3-dev1/', url)
            Path(destination).write_bytes(dev_archive)
            return hashlib.sha256(dev_archive).hexdigest()

        with patch.object(update, 'fetch_manifest_bytes', tracking_fetch), \
                patch.object(update, 'download_package', download_dev):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json'},
                body=json.dumps({'version': 'v0.5.3-dev1', 'source': 'auto'}),
            )
            self.assertEqual(res.code, 200)
            self._wait_online_done()
        self.assertFalse(any(url.endswith('/auth.json') for url in requested_manifests), requested_manifests)
        self.assertTrue(any(url.endswith('/auth-dev.json') for url in requested_manifests), requested_manifests)
        self.assertEqual(launcher.slot(self.directory, self.dev_digest).read_bytes(), self.dev_payload)
        self.restart.assert_called_once()

    def test_online_update_can_be_cancelled_and_blocks_concurrent_start(self):
        started = asyncio.Event()

        async def slow_download(url, destination, **_kwargs):
            started.set()
            await asyncio.Future()

        with patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher()), \
                patch.object(update, 'download_package', slow_download):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json'},
                body=json.dumps({'version': 'v0.5.3-dev1', 'source': 'r2'}),
            )
            self.assertEqual(res.code, 200)
            self.io_loop.run_sync(started.wait)
            busy = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json'},
                body=json.dumps({'version': 'latest', 'source': 'auto'}),
            )
            self.assertEqual(busy.code, 409)
            cancel = self.fetch('/online', method='DELETE', headers={'X-TaoSync-Update': '1'})
            self.assertEqual(cancel.code, 200)
            self._wait_online_done()
            status = json.loads(self.fetch('/online').body)['data']
        self.assertEqual(status['phase'], 'cancelled')
        self.assertEqual(list(self.directory.iterdir()), [])
        self.restart.assert_not_called()

    def test_online_update_rejects_currently_running_version_before_downloading(self):
        probe = Mock(side_effect=AssertionError('should not probe current version'))
        download = Mock(side_effect=AssertionError('should not download current version'))
        with patch.object(update, 'current_version', return_value='v0.5.2'), \
                patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher()), \
                patch.object(update, 'probe_source', probe), \
                patch.object(update, 'download_package', download):
            for version_choice, source_choice in (('latest', 'auto'), ('v0.5.2', 'r2')):
                with self.subTest(version=version_choice, source=source_choice):
                    res = self.fetch(
                        '/online', method='POST',
                        headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json', 'Accept-Language': 'en'},
                        body=json.dumps({'version': version_choice, 'source': source_choice}),
                    )
                    self.assertEqual(res.code, 400, res.body)
                    self.assertIn('already running', json.loads(res.body)['msg'])
        self.assertFalse(ProgramUpload.lock.locked())
        probe.assert_not_called()
        download.assert_not_called()
        self.restart.assert_not_called()


class TrustRaceTest(unittest.IsolatedAsyncioTestCase):
    async def test_latest_match_closes_other_origin_and_skips_history(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        requested = []

        async def fetch(url):
            requested.append(url)
            if url == 'https://taoapi.dr34m.cn/latest.json':
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            self.assertEqual(url, 'https://dr34m-cn.github.io/taosync/latest.json')
            await started.wait()
            return encode_manifest([('v1', update.platform_target(), DIGEST)], version='v1')

        with patch.dict(os.environ, TAO_UPDATE_SHA256=''), patch.object(update, 'fetch_manifest_bytes', fetch):
            await asyncio.wait_for(update.verify_digest(DIGEST), 1)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(set(requested), {
            'https://taoapi.dr34m.cn/latest.json',
            'https://dr34m-cn.github.io/taosync/latest.json',
        })

    async def test_miss_in_latest_checks_auth_then_auth_dev_on_winning_origin_only(self):
        stable_sha, dev_sha, wrong_arch_sha = 'a' * 64, 'b' * 64, 'd' * 64
        winning = update.TRUST_ORIGINS[1]
        for digest, expected_tail, should_fail in (
            (stable_sha, [f'{winning}/auth.json'], None),
            (dev_sha, [f'{winning}/auth.json', f'{winning}/auth-dev.json'], None),
            (wrong_arch_sha, [f'{winning}/auth.json', f'{winning}/auth-dev.json'], update.ArchitectureMismatch),
            ('f' * 64, [f'{winning}/auth.json', f'{winning}/auth-dev.json'], ValueError),
        ):
            with self.subTest(digest=digest):
                started, cancelled = asyncio.Event(), asyncio.Event()
                followups = []

                async def fetch(url):
                    if url == f'{update.TRUST_ORIGINS[0]}/latest.json':
                        started.set()
                        try:
                            await asyncio.Future()
                        finally:
                            cancelled.set()
                    if url == f'{winning}/latest.json':
                        await started.wait()
                        return encode_manifest([('v2', 'target', '9' * 64)], version='v2')
                    self.assertTrue(url.startswith(winning + '/'), url)
                    followups.append(url)
                    if url.endswith('/auth.json'):
                        return encode_manifest([('v1', 'target', stable_sha), ('v2', 'wrong', wrong_arch_sha)])
                    if url.endswith('/auth-dev.json'):
                        return encode_manifest([('v2-dev', 'target', dev_sha)])
                    raise AssertionError(url)

                with patch.object(update, 'fetch_manifest_bytes', fetch), \
                        patch.object(update, 'platform_target', return_value='target'):
                    if should_fail is None:
                        await update.verify_digest(digest)
                    else:
                        with self.assertRaises(should_fail) as caught:
                            await update.verify_digest(digest)
                        if should_fail is ValueError:
                            self.assertEqual(str(caught.exception), 'update_not_trusted')
                self.assertTrue(cancelled.is_set())
                self.assertEqual(followups, expected_tail)

    async def test_bad_first_latest_uses_other_origin_and_checks_dev_when_auth_fails(self):
        dev_sha = 'e' * 64
        winning = update.TRUST_ORIGINS[1]

        async def fetch(url):
            if url == f'{update.TRUST_ORIGINS[0]}/latest.json':
                return b'{"entries":[]}'
            await asyncio.sleep(0)
            if url == f'{winning}/latest.json':
                return encode_manifest([('v2', 'target', '9' * 64)], version='v2')
            if url == f'{winning}/auth.json':
                raise ValueError('manifest unavailable')
            if url == f'{winning}/auth-dev.json':
                return encode_manifest([('v2-dev', 'target', dev_sha)])
            raise AssertionError(url)

        with patch.object(update, 'fetch_manifest_bytes', fetch), \
                patch.object(update, 'platform_target', return_value='target'):
            await update.verify_digest(dev_sha)
            with self.assertRaises(ValueError) as caught:
                await update.verify_digest('0' * 64)
            self.assertEqual(str(caught.exception), 'update_trust_unavailable')

    async def test_verify_digest_latest_stable_reads_only_latest_even_on_failure(self):
        latest_sha, wrong_arch_sha, old_stable_sha, dev_sha = '1' * 64, '2' * 64, '3' * 64, '4' * 64
        winning = update.TRUST_ORIGINS[0]

        for channel in ('stable', None):
            for digest, expected_exc, expected_msg in (
                (latest_sha, None, None),
                (wrong_arch_sha, update.ArchitectureMismatch, 'update_wrong_arch'),
                (old_stable_sha, ValueError, 'update_not_trusted'),
                (dev_sha, ValueError, 'update_not_trusted'),
                ('f' * 64, ValueError, 'update_not_trusted'),
            ):
                with self.subTest(channel=channel, digest=digest):
                    followups = []

                    async def fetch(url):
                        if url == f'{winning}/latest.json':
                            return encode_manifest(
                                [('v0.5.2', 'target', latest_sha), ('v0.5.2', 'other', wrong_arch_sha)],
                                version='v0.5.2',
                            )
                        if url.endswith('/latest.json'):
                            await asyncio.Future()
                        followups.append(url)
                        raise AssertionError(f'unexpected manifest fetch: {url}')

                    with patch.object(update, 'fetch_manifest_bytes', fetch), \
                            patch.object(update, 'platform_target', return_value='target'):
                        if expected_exc is None:
                            await update.verify_digest(digest, expected_version='v0.5.2', channel=channel)
                        else:
                            with self.assertRaises(expected_exc) as caught:
                                await update.verify_digest(digest, expected_version='v0.5.2', channel=channel)
                            self.assertEqual(str(caught.exception), expected_msg)
                    self.assertEqual(followups, [])

    async def test_verify_digest_non_latest_stable_reads_auth_but_never_auth_dev(self):
        latest_sha, old_stable_sha, other_stable_sha, dev_sha = '1' * 64, '2' * 64, '3' * 64, '4' * 64
        winning = update.TRUST_ORIGINS[0]

        for digest, fail_auth, expected_exc, expected_msg in (
            (old_stable_sha, False, None, None),
            (latest_sha, False, ValueError, 'update_version_mismatch'),
            (other_stable_sha, False, ValueError, 'update_version_mismatch'),
            (dev_sha, False, ValueError, 'update_not_trusted'),
            ('f' * 64, False, ValueError, 'update_not_trusted'),
            ('f' * 64, True, ValueError, 'update_trust_unavailable'),
        ):
            with self.subTest(digest=digest, fail_auth=fail_auth):
                followups = []

                async def fetch(url):
                    if url == f'{winning}/latest.json':
                        return encode_manifest([('v0.5.2', 'target', latest_sha)], version='v0.5.2')
                    if url.endswith('/latest.json'):
                        await asyncio.Future()
                    followups.append(url)
                    if url == f'{winning}/auth.json':
                        if fail_auth:
                            raise ValueError('manifest unavailable')
                        return encode_manifest([
                            ('v0.5.0', 'target', other_stable_sha),
                            ('v0.5.1', 'target', old_stable_sha),
                            ('v0.5.2', 'target', latest_sha),
                        ])
                    raise AssertionError(f'unexpected manifest fetch: {url}')

                with patch.object(update, 'fetch_manifest_bytes', fetch), \
                        patch.object(update, 'platform_target', return_value='target'):
                    if expected_exc is None:
                        await update.verify_digest(digest, expected_version='v0.5.1', channel='stable')
                    else:
                        with self.assertRaises(expected_exc) as caught:
                            await update.verify_digest(digest, expected_version='v0.5.1', channel='stable')
                        self.assertEqual(str(caught.exception), expected_msg)
                self.assertEqual(followups, [f'{winning}/auth.json'])

    async def test_verify_digest_dev_channel_skips_auth_and_reads_auth_dev_only(self):
        latest_sha, old_stable_sha, dev_sha, other_dev_sha = '1' * 64, '2' * 64, '3' * 64, '4' * 64
        winning = update.TRUST_ORIGINS[0]

        for channel in ('dev', None):
            for digest, fail_dev, expected_exc, expected_msg in (
                (dev_sha, False, None, None),
                (other_dev_sha, False, ValueError, 'update_version_mismatch'),
                (latest_sha, False, ValueError, 'update_version_mismatch'),
                (old_stable_sha, False, ValueError, 'update_not_trusted'),
                ('f' * 64, True, ValueError, 'update_trust_unavailable'),
            ):
                with self.subTest(channel=channel, digest=digest, fail_dev=fail_dev):
                    followups = []

                    async def fetch(url):
                        if url == f'{winning}/latest.json':
                            return encode_manifest([('v0.5.2', 'target', latest_sha)], version='v0.5.2')
                        if url.endswith('/latest.json'):
                            await asyncio.Future()
                        followups.append(url)
                        if url == f'{winning}/auth-dev.json':
                            if fail_dev:
                                raise ValueError('manifest unavailable')
                            return encode_manifest([
                                ('v0.5.3-dev1', 'target', dev_sha),
                                ('v0.5.3-dev2', 'target', other_dev_sha),
                            ])
                        raise AssertionError(f'unexpected manifest fetch: {url}')

                    with patch.object(update, 'fetch_manifest_bytes', fetch), \
                            patch.object(update, 'platform_target', return_value='target'):
                        if expected_exc is None:
                            await update.verify_digest(digest, expected_version='v0.5.3-dev1', channel=channel)
                        else:
                            with self.assertRaises(expected_exc) as caught:
                                await update.verify_digest(digest, expected_version='v0.5.3-dev1', channel=channel)
                            self.assertEqual(str(caught.exception), expected_msg)
                    self.assertEqual(followups, [f'{winning}/auth-dev.json'])

        called = []

        async def should_not_fetch(url):
            called.append(url)
            raise AssertionError(url)

        with patch.object(update, 'fetch_manifest_bytes', should_not_fetch):
            with self.assertRaises(ValueError) as caught:
                await update.verify_digest(dev_sha, expected_version='v0.5.3-dev1', channel='invalid')
        self.assertEqual(str(caught.exception), 'update_not_trusted')
        self.assertEqual(called, [])

    async def test_check_latest_version_cancels_slower_origin(self):
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def fetch(url):
            if url == f'{update.TRUST_ORIGINS[0]}/latest.json':
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            await started.wait()
            return encode_manifest([('v0.6.0', 'linux-amd64', DIGEST)], version='v0.6.0')

        with patch.object(update, 'fetch_manifest_bytes', fetch), \
                patch.object(update, 'current_version', return_value='v0.5.2-dev-test-build3'):
            result = await asyncio.wait_for(update.check_latest_version(), 1)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(result, {
            'currentVersion': 'v0.5.2-dev-test-build3',
            'latestVersion': 'v0.6.0',
            'hasUpdate': True,
            'checked': True,
        })

    def test_info_handles_permission_error_checking_dockerenv(self):
        real_exists = Path.exists

        def guarded_exists(path_self):
            if str(path_self).replace('\\', '/') == '/.dockerenv':
                raise PermissionError('SELinux denied')
            return real_exists(path_self)

        with patch.object(Path, 'exists', guarded_exists):
            self.assertFalse(update.info()['container'])

    async def test_fetch_manifest_bytes_configures_httpx_timeout(self):
        import sys
        import types

        captured = {}

        class FakeTimeout:
            def __init__(self, *, connect, read, write, pool):
                self.connect = connect
                self.read = read
                self.write = write
                self.pool = pool

        class FakeResponse:
            def raise_for_status(self):
                pass

            async def aiter_bytes(self, chunk_size=65536):
                yield b'{"schema":1,"entries":[]}'

        class FakeStream:
            async def __aenter__(self):
                return FakeResponse()

            async def __aexit__(self, *_exc):
                return False

        class FakeAsyncClient:
            def __init__(self, *, follow_redirects, timeout=None):
                captured['follow_redirects'] = follow_redirects
                captured['timeout'] = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return False

            def stream(self, method, url, headers=None):
                captured['request'] = (method, url, headers)
                return FakeStream()

        fake_httpx = types.SimpleNamespace(
            AsyncClient=FakeAsyncClient,
            Timeout=FakeTimeout,
            HTTPError=OSError,
        )
        with patch.dict(sys.modules, {'httpx': fake_httpx}):
            data = await update.fetch_manifest_bytes('https://taoapi.dr34m.cn/latest.json')

        self.assertEqual(data, b'{"schema":1,"entries":[]}')
        self.assertFalse(captured['follow_redirects'])
        self.assertIsInstance(captured['timeout'], FakeTimeout)
        self.assertEqual(
            (captured['timeout'].connect, captured['timeout'].read,
             captured['timeout'].write, captured['timeout'].pool),
            (update.MANIFEST_TIMEOUT,) * 4,
        )

    def test_online_update_restart_delay_exceeds_poll_interval(self):
        self.assertGreaterEqual(OnlineUpdate.restart_delay, 1.0)


class LauncherTest(unittest.TestCase):
    def simulate(self, fail=False, corrupt=False):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        base = root / 'taoSync'
        base.write_bytes(b'original')
        directory = root / '.taoSync-updates'
        directory.mkdir()
        target = launcher.slot(directory, DIGEST)
        target.write_bytes(b'invalid' if corrupt else PAYLOAD)
        commands = []
        def spawn(command, env, **kwargs):
            commands.append(Path(command[0]))
            channel = Path(env['TAO_UPDATE_CHANNEL'])
            child = Mock()
            child.returncode = 0
            if len(commands) == 1:
                launcher.write_json(channel / 'request', {'id': 'test', 'digest': DIGEST})
                child.returncode = launcher.RESTART
            elif commands[-1] == target and not fail:
                (channel / 'ready').touch()
            child.poll.return_value = child.returncode
            if commands[-1] == target and not fail:
                child.poll.side_effect = [None, 0, 0]
            return child
        results = []
        write = launcher.write_json
        def record(path, value):
            write(path, value)
            if path.name == 'result':
                results.append(value)
        with patch.object(launcher.subprocess, 'Popen', side_effect=spawn), patch.object(launcher.signal, 'signal'), \
                patch.object(launcher, 'write_json', side_effect=record):
            self.assertEqual(launcher.supervise(base, []), 0)
        self.assertEqual(base.read_bytes(), b'original')
        return commands, base, target, results, launcher.read_json(directory / 'active.json')

    def test_healthy_new_worker_becomes_active(self):
        cmds, base, target, result, state = self.simulate()
        self.assertEqual(cmds, [base, target])
        self.assertEqual(result, [{'id': 'test', 'status': 'started'}])
        self.assertEqual(state['active'], DIGEST)
        self.assertEqual(state['result'], result[0])

    def test_failed_start_and_tampering_relaunch_original(self):
        for corrupt in (True, False):
            cmds, base, target, result, state = self.simulate(fail=True, corrupt=corrupt)
            self.assertEqual(cmds, [base, base] if corrupt else [base, target, base])
            self.assertEqual(result, [{'id': 'test', 'status': 'rollback'}])
            self.assertIsNone(state['active'])
            self.assertEqual(state['result'], result[0])


class AndroidOnlineUpdateTest(AsyncHTTPTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.files_dir = root / 'files'
        self.app_dir = self.files_dir / 'app'
        self.app_dir.mkdir(parents=True)
        self.target = androidUpdater.ANDROID_TARGET
        self.apk_v2 = release_archive('zip', ('AndroidManifest.xml', b'manifest-v2'), ('classes.dex', b'dex-v2'))
        self.apk_v2_digest = hashlib.sha256(self.apk_v2).hexdigest()
        self.apk_v1 = release_archive('zip', ('AndroidManifest.xml', b'manifest-v1'))
        self.apk_v1_digest = hashlib.sha256(self.apk_v1).hexdigest()
        self.apk_dev = release_archive('zip', ('AndroidManifest.xml', b'manifest-dev'))
        self.apk_dev_digest = hashlib.sha256(self.apk_dev).hexdigest()
        self.enterContext(patch.dict(
            os.environ,
            {
                'ANDROID_PRIVATE': str(self.files_dir),
                'ANDROID_ARGUMENT': str(self.app_dir),
            },
        ))
        self.enterContext(patch.object(update.sys, 'frozen', False, create=True))
        self.enterContext(patch.object(update, 'current_version', return_value='v0.5.1'))
        self.enterContext(patch.object(UpdateInfo, 'authenticated_user', return_value={'id': 1, 'userName': 'admin'}))
        self.enterContext(patch.object(UpdateReleases, 'authenticated_user', return_value={'id': 1, 'userName': 'admin'}))
        self.enterContext(patch.object(OnlineUpdate, 'authenticated', return_value=True))
        self.enterContext(patch.object(AndroidInstallTrigger, 'authenticated', return_value=True))
        self.enterContext(patch.object(OnlineUpdatePackage, 'authenticated', return_value=True))
        OnlineUpdate.reset()
        self.addCleanup(OnlineUpdate.reset)
        super().setUp()

    def get_app(self):
        return Application([
            ('/info', UpdateInfo),
            ('/releases', UpdateReleases),
            ('/online', OnlineUpdate),
            ('/online/install', AndroidInstallTrigger),
            ('/online/package', OnlineUpdatePackage),
        ])

    def _manifest_fetcher(self):
        sources = load_download_sources()
        stable_rows = [
            ('v0.5.1', self.target, self.apk_v1_digest, '2026-11-20T00:00:00Z'),
            ('v0.5.2', self.target, self.apk_v2_digest, '2026-11-25T00:00:00Z'),
            ('v0.5.2', 'linux-amd64', 'f' * 64, '2026-11-25T00:00:00Z'),
        ]
        dev_rows = [
            ('v0.5.3-dev1', self.target, self.apk_dev_digest, '2026-11-27T00:00:00Z'),
        ]
        v_sources = {
            'v0.5.2': ['github', 'r2'],
            'v0.5.1': ['github'],
            'v0.5.3-dev1': ['r2'],
        }
        latest_rows = [row for row in stable_rows if row[0] == 'v0.5.2']
        downloads = build_downloads_catalog(stable_rows, dev_rows, sources, version_sources=v_sources)
        docs = {
            'latest.json': encode_manifest(latest_rows, version='v0.5.2', downloads=downloads),
            'auth.json': encode_manifest(stable_rows, download_sources=sources, version_sources=v_sources),
            'auth-dev.json': encode_manifest(dev_rows, download_sources=sources, version_sources=v_sources),
        }

        async def fetch(url):
            return docs[url.rsplit('/', 1)[-1]]

        return fetch

    def _wait_online_done(self):
        async def wait_task():
            if OnlineUpdate.active_task is not None:
                await OnlineUpdate.active_task
        self.io_loop.run_sync(wait_task)

    def test_android_info_and_releases_advertise_apk_online_update(self):
        info_data = update.info()
        self.assertEqual(info_data['target'], self.target)
        self.assertFalse(info_data['supported'])
        self.assertTrue(info_data['onlineSupported'])
        self.assertFalse(info_data['manualSupported'])
        self.assertEqual(info_data['mode'], 'android')

        with patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher()):
            res = self.fetch('/releases')
        self.assertEqual(res.code, 200, res.body)
        data = json.loads(res.body)['data']
        self.assertEqual(data['target'], self.target)
        # v0.5.1 equals current_version and must not be listed for Android download.
        self.assertEqual([v['version'] for v in data['versions']], ['v0.5.2', 'v0.5.3-dev1'])
        self.assertEqual(data['versions'][0]['filename'], 'taoSync-v0.5.2-android-debug.apk')
        self.assertEqual(
            data['versions'][0]['sources'][1]['url'],
            'https://cdn.20240303.xyz/taosync-release/v0.5.2/taoSync-v0.5.2-android-debug.apk',
        )

        # Running a newer DEV build excludes older stable v0.5.2 and equal DEV build on Android too.
        with patch.object(update, 'current_version', return_value='v0.5.3-dev-build1'), \
                patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher()):
            filtered = json.loads(self.fetch('/releases').body)['data']
            self.assertEqual(filtered['versions'], [])
            self.assertFalse(filtered['latestAvailable'])
            downgrade = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json', 'Accept-Language': 'en'},
                body=json.dumps({'version': 'latest', 'source': 'r2'}),
            )
            self.assertEqual(downgrade.code, 400, downgrade.body)
            self.assertIn('newer than the current version', json.loads(downgrade.body)['msg'])

    def test_android_online_update_downloads_verifies_stages_installs_and_serves_apk(self):
        triggered = []

        async def fake_download(url, destination, *, limit=update.MAX_BYTES, on_progress=None):
            self.assertTrue(url.endswith('taoSync-v0.5.2-android-debug.apk'))
            Path(destination).write_bytes(self.apk_v2)
            if on_progress:
                on_progress(len(self.apk_v2), len(self.apk_v2))
            return self.apk_v2_digest

        async def fake_trigger(apk_path, request_id):
            triggered.append((Path(apk_path), request_id))
            return {'status': 'prompted', 'message': ''}

        with patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher()), \
                patch.object(update, 'download_package', fake_download), \
                patch.object(androidUpdater, 'trigger_install', fake_trigger):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json', 'Accept-Language': 'en'},
                body=json.dumps({'version': 'latest', 'source': 'r2'}),
            )
            self.assertEqual(res.code, 200, res.body)
            self._wait_online_done()
            status = json.loads(self.fetch('/online', headers={'Accept-Language': 'en'}).body)['data']

        self.assertEqual(status['phase'], 'ready_to_install')
        self.assertEqual(status['mode'], 'android')
        self.assertEqual(status['installStatus'], 'prompted')
        self.assertTrue(status['packageReady'])
        self.assertEqual(status['packageFilename'], 'taoSync-v0.5.2-android-debug.apk')
        self.assertNotIn('digest', status)
        self.assertNotIn('stagedPath', status)
        self.assertEqual(len(triggered), 1)
        staged = androidUpdater.staged_apk_path()
        self.assertEqual(triggered[0][0], staged)
        self.assertEqual(staged.read_bytes(), self.apk_v2)

        # Simulate Android BroadcastReceiver writing install_cancelled to install_state.json
        androidUpdater.install_state_path().write_text(
            json.dumps({'id': status['id'], 'status': 'install_cancelled', 'message': ''}),
            encoding='utf-8',
        )
        synced = json.loads(self.fetch('/online', headers={'Accept-Language': 'en'}).body)['data']
        self.assertEqual(synced['phase'], 'ready_to_install')
        self.assertEqual(synced['installStatus'], 'install_cancelled')
        self.assertIn('canceled', synced['message'].lower())

        # Re-trigger install via POST /online/install without re-downloading
        async def fake_retrigger(apk_path, request_id):
            triggered.append((Path(apk_path), request_id))
            return {'status': 'permission_required', 'message': ''}

        with patch.object(androidUpdater, 'trigger_install', fake_retrigger):
            reinstall = self.fetch(
                '/online/install', method='POST',
                headers={'X-TaoSync-Update': '1', 'Accept-Language': 'en'},
                body=b'',
            )
            self.assertEqual(reinstall.code, 200, reinstall.body)
            self._wait_online_done()
            after = json.loads(self.fetch('/online', headers={'Accept-Language': 'en'}).body)['data']
        self.assertEqual(after['phase'], 'ready_to_install')
        self.assertEqual(after['installStatus'], 'permission_required')
        self.assertEqual(len(triggered), 2)

        # Download verified APK via GET /online/package
        pkg = self.fetch('/online/package')
        self.assertEqual(pkg.code, 200)
        self.assertEqual(pkg.headers['Content-Type'], 'application/vnd.android.package-archive')
        self.assertIn('taoSync-v0.5.2-android-debug.apk', pkg.headers['Content-Disposition'])
        self.assertEqual(pkg.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(pkg.body, self.apk_v2)

        # Tampering staged APK on disk blocks both re-trigger and download
        staged.write_bytes(b'tampered-apk')
        bad_install = self.fetch(
            '/online/install', method='POST',
            headers={'X-TaoSync-Update': '1'},
            body=b'',
        )
        self.assertEqual(bad_install.code, 409)
        bad_pkg = self.fetch('/online/package')
        self.assertEqual(bad_pkg.code, 404)

    def test_android_online_update_rejects_invalid_apk_and_version_mismatch(self):
        trigger = Mock(side_effect=AssertionError('installer must not run for invalid payloads'))

        async def download_non_apk(url, destination, **_kwargs):
            payload = b'not-a-zip-apk'
            Path(destination).write_bytes(payload)
            return hashlib.sha256(payload).hexdigest()

        with patch.object(update, 'fetch_manifest_bytes', self._manifest_fetcher()), \
                patch.object(update, 'download_package', download_non_apk), \
                patch.object(androidUpdater, 'trigger_install', trigger):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json', 'Accept-Language': 'en'},
                body=json.dumps({'version': 'latest', 'source': 'r2'}),
            )
            self.assertEqual(res.code, 200)
            self._wait_online_done()
            status = json.loads(self.fetch('/online', headers={'Accept-Language': 'en'}).body)['data']
        self.assertEqual(status['phase'], 'error')
        self.assertIn('valid Android APK', status['message'])
        self.assertFalse(status['packageReady'])
        self.assertFalse(androidUpdater.staged_apk_path().exists())

        base_fetch = self._manifest_fetcher()
        requested_manifests = []

        async def tracking_fetch(url):
            requested_manifests.append(url)
            return await base_fetch(url)

        async def download_wrong_latest_version(url, destination, **_kwargs):
            Path(destination).write_bytes(self.apk_v2)
            return self.apk_v2_digest

        with patch.object(update, 'fetch_manifest_bytes', tracking_fetch), \
                patch.object(update, 'download_package', download_wrong_latest_version), \
                patch.object(androidUpdater, 'trigger_install', trigger):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json', 'Accept-Language': 'en'},
                body=json.dumps({'version': 'v0.5.3-dev1', 'source': 'r2'}),
            )
            self.assertEqual(res.code, 200)
            self._wait_online_done()
            status = json.loads(self.fetch('/online', headers={'Accept-Language': 'en'}).body)['data']
        self.assertEqual(status['phase'], 'error')
        self.assertIn('does not match the selected version', status['message'])
        self.assertFalse(any(url.endswith('/auth.json') for url in requested_manifests), requested_manifests)
        self.assertFalse(androidUpdater.staged_apk_path().exists())
        trigger.assert_not_called()

        requested_manifests.clear()

        async def download_old_stable_version(url, destination, **_kwargs):
            Path(destination).write_bytes(self.apk_v1)
            return self.apk_v1_digest

        with patch.object(update, 'fetch_manifest_bytes', tracking_fetch), \
                patch.object(update, 'download_package', download_old_stable_version), \
                patch.object(androidUpdater, 'trigger_install', trigger):
            res = self.fetch(
                '/online', method='POST',
                headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json', 'Accept-Language': 'en'},
                body=json.dumps({'version': 'v0.5.3-dev1', 'source': 'r2'}),
            )
            self.assertEqual(res.code, 200)
            self._wait_online_done()
            status = json.loads(self.fetch('/online', headers={'Accept-Language': 'en'}).body)['data']
        self.assertEqual(status['phase'], 'error')
        self.assertIn('not trusted', status['message'])
        self.assertFalse(any(url.endswith('/auth.json') for url in requested_manifests), requested_manifests)
        self.assertFalse(androidUpdater.staged_apk_path().exists())
        trigger.assert_not_called()


class RequestsFallbackUpdateTest(unittest.IsolatedAsyncioTestCase):
    async def test_probe_and_download_use_requests_when_httpx_is_unavailable(self):
        import sys
        import types

        payload = b'apk-stream-payload-123456'
        requests_seen = []

        class FakeResponse:
            def __init__(self, status_code, headers, chunks):
                self.status_code = status_code
                self.headers = headers
                self._chunks = chunks
                self.closed = False

            def iter_content(self, chunk_size=65536):
                for chunk in self._chunks:
                    yield chunk

            def close(self):
                self.closed = True

        class FakeSession:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def request(self, method, url, **kwargs):
                requests_seen.append((method, url, kwargs))
                if url == 'https://cdn.example/redirect':
                    return FakeResponse(302, {'location': 'https://cdn.example/file.apk'}, [])
                if url == 'https://cdn.example/http-downgrade':
                    return FakeResponse(302, {'location': 'http://insecure.example/file.apk'}, [])
                if kwargs.get('headers', {}).get('Range') == 'bytes=0-0':
                    return FakeResponse(206, {'content-range': f'bytes 0-0/{len(payload)}', 'content-type': 'application/octet-stream'}, [payload[:1]])
                return FakeResponse(200, {'content-length': str(len(payload)), 'content-type': 'application/vnd.android.package-archive'}, [payload[:10], payload[10:]])

        fake_requests = types.SimpleNamespace(Session=FakeSession, RequestException=OSError)
        progress_events = []
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dest = root / 'out.apk'

        with patch.dict(sys.modules, {'httpx': None, 'requests': fake_requests}):
            probed, latency = await update.probe_source({'id': 'r2', 'url': 'https://cdn.example/redirect'})
            self.assertEqual(probed['id'], 'r2')
            self.assertGreaterEqual(latency, 1)

            digest = await update.download_package(
                'https://cdn.example/redirect',
                dest,
                on_progress=lambda loaded, total: progress_events.append((loaded, total)),
            )
            self.assertEqual(digest, hashlib.sha256(payload).hexdigest())
            self.assertEqual(dest.read_bytes(), payload)
            self.assertEqual(progress_events[-1], (len(payload), len(payload)))

            with self.assertRaises(ValueError) as exc:
                await update.download_package('https://cdn.example/http-downgrade', root / 'bad.apk')
            self.assertEqual(str(exc.exception), 'update_download_failed')

        self.assertTrue(all(call[2]['allow_redirects'] is False for call in requests_seen))
        self.assertTrue(all(call[2]['verify'] for call in requests_seen))


class AndroidUpdaterBridgeTest(unittest.IsolatedAsyncioTestCase):
    async def test_trigger_install_prefers_activity_handoff_and_falls_back_to_service(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files_dir = root / 'files'
        app_dir = files_dir / 'app'
        app_dir.mkdir(parents=True)
        env = {'ANDROID_PRIVATE': str(files_dir), 'ANDROID_ARGUMENT': str(app_dir)}
        apk = androidUpdater.staged_apk_path(env=env)
        apk.parent.mkdir(parents=True, exist_ok=True)
        apk.write_bytes(release_archive('zip', ('AndroidManifest.xml', b'manifest')))

        calls = []

        class FakeInstaller:
            @staticmethod
            def requestInstallFromService(service, apk_path, request_id, state_path):
                calls.append(('broadcast', request_id))
                Path(state_path).write_text(
                    json.dumps({'id': request_id, 'status': 'prompted', 'message': ''}),
                    encoding='utf-8',
                )

            @staticmethod
            def installApk(ctx, apk_path, request_id, state_path):
                calls.append(('direct', ctx, request_id))
                return 'permission_required'

        with patch.object(androidUpdater, '_resolve_android_bridge', return_value=(None, 'fake-service', FakeInstaller)), \
                patch.object(androidUpdater, 'ACTIVITY_HANDOFF_TIMEOUT', 0.2), \
                patch.object(androidUpdater, 'INSTALL_POLL_INTERVAL', 0.02):
            res = await androidUpdater.trigger_install(apk, 'req-handoff', env=env)
        self.assertEqual(res['status'], 'prompted')
        self.assertEqual(calls, [('broadcast', 'req-handoff')])

        calls.clear()

        class SilentActivityInstaller(FakeInstaller):
            @staticmethod
            def requestInstallFromService(service, apk_path, request_id, state_path):
                calls.append(('broadcast', request_id))

        with patch.object(androidUpdater, '_resolve_android_bridge', return_value=(None, 'fake-service', SilentActivityInstaller)), \
                patch.object(androidUpdater, 'ACTIVITY_HANDOFF_TIMEOUT', 0.08), \
                patch.object(androidUpdater, 'INSTALL_POLL_INTERVAL', 0.02):
            res = await androidUpdater.trigger_install(apk, 'req-fallback', env=env)
        self.assertEqual(res['status'], 'permission_required')
        self.assertEqual(calls, [('broadcast', 'req-fallback'), ('direct', 'fake-service', 'req-fallback')])

    async def test_trigger_install_resolves_bridge_on_event_loop_thread(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files_dir = root / 'files'
        app_dir = files_dir / 'app'
        app_dir.mkdir(parents=True)
        env = {'ANDROID_PRIVATE': str(files_dir), 'ANDROID_ARGUMENT': str(app_dir)}
        apk = androidUpdater.staged_apk_path(env=env)
        apk.parent.mkdir(parents=True, exist_ok=True)
        apk.write_bytes(release_archive('zip', ('AndroidManifest.xml', b'manifest')))

        caller_tid = threading.get_ident()
        observed_tids = []

        class FakeInstaller:
            @staticmethod
            def requestInstallFromService(service, apk_path, request_id, state_path):
                observed_tids.append(('broadcast', threading.get_ident()))
                Path(state_path).write_text(
                    json.dumps({'id': request_id, 'status': 'prompted', 'message': ''}),
                    encoding='utf-8',
                )

            @staticmethod
            def installApk(ctx, apk_path, request_id, state_path):
                return 'committed'

        def fake_resolve():
            observed_tids.append(('resolve', threading.get_ident()))
            return None, 'fake-service', FakeInstaller

        with patch.object(androidUpdater, '_resolve_android_bridge', side_effect=fake_resolve), \
                patch.object(androidUpdater, 'ACTIVITY_HANDOFF_TIMEOUT', 0.2), \
                patch.object(androidUpdater, 'INSTALL_POLL_INTERVAL', 0.02):
            res = await androidUpdater.trigger_install(apk, 'req-main-thread', env=env)

        self.assertEqual(res['status'], 'prompted')
        self.assertEqual(observed_tids, [('resolve', caller_tid), ('broadcast', caller_tid)])

    def test_preload_caches_classes_and_context_classloader_fallback(self):
        import types

        self.addCleanup(setattr, androidUpdater, '_CACHED_BRIDGE_CLASSES', None)
        androidUpdater._CACHED_BRIDGE_CLASSES = None

        invoked = []

        class FakeMethod:
            def __init__(self, name):
                self._name = name

            def invoke(self, target, *args):
                invoked.append((self._name, target, args))
                return 'committed' if self._name == 'installApk' else None

        class FakeJavaClass:
            def getMethod(self, name, param_types):
                if len(param_types) != 4:
                    raise ValueError('bad param count')
                return FakeMethod(name)

        class FakeClassLoader:
            def loadClass(self, name):
                if name != 'com.github.taosync.ApkInstaller':
                    raise RuntimeError('unexpected class ' + name)
                return FakeJavaClass()

        class FakeService:
            def getClassLoader(self):
                return FakeClassLoader()

        class FakePythonActivity:
            mActivity = None

        class FakePythonService:
            mService = FakeService()

        class FakeJavaLangClass:
            @staticmethod
            def forName(name):
                return f'Class<{name}>'

        autoclass_calls = []

        def fake_autoclass(name):
            autoclass_calls.append(name)
            if name == 'org.kivy.android.PythonActivity':
                return FakePythonActivity
            if name == 'org.kivy.android.PythonService':
                return FakePythonService
            if name == 'java.lang.Class':
                return FakeJavaLangClass
            if name == 'com.github.taosync.ApkInstaller':
                raise RuntimeError(
                    'JVM exception occurred: Didn\'t find class "com.github.taosync.ApkInstaller" '
                    'on path: DexPathList[[directory "."]] java.lang.ClassNotFoundException'
                )
            raise RuntimeError('unknown class ' + name)

        fake_jnius = types.SimpleNamespace(autoclass=fake_autoclass, cast=lambda _cls, obj: obj)
        with patch.dict(sys.modules, {'jnius': fake_jnius}):
            activity, service, installer = androidUpdater._resolve_android_bridge()
            self.assertIsNone(activity)
            self.assertIs(service, FakePythonService.mService)
            installer.requestInstallFromService(service, '/apk', 'req-1', '/state')
            self.assertEqual(installer.installApk(service, '/apk', 'req-1', '/state'), 'committed')

            # Second resolution uses the cached classes without re-invoking autoclass.
            call_count_before = len(autoclass_calls)
            activity2, service2, installer2 = androidUpdater._resolve_android_bridge()
            self.assertIs(service2, service)
            self.assertIs(installer2, installer)
            self.assertEqual(len(autoclass_calls), call_count_before)

        self.assertEqual(
            invoked,
            [
                ('requestInstallFromService', None, (FakePythonService.mService, '/apk', 'req-1', '/state')),
                ('installApk', None, (FakePythonService.mService, '/apk', 'req-1', '/state')),
            ],
        )

    async def test_reflective_installer_converts_java_string_and_does_not_retry_java_errors(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files_dir = root / 'files'
        app_dir = files_dir / 'app'
        app_dir.mkdir(parents=True)
        env = {'ANDROID_PRIVATE': str(files_dir), 'ANDROID_ARGUMENT': str(app_dir)}
        apk = androidUpdater.staged_apk_path(env=env)
        apk.parent.mkdir(parents=True, exist_ok=True)
        apk.write_bytes(release_archive('zip', ('AndroidManifest.xml', b'manifest')))

        class FakeJavaObjectString:
            def __init__(self, text):
                self._text = text

            def toString(self):
                return self._text

            def __eq__(self, other):
                return False

            def __repr__(self):
                return '<java.lang.Object>'

        class FakeJvmException(Exception):
            classname = 'java.lang.reflect.InvocationTargetException'

        invoke_calls = []

        class WrappingMethod:
            def __init__(self, mode):
                self._mode = mode

            def invoke(self, target, *args):
                invoke_calls.append((self._mode, args))
                if self._mode == 'signature_fallback':
                    if len(args) > 1:
                        raise TypeError('expected 2 arguments, got 5')
                    return FakeJavaObjectString('permission_required')
                if self._mode == 'java_error':
                    raise FakeJvmException('JVM exception occurred: java.lang.SecurityException')
                return FakeJavaObjectString(self._mode)

        class FakeClass:
            def __init__(self, mode):
                self._mode = mode

            def getMethod(self, name, param_types):
                return WrappingMethod(self._mode)

        # 1. JavaObject return value from Method.invoke is converted to Python str so
        # 'failed' without state file does not wait 4s and misreport 'prompted'.
        failed_installer = androidUpdater._ReflectiveApkInstaller(
            FakeClass('failed'), 'Context', 'String', caster=lambda _cls, obj: obj
        )
        self.assertEqual(failed_installer.installApk('act', str(apk), 'req-f', 'state'), 'failed')
        with patch.object(androidUpdater, '_resolve_android_bridge', return_value=('act', None, failed_installer)), \
                patch.object(androidUpdater, 'INSTALL_RESULT_WAIT_TIMEOUT', 0.05):
            outcome = await androidUpdater.trigger_install(apk, 'req-fail', env=env)
        self.assertEqual(outcome['status'], 'failed')

        # 2. Signature TypeError falls back to list(args) and still converts JavaObject to str.
        invoke_calls.clear()
        fallback_installer = androidUpdater._ReflectiveApkInstaller(
            FakeClass('signature_fallback'), 'Context', 'String', caster=lambda _cls, obj: obj
        )
        self.assertEqual(fallback_installer.installApk('act', str(apk), 'req-p', 'state'), 'permission_required')
        self.assertEqual(len(invoke_calls), 2)

        # 3. Real JVM InvocationTargetException must NOT invoke installApk a second time.
        invoke_calls.clear()
        error_installer = androidUpdater._ReflectiveApkInstaller(
            FakeClass('java_error'), 'Context', 'String', caster=lambda _cls, obj: obj
        )
        with self.assertRaises(FakeJvmException):
            error_installer.installApk('act', str(apk), 'req-e', 'state')
        self.assertEqual(len(invoke_calls), 1)


class VersionComparisonTest(unittest.TestCase):
    def test_compare_stable_and_dev_versions(self):
        self.assertEqual(parse_version('v1.2.3'), ((1, 2, 3), True, None))
        self.assertEqual(parse_version('v0.5.3-pre-build2'), ((0, 5, 3), False, 2))
        self.assertEqual(parse_version('v0.5.3-dev-test-build10'), ((0, 5, 3), False, 10))
        self.assertIsNone(parse_version('not-a-version'))

        # A, B, C ordering
        self.assertEqual(compare_versions('v2.0.0', 'v1.9.9'), 1)
        self.assertEqual(compare_versions('v0.10.0', 'v0.5.9'), 1)
        self.assertEqual(compare_versions('v0.5.3', 'v0.5.2'), 1)
        self.assertEqual(compare_versions('v0.5.2', 'v0.5.2'), 0)
        self.assertEqual(compare_versions('v0.5.1', 'v0.5.2'), -1)

        # Same A.B.C: stable > DEV
        self.assertEqual(compare_versions('v0.5.3', 'v0.5.3-dev-build99'), 1)
        self.assertEqual(compare_versions('v0.5.3', 'v0.5.3-dev-test-build0'), 1)
        self.assertEqual(compare_versions('v0.5.3-pre-build5', 'v0.5.3'), -1)

        # Higher A.B.C DEV > lower A.B.C stable
        self.assertEqual(compare_versions('v0.5.3-dev-test-build0', 'v0.5.2'), 1)
        self.assertEqual(compare_versions('v0.5.2', 'v0.5.3-dev-test-build0'), -1)

        # Same A.B.C, both DEV: compare n numerically
        self.assertEqual(compare_versions('v0.5.3-dev-build10', 'v0.5.3-dev-build2'), 1)
        self.assertEqual(compare_versions('v0.5.3-pre-build3', 'v0.5.3-dev-test-build2'), 1)
        self.assertEqual(compare_versions('v0.5.3-pre-build2', 'v0.5.3-dev-test-build2'), 0)
        self.assertEqual(compare_versions('v0.5.3-dev-build0', 'v0.5.3-dev-build1'), -1)

        # is_newer_version helper
        self.assertTrue(is_newer_version('v0.5.3', 'v0.5.3-dev-test-build5'))
        self.assertTrue(is_newer_version('v0.5.3-pre-build6', 'v0.5.3-dev-test-build5'))
        self.assertFalse(is_newer_version('v0.5.2', 'v0.5.3-dev-test-build0'))
        self.assertFalse(is_newer_version('v0.5.3-dev-build5', 'v0.5.3-dev-test-build5'))
        self.assertFalse(is_newer_version('v0.5.3-dev-build9', 'v0.5.3'))
        self.assertTrue(is_newer_version('v0.5.2', ''))
