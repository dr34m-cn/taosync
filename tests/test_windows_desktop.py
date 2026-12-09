import asyncio
import configparser
import gc
import hashlib
import io
import json
import logging
import os
import runpy
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

from apiServer.trust_manifest import (
    artifact_filename,
    build_downloads_catalog,
    encode_manifest,
    load_download_sources,
)
from common import LNG, commonService, config, locales
from service.system import (
    desktopConfig,
    programUpdate as update,
    updateLauncher as launcher,
    userService,
    windowsAutostart,
    windowsDesktopApp,
    windowsTray,
)


class _MemoryRegStore:
    def __init__(self, initial=None):
        self.data = dict(initial or {})

    def get(self, name):
        return self.data.get(name)

    def set(self, name, value):
        self.data[name] = value

    def delete(self, name):
        self.data.pop(name, None)


class DesktopConfigTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg_path = self.root / 'config.ini'
        self.https_path = self.root / 'https.pem'
        self.runtime = dict(desktopConfig.SERVER_DEFAULTS)
        self.enterContext(patch.object(config, 'sysConfig', {'server': self.runtime, 'db': {'dbname': ':memory:'}}))

    def test_save_preserves_password_and_desktop_section_and_updates_live_settings(self):
        self.cfg_path.write_text(
            '[tao]\npassword=KeepMeSecret\ntask_timeout=24\nsource_full_scan_hours=48\n\n'
            '[desktop]\nclose_to_tray=false\nstart_minimized=true\n',
            encoding='utf-8',
        )
        new_values = dict(desktopConfig.SERVER_DEFAULTS)
        new_values.update({
            'task_save': 30,
            'timeout': 48,
            'source_full_scan_days': 7.5,
            'aliyun_auth_server': 'https://auth.example.com/',
            'anonymous_stats': False,
        })
        result = desktopConfig.save_server_settings(
            new_values,
            config_path=str(self.cfg_path),
            https_pem_path=str(self.https_path),
            lang='zh_CN',
        )
        self.assertFalse(result['restart_required'])
        self.assertEqual(self.runtime['task_save'], 30)
        self.assertEqual(self.runtime['timeout'], 48)
        self.assertEqual(self.runtime['source_full_scan_days'], 7.5)
        self.assertEqual(self.runtime['aliyun_auth_server'], 'https://auth.example.com')
        self.assertFalse(self.runtime['anonymous_stats'])

        parser = configparser.ConfigParser(interpolation=None)
        parser.read(self.cfg_path, encoding='utf-8')
        self.assertEqual(parser.get('tao', 'password'), 'KeepMeSecret')
        self.assertEqual(parser.get('tao', 'task_timeout'), '48')
        self.assertFalse(parser.has_option('tao', 'source_full_scan_hours'))
        self.assertEqual(parser.get('desktop', 'close_to_tray'), 'false')
        self.assertEqual(parser.get('desktop', 'start_minimized'), 'true')

    def test_restart_required_keys_flag_pending_restart_without_mutating_running_port(self):
        new_values = dict(desktopConfig.SERVER_DEFAULTS)
        new_values['port'] = 18023
        new_values['log_level'] = 0
        result = desktopConfig.save_server_settings(
            new_values,
            config_path=str(self.cfg_path),
            https_pem_path=str(self.https_path),
            lang='en',
        )
        self.assertTrue(result['restart_required'])
        self.assertEqual(self.runtime['port'], 8023)

        loaded = desktopConfig.load_server_settings(config_path=str(self.cfg_path))
        self.assertTrue(loaded['pending_restart'])
        self.assertEqual(loaded['values']['port'], 18023)
        self.assertEqual(loaded['running']['port'], 8023)

    def test_validation_rejects_bad_port_https_conflict_and_bad_url(self):
        self.https_path.write_text('# TaoSync: HTTPS port 8443\n-----BEGIN CERTIFICATE-----\nabc\n', encoding='utf-8')
        bad_port = dict(desktopConfig.SERVER_DEFAULTS, port=8443)
        with self.assertRaisesRegex(ValueError, '8443'):
            desktopConfig.save_server_settings(
                bad_port,
                config_path=str(self.cfg_path),
                https_pem_path=str(self.https_path),
                lang='en',
            )

        with self.assertRaises(ValueError):
            desktopConfig.validate_server_settings(dict(desktopConfig.SERVER_DEFAULTS, port=70000), lang='en')
        with self.assertRaises(ValueError):
            desktopConfig.validate_server_settings(dict(desktopConfig.SERVER_DEFAULTS, expires=0), lang='en')
        with self.assertRaises(ValueError):
            desktopConfig.validate_server_settings(dict(desktopConfig.SERVER_DEFAULTS, log_level=9), lang='en')
        with self.assertRaises(ValueError):
            desktopConfig.validate_server_settings(
                dict(desktopConfig.SERVER_DEFAULTS, aliyun_auth_server='ftp://example.com'),
                lang='en',
            )

    def test_desktop_prefs_round_trip(self):
        self.assertEqual(desktopConfig.load_desktop_prefs(str(self.cfg_path)), {
            'close_to_tray': True,
            'start_minimized': True,
            'theme': 'system',
        })
        saved = desktopConfig.save_desktop_prefs({'close_to_tray': False, 'theme': 'dark'}, str(self.cfg_path))
        self.assertEqual(saved, {'close_to_tray': False, 'start_minimized': True, 'theme': 'dark'})
        self.assertEqual(desktopConfig.load_desktop_prefs(str(self.cfg_path)), saved)
        with self.assertRaises(ValueError):
            desktopConfig.save_desktop_prefs({'theme': 'neon'}, str(self.cfg_path))

    def test_get_config_handles_desktop_only_config_ini_without_tao_section(self):
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                desktopConfig.save_desktop_prefs({'theme': 'dark', 'close_to_tray': False})
                with patch.object(config, 'sysConfig', None), \
                        self.assertNoLogs(logging.getLogger(), level='ERROR'):
                    loaded = config.getConfig()
                self.assertEqual(loaded['server']['port'], desktopConfig.SERVER_DEFAULTS['port'])
                self.assertEqual(loaded['server']['password'], config.DEFAULT_PASSWORD)
            finally:
                os.chdir(orig_cwd)


