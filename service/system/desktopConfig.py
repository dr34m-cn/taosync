"""Configuration reader/validator/writer for the Windows Desktop control shell."""
import configparser
import math
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from common import config as app_config
from common.dataPaths import data_path
from common.locales import t
from service.system.httpsListener import HttpsError, HttpsListener


LIVE_KEYS = app_config.EDITABLE_SETTINGS
RESTART_KEYS = ('port', 'expires', 'log_level', 'console_level', 'log_save')
ALL_SERVER_KEYS = RESTART_KEYS + LIVE_KEYS

SERVER_DEFAULTS = {
    'port': 8023,
    'expires': 2,
    'log_level': 1,
    'console_level': 2,
    'log_save': 7,
    'task_save': 0,
    'timeout': 72,
    'source_full_scan_days': 15,
    'aliyun_auth_server': 'https://taoapi.dr34m.cn',
    'anonymous_stats': True,
}

DESKTOP_DEFAULTS = {
    'close_to_tray': True,
    'start_minimized': True,
    'theme': 'system',
}
DESKTOP_THEMES = ('system', 'light', 'dark')

LOG_LEVEL_VALUES = (0, 1, 2, 3, 4)


def _msg(key, lang=None, **kwargs):
    text = t(key, lang)
    return text.format(**kwargs) if kwargs else text


