"""LuCI access to the shared [tao] settings in the active data directory."""
import configparser
import json
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from common.config import edit_config_file
from common.dataPaths import data_path
from service.system.httpsListener import HttpsError, HttpsListener


LIMITS = {'port': (1, 65535), 'expires': (1, None), 'log_level': (0, 4),
          'console_level': (0, 4), 'log_save': (0, None), 'task_save': (0, None),
          'task_timeout': (0, None)}
_TIMEZONE_SET = None
_TIMEZONE_INDEX = None


def _resolve_timezone(value):
    global _TIMEZONE_SET, _TIMEZONE_INDEX
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError('invalid_timezone')
    if _TIMEZONE_SET is None:
        zones = available_timezones()
        _TIMEZONE_SET = frozenset(zones)
        _TIMEZONE_INDEX = {name.lower(): name for name in sorted(zones)}
    if value in _TIMEZONE_SET:
        ZoneInfo(value)
        return value
    canonical = _TIMEZONE_INDEX.get(value.lower())
    if canonical:
        ZoneInfo(canonical)
        return canonical
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError, OSError):
        raise ValueError('invalid_timezone') from None
    return value


def _enabled_https_port():
    try:
        port, enabled, _ = HttpsListener(None).read_config()
    except (HttpsError, OSError):
        return None
    return port if enabled else None


def read_settings():
    parser = configparser.ConfigParser(interpolation=None)
    path = data_path('config.ini')
    if path.exists():
        with path.open(encoding='utf-8') as source:
            parser.read_file(source)
    section = parser['tao'] if parser.has_section('tao') else {}
    result = {key: section[key] for key in LIMITS if key in section}
    if 'task_timeout' not in result and 'timeout' in section:
        result['task_timeout'] = section['timeout']
    for key, value in list(result.items()):
        try:
            number = int(value)
        except ValueError:
            del result[key]  # The service falls back to UCI or defaults.
            continue
        result[key] = str(max(1, number) if key == 'expires' else number)
    if section.get('tz'):
        try:
            result['tz'] = _resolve_timezone(section['tz'].strip())
        except (ValueError, ZoneInfoNotFoundError, OSError):
            pass
    if 'password' in section:
        result['passwordConfigured'] = bool(section['password'].strip() and section['password'] != 'RANDOM')
    https_port = _enabled_https_port()
    if https_port is not None:
        result['httpsPort'] = str(https_port)
    return result


def write_settings(values):
    if not isinstance(values, dict) or values.keys() - (LIMITS.keys() | {'password', 'tz'}):
        raise ValueError('invalid_fields')
    clean = {}
    https_port = _enabled_https_port() if 'port' in values else None
    for key, value in values.items():
        if key == 'password':
            if not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError('invalid_password')
            clean[key] = value or 'RANDOM'
        elif key == 'tz':
            clean[key] = _resolve_timezone(value)
        else:
            minimum, maximum = LIMITS[key]
            if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
                raise ValueError('invalid_number')
            number = int(value)
            if number < minimum or maximum is not None and number > maximum:
                raise ValueError('invalid_number')
            if key == 'port' and https_port is not None and number == https_port:
                raise ValueError('port_conflict_https')
            clean['timeout' if key == 'task_timeout' else key] = str(number)
    if clean:
        with edit_config_file() as parser:
            if 'timeout' in clean:
                parser.remove_option('tao', 'task_timeout')
            parser['tao'].update(clean)


def run_cli(write):
    try:
        if write:
            write_settings(json.load(sys.stdin))
        print(json.dumps({'ok': True, 'settings': read_settings()}))
        return 0
    except (OSError, ValueError, ZoneInfoNotFoundError, configparser.Error):
        print(json.dumps({'ok': False, 'code': 'config_error'}))
        return 1
