import base64
import gzip
import hashlib
import importlib.util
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
from common import LNG, commonService, config, dataPaths, sqlInit
from controller.updateController import OnlineUpdate, ProgramUpload, UpdateCheck, UpdateInfo
from mapper import userMapper
from service.storage import localAccess
from service.storage.drivers.local import LocalDriver
from service.system import httpsListener, logJobService, onStart, programUpdate as update, updateLauncher, userService

REPO_ROOT = Path(__file__).resolve().parents[1]
PKG_SCRIPT = runpy.run_path(str(REPO_ROOT / 'scripts' / 'build-openwrt-pkg.py'))
CHECKSUM_SCRIPT = runpy.run_path(str(REPO_ROOT / 'scripts' / 'release-checksums.py'))
R2_SCRIPT = runpy.run_path(str(REPO_ROOT / 'scripts' / 'publish-r2.py'))


def _load_feed_module():
    spec = importlib.util.spec_from_file_location('publish_openwrt_feed', REPO_ROOT / 'scripts' / 'publish-openwrt-feed.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FEED_MOD = _load_feed_module()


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

    def test_luci_and_desktop_use_shared_file_and_preserve_other_sections(self):
        from common import config, openwrtConfig
        from service.system import desktopConfig

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'TAO_DATA_DIR': tmp}):
            path = Path(tmp) / 'config.ini'
            path.write_text('[desktop]\ntheme=dark\n[tao]\ntask_timeout=9\nexpires=0\npassword=private\n', encoding='utf-8')
            self.assertEqual(openwrtConfig.read_settings(), {
                'task_timeout': '9', 'expires': '1', 'passwordConfigured': True,
            })
            self.assertEqual(config.getConfig()['server']['expires'], 1)
            openwrtConfig.write_settings({'task_timeout': '18', 'port': '8040', 'tz': 'Asia/Shanghai'})
            self.assertEqual(desktopConfig.load_server_settings()['values']['port'], 8040)
            self.assertEqual(desktopConfig.load_desktop_prefs()['theme'], 'dark')
            config.updateSettings({'task_save': 5})
            self.assertEqual(openwrtConfig.read_settings()['task_timeout'], '18')
            self.assertEqual(openwrtConfig.read_settings()['task_save'], '5')
            self.assertEqual(openwrtConfig.read_settings()['tz'], 'Asia/Shanghai')
            self.assertNotIn('private', str(openwrtConfig.read_settings()))
            with self.assertRaises(ValueError):
                openwrtConfig.write_settings({'expires': '0', 'port': '8041'})
            self.assertEqual(openwrtConfig.read_settings()['port'], '8040')

            # Lowercase IANA timezones canonicalize cleanly; whitespace/invalid rejected.
            openwrtConfig.write_settings({'tz': 'asia/shanghai'})
            self.assertEqual(openwrtConfig.read_settings()['tz'], 'Asia/Shanghai')
            openwrtConfig.write_settings({'tz': 'utc'})
            self.assertEqual(openwrtConfig.read_settings()['tz'], 'UTC')
            for bad_tz in ('Asia/Shanghai ', ' UTC', 'Mars/Phobos', 'CST-8', ''):
                with self.assertRaises(ValueError):
                    openwrtConfig.write_settings({'tz': bad_tz})

            # Unvalidated/POSIX tz manually written into config.ini is ignored on read.
            path.write_text('[tao]\nport=8040\ntz=CST-8\n', encoding='utf-8')
            self.assertNotIn('tz', openwrtConfig.read_settings())

            # HTTP port cannot match an enabled HTTPS port, while disabled HTTPS does not block.
            pem_path = Path(tmp) / 'https.pem'
            pem_path.write_bytes(b'# TaoSync: HTTPS port 8045\n-----BEGIN CERTIFICATE-----\nfake\n')
            self.assertEqual(openwrtConfig.read_settings()['httpsPort'], '8045')
            with self.assertRaisesRegex(ValueError, 'port_conflict_https'):
                openwrtConfig.write_settings({'port': '8045'})
            pem_path.write_bytes(b'# TaoSync: HTTPS port 8045\n# TaoSync: HTTPS disabled\n-----BEGIN CERTIFICATE-----\nfake\n')
            self.assertNotIn('httpsPort', openwrtConfig.read_settings())
            openwrtConfig.write_settings({'port': '8045'})
            self.assertEqual(openwrtConfig.read_settings()['port'], '8045')

    def test_logger_and_cleanup_honor_iana_tz_env(self):
        import datetime
        from zoneinfo import ZoneInfo
        from common import commonService
        from service.system import logJobService

        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / 'log'
            log_dir.mkdir(parents=True)
            try:
                with patch.dict(os.environ, {'TAO_DATA_DIR': tmp, 'TZ': 'Pacific/Kiritimati'}, clear=False):
                    config.sysConfig = None
                    expected_date = datetime.datetime.now(ZoneInfo('Pacific/Kiritimati')).strftime('%Y-%m-%d')
                    commonService.setLogger()
                    file_handlers = [
                        h for h in logging.getLogger().handlers
                        if getattr(h, '_taosync_file_handler', False)
                    ]
                    self.assertEqual(len(file_handlers), 1)
                    self.assertEqual(Path(file_handlers[0].baseFilename).name, f'sys_{expected_date}.log')
                    record = logging.LogRecord('test', logging.INFO, __file__, 1, 'tz-check', (), None)
                    record.created = 1700000000.0
                    formatted = file_handlers[0].formatter.formatTime(record, '%Y-%m-%d %H:%M:%S')
                    expected_ts = datetime.datetime.fromtimestamp(
                        1700000000.0, ZoneInfo('Pacific/Kiritimati')
                    ).strftime('%Y-%m-%d %H:%M:%S')
                    self.assertEqual(formatted, expected_ts)

                    # Current timezone's log file must survive logClearJob(log_save=1).
                    stale = log_dir / 'sys_2000-01-01.log'
                    stale.write_text('old\n', encoding='utf-8')
                    config.getConfig()['server']['log_save'] = 1
                    config.getConfig()['server']['task_save'] = 0
                    logJobService.logClearJob()
                    self.assertTrue((log_dir / f'sys_{expected_date}.log').exists())
                    self.assertFalse(stale.exists())
            finally:
                self._close_file_handlers()

    def test_scheduler_timezone_omits_local_and_invalid_values(self):
        import types
        from zoneinfo import ZoneInfo
        from controller import jobController

        with patch.object(jobController.jobClient, '_scheduler', None, create=True):
            with patch.object(jobController, 'get_localzone', return_value=types.SimpleNamespace(key='local')):
                self.assertIsNone(jobController._resolve_scheduler_timezone())
            with patch.object(jobController, 'get_localzone', return_value=types.SimpleNamespace(key=None)):
                self.assertIsNone(jobController._resolve_scheduler_timezone())
            with patch.object(jobController, 'get_localzone', return_value=None):
                self.assertIsNone(jobController._resolve_scheduler_timezone())
            with patch.object(jobController, 'get_localzone', return_value=ZoneInfo('Asia/Shanghai')):
                self.assertEqual(jobController._resolve_scheduler_timezone(), 'Asia/Shanghai')

        fake_sched = types.SimpleNamespace(timezone=ZoneInfo('UTC'))
        with patch.object(jobController.jobClient, '_scheduler', fake_sched, create=True):
            self.assertEqual(jobController._resolve_scheduler_timezone(), 'UTC')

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

    def test_reset_password_cli_flag(self):
        prev_config = config.sysConfig
        prev_lang = LNG.sysLanguage
        prev_users = dict(userMapper.users)

        def _restore():
            config.sysConfig = prev_config
            LNG.sysLanguage = prev_lang
            userMapper.users.clear()
            userMapper.users.update(prev_users)
            userService.clearPwdErrors()

        self.addCleanup(_restore)

        with tempfile.TemporaryDirectory() as tmp:
            custom_dir = Path(tmp) / 'taosync-data'
            custom_dir.mkdir(parents=True)
            with patch.dict(os.environ, {'TAO_DATA_DIR': str(custom_dir)}, clear=False):
                config.sysConfig = None
                LNG.sysLanguage = None
                userMapper.users.clear()

                # Uninitialized directory returns db_not_found without creating an empty database
                out = io.StringIO()
                with patch.object(sys, 'stdout', out):
                    rc = app_main._handle_cli_flags(['--reset-password'])
                self.assertEqual(rc, 1)
                payload = json.loads(out.getvalue())
                self.assertFalse(payload['ok'])
                self.assertEqual(payload['code'], 'db_not_found')
                self.assertFalse((custom_dir / 'taoSync.db').exists())
                self.assertFalse((custom_dir / 'secret.key').exists())

                # Initialize database with a known password
                with patch.dict(os.environ, {'TAO_PASSWORD': 'InitialPass1'}, clear=False):
                    config.sysConfig = None
                    sqlInit.init_sql()
                self.assertTrue((custom_dir / 'taoSync.db').is_file())

                # Reset to random password
                out = io.StringIO()
                with patch.object(sys, 'stdout', out):
                    rc = app_main._handle_cli_flags(['--reset-password'])
                self.assertEqual(rc, 0)
                payload = json.loads(out.getvalue())
                self.assertTrue(payload['ok'])
                self.assertEqual(payload['userName'], 'admin')
                self.assertTrue(payload['generated'])
                self.assertEqual(len(payload['password']), 8)
                userMapper.users.clear()
                self.assertEqual(userService.checkPwd(None, payload['password'], 'admin')['userName'], 'admin')

                # Reset to custom password via stdin (trims trailing newline and outer spaces)
                out = io.StringIO()
                with patch.object(sys, 'stdout', out), patch.object(sys, 'stdin', io.StringIO('  OpenWrt#2026  \n')):
                    rc = app_main._handle_cli_flags(['--reset-password', '--password-stdin'])
                self.assertEqual(rc, 0)
                payload = json.loads(out.getvalue())
                self.assertTrue(payload['ok'])
                self.assertFalse(payload['generated'])
                self.assertEqual(payload['password'], 'OpenWrt#2026')
                userMapper.users.clear()
                self.assertEqual(userService.checkPwd(None, 'OpenWrt#2026', 'admin')['userName'], 'admin')

                # Blank stdin falls back to random generated password
                out = io.StringIO()
                with patch.object(sys, 'stdout', out), patch.object(sys, 'stdin', io.StringIO('   \n')):
                    rc = app_main._handle_cli_flags(['--reset-password', '--password-stdin'])
                self.assertEqual(rc, 0)
                payload = json.loads(out.getvalue())
                self.assertTrue(payload['ok'])
                self.assertTrue(payload['generated'])
                generated_pwd = payload['password']

                # Control character in password is rejected without overwriting existing password
                out = io.StringIO()
                with patch.object(sys, 'stdout', out), patch.object(sys, 'stdin', io.StringIO('bad\tpass\n')):
                    rc = app_main._handle_cli_flags(['--reset-password', '--password-stdin'])
                self.assertEqual(rc, 1)
                payload = json.loads(out.getvalue())
                self.assertFalse(payload['ok'])
                self.assertEqual(payload['code'], 'invalid_password')
                userMapper.users.clear()
                self.assertEqual(userService.checkPwd(None, generated_pwd, 'admin')['userName'], 'admin')