def _atomic_write_ini(parser, config_path=None):
    target = Path(config_path) if config_path is not None else data_path('config.ini')
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='config-', suffix='.ini', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            parser.write(output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def _read_parser(config_path=None):
    if config_path is None:
        config_path = data_path('config.ini')
    parser = configparser.ConfigParser(interpolation=None)
    if os.path.exists(config_path):
        with open(config_path, encoding='utf-8') as source:
            parser.read_file(source)
    return parser


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        key = value.strip().lower()
        if key in configparser.ConfigParser.BOOLEAN_STATES:
            return configparser.ConfigParser.BOOLEAN_STATES[key]
    raise ValueError('invalid boolean')


def _parse_int(value):
    if isinstance(value, bool):
        raise ValueError('invalid int')
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value == int(value):
            return int(value)
        raise ValueError('invalid int')
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError('invalid int')
        return int(stripped)
    raise ValueError('invalid int')


def _parse_float(value):
    if isinstance(value, bool):
        raise ValueError('invalid float')
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError('invalid float')
        parsed = float(stripped)
    else:
        raise ValueError('invalid float')
    if not math.isfinite(parsed):
        raise ValueError('invalid float')
    return parsed


def _format_days_number(value):
    if value == int(value):
        return int(value)
    return value


def read_https_info(pem_path=None):
    listener = HttpsListener(None, path=Path(pem_path) if pem_path is not None else data_path('https.pem'))
    try:
        port, enabled, pem = listener.read_config()
        return {
            'configured': bool(pem),
            'enabled': bool(enabled),
            'port': port,
        }
    except HttpsError:
        return {
            'configured': False,
            'enabled': False,
            'port': listener.default_port,
        }


def _read_server_section_values(parser, base_values):
    values = dict(base_values)
    if not parser.has_section('tao'):
        return values
    tao = parser['tao']
    for key in ALL_SERVER_KEYS:
        option = key
        if key == 'timeout' and 'task_timeout' in tao:
            option = 'task_timeout'
        elif key == 'source_full_scan_days' and key not in tao and 'source_full_scan_hours' in tao:
            option = 'source_full_scan_hours'
        if option not in tao:
            continue
        raw = tao.get(option, raw=True)
        try:
            if key == 'anonymous_stats':
                values[key] = _parse_bool(raw)
            elif key == 'source_full_scan_days':
                parsed = _parse_float(raw)
                values[key] = _format_days_number(parsed / 24 if option == 'source_full_scan_hours' else parsed)
            elif key == 'aliyun_auth_server':
                stripped = raw.strip()
                if stripped:
                    values[key] = stripped
            else:
                values[key] = _parse_int(raw)
        except (TypeError, ValueError):
            continue
    return values


def load_server_settings(config_path=None, runtime_server=None):
    with app_config.CONFIG_LOCK:
        if runtime_server is None:
            if app_config.sysConfig is not None:
                runtime = dict(app_config.sysConfig['server'])
            else:
                runtime = dict(SERVER_DEFAULTS)
        else:
            runtime = dict(runtime_server)
        running = {key: runtime.get(key, SERVER_DEFAULTS[key]) for key in ALL_SERVER_KEYS}
        running['source_full_scan_days'] = _format_days_number(float(running['source_full_scan_days']))
        try:
            parser = _read_parser(config_path)
            saved = _read_server_section_values(parser, running)
        except Exception:
            saved = dict(running)
        pending_restart = any(saved[key] != running[key] for key in RESTART_KEYS)
        return {
            'values': saved,
            'running': running,
            'pending_restart': pending_restart,
        }


def validate_server_settings(raw, *, https_port=None, https_enabled=False, lang=None):
    if not isinstance(raw, dict):
        raise ValueError(_msg('desktop_config_invalid', lang))
    normalized = {}

    try:
        port = _parse_int(raw.get('port'))
    except ValueError:
        raise ValueError(_msg('desktop_config_invalid_port', lang)) from None
    if not 1 <= port <= 65535:
        raise ValueError(_msg('desktop_config_invalid_port', lang))
    if https_enabled and https_port is not None and port == https_port:
        raise ValueError(_msg('desktop_config_port_https_conflict', lang, port=https_port))
    normalized['port'] = port

    try:
        expires = _parse_int(raw.get('expires'))
    except ValueError:
        raise ValueError(_msg('desktop_config_invalid_expires', lang)) from None
    if not 1 <= expires <= 3650:
        raise ValueError(_msg('desktop_config_invalid_expires', lang))
    normalized['expires'] = expires

    for key in ('log_level', 'console_level'):
        try:
            level = _parse_int(raw.get(key))
        except ValueError:
            raise ValueError(_msg('desktop_config_invalid_level', lang)) from None
        if level not in LOG_LEVEL_VALUES:
            raise ValueError(_msg('desktop_config_invalid_level', lang))
        normalized[key] = level

    for key, err_key in (
        ('log_save', 'desktop_config_invalid_non_negative_int'),
        ('task_save', 'desktop_config_invalid_non_negative_int'),
        ('timeout', 'desktop_config_invalid_non_negative_int'),
    ):
        try:
            val = _parse_int(raw.get(key))
        except ValueError:
            raise ValueError(_msg(err_key, lang, field=_msg(f'desktop_cfg_{key}', lang))) from None
        if val < 0:
            raise ValueError(_msg(err_key, lang, field=_msg(f'desktop_cfg_{key}', lang)))
        normalized[key] = val

    try:
        days = _parse_float(raw.get('source_full_scan_days'))
    except ValueError:
        raise ValueError(
            _msg('desktop_config_invalid_non_negative_number', lang, field=_msg('desktop_cfg_source_full_scan_days', lang))
        ) from None
    if days < 0:
        raise ValueError(
            _msg('desktop_config_invalid_non_negative_number', lang, field=_msg('desktop_cfg_source_full_scan_days', lang))
        )
    normalized['source_full_scan_days'] = _format_days_number(days)

    auth_server = raw.get('aliyun_auth_server')
    if not isinstance(auth_server, str):
        raise ValueError(_msg('desktop_config_invalid_auth_server', lang))
    auth_server = auth_server.strip().rstrip('/')
    parsed = urlsplit(auth_server)
    if (
        parsed.scheme not in ('http', 'https')
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(_msg('desktop_config_invalid_auth_server', lang))
    normalized['aliyun_auth_server'] = auth_server

    try:
        normalized['anonymous_stats'] = _parse_bool(raw.get('anonymous_stats'))
    except ValueError:
        raise ValueError(_msg('invalid_stats_setting', lang)) from None

    return normalized


def save_server_settings(
    values,
    *,
    config_path=None,
    https_pem_path=None,
    runtime_server=None,
    lang=None,
):
    https_info = read_https_info(https_pem_path)
    normalized = validate_server_settings(
        values,
        https_port=https_info['port'],
        https_enabled=https_info['enabled'],
        lang=lang,
    )
    with app_config.CONFIG_LOCK:
        parser = _read_parser(config_path)
        if not parser.has_section('tao'):
            parser.add_section('tao')
        for key in ALL_SERVER_KEYS:
            value = normalized[key]
            if key == 'anonymous_stats':
                parser.set('tao', key, 'true' if value else 'false')
            else:
                parser.set('tao', key, str(value))
        parser.remove_option('tao', 'source_full_scan_hours')
        if parser.has_option('tao', 'task_timeout'):
            parser.set('tao', 'task_timeout', str(normalized['timeout']))
        _atomic_write_ini(parser, config_path)

        server = runtime_server
        if server is None and app_config.sysConfig is not None:
            server = app_config.sysConfig['server']
        restart_required = False
        if server is not None:
            restart_required = any(server.get(key) != normalized[key] for key in RESTART_KEYS)
            for key in LIVE_KEYS:
                server[key] = normalized[key]
        else:
            restart_required = True
        return {
            'settings': normalized,
            'restart_required': restart_required,
        }


def _parse_theme(value):
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in DESKTOP_THEMES:
            return cleaned
    raise ValueError('invalid theme')


def load_desktop_prefs(config_path=None):
    prefs = dict(DESKTOP_DEFAULTS)
    with app_config.CONFIG_LOCK:
        try:
            parser = _read_parser(config_path)
        except Exception:
            return prefs
        if not parser.has_section('desktop'):
            return prefs
        section = parser['desktop']
        for key in DESKTOP_DEFAULTS:
            if key in section:
                try:
                    raw_val = section.get(key, raw=True)
                    prefs[key] = _parse_theme(raw_val) if key == 'theme' else _parse_bool(raw_val)
                except ValueError:
                    pass
    return prefs


def save_desktop_prefs(prefs, config_path=None):
    if not isinstance(prefs, dict):
        raise ValueError('invalid desktop preferences')
    normalized = load_desktop_prefs(config_path)
    for key in DESKTOP_DEFAULTS:
        if key in prefs:
            normalized[key] = _parse_theme(prefs[key]) if key == 'theme' else _parse_bool(prefs[key])
    with app_config.CONFIG_LOCK:
        parser = _read_parser(config_path)
        if not parser.has_section('desktop'):
            parser.add_section('desktop')
        for key, value in normalized.items():
            if isinstance(value, bool):
                parser.set('desktop', key, 'true' if value else 'false')
            else:
                parser.set('desktop', key, str(value))
        _atomic_write_ini(parser, config_path)
    return normalized