class WindowsAutostartTest(unittest.TestCase):
    def test_enable_disable_minimized_and_path_mismatch(self):
        store = _MemoryRegStore()
        exe = r'D:\My Apps\TaoSync\taoSync.exe'
        status = windowsAutostart.get_autostart_status(executable=exe, store=store)
        self.assertTrue(status['supported'])
        self.assertFalse(status['enabled'])
        self.assertFalse(status['path_mismatch'])

        enabled = windowsAutostart.set_autostart(True, minimized=True, executable=exe, store=store)
        self.assertTrue(enabled['enabled'])
        self.assertTrue(enabled['minimized'])
        self.assertEqual(store.get(windowsAutostart.VALUE_NAME), f'"{exe}" --minimized')

        # Switching to non-minimized updates command cleanly.
        shown = windowsAutostart.set_autostart(True, minimized=False, executable=exe, store=store)
        self.assertTrue(shown['enabled'])
        self.assertFalse(shown['minimized'])
        self.assertEqual(store.get(windowsAutostart.VALUE_NAME), f'"{exe}"')

        # Moving executable detects path mismatch.
        moved_exe = r'E:\Moved\TaoSync\taoSync.exe'
        moved_status = windowsAutostart.get_autostart_status(executable=moved_exe, store=store)
        self.assertFalse(moved_status['enabled'])
        self.assertTrue(moved_status['registered'])
        self.assertTrue(moved_status['path_mismatch'])

        # Disabling deletes registry entry cleanly.
        disabled = windowsAutostart.set_autostart(False, executable=moved_exe, store=store)
        self.assertFalse(disabled['enabled'])
        self.assertFalse(disabled['registered'])
        self.assertIsNone(store.get(windowsAutostart.VALUE_NAME))

    def test_resolve_launcher_target_prefers_tao_launcher_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            stable_exe = Path(tmp) / 'taoSync.exe'
            stable_exe.write_bytes(b'stub')
            with patch.dict(os.environ, {'TAO_LAUNCHER_EXE': str(stable_exe)}):
                exe, script = windowsAutostart.resolve_launcher_target()
        self.assertEqual(Path(exe).resolve(), stable_exe.resolve())
        self.assertIsNone(script)