class OpenWrtPackagingTest(unittest.TestCase):
    def test_po2lmo_roundtrip_and_covers_all_luci_strings(self):
        luci_root = REPO_ROOT / 'openwrt' / 'luci-app-taosync'
        pot_text = (luci_root / 'po' / 'templates' / 'taosync.pot').read_text(encoding='utf-8')
        po_text = (luci_root / 'po' / 'zh_Hans' / 'taosync.po').read_text(encoding='utf-8')
        view_dir = luci_root / 'htdocs' / 'luci-static' / 'resources' / 'view' / 'taosync'
        menu_data = json.loads((luci_root / 'root' / 'usr' / 'share' / 'luci' / 'menu.d' / 'luci-app-taosync.json').read_text(encoding='utf-8'))

        pot_keys = set(re.findall(r'^msgid "(.+)"$', pot_text, flags=re.MULTILINE))
        parsed = dict(PKG_SCRIPT['parse_po'](po_text))
        lmo_bytes = PKG_SCRIPT['compile_po_to_lmo'](po_text)
        decoded = PKG_SCRIPT['decode_lmo'](lmo_bytes)
        sfh_hash = PKG_SCRIPT['sfh_hash']

        ui_keys = {entry['title'] for entry in menu_data.values() if isinstance(entry, dict) and entry.get('title')}
        js_files = sorted(view_dir.glob('*.js'))
        self.assertGreaterEqual(len(js_files), 2)
        for js_file in js_files:
            ui_keys.update(re.findall(r"_\('([^']+)'\)", js_file.read_text(encoding='utf-8')))

        self.assertTrue(ui_keys)
        for key in ui_keys:
            self.assertIn(key, pot_keys, f'Missing template entry in taosync.pot for LuCI string: {key!r}')
            self.assertIn(key, parsed, f'Missing zh_Hans translation for LuCI string: {key!r}')
            if parsed[key] != key:
                key_id = sfh_hash(key.encode('utf-8'))
                self.assertEqual(decoded.get(key_id), parsed[key].encode('utf-8'))

    def test_opkg_version_formatting_keeps_dev_below_stable(self):
        fmt = PKG_SCRIPT['format_opkg_version']
        self.assertEqual(fmt('v0.5.4'), 'v0.5.4')
        self.assertEqual(fmt('V0.5.4'), 'v0.5.4')
        self.assertEqual(fmt('0.5.4'), 'v0.5.4')
        self.assertEqual(fmt('v0.5.4-dev-build1'), 'v0.5.4~1')
        self.assertEqual(fmt('v0.5.4-dev-build10'), 'v0.5.4~10')
        self.assertEqual(fmt('v0.5.5-dev-test-build6'), 'v0.5.5~6')
        self.assertEqual(fmt('v0.5.5-dev-build7'), 'v0.5.5~7')
        self.assertEqual(fmt('v0.5.4-dev-test-build0'), 'v0.5.4~0')
        self.assertEqual(fmt('v0.5.4-pre-build2'), 'v0.5.4~2')
        with self.assertRaises(ValueError):
            fmt('v0.5.4-dev')

        # Verify opkg Debian-style verrevcmp monotonicity across legacy, dev-test, dev, and stable.
        def _order(ch):
            if ch == '~':
                return -1
            if ch == '':
                return 0
            if ch.isalpha():
                return ord(ch)
            return ord(ch) + 256

        def _verrevcmp(a, b):
            i = j = 0
            while i < len(a) or j < len(b):
                while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
                    ac = _order(a[i]) if i < len(a) and not a[i].isdigit() else 0
                    bc = _order(b[j]) if j < len(b) and not b[j].isdigit() else 0
                    if ac != bc:
                        return -1 if ac < bc else 1
                    if i < len(a) and not a[i].isdigit():
                        i += 1
                    if j < len(b) and not b[j].isdigit():
                        j += 1
                ni = i
                while ni < len(a) and a[ni].isdigit():
                    ni += 1
                nj = j
                while nj < len(b) and b[nj].isdigit():
                    nj += 1
                an = int(a[i:ni] or '0')
                bn = int(b[j:nj] or '0')
                if an != bn:
                    return -1 if an < bn else 1
                i, j = ni, nj
            return 0

        chain = [
            '0.5.5~dev.test.build6-1',
            fmt('v0.5.5-dev-test-build6'),
            fmt('v0.5.5-dev-build7'),
            fmt('v0.5.5-pre-build10'),
            fmt('v0.5.5'),
            fmt('v0.5.6-dev-test-build0'),
            fmt('v0.5.6'),
        ]
        for left, right in zip(chain, chain[1:]):
            self.assertEqual(_verrevcmp(left, right), -1, f'Expected {left} < {right}')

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
                        'taosync_v0.5.4_all.ipk',
                        'luci-app-taosync_v0.5.4_all.ipk',
                        'luci-i18n-taosync-zh-cn_v0.5.4_all.ipk',
                        *[f'taosync-abi-arm64_1_{cpu}.ipk' for cpu in PKG_SCRIPT['OPKG_ARCHITECTURES']['arm64']],
                    ],
                )
                core_bytes = outer.extractfile('taosync_v0.5.4_all.ipk').read()
                luci_bytes = outer.extractfile('luci-app-taosync_v0.5.4_all.ipk').read()
                i18n_bytes = outer.extractfile('luci-i18n-taosync-zh-cn_v0.5.4_all.ipk').read()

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
                postinst = ctrl.extractfile('./postinst').read().decode('utf-8')
                self.assertNotIn('\r', postinst)
                self.assertIn('/etc/init.d/taosync enable', postinst)
                self.assertIn('/etc/init.d/taosync restart', postinst)
                self.assertIn('/etc/init.d/taosync start', postinst)
                control_txt = ctrl.extractfile('./control').read().decode('utf-8')
                self.assertIn('Package: taosync\n', control_txt)
                self.assertIn('Version: v0.5.4\n', control_txt)
                self.assertIn('Architecture: all\n', control_txt)
                self.assertIn('Depends: taosync-abi-arm64\n', control_txt)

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
                self.assertIn(b'reload_service()', init_body)
                self.assertIn(b'clear_config_edits', init_body)
                self.assertIn(b'APPLY_ERROR_MARKER', init_body)
                self.assertIn(b'stop "$@"', init_body)
                self.assertIn(b'procd_set_param file /etc/config/taosync', init_body)
                self.assertIn(b'procd_add_reload_trigger "taosync"', init_body)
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
                luci_members = {m.name: m for m in data.getmembers()}
                menu = json.loads(data.extractfile('./usr/share/luci/menu.d/luci-app-taosync.json').read().decode('utf-8'))
                acl = json.loads(data.extractfile('./usr/share/rpcd/acl.d/luci-app-taosync.json').read().decode('utf-8'))
                view_js = data.extractfile('./www/luci-static/resources/view/taosync/config.js').read().decode('utf-8')
                log_js = data.extractfile('./www/luci-static/resources/view/taosync/log.js').read().decode('utf-8')
                rpcd_script = data.extractfile('./usr/libexec/rpcd/luci.taosync').read().decode('utf-8')
                self.assertIn('admin/services/taosync', menu)
                self.assertIn('admin/services/taosync/config', menu)
                self.assertIn('admin/services/taosync/log', menu)
                self.assertEqual(menu['admin/services/taosync']['action']['type'], 'firstchild')
                self.assertEqual(menu['admin/services/taosync/log']['action']['path'], 'taosync/log')
                self.assertIn('luci-app-taosync', acl)
                self.assertEqual(
                    acl['luci-app-taosync']['read']['ubus']['luci.taosync'],
                    ['getLogs', 'getConfig'],
                )
                self.assertEqual(
                    acl['luci-app-taosync']['write']['ubus']['luci.taosync'],
                    ['resetPassword'],
                )
                self.assertEqual(
                    acl['luci-app-taosync']['write']['file']['/etc/init.d/taosync'],
                    ['exec'],
                )
                self.assertEqual(luci_members['./usr/libexec/rpcd/luci.taosync'].mode, 0o755)
                self.assertNotIn('\r', rpcd_script)
                self.assertIn('handle_get_config', rpcd_script)
                self.assertIn('getLogs', rpcd_script)
                self.assertIn('resetPassword', rpcd_script)
                self.assertIn('--reset-password --password-stdin', rpcd_script)
                self.assertIn("trap '' HUP", rpcd_script)
                self.assertIn('handleSaveApply', view_js)
                self.assertIn("document.addEventListener('uci-applied'", view_js)
                self.assertIn("fs.exec('/etc/init.d/taosync', [action])", view_js)
                self.assertIn("datatype = 'and(uinteger,range(1,65535))'", view_js)
                self.assertIn('httpsPort', view_js)
                self.assertIn('self._map.reset()', view_js)
                self.assertNotIn('••••••••', view_js)
                self.assertIn("method: 'resetPassword'", view_js)
                self.assertIn("method: 'getLogs'", log_js)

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
                self.assertEqual(
                    decoded[PKG_SCRIPT['sfh_hash'](b'Reset Admin Password')],
                    '重置管理员密码'.encode('utf-8'),
                )
                self.assertEqual(
                    decoded[PKG_SCRIPT['sfh_hash'](b'Logs')],
                    '日志'.encode('utf-8'),
                )

            # Release checksums and trust manifest compatibility
            expected_sha = hashlib.sha256(bundle.read_bytes()).hexdigest()
            self.assertEqual(
                list(CHECKSUM_SCRIPT['manifest'](out_dir, 'v0.5.4', include_apk=True)),
                [(expected_sha, 'openwrt-arm64')],
            )
            self.assertEqual(artifact_filename('v0.5.4', 'openwrt-arm64'), 'taoSync-v0.5.4-openwrt-arm64.tar.gz')

    def test_opkg_feed_generation_usign_signing_and_r2_publish(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_dist = root / 'dist-onedir' / 'taoSync'
            (fake_dist / '_internal' / 'front').mkdir(parents=True)
            (fake_dist / 'taoSync').write_bytes(b'\x7fELFfake-openwrt-binary')
            (fake_dist / '_internal' / 'ld-musl-x86_64.so.1').write_bytes(b'\x7fELFmusl')
            (fake_dist / '_internal' / 'build-target.txt').write_text('openwrt-amd64', encoding='utf-8')
            (fake_dist / '_internal' / 'front' / 'index.html').write_text('<html></html>', encoding='utf-8')

            dist_dir = root / 'dist'
            PKG_SCRIPT['build_openwrt_bundle'](fake_dist, 'v0.5.5', 'amd64', dist_dir / 'taoSync-v0.5.5-openwrt-amd64.tar.gz')
            with self.assertRaisesRegex(ValueError, 'Runtime target does not match'):
                PKG_SCRIPT['build_openwrt_bundle'](fake_dist, 'v0.5.5', 'arm64', dist_dir / 'wrong.tar.gz')
            (fake_dist / '_internal' / 'build-target.txt').unlink()
            with self.assertRaisesRegex(ValueError, 'Runtime target does not match'):
                PKG_SCRIPT['build_openwrt_bundle'](fake_dist, 'v0.5.5', 'amd64', dist_dir / 'missing.tar.gz')
            (fake_dist / '_internal' / 'build-target.txt').write_text('openwrt-arm64', encoding='utf-8')
            (fake_dist / '_internal' / 'ld-musl-x86_64.so.1').rename(fake_dist / '_internal' / 'ld-musl-aarch64.so.1')
            PKG_SCRIPT['build_openwrt_bundle'](fake_dist, 'v0.5.5', 'arm64', dist_dir / 'taoSync-v0.5.5-openwrt-arm64.tar.gz')

            # Generate OpenWrt usign Ed25519 keypair and verify raw-hex key support too
            pair = FEED_MOD.generate_usign_keypair()
            self.assertEqual(len(pair['keyid']), 16)
            hex_key = FEED_MOD.load_usign_signing_key('ab' * 32)
            self.assertEqual(len(hex_key[2]), 8)

            # Build feed directory locally and validate Packages / Packages.gz / Packages.sig
            feed_dir = root / 'feed-amd64'
            meta = FEED_MOD.build_arch_feed_dir(
                dist_dir / 'taoSync-v0.5.5-openwrt-amd64.tar.gz',
                feed_dir,
                usign_secret=pair['secret_key'],
            )
            self.assertTrue(meta['signed'])
            self.assertEqual(meta['keyid'], pair['keyid'])
            self.assertEqual(
                meta['ipk_files'],
                [
                    'luci-app-taosync_v0.5.5_all.ipk',
                    'luci-i18n-taosync-zh-cn_v0.5.5_all.ipk',
                    'taosync-abi-amd64_1_x86_64.ipk',
                    'taosync_v0.5.5_all.ipk',
                ],
            )
            packages_bytes = (feed_dir / 'Packages').read_bytes()
            self.assertEqual(gzip.decompress((feed_dir / 'Packages.gz').read_bytes()), packages_bytes)
            stanzas = [block for block in packages_bytes.decode('utf-8').strip().split('\n\n') if block.strip()]
            self.assertEqual(len(stanzas), 4)
            for stanza in stanzas:
                fields = {}
                for line in stanza.splitlines():
                    if ':' in line:
                        k, v = line.split(':', 1)
                        fields[k.strip()] = v.strip()
                ipk_file = feed_dir / fields['Filename']
                raw_ipk = ipk_file.read_bytes()
                self.assertEqual(int(fields['Size']), len(raw_ipk))
                self.assertEqual(fields['SHA256sum'], hashlib.sha256(raw_ipk).hexdigest())
                self.assertLess(stanza.index('SHA256sum:'), stanza.index('Description:'))

            # Verify usign binary pubkey (42 bytes) and signature (74 bytes) against uncompressed Packages
            pub_b64 = [l.strip() for l in pair['public_key'].splitlines() if l.strip() and not l.startswith('untrusted')][0]
            sig_b64 = [l.strip() for l in (feed_dir / 'Packages.sig').read_text(encoding='utf-8').splitlines() if l.strip() and not l.startswith('untrusted')][0]
            pub_raw = base64.b64decode(pub_b64)
            sig_raw = base64.b64decode(sig_b64)
            self.assertEqual(len(pub_raw), 42)
            self.assertEqual(len(sig_raw), 74)
            self.assertEqual(pub_raw[:2], b'Ed')
            self.assertEqual(sig_raw[:2], b'Ed')
            self.assertEqual(pub_raw[2:10], sig_raw[2:10])
            self.assertEqual(pub_raw[2:10].hex(), pair['keyid'])
            Ed25519PublicKey.from_public_bytes(pub_raw[10:]).verify(sig_raw[10:], packages_bytes)

            # Test R2 publication order, cache TTLs, public key upload, and obsolete .ipk pruning
            aws_calls = []

            def fake_run_aws(args, env, capture=False):
                aws_calls.append(list(args))
                return ''

            def fake_list_objects(bucket, endpoint, prefix, env):
                return [
                    {'Key': f'{prefix}taosync_v0.5.3_all.ipk'},
                    {'Key': f'{prefix}taosync_v0.5.4_all.ipk'},
                    {'Key': f'{prefix}taosync_v0.5.5_all.ipk'},
                    {'Key': f'{prefix}Packages'},
                    {'Key': f'{prefix}Packages.gz'},
                    {'Key': f'{prefix}Packages.sig'},
                ]

            with patch.object(FEED_MOD._PUBLISH_R2, '_run_aws', side_effect=fake_run_aws), \
                    patch.object(FEED_MOD._PUBLISH_R2, 'list_objects', side_effect=fake_list_objects):
                prefixes = FEED_MOD.publish_openwrt_feed_to_r2(
                    dist_dir,
                    'v0.5.5',
                    endpoint='https://r2.example.com',
                    bucket='my-bucket',
                    access_key_id='ak',
                    secret_access_key='sk',
                    usign_secret=pair['secret_key'],
                )

            self.assertEqual(
                prefixes,
                [
                    'taosync-release/openwrt/stable/amd64/',
                    'taosync-release/openwrt/stable/arm64/',
                ],
            )
            # Public signing keys must be uploaded before any Packages.sig referencing them.
            cp_targets = [cmd[3] for cmd in aws_calls if cmd[:2] == ['s3', 'cp']]
            pub_idx = cp_targets.index('s3://my-bucket/taosync-release/openwrt/taosync.pub')
            key_idx = cp_targets.index(f's3://my-bucket/taosync-release/openwrt/keys/{pair["keyid"]}')
            sig_idx = cp_targets.index('s3://my-bucket/taosync-release/openwrt/stable/amd64/Packages.sig')
            self.assertLess(pub_idx, sig_idx)
            self.assertLess(key_idx, sig_idx)
            self.assertIn('s3://my-bucket/taosync-release/openwrt/stable/amd64/Packages.gz', cp_targets)

            # For each arch, .ipk sync must precede Packages metadata upload.
            sync_calls = [i for i, cmd in enumerate(aws_calls) if cmd[:2] == ['s3', 'sync']]
            self.assertEqual(len(sync_calls), 2)
            self.assertIn('*.ipk', aws_calls[sync_calls[0]])
            self.assertIn('public, max-age=86400', aws_calls[sync_calls[0]])
            first_pkg_cp = next(
                i for i, cmd in enumerate(aws_calls)
                if cmd[:2] == ['s3', 'cp'] and cmd[3].endswith('/stable/amd64/Packages')
            )
            self.assertLess(sync_calls[0], first_pkg_cp)

            # Default keep_versions=2 retains v0.5.5 + v0.5.4 and prunes only v0.5.3.
            rm_targets = [cmd[2] for cmd in aws_calls if cmd[:2] == ['s3', 'rm']]
            self.assertEqual(
                rm_targets,
                [
                    's3://my-bucket/taosync-release/openwrt/stable/amd64/taosync_v0.5.3_all.ipk',
                    's3://my-bucket/taosync-release/openwrt/stable/arm64/taosync_v0.5.3_all.ipk',
                ],
            )

            # Downgrade guard rejects publishing v0.5.5 over live v0.5.6 unless allow_downgrade=True.
            def fake_newer_objects(bucket, endpoint, prefix, env):
                return [{'Key': f'{prefix}taosync_v0.5.6_all.ipk'}]

            aws_calls.clear()
            with patch.object(FEED_MOD._PUBLISH_R2, '_run_aws', side_effect=fake_run_aws), \
                    patch.object(FEED_MOD._PUBLISH_R2, 'list_objects', side_effect=fake_newer_objects):
                with self.assertRaisesRegex(ValueError, 'Refusing to downgrade'):
                    FEED_MOD.publish_openwrt_feed_to_r2(
                        dist_dir,
                        'v0.5.5',
                        endpoint='https://r2.example.com',
                        bucket='my-bucket',
                        access_key_id='ak',
                        secret_access_key='sk',
                        usign_secret=pair['secret_key'],
                    )
                self.assertEqual(aws_calls, [])
                FEED_MOD.publish_openwrt_feed_to_r2(
                    dist_dir,
                    'v0.5.5',
                    endpoint='https://r2.example.com',
                    bucket='my-bucket',
                    access_key_id='ak',
                    secret_access_key='sk',
                    usign_secret=pair['secret_key'],
                    allow_downgrade=True,
                )
                self.assertGreater(len(aws_calls), 0)

            # Dev versions route cleanly into openwrt/dev/<arch>/
            self.assertEqual(
                FEED_MOD.feed_arch_prefix('v0.5.5-dev-test-build4', 'arm64'),
                'taosync-release/openwrt/dev/arm64/',
            )

    def test_r2_release_retention_never_prunes_openwrt_feed(self):
        objects = [
            {'Key': 'taosync-release/v0.5.0/a.tar.gz', 'LastModified': '2026-11-01T00:00:00Z'},
            {'Key': 'taosync-release/v0.5.1/a.tar.gz', 'LastModified': '2026-11-02T00:00:00Z'},
            {'Key': 'taosync-release/v0.5.2/a.tar.gz', 'LastModified': '2026-11-03T00:00:00Z'},
            {'Key': 'taosync-release/v0.5.3/a.tar.gz', 'LastModified': '2026-11-04T00:00:00Z'},
            {'Key': 'taosync-release/openwrt/taosync.pub', 'LastModified': '2026-11-04T00:00:00Z'},
            {'Key': 'taosync-release/openwrt/stable/amd64/Packages.gz', 'LastModified': '2026-11-04T00:00:00Z'},
            {'Key': 'taosync-release/openwrt/dev/arm64/Packages.gz', 'LastModified': '2026-11-04T00:00:00Z'},
        ]
        pruned, present = R2_SCRIPT['select_retention_state'](objects, current_version='v0.5.3')
        self.assertEqual(pruned, ['taosync-release/v0.5.0/'])
        self.assertNotIn('openwrt', present)

    def test_build_workflow_wires_openwrt_targets_and_publishers(self):
        import yaml

        workflow = yaml.safe_load((REPO_ROOT / '.github' / 'workflows' / 'build.yml').read_text(encoding='utf-8'))
        jobs = workflow['jobs']
        self.assertIn('build-openwrt', jobs)
        self.assertIn('OPENWRT_TARGETS', jobs['get-version']['outputs'])
        for publisher in ('publish-r2', 'publish-cnb'):
            self.assertIn('build-openwrt', jobs[publisher]['needs'])
        self.assertEqual(
            jobs['create-release']['needs'],
            ['get-version', 'publish-r2', 'publish-cnb', 'sync-docker-cnb'],
        )
        self.assertEqual(
            jobs['create-release']['if'],
            "${{ !contains(needs.get-version.outputs.VERSION, 'dev') }}",
        )
        r2_runs = '\n'.join(step.get('run', '') for step in jobs['publish-r2']['steps'])
        self.assertIn('scripts/publish-openwrt-feed.py', r2_runs)
        r2_envs = {}
        for step in jobs['publish-r2']['steps']:
            r2_envs.update(step.get('env') or {})
        self.assertIn('OPENWRT_USIGN_KEY', r2_envs)
        version_script = jobs['get-version']['steps'][1]['run']
        self.assertEqual(jobs['build-openwrt']['runs-on'], '${{ matrix.os }}')
        self.assertIn('"arch":"amd64","docker_platform":"linux/amd64","os":"ubuntu-latest","use_qemu":false', version_script)
        self.assertIn('"arch":"arm64","docker_platform":"linux/arm64","os":"ubuntu-24.04-arm","use_qemu":false', version_script)
        self.assertIn('"arch":"arm-v7"', version_script)
        self.assertIn('"arch":"386"', version_script)
        self.assertIn('"arch":"arm-v6"', version_script)
