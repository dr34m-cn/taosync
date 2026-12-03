import hashlib
import io
import json
import logging
import os
import re
import runpy
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tornado.testing import AsyncHTTPTestCase
from tornado.web import Application

import main as app_main
from apiServer.trust_manifest import artifact_filename, encode_manifest
from common import LNG, commonService, config, dataPaths
from controller.updateController import OnlineUpdate, ProgramUpload, UpdateCheck, UpdateInfo
from service.storage import localAccess
from service.storage.drivers.local import LocalDriver
from service.system import httpsListener, logJobService, onStart, programUpdate as update, updateLauncher

REPO_ROOT = Path(__file__).resolve().parents[1]
PKG_SCRIPT = runpy.run_path(str(REPO_ROOT / 'scripts' / 'build-openwrt-pkg.py'))
CHECKSUM_SCRIPT = runpy.run_path(str(REPO_ROOT / 'scripts' / 'release-checksums.py'))


class DataPathsTest(unittest.TestCase):
    def setUp(self):
        self.prev_config = config.sysConfig
        self.prev_lang = LNG.sysLanguage
        config.sysConfig = None
        LNG.sysLanguage = None
        self.addCleanup(self._restore_globals)

    def _close_file_handlers(self):
        logger = logging.getLogger()
        for handler in list(logger.handlers):
            if getattr(handler, '_taosync_file_handler', False):
                logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass

    def _restore_globals(self):
        config.sysConfig = self.prev_config
        LNG.sysLanguage = self.prev_lang
        self._close_file_handlers()

    def test_default_and_custom_data_dir_resolution(self):
        for raw in (None, '', '   ', 'DEFAULT', 'default', ' Default '):
            env = {} if raw is None else {'TAO_DATA_DIR': raw}
            self.assertTrue(dataPaths.is_default_data_dir(env))
            self.assertEqual(dataPaths.data_dir(env), Path('data'))
            self.assertEqual(dataPaths.data_path('config.ini', env=env), Path('data') / 'config.ini')

        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / 'custom-data'
            env = {'TAO_DATA_DIR': str(custom)}
            self.assertFalse(dataPaths.is_default_data_dir(env))
            self.assertEqual(dataPaths.data_dir(env), custom.resolve())
            self.assertEqual(dataPaths.data_path('taoSync.db', env=env), custom.resolve() / 'taoSync.db')

    def test_custom_data_dir_isolates_config_lang_logs_https_and_local_protection(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.addCleanup(self._close_file_handlers)
        custom_data = root / 'mnt' / 'sda1' / 'taosync'
        public_dir = root / 'mnt' / 'sda1' / 'photos'
        public_dir.mkdir(parents=True)
        (public_dir / 'sample.txt').write_text('ok', encoding='utf-8')
        work_dir = root / 'empty-cwd'
        work_dir.mkdir()
        orig_cwd = os.getcwd()
        os.chdir(work_dir)
        self.addCleanup(os.chdir, orig_cwd)

        with patch.dict(os.environ, {'TAO_DATA_DIR': str(custom_data)}, clear=False):
            os.makedirs(dataPaths.data_dir(), exist_ok=True)
            os.makedirs(dataPaths.data_path('log'), exist_ok=True)

            cfg = config.getConfig()
            self.assertEqual(Path(cfg['db']['dbname']).resolve(), (custom_data / 'taoSync.db').resolve())
            self.assertTrue((custom_data / 'secret.key').is_file())
            self.assertFalse((work_dir / 'data').exists())

            config.updateSettings({'timeout': 24})
            self.assertTrue((custom_data / 'config.ini').is_file())
            self.assertIn('timeout = 24', (custom_data / 'config.ini').read_text(encoding='utf-8'))

            LNG.language('en')
            self.assertEqual((custom_data / 'language.txt').read_text(encoding='utf-8'), 'en')

            commonService.setLogger()
            log_files = list((custom_data / 'log').glob('sys_*.log'))
            self.assertEqual(len(log_files), 1)
            stale = custom_data / 'log' / 'sys_2000-01-01.log'
            stale.write_text('old', encoding='utf-8')
            logJobService.logClearJob()
            self.assertFalse(stale.exists())

            listener = httpsListener.HttpsListener(Application([]))
            self.assertEqual(listener.path.resolve(), (custom_data / 'https.pem').resolve())

            self.assertIn(custom_data.resolve(), [p.resolve() for p in localAccess.protected_paths()])
            driver = LocalDriver({'root_path': str(root / 'mnt' / 'sda1')})
            names = [entry['name'] for entry in driver.list('/')]
            self.assertEqual(names, ['photos'])
            with self.assertRaises(ValueError):
                driver.list('/taosync')


class OpenWrtUpdateModeTest(AsyncHTTPTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(
            os.environ,
            {
                'TAO_RUNTIME': 'openwrt',
                'TAO_UPDATE_CHANNEL': str(self.root),
                'TAO_UPDATE_DIR': str(self.root / 'slots'),
            },
            clear=False,
        ))
        self.enterContext(patch.object(update.sys, 'frozen', True, create=True))
        self.enterContext(patch.object(update, 'current_version', return_value='v0.5.4'))
        self.enterContext(patch.object(update, 'platform_target', return_value='openwrt-arm64'))
        self.mirrors = self.enterContext(patch.object(
            update,
            'fetch_manifest_bytes',
            return_value=encode_manifest([('v0.5.5', 'linux-amd64', 'a' * 64)], version='v0.5.5'),
        ))
        self.enterContext(patch.object(UpdateInfo, 'authenticated_user', return_value={'id': 1, 'userName': 'admin'}))
        self.enterContext(patch.object(UpdateCheck, 'authenticated_user', return_value={'id': 1, 'userName': 'admin'}))
        self.enterContext(patch.object(OnlineUpdate, 'authenticated_user', return_value={'id': 1, 'userName': 'admin'}))
        self.enterContext(patch.object(ProgramUpload, 'authenticated', return_value=True))
        super().setUp()

    def get_app(self):
        return Application([
            ('/update', UpdateInfo),
            ('/update/check', UpdateCheck),
            ('/update/online', OnlineUpdate),
            ('/update/upload', ProgramUpload),
        ], restart_for_update=Mock())

    def test_openwrt_disables_online_and_manual_updates_but_keeps_version_check(self):
        self.assertTrue(update.is_openwrt())
        self.assertFalse(update.supported())
        self.assertFalse(update.android_supported())
        self.assertFalse(update.online_supported())

        info_res = self.fetch('/update')
        self.assertEqual(info_res.code, 200)
        info = json.loads(info_res.body)['data']
        self.assertEqual(info['mode'], 'openwrt')
        self.assertEqual(info['target'], 'openwrt-arm64')
        self.assertFalse(info['supported'])
        self.assertFalse(info['onlineSupported'])
        self.assertFalse(info['manualSupported'])

        check_res = self.fetch('/update/check')
        self.assertEqual(check_res.code, 200)
        self.assertEqual(json.loads(check_res.body)['data'], {
            'currentVersion': 'v0.5.4',
            'latestVersion': 'v0.5.5',
            'hasUpdate': True,
            'checked': True,
        })

        online_res = self.fetch(
            '/update/online',
            method='POST',
            headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/json'},
            body=json.dumps({'version': 'latest', 'source': 'auto'}),
        )
        self.assertEqual(online_res.code, 409)

        upload_res = self.fetch(
            '/update/upload',
            method='POST',
            headers={'X-TaoSync-Update': '1', 'Content-Type': 'application/octet-stream'},
            body=b'fake-payload',
        )
        self.assertEqual(upload_res.code, 409)


class MainRuntimeFlagsTest(unittest.TestCase):
    def test_supervisor_skip_rules_and_version_flag(self):
        with patch.object(app_main.sys, 'frozen', True, create=True), \
                patch.dict(os.environ, {'TAO_NO_SUPERVISOR': '', 'TAO_RUNTIME': ''}, clear=False), \
                patch.object(update, 'platform_target', return_value='linux-amd64'):
            self.assertTrue(app_main._should_supervise([]))
            self.assertFalse(app_main._should_supervise([updateLauncher.WORKER]))

        with patch.object(app_main.sys, 'frozen', True, create=True), \
                patch.dict(os.environ, {'TAO_NO_SUPERVISOR': '1', 'TAO_RUNTIME': ''}, clear=False), \
                patch.object(update, 'platform_target', return_value='linux-amd64'):
            self.assertFalse(app_main._should_supervise([]))

        with patch.object(app_main.sys, 'frozen', True, create=True), \
                patch.dict(os.environ, {'TAO_NO_SUPERVISOR': '', 'TAO_RUNTIME': 'openwrt'}, clear=False):
            self.assertFalse(app_main._should_supervise([]))

        out = io.StringIO()
        with patch.object(sys, 'stdout', out), \
                patch.object(update, 'current_version', return_value='v0.5.4'), \
                patch.object(update, 'platform_target', return_value='openwrt-arm64'):
            self.assertEqual(app_main._handle_cli_flags(['--version']), 0)
        self.assertEqual(out.getvalue().strip(), 'taoSync v0.5.4 (openwrt-arm64)')


class OpenWrtPackagingTest(unittest.TestCase):
    def test_po2lmo_roundtrip_and_covers_all_luci_strings(self):
        po_path = REPO_ROOT / 'openwrt' / 'luci-app-taosync' / 'po' / 'zh_Hans' / 'taosync.po'
        js_path = REPO_ROOT / 'openwrt' / 'luci-app-taosync' / 'htdocs' / 'luci-static' / 'resources' / 'view' / 'taosync' / 'config.js'
        po_text = po_path.read_text(encoding='utf-8')
        js_text = js_path.read_text(encoding='utf-8')

        parsed = dict(PKG_SCRIPT['parse_po'](po_text))
        lmo_bytes = PKG_SCRIPT['compile_po_to_lmo'](po_text)
        decoded = PKG_SCRIPT['decode_lmo'](lmo_bytes)
        sfh_hash = PKG_SCRIPT['sfh_hash']

        js_keys = set(re.findall(r"_\('([^']+)'\)", js_text))
        self.assertTrue(js_keys)
        for key in js_keys:
            self.assertIn(key, parsed, f'Missing zh_Hans translation for LuCI string: {key!r}')
            if parsed[key] != key:
                key_id = sfh_hash(key.encode('utf-8'))
                self.assertEqual(decoded.get(key_id), parsed[key].encode('utf-8'))

    def test_opkg_version_formatting_keeps_dev_below_stable(self):
        fmt = PKG_SCRIPT['format_opkg_version']
        self.assertEqual(fmt('v0.5.4'), '0.5.4-1')
        self.assertEqual(fmt('v0.5.4-dev-build1'), '0.5.4~dev.build1-1')
        self.assertEqual(fmt('v0.5.4-dev-test-build0'), '0.5.4~dev.test.build0-1')
        self.assertIn('~', fmt('v0.5.4-pre-build2'))

    def test_build_openwrt_bundle_and_release_checksums(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_dist = root / 'dist-onedir' / 'taoSync'
            (fake_dist / '_internal' / 'front').mkdir(parents=True)
            (fake_dist / 'taoSync').write_bytes(b'\x7fELFfake-openwrt-binary')
            (fake_dist / '_internal' / 'ld-musl-aarch64.so.1').write_bytes(b'\x7fELFmusl')
            (fake_dist / '_internal' / 'build-target.txt').write_text('openwrt-arm64', encoding='utf-8')
            (fake_dist / '_internal' / 'front' / 'index.html').write_text('<html></html>', encoding='utf-8')

            out_dir = root / 'release'
            bundle = out_dir / 'taoSync-v0.5.4-openwrt-arm64.tar.gz'
            PKG_SCRIPT['build_openwrt_bundle'](fake_dist, 'v0.5.4', 'arm64', bundle)
            self.assertTrue(bundle.is_file())

            with tarfile.open(bundle, 'r:gz') as outer:
                ipk_names = outer.getnames()
                self.assertEqual(
                    ipk_names,
                    [
                        'taosync_0.5.4-1_all.ipk',
                        'luci-app-taosync_0.5.4-1_all.ipk',
                        'luci-i18n-taosync-zh-cn_0.5.4-1_all.ipk',
                    ],
                )
                core_bytes = outer.extractfile('taosync_0.5.4-1_all.ipk').read()
                luci_bytes = outer.extractfile('luci-app-taosync_0.5.4-1_all.ipk').read()
                i18n_bytes = outer.extractfile('luci-i18n-taosync-zh-cn_0.5.4-1_all.ipk').read()

            # Inspect core IPK structure
            with tarfile.open(fileobj=io.BytesIO(core_bytes), mode='r:gz') as ipk:
                self.assertEqual(
                    set(ipk.getnames()),
                    {'./debian-binary', './control.tar.gz', './data.tar.gz'},
                )
                self.assertEqual(ipk.extractfile('./debian-binary').read(), b'2.0\n')
                ctrl_raw = ipk.extractfile('./control.tar.gz').read()
                data_raw = ipk.extractfile('./data.tar.gz').read()

            with tarfile.open(fileobj=io.BytesIO(ctrl_raw), mode='r:gz') as ctrl:
                self.assertEqual(ctrl.extractfile('./conffiles').read(), b'/etc/config/taosync\n')
                preinst = ctrl.extractfile('./preinst').read().decode('utf-8')
                self.assertIn('aarch64|arm64', preinst)
                self.assertNotIn('\r', preinst)
                control_txt = ctrl.extractfile('./control').read().decode('utf-8')
                self.assertIn('Package: taosync\n', control_txt)
                self.assertIn('Version: 0.5.4-1\n', control_txt)
                self.assertIn('Architecture: all\n', control_txt)

            with tarfile.open(fileobj=io.BytesIO(data_raw), mode='r:gz') as data:
                members = {m.name: m for m in data.getmembers()}
                self.assertIn('./usr/lib/taosync/taoSync', members)
                self.assertIn('./usr/lib/taosync/_internal/ld-musl-aarch64.so.1', members)
                self.assertIn('./usr/bin/taosync', members)
                self.assertIn('./etc/config/taosync', members)
                self.assertIn('./etc/init.d/taosync', members)
                self.assertEqual(members['./usr/bin/taosync'].mode, 0o755)
                self.assertEqual(members['./etc/init.d/taosync'].mode, 0o755)
                self.assertEqual(members['./usr/lib/taosync/taoSync'].mode, 0o755)
                init_body = data.extractfile('./etc/init.d/taosync').read()
                self.assertNotIn(b'\r', init_body)
                self.assertIn(b'TAO_DATA_DIR="$data_dir"', init_body)
                self.assertIn(b'TAO_RUNTIME="openwrt"', init_body)
                self.assertIn(b'TAO_NO_SUPERVISOR="1"', init_body)

            # Inspect LuCI IPK JSON validity and cache scripts
            with tarfile.open(fileobj=io.BytesIO(luci_bytes), mode='r:gz') as ipk:
                data_raw = ipk.extractfile('./data.tar.gz').read()
                ctrl_raw = ipk.extractfile('./control.tar.gz').read()
            with tarfile.open(fileobj=io.BytesIO(ctrl_raw), mode='r:gz') as ctrl:
                self.assertIn('Depends: taosync\n', ctrl.extractfile('./control').read().decode('utf-8'))
                self.assertIn('rpcd reload', ctrl.extractfile('./postinst').read().decode('utf-8'))
            with tarfile.open(fileobj=io.BytesIO(data_raw), mode='r:gz') as data:
                menu = json.loads(data.extractfile('./usr/share/luci/menu.d/luci-app-taosync.json').read().decode('utf-8'))
                acl = json.loads(data.extractfile('./usr/share/rpcd/acl.d/luci-app-taosync.json').read().decode('utf-8'))
                self.assertIn('admin/services/taosync', menu)
                self.assertIn('luci-app-taosync', acl)

            # Inspect i18n IPK LMO catalog
            with tarfile.open(fileobj=io.BytesIO(i18n_bytes), mode='r:gz') as ipk:
                data_raw = ipk.extractfile('./data.tar.gz').read()
            with tarfile.open(fileobj=io.BytesIO(data_raw), mode='r:gz') as data:
                lmo = data.extractfile('./usr/lib/lua/luci/i18n/taosync.zh-cn.lmo').read()
                decoded = PKG_SCRIPT['decode_lmo'](lmo)
                self.assertEqual(
                    decoded[PKG_SCRIPT['sfh_hash'](b'Open Web Interface')],
                    '打开 Web 界面'.encode('utf-8'),
                )

            # Release checksums and trust manifest compatibility
            expected_sha = hashlib.sha256(bundle.read_bytes()).hexdigest()
            self.assertEqual(
                list(CHECKSUM_SCRIPT['manifest'](out_dir, 'v0.5.4', include_apk=True)),
                [(expected_sha, 'openwrt-arm64')],
            )
            self.assertEqual(artifact_filename('v0.5.4', 'openwrt-arm64'), 'taoSync-v0.5.4-openwrt-arm64.tar.gz')

    def test_build_workflow_wires_openwrt_targets_and_publishers(self):
        import yaml

        workflow = yaml.safe_load((REPO_ROOT / '.github' / 'workflows' / 'build.yml').read_text(encoding='utf-8'))
        jobs = workflow['jobs']
        self.assertIn('build-openwrt', jobs)
        self.assertIn('OPENWRT_TARGETS', jobs['get-version']['outputs'])
        for publisher in ('create-release', 'publish-r2', 'publish-cnb'):
            self.assertIn('build-openwrt', jobs[publisher]['needs'])
        version_script = jobs['get-version']['steps'][1]['run']
        self.assertEqual(jobs['build-openwrt']['runs-on'], '${{ matrix.os }}')
        self.assertIn('"arch":"amd64","docker_platform":"linux/amd64","os":"ubuntu-latest","use_qemu":false', version_script)
        self.assertIn('"arch":"arm64","docker_platform":"linux/arm64","os":"ubuntu-24.04-arm","use_qemu":false', version_script)
        self.assertIn('"arch":"arm-v7"', version_script)
        self.assertIn('"arch":"386"', version_script)
        self.assertIn('"arch":"arm-v6"', version_script)