class WindowsDesktopHelpersTest(unittest.TestCase):
    def test_single_instance_identifiers_are_deterministic_per_directory(self):
        a = windowsTray.instance_id_for_dir('/tmp/taosync-a')
        b = windowsTray.instance_id_for_dir('/tmp/taosync-b')
        self.assertEqual(a, windowsTray.instance_id_for_dir('/tmp/taosync-a'))
        self.assertNotEqual(a, b)
        self.assertIn(a, windowsTray.mutex_name_for_dir('/tmp/taosync-a'))
        self.assertIn(a, windowsTray.window_class_for_dir('/tmp/taosync-a'))

    def test_set_logger_preserves_external_desktop_handler_across_rotations(self):
        root_logger = logging.getLogger()
        original_handlers = list(root_logger.handlers)
        original_level = root_logger.level
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                os.makedirs('data/log', exist_ok=True)
                root_logger.handlers.clear()
                buf = windowsDesktopApp.DesktopLogBuffer()
                ext = windowsDesktopApp.DesktopLogHandler(buf)
                root_logger.addHandler(ext)
                with patch.object(commonService, 'getConfig', return_value={'server': {'log_level': 1, 'console_level': 2}}):
                    commonService.setLogger()
                    commonService.setLogger()
                self.assertIn(ext, root_logger.handlers)
                file_handlers = [h for h in root_logger.handlers if getattr(h, '_taosync_file_handler', False)]
                stream_handlers = [h for h in root_logger.handlers if getattr(h, '_taosync_stream_handler', False)]
                self.assertEqual(len(file_handlers), 1)
                self.assertEqual(len(stream_handlers), 1)
                root_logger.info('desktop log check')
                entries, seq = buf.since(0)
                self.assertGreater(seq, 0)
                self.assertTrue(any('desktop log check' in entry[4] for entry in entries))
            finally:
                for handler in list(root_logger.handlers):
                    root_logger.removeHandler(handler)
                    if handler not in original_handlers:
                        try:
                            handler.close()
                        except Exception:
                            pass
                for handler in original_handlers:
                    root_logger.addHandler(handler)
                root_logger.setLevel(original_level)
                os.chdir(original_cwd)

    def test_consoleless_desktop_logger_does_not_duplicate_warnings_via_null_stderr(self):
        root_logger = logging.getLogger()
        original_handlers = list(root_logger.handlers)
        original_level = root_logger.level
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                os.makedirs('data/log', exist_ok=True)
                root_logger.handlers.clear()
                buf = windowsDesktopApp.DesktopLogBuffer()
                ext = windowsDesktopApp.DesktopLogHandler(buf)
                root_logger.addHandler(ext)
                with patch.object(sys, 'stdout', None), \
                        patch.object(sys, 'stderr', None):
                    windowsDesktopApp.install_stdio_guards(buf)
                    with patch.object(commonService, 'getConfig', return_value={'server': {'log_level': 1, 'console_level': 2}}):
                        commonService.setLogger()
                    stream_handlers = [h for h in root_logger.handlers if getattr(h, '_taosync_stream_handler', False)]
                    self.assertEqual(stream_handlers, [])
                    root_logger.warning('single warning entry')
                    root_logger.critical('single critical entry')
                    entries, _seq = buf.since(0)
                    matching = [(lvl, msg) for _s, _ts, _no, lvl, msg in entries if 'single ' in msg]
                    self.assertEqual(matching, [
                        ('WARNING', 'single warning entry'),
                        ('CRITICAL', 'single critical entry'),
                    ])
            finally:
                for handler in list(root_logger.handlers):
                    root_logger.removeHandler(handler)
                    if handler not in original_handlers:
                        try:
                            handler.close()
                        except Exception:
                            pass
                for handler in original_handlers:
                    root_logger.addHandler(handler)
                root_logger.setLevel(original_level)
                os.chdir(original_cwd)

    def test_reset_primary_password_supports_random_and_custom(self):
        fake_user = {'id': 1, 'userName': 'admin'}
        stored = []

        def fake_reset(uid, hashed):
            stored.append((uid, hashed))

        with patch.object(userService.userMapper, 'getPrimaryUser', return_value=fake_user), \
                patch.object(userService.userMapper, 'resetPasswd', side_effect=fake_reset):
            prev_lang = LNG.get_context_lang()
            LNG.set_context_lang('en')
            try:
                res_random = userService.resetPrimaryPasswd()
                self.assertEqual(res_random['userName'], 'admin')
                self.assertEqual(len(res_random['passwd']), 8)

                res_custom = userService.resetPrimaryPasswd('  MyNewPass!23  ')
                self.assertEqual(res_custom['passwd'], 'MyNewPass!23')

                with self.assertRaises(ValueError):
                    userService.resetPrimaryPasswd('bad\npassword')
            finally:
                LNG._local.lang = prev_lang
        self.assertEqual(len(stored), 2)

    def test_desktop_locale_keys_match_between_zh_cn_and_en(self):
        project_root = Path(__file__).resolve().parents[1]
        zh = yaml.safe_load((project_root / 'locales' / 'zh_CN.yaml').read_text(encoding='utf-8'))
        en = yaml.safe_load((project_root / 'locales' / 'en.yaml').read_text(encoding='utf-8'))
        zh_desktop = {k for k in zh if k.startswith('desktop_')}
        en_desktop = {k for k in en if k.startswith('desktop_')}
        self.assertGreater(len(zh_desktop), 50)
        self.assertEqual(zh_desktop, en_desktop)
        self.assertNotIn('desktop_version_label', zh_desktop)
        self.assertNotIn('desktop_target_label', zh_desktop)
        self.assertIn('desktop_source_restart_only_notice', zh_desktop)

    def test_toggle_switch_toggles_and_respects_disabled_state(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display is unavailable in headless environment')
        root.withdraw()
        var = sw = fired = None
        try:
            var = tk.BooleanVar(value=False)
            fired = []
            sw = windowsDesktopApp.ToggleSwitch(
                root,
                variable=var,
                theme=windowsDesktopApp.LIGHT_THEME,
                text='Auto-scroll',
                command=lambda: fired.append(var.get()),
            )
            sw.pack()
            root.update_idletasks()
            self.assertFalse(var.get())
            sw._on_click()
            self.assertTrue(var.get())
            self.assertEqual(fired, [True])

            sw.configure(state='disabled', text='Updated')
            sw._on_click()
            self.assertTrue(var.get())
            self.assertEqual(fired, [True])

            sw.configure(state='normal')
            sw._on_click()
            self.assertFalse(var.get())
            self.assertEqual(fired, [True, False])
            sw.apply_theme(windowsDesktopApp.DARK_THEME, bg=windowsDesktopApp.DARK_THEME['surface'])
            self.assertEqual(sw.cget('bg'), windowsDesktopApp.DARK_THEME['surface'])
            sw.destroy()
        finally:
            sw = var = fired = None
            gc.collect()
            root.destroy()
            root = None
            gc.collect()

    def test_window_title_version_arch_badge_and_config_top_action_bar(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display is unavailable in headless environment')
        root.withdraw()

        root_logger = logging.getLogger()
        app = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                app_dir = Path(tmp)
                frontend_dir = app_dir / 'front'
                frontend_dir.mkdir()
                loaded_cfg = {
                    'values': dict(desktopConfig.SERVER_DEFAULTS),
                    'running': dict(desktopConfig.SERVER_DEFAULTS),
                    'pending_restart': False,
                }
                autostart_off = {
                    'supported': False,
                    'enabled': False,
                    'registered': False,
                    'path_mismatch': False,
                    'minimized': False,
                    'expected_exe': '',
                    'registered_exe': '',
                }
                with patch.object(desktopConfig, 'load_desktop_prefs', return_value={'close_to_tray': True, 'start_minimized': True, 'theme': 'light'}), \
                        patch.object(desktopConfig, 'load_server_settings', return_value=loaded_cfg), \
                        patch.object(desktopConfig, 'read_https_info', return_value={'enabled': False, 'port': 8025}), \
                        patch.object(windowsAutostart, 'get_autostart_status', return_value=autostart_off), \
                        patch.object(windowsDesktopApp.programUpdate, 'current_version', return_value='v0.5.5-test'), \
                        patch.object(windowsDesktopApp.programUpdate, 'platform_target', return_value='windows-amd64-desktop'):
                    app = windowsDesktopApp.WindowsDesktopApp(app_dir=app_dir, frontend_path=frontend_dir)
                    app.lang = 'zh_CN'
                    app.root = root
                    app._configure_window()
                    app._configure_styles()
                    app._build_ui()
                    app._apply_texts()
                    app._select_tab('config', reload_config=False)
                    root.update()

                    # Version sits to the right of the title bar text; arch stays in its original badge.
                    self.assertEqual(root.title(), 'TaoSync 桌面控制台 v0.5.5-test')
                    self.assertEqual(app.lbl_meta_badge.cget('text'), 'windows-amd64-desktop')

                    # Switching to English keeps version next to the localized title.
                    app.lang = 'en'
                    app._apply_texts()
                    self.assertEqual(root.title(), 'TaoSync Desktop Console v0.5.5-test')
                    self.assertEqual(app.lbl_meta_badge.cget('text'), 'windows-amd64-desktop')

                    # Config tab action bar is positioned at the top (row 0) above the scrollable body (row 1).
                    self.assertEqual(int(app._config_action_bar.grid_info()['row']), 0)
                    self.assertEqual(int(app._config_scroll_wrap.grid_info()['row']), 1)
                    for btn in (app.btn_cfg_reload, app.btn_cfg_save, app.btn_cfg_save_restart):
                        self.assertEqual(btn.master.master, app._config_action_bar)
                    root.update()
        finally:
            if app is not None:
                root_logger.removeHandler(app.log_handler)
            app = None
            btn = None
            gc.collect()
            try:
                root.destroy()
            except Exception:
                pass
            root = None
            gc.collect()

    def test_backend_runner_reports_db_ready_accurately_on_error(self):
        # Failure during onStart.init -> db_ready must be False.
        events_init_fail = []
        runner_fail = windowsDesktopApp.DesktopBackendRunner(
            frontend_path='/tmp/front',
            on_event=lambda kind, payload: events_init_fail.append((kind, payload)),
        )
        with patch.object(windowsDesktopApp.onStart, 'init', side_effect=RuntimeError('db init failed')), \
                patch.object(desktopConfig, 'load_server_settings', return_value={'values': {'port': 8023}}):
            runner_fail._run_thread()
        self.assertEqual(len(events_init_fail), 1)
        self.assertEqual(events_init_fail[0][0], 'server_error')
        self.assertFalse(events_init_fail[0][1]['db_ready'])

        # Failure after onStart.init (e.g. port bind error) -> db_ready must be True.
        events_listen_fail = []
        runner_listen = windowsDesktopApp.DesktopBackendRunner(
            frontend_path='/tmp/front',
            on_event=lambda kind, payload: events_listen_fail.append((kind, payload)),
        )
        fake_app = Mock()
        fake_app.listen.side_effect = OSError('port in use')
        with patch.object(windowsDesktopApp.onStart, 'init', return_value={'generated_password': None}), \
                patch.object(windowsDesktopApp, 'getConfig', return_value={'server': {'port': 8023}}), \
                patch.object(windowsDesktopApp.server_main, 'make_app', return_value=fake_app):
            runner_listen._run_thread()
        self.assertEqual(len(events_listen_fail), 1)
        self.assertEqual(events_listen_fail[0][0], 'server_error')
        self.assertTrue(events_listen_fail[0][1]['db_ready'])

    def test_desktop_shell_ux_and_state_guards(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display is unavailable in headless environment')
        root.withdraw()

        root_logger = logging.getLogger()
        app = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                app_dir = Path(tmp)
                frontend_dir = app_dir / 'front'
                frontend_dir.mkdir()
                disk_cfg = {
                    'values': dict(desktopConfig.SERVER_DEFAULTS),
                    'running': dict(desktopConfig.SERVER_DEFAULTS),
                    'pending_restart': False,
                }
                autostart_state = {
                    'supported': True,
                    'enabled': True,
                    'registered': True,
                    'path_mismatch': False,
                    'minimized': False,
                    'expected_exe': r'C:\TaoSync\taoSync.exe',
                    'registered_exe': r'C:\TaoSync\taoSync.exe',
                }
                saved_prefs_calls = []

                def fake_save_prefs(updates):
                    saved_prefs_calls.append(dict(updates))
                    merged = {'close_to_tray': True, 'start_minimized': True, 'theme': 'light'}
                    merged.update(updates)
                    return merged

                with patch.object(desktopConfig, 'load_desktop_prefs', return_value={'close_to_tray': True, 'start_minimized': True, 'theme': 'light'}), \
                        patch.object(desktopConfig, 'save_desktop_prefs', side_effect=fake_save_prefs), \
                        patch.object(desktopConfig, 'load_server_settings', side_effect=lambda: {
                            'values': dict(disk_cfg['values']),
                            'running': dict(disk_cfg['running']),
                            'pending_restart': disk_cfg['pending_restart'],
                        }), \
                        patch.object(desktopConfig, 'read_https_info', return_value={'enabled': False, 'port': 8025}), \
                        patch.object(windowsAutostart, 'get_autostart_status', side_effect=lambda: dict(autostart_state)), \
                        patch.object(windowsDesktopApp.programUpdate, 'current_version', return_value='v0.5.5'), \
                        patch.object(windowsDesktopApp.programUpdate, 'platform_target', return_value='windows-amd64-desktop'):
                    app = windowsDesktopApp.WindowsDesktopApp(
                        app_dir=app_dir,
                        frontend_path=frontend_dir,
                        start_minimized=True,
                    )
                    app.lang = 'en'
                    app.root = root
                    app._configure_window()
                    app._configure_styles()
                    app._build_ui()
                    app._apply_texts()
                    app._refresh_overview()
                    app._reload_config_form(silent=True)

                    # 2.3: Registry minimized=False overrides stale config.ini start_minimized=True.
                    self.assertFalse(app.var_start_minimized.get())
                    self.assertIn({'start_minimized': False}, saved_prefs_calls)

                    # 2.8: Reset password disabled during startup and on db_ready=False error, enabled once db is ready.
                    self.assertEqual(str(app.btn_reset_pwd.cget('state')), 'disabled')
                    with patch.object(windowsDesktopApp.tk, 'Toplevel') as mock_top:
                        app._open_reset_password_dialog()
                        mock_top.assert_not_called()

                    app._handle_event('server_error', {'error': 'db failed', 'port': 8023, 'db_ready': False})
                    self.assertEqual(str(app.btn_reset_pwd.cget('state')), 'disabled')

                    app._handle_event('server_error', {'error': 'port busy', 'port': 8023, 'db_ready': True})
                    self.assertEqual(str(app.btn_reset_pwd.cget('state')), 'normal')

                    # 2.7: First _show_window centers once when launched minimized; subsequent calls do not re-center.
                    app._window_centered = False
                    with patch.object(app, '_center_window', wraps=app._center_window) as mock_center:
                        app._show_window()
                        self.assertEqual(mock_center.call_count, 1)
                        self.assertTrue(app._window_centered)
                        app._show_window()
                        self.assertEqual(mock_center.call_count, 1)

                    # 2.5: Unsaved config edits survive tab switches and server_running; clean form still reloads.
                    app._select_tab('config')
                    port_var = app._cfg_vars['port'][1]
                    port_var.set('9090')
                    self.assertTrue(app._is_config_dirty())
                    app._select_tab('logs')
                    app._select_tab('config')
                    self.assertEqual(port_var.get(), '9090')

                    app._handle_event('server_running', {'port': 8023, 'https': {'enabled': False, 'port': 8025}})
                    self.assertEqual(port_var.get(), '9090')
                    self.assertEqual(str(app.btn_reset_pwd.cget('state')), 'normal')

                    # Explicit Reload discards unsaved edits; once clean, tab switch reloads updated disk values.
                    app._reload_config_form(silent=False)
                    self.assertEqual(port_var.get(), '8023')
                    self.assertFalse(app._is_config_dirty())
                    disk_cfg['values']['port'] = 8024
                    app._select_tab('overview')
                    app._select_tab('config')
                    self.assertEqual(port_var.get(), '8024')

                    # 2.2: Source-mode restart button shows restart-only notice (without claiming config was saved).
                    app.can_self_restart = False
                    with patch.object(windowsDesktopApp.messagebox, 'showinfo') as mock_info:
                        started = app._confirm_and_restart()
                    self.assertFalse(started)
                    self.assertEqual(
                        mock_info.call_args.args[1],
                        app._t('desktop_source_restart_only_notice'),
                    )

                    # Save & Restart in source mode still uses the config-saved source notice.
                    with patch.object(
                        desktopConfig,
                        'save_server_settings',
                        return_value={'settings': dict(disk_cfg['values']), 'restart_required': True},
                    ):
                        app._save_config(restart_after=True)
                    self.assertEqual(
                        app.lbl_cfg_feedback.cget('text'),
                        app._t('desktop_source_restart_notice'),
                    )

                    # 2.6: Save & Restart when user declines busy confirmation still shows saved feedback.
                    app.can_self_restart = True
                    with patch.object(
                        desktopConfig,
                        'save_server_settings',
                        return_value={'settings': dict(disk_cfg['values']), 'restart_required': True},
                    ), patch.object(windowsDesktopApp.jobClient, 'hasRunningJobs', return_value=True), \
                            patch.object(windowsDesktopApp.messagebox, 'askyesno', return_value=False):
                        app._save_config(restart_after=True)
                    self.assertEqual(
                        app.lbl_cfg_feedback.cget('text'),
                        app._t('desktop_config_saved_restart'),
                    )

                    # 2.8: update_restarting disables reset password again.
                    app._handle_event('update_restarting', {})
                    self.assertEqual(str(app.btn_reset_pwd.cget('state')), 'disabled')
                    root.update()
        finally:
            if app is not None:
                root_logger.removeHandler(app.log_handler)
            app = None
            gc.collect()
            try:
                root.destroy()
            except Exception:
                pass
            root = None
            gc.collect()


class WindowsDesktopUpdateAndBuildTest(unittest.TestCase):
    def test_windows_amd64_and_desktop_targets_are_strictly_isolated(self):
        console_payload = b'console-exe-bytes-v055'
        desktop_payload = b'desktop-exe-bytes-v055'
        console_sha = hashlib.sha256(console_payload).hexdigest()
        desktop_sha = hashlib.sha256(desktop_payload).hexdigest()

        # 1. Verify release-checksums.py extracts distinct arch keys for both zips.
        manifest_fn = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts' / 'release-checksums.py'))['manifest']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for arch, data in (('windows-amd64', console_payload), ('windows-amd64-desktop', desktop_payload)):
                with zipfile.ZipFile(root / f'taoSync-v0.5.5-dev-test-build1-{arch}.zip', 'w') as zf:
                    zf.writestr('taoSync.exe', data)
            collected = dict((arch, sha) for sha, arch in manifest_fn(root, 'v0.5.5-dev-test-build1'))
        self.assertEqual(collected, {
            'windows-amd64': console_sha,
            'windows-amd64-desktop': desktop_sha,
        })

        # 2. Verify trust_manifest artifact_filename & downloads catalog separate both targets.
        self.assertEqual(artifact_filename('v0.5.5', 'windows-amd64'), 'taoSync-v0.5.5-windows-amd64.zip')
        self.assertEqual(artifact_filename('v0.5.5', 'windows-amd64-desktop'), 'taoSync-v0.5.5-windows-amd64-desktop.zip')
        self.assertEqual(artifact_filename('v0.5.5', 'windows-arm64-desktop'), 'taoSync-v0.5.5-windows-arm64-desktop.zip')

        sources = load_download_sources()
        stable_rows = [
            ('v0.5.5', 'windows-amd64', console_sha, '2026-12-02T00:00:00Z'),
            ('v0.5.5', 'windows-amd64-desktop', desktop_sha, '2026-12-02T00:00:00Z'),
        ]
        dev_rows = [
            ('v0.5.6-dev-test-build1', 'windows-amd64', console_sha, '2026-12-02T01:00:00Z'),
            ('v0.5.6-dev-test-build1', 'windows-amd64-desktop', desktop_sha, '2026-12-02T01:00:00Z'),
        ]
        downloads = build_downloads_catalog(
            stable_rows,
            dev_rows,
            sources,
            version_sources={'v0.5.5': ['github', 'r2'], 'v0.5.6-dev-test-build1': ['r2', 'cnb']},
        )

        # Console target receives ONLY windows-amd64 packages.
        console_catalog = update.build_online_releases(
            'v0.5.5', stable_rows, downloads, target='windows-amd64', current='v0.5.4'
        )
        self.assertEqual(
            {item['version']: item['filename'] for item in console_catalog['versions']},
            {
                'v0.5.5': 'taoSync-v0.5.5-windows-amd64.zip',
                'v0.5.6-dev-test-build1': 'taoSync-v0.5.6-dev-test-build1-windows-amd64.zip',
            },
        )

        # Desktop target receives ONLY windows-amd64-desktop packages.
        desktop_catalog = update.build_online_releases(
            'v0.5.5', stable_rows, downloads, target='windows-amd64-desktop', current='v0.5.4'
        )
        self.assertEqual(
            {item['version']: item['filename'] for item in desktop_catalog['versions']},
            {
                'v0.5.5': 'taoSync-v0.5.5-windows-amd64-desktop.zip',
                'v0.5.6-dev-test-build1': 'taoSync-v0.5.6-dev-test-build1-windows-amd64-desktop.zip',
            },
        )

        # 3. Verify cross-architecture uploads are rejected in BOTH directions.
        latest_bytes = encode_manifest(stable_rows, version='v0.5.5', downloads=downloads)
        with patch.object(update, 'fetch_manifest_bytes', return_value=latest_bytes):
            with patch.object(update, 'platform_target', return_value='windows-amd64'):
                asyncio.run(update.verify_digest(console_sha, expected_version='v0.5.5', channel='stable'))
                with self.assertRaises(update.ArchitectureMismatch) as ctx:
                    asyncio.run(update.verify_digest(desktop_sha, expected_version='v0.5.5', channel='stable'))
                self.assertEqual(ctx.exception.details, {'system': 'windows-amd64', 'package': 'windows-amd64-desktop'})

            with patch.object(update, 'platform_target', return_value='windows-amd64-desktop'):
                asyncio.run(update.verify_digest(desktop_sha, expected_version='v0.5.5', channel='stable'))
                with self.assertRaises(update.ArchitectureMismatch) as ctx:
                    asyncio.run(update.verify_digest(console_sha, expected_version='v0.5.5', channel='stable'))
                self.assertEqual(ctx.exception.details, {'system': 'windows-amd64-desktop', 'package': 'windows-amd64'})

    def test_platform_target_reads_build_target_and_desktop_env_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'build-target.txt').write_text('windows-amd64-desktop', encoding='ascii')
            with patch.object(update.sys, '_MEIPASS', str(root), create=True):
                self.assertEqual(update.platform_target(), 'windows-amd64-desktop')

            (root / 'build-target.txt').unlink()
            with patch.object(update.sys, '_MEIPASS', str(root), create=True), \
                    patch.object(update.platform, 'system', return_value='Windows'), \
                    patch.object(update.platform, 'machine', return_value='AMD64'), \
                    patch.object(update, 'is_android', return_value=False), \
                    patch.dict(os.environ, {'TAO_DESKTOP_MODE': '1'}, clear=False):
                self.assertEqual(update.platform_target(), 'windows-amd64-desktop')

    def test_supervisor_reload_restarts_worker_with_cwd_and_launcher_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / 'taoSync.exe'
            base.write_bytes(b'desktop-bin')
            seen = []

            def spawn(command, env, **kwargs):
                seen.append((list(command), dict(env), dict(kwargs)))
                channel = Path(env['TAO_UPDATE_CHANNEL'])
                child = Mock()
                if len(seen) == 1:
                    launcher.write_json(channel / 'reload.json', {'args': []})
                    child.returncode = launcher.RELOAD
                else:
                    child.returncode = 0
                child.poll.return_value = child.returncode
                return child

            with patch.object(launcher.subprocess, 'Popen', side_effect=spawn), \
                    patch.object(launcher.signal, 'signal'):
                code = launcher.supervise(base, ['--minimized'], working_dir=root)
        self.assertEqual(code, 0)
        self.assertEqual(len(seen), 2)
        # First spawn had --minimized; reload.json stripped it for the second spawn.
        self.assertEqual(seen[0][0], [str(base), launcher.WORKER, '--minimized'])
        self.assertEqual(seen[1][0], [str(base), launcher.WORKER])
        self.assertEqual(seen[0][1]['TAO_LAUNCHER_EXE'], str(base))
        self.assertEqual(seen[0][1]['TAO_APP_DIR'], str(root))
        self.assertEqual(seen[0][1]['TAO_UPDATE_VERIFY'], '0')
        self.assertEqual(seen[0][2]['cwd'], str(root))

    def test_build_workflow_builds_windows_amd64_and_desktop_for_dev_test(self):
        workflow_path = Path(__file__).resolve().parents[1] / '.github' / 'workflows' / 'build.yml'
        doc = yaml.safe_load(workflow_path.read_text(encoding='utf-8'))
        get_ver_run = doc['jobs']['get-version']['steps'][1]['run']
        self.assertIn('*dev-test*', get_ver_run)
        self.assertIn('BUILD_WINDOWS', get_ver_run)
        self.assertIn('WINDOWS_TARGETS', get_ver_run)
        win_job = doc['jobs']['build-windows']
        self.assertIn('BUILD_WINDOWS', win_job['if'])
        build_script = '\n'.join(step.get('run', '') for step in win_job['steps'])
        self.assertIn('Desktop.spec', build_script)
        self.assertIn('-desktop', build_script)

    def test_build_workflow_dev_builds_full_windows_and_darwin_without_release(self):
        workflow_path = Path(__file__).resolve().parents[1] / '.github' / 'workflows' / 'build.yml'
        doc = yaml.safe_load(workflow_path.read_text(encoding='utf-8'))
        get_ver = doc['jobs']['get-version']
        self.assertIn('BUILD_DARWIN', get_ver['outputs'])
        get_ver_run = get_ver['steps'][1]['run']

        branches = {}
        current = None
        for raw_line in get_ver_run.splitlines():
            line = raw_line.strip()
            if line.startswith('if [[ "$cuVersion" == *dev-test* ]]'):
                current = 'dev-test'
                branches[current] = {}
            elif line.startswith('elif [[ "$cuVersion" == *dev* ]]'):
                current = 'dev'
                branches[current] = {}
            elif line == 'else' and current is not None:
                current = 'release'
                branches[current] = {}
            elif line == 'fi' and current is not None:
                current = None
            elif current is not None and '=' in line:
                key, value = line.split('=', 1)
                branches[current][key.strip()] = value.strip().strip("'")

        self.assertEqual(set(branches), {'dev-test', 'dev', 'release'})

        full_windows = [
            {'os': 'windows-latest', 'platform': 'amd64'},
            {'os': 'windows-11-arm', 'platform': 'arm64'},
        ]
        # dev-test: native amd64 + arm64 Docker/StaticX, amd64 Windows, no Darwin
        self.assertEqual(
            json.loads(branches['dev-test']['dockerPlatforms']),
            ['linux/amd64', 'linux/arm64'],
        )
        self.assertEqual(branches['dev-test']['buildWindows'], 'true')
        self.assertEqual(
            json.loads(branches['dev-test']['windowsTargets']),
            [{'os': 'windows-latest', 'platform': 'amd64'}],
        )
        self.assertEqual(branches['dev-test']['buildDarwin'], 'false')

        # dev (non dev-test): full Docker, full Windows, full Darwin
        self.assertEqual(
            json.loads(branches['dev']['dockerPlatforms']),
            json.loads(branches['release']['dockerPlatforms']),
        )
        self.assertGreater(
            len(json.loads(branches['dev']['dockerPlatforms'])),
            len(json.loads(branches['dev-test']['dockerPlatforms'])),
        )
        self.assertEqual(branches['dev']['buildWindows'], 'true')
        self.assertEqual(json.loads(branches['dev']['windowsTargets']), full_windows)
        self.assertEqual(branches['dev']['buildDarwin'], 'true')

        # release: full Windows and full Darwin
        self.assertEqual(branches['release']['buildWindows'], 'true')
        self.assertEqual(json.loads(branches['release']['windowsTargets']), full_windows)
        self.assertEqual(branches['release']['buildDarwin'], 'true')

        darwin_job = doc['jobs']['build-darwin']
        self.assertEqual(darwin_job['strategy']['matrix']['os'], ['macos-15-intel', 'macos-15'])
        self.assertIn('BUILD_DARWIN', darwin_job['if'])
        self.assertNotIn("'dev'", darwin_job['if'])

        release_job = doc['jobs']['create-release']
        self.assertIn("!contains(needs.get-version.outputs.VERSION, 'dev')", release_job['if'])

    def test_arm64_native_runner_wiring_for_docker_staticx_and_pipreq(self):
        root = Path(__file__).resolve().parents[1]
        build_doc = yaml.safe_load((root / '.github' / 'workflows' / 'build.yml').read_text(encoding='utf-8'))
        build_jobs = build_doc['jobs']
        get_ver = build_jobs['get-version']
        self.assertIn('DOCKER_TARGETS', get_ver['outputs'])
        self.assertIn('STATICX_TARGETS', get_ver['outputs'])
        get_ver_run = get_ver['steps'][1]['run']

        self.assertIn('"linux/amd64": {os:"ubuntu-latest", use_qemu:false}', get_ver_run)
        self.assertIn('"linux/arm64": {os:"ubuntu-24.04-arm", use_qemu:false}', get_ver_run)
        self.assertIn('{os:"ubuntu-latest", use_qemu:true}', get_ver_run)
        self.assertIn(
            '{platform:"amd64", target_arch:"amd64",  cache_platform:"linux-amd64",  '
            'lib_path:"/usr/lib/x86_64-linux-gnu",  os:"ubuntu-latest",    use_qemu:false}',
            get_ver_run,
        )
        self.assertIn(
            '{platform:"arm64", target_arch:"arm64",  cache_platform:"linux-arm64",  '
            'lib_path:"/usr/lib/aarch64-linux-gnu", os:"ubuntu-24.04-arm", use_qemu:false}',
            get_ver_run,
        )
        self.assertIn(
            '{platform:"arm32", target_arch:"arm/v7", cache_platform:"linux-arm-v7", '
            'lib_path:"/usr/lib/arm-linux-gnueabihf", os:"ubuntu-latest",  use_qemu:true}',
            get_ver_run,
        )

        for job_name, output_name in (
            ('build-docker', 'DOCKER_TARGETS'),
            ('build-staticx', 'STATICX_TARGETS'),
        ):
            job = build_jobs[job_name]
            self.assertEqual(job['runs-on'], '${{ matrix.os }}')
            self.assertIn(output_name, job['strategy']['matrix']['include'])
            qemu_steps = [
                step for step in job['steps']
                if str(step.get('uses', '')).startswith('docker/setup-qemu-action')
            ]
            self.assertEqual(len(qemu_steps), 1)
            self.assertEqual(qemu_steps[0].get('if'), '${{ matrix.use_qemu }}')

        pipreq_doc = yaml.safe_load((root / '.github' / 'workflows' / 'buildPipReq.yml').read_text(encoding='utf-8'))
        pipreq_job = pipreq_doc['jobs']['build-docker']
        self.assertEqual(pipreq_job['runs-on'], '${{ matrix.os }}')
        qemu_steps = [
            step for step in pipreq_job['steps']
            if str(step.get('uses', '')).startswith('docker/setup-qemu-action')
        ]
        self.assertEqual(len(qemu_steps), 1)
        self.assertEqual(qemu_steps[0].get('if'), '${{ matrix.use_qemu }}')

        entries = {entry['platform']: entry for entry in pipreq_job['strategy']['matrix']['include']}
        self.assertEqual(entries['linux/amd64']['os'], 'ubuntu-latest')
        self.assertIs(entries['linux/amd64']['use_qemu'], False)
        self.assertEqual(entries['linux/arm64']['os'], 'ubuntu-24.04-arm')
        self.assertIs(entries['linux/arm64']['use_qemu'], False)
        for emulated in ('linux/arm/v7', 'linux/386', 'linux/arm/v6', 'linux/s390x', 'linux/ppc64le'):
            self.assertEqual(entries[emulated]['os'], 'ubuntu-latest')
            self.assertIs(entries[emulated]['use_qemu'], True)

    def test_windows_arm64_cryptography_wheel_lock_and_build_checks(self):
        try:
            from packaging.requirements import Requirement
        except ImportError:
            from pip._vendor.packaging.requirements import Requirement

        root = Path(__file__).resolve().parents[1]
        verify_script = root / 'dockerfiles' / 'verify_requirements_lock.py'
        req_in = root / 'requirements.in'
        req_txt = root / 'requirements.txt'

        verify_mod = runpy.run_path(str(verify_script))
        with patch.object(sys, 'argv', [str(verify_script), str(req_in), str(req_txt)]):
            self.assertEqual(verify_mod['main'](), 0)

        crypto_reqs = []
        for raw_line in req_txt.read_text(encoding='utf-8').splitlines():
            line = raw_line.split('#', 1)[0].strip()
            if not line:
                continue
            req = Requirement(line)
            if req.name.lower() == 'cryptography':
                crypto_reqs.append(req)
        self.assertGreaterEqual(len(crypto_reqs), 2)

        target_envs = [
            ('win32', 'ARM64', '==51.0.0'),
            ('win32', 'arm64', '==51.0.0'),
            ('win32', 'AMD64', '==49.0.0'),
            ('linux', 'x86_64', '==49.0.0'),
            ('linux', 'aarch64', '==49.0.0'),
            ('linux', 'armv7l', '==49.0.0'),
            ('linux', 'armv6l', '==49.0.0'),
            ('linux', 'i686', '==49.0.0'),
            ('linux', 's390x', '==49.0.0'),
            ('linux', 'ppc64le', '==49.0.0'),
            ('darwin', 'x86_64', '==49.0.0'),
            ('darwin', 'arm64', '==49.0.0'),
        ]
        for sys_platform, platform_machine, expected_spec in target_envs:
            env = {'sys_platform': sys_platform, 'platform_machine': platform_machine}
            matched = [req for req in crypto_reqs if req.marker is None or req.marker.evaluate(env)]
            self.assertEqual(len(matched), 1, f'Expected 1 cryptography pin for {env}, got {matched}')
            self.assertEqual(str(matched[0].specifier), expected_spec, f'Unexpected pin for {env}')

        workflow_path = root / '.github' / 'workflows' / 'build.yml'
        doc = yaml.safe_load(workflow_path.read_text(encoding='utf-8'))
        build_script = '\n'.join(step.get('run', '') for step in doc['jobs']['build-windows']['steps'])
        self.assertIn('python -m pip check', build_script)
        self.assertIn('import cryptography', build_script)


if __name__ == '__main__':
    unittest.main()
