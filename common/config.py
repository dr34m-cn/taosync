import configparser
import logging
import math
import os
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from common.LNG import get_context_lang
from common.dataPaths import data_dir, data_path
from common.locales import t
from common.commonUtils import generatePasswd, readOrSet

sysConfig = None
DEFAULT_PASSWORD = 'RANDOM'
CONFIG_LOCK = threading.RLock()
EDITABLE_SETTINGS = ('task_save', 'timeout', 'aliyun_auth_server', 'source_full_scan_days', 'anonymous_stats')


def getPasswordStr():
    """
    获取加密字符串
    :return: 加密字符串
    """
    fileName = str(data_path('secret.key'))
    passwdStr = readOrSet(fileName, generatePasswd(256))
    return passwdStr


def getConfig():
    global sysConfig
    if sysConfig is None:
        passwdStr = getPasswordStr()
        dbname = str(data_path('taoSync.db'))
        sCfg = {
            'port': 8023,
            'expires': 2,
            'log_level': 1,
            'console_level': 2,
            'log_save': 7,
            'task_save': 0,
            'timeout': 72,
            'anonymous_stats': True,
            'source_full_scan_days': 15,
            'aliyun_auth_server': 'https://taoapi.dr34m.cn'
        }
        password = os.getenv('TAO_PASSWORD')
        if password is None:
            password = os.getenv('TAO_PASSWD', DEFAULT_PASSWORD)

        def readValue(key, value):
            if key == 'expires':
                return max(1, int(value))
            if key == 'anonymous_stats':
                try:
                    return configparser.ConfigParser.BOOLEAN_STATES[value.strip().lower()]
                except KeyError:
                    raise ValueError('invalid boolean') from None
            if key == 'source_full_scan_days':
                return float(value)
            if isinstance(sCfg[key], int):
                return int(value)
            return value.strip() or sCfg[key]

        for key in sCfg:
            envKey = 'TAO_TASK_TIMEOUT' if key == 'timeout' else 'TAO_' + key.upper()
            value = os.getenv(envKey)
            try:
                if key == 'source_full_scan_days' and value is None:
                    hours = os.getenv('TAO_SOURCE_FULL_SCAN_HOURS')
                    if hours is not None:
                        sCfg[key] = float(hours) / 24
                elif value is not None:
                    sCfg[key] = readValue(key, value)
            except (TypeError, ValueError):
                logging.getLogger().error(f'环境变量读取失败_/_Invalid environment setting: {envKey}')
        config_path = str(data_path('config.ini'))
        if os.path.exists(config_path):
            try:
                cfg = configparser.ConfigParser(interpolation=None)
                cfg.read(config_path, encoding='utf8')
                if cfg.has_section('tao'):
                    tao = cfg['tao']
                    if 'password' in tao:
                        password = tao.get('password', raw=True)
                    for keyItem in sCfg:
                        option = keyItem
                        if keyItem == 'timeout' and 'task_timeout' in tao:
                            option = 'task_timeout'
                        elif keyItem == 'source_full_scan_days' and keyItem not in tao:
                            option = 'source_full_scan_hours'
                        if option in tao:
                            try:
                                value = readValue(keyItem, tao.get(option, raw=True))
                                sCfg[keyItem] = value / 24 if option == 'source_full_scan_hours' else value
                            except (TypeError, ValueError):
                                logging.getLogger().error(f'配置项读取失败_/_Invalid config setting: {option}')
            except Exception as e:
                logger = logging.getLogger()
                error_type = type(e).__name__
                logger.error(f"配置文件读取失败，将使用环境变量或默认配置_/_config.ini read error: {error_type}")
        if not password or not password.strip():
            password = DEFAULT_PASSWORD
        sysConfig = {
            'db': {
                'dbname': dbname
            },
            'server': {
                'passwdStr': passwdStr,
                'password': password,
                **sCfg
            }
        }
    return sysConfig


def anonymousStatsEnabled():
    # Optional reporting must never initialize configuration or touch disk.
    return sysConfig is not None and sysConfig['server'].get('anonymous_stats') is True


def getSettings():
    with CONFIG_LOCK:
        server = getConfig()['server']
        return {key: server[key] for key in EDITABLE_SETTINGS}


def _is_openwrt_runtime():
    if (os.getenv('TAO_RUNTIME') or '').strip().lower() == 'openwrt':
        return True
    root = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))
    marker = root / 'build-target.txt'
    try:
        return marker.is_file() and marker.read_text(encoding='utf-8').strip().startswith('openwrt-')
    except OSError:
        return False


@contextmanager
def edit_config_file():
    """Serialize OpenWrt CLI and WebUI read-modify-write operations across processes."""
    directory = data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'config.ini'
    lock = None
    try:
        if os.name == 'posix' and _is_openwrt_runtime():
            import fcntl
            lock = (directory / '.config.lock').open('a+b')
            fcntl.flock(lock, fcntl.LOCK_EX)
        parser = configparser.ConfigParser(interpolation=None)
        if path.exists():
            with path.open(encoding='utf-8') as source:
                parser.read_file(source)
        if not parser.has_section('tao'):
            parser.add_section('tao')
        yield parser
        fd, temporary = tempfile.mkstemp(prefix='config-', suffix='.ini', dir=directory)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as output:
                parser.write(output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)
    finally:
        if lock is not None:
            lock.close()


def updateSettings(values):
    if not isinstance(values, dict) or not values or set(values) - set(EDITABLE_SETTINGS):
        raise ValueError('Unsupported settings')
    normalized = {}
    for key, value in values.items():
        if key == 'anonymous_stats':
            if type(value) is not bool:
                raise ValueError(t('invalid_stats_setting', get_context_lang()))
        elif key == 'aliyun_auth_server':
            if not isinstance(value, str):
                raise ValueError('aliyun_auth_server must be an HTTP(S) URL')
            value = value.strip().rstrip('/')
            url = urlsplit(value)
            if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError('aliyun_auth_server must be an HTTP(S) URL')
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f'{key} must be a non-negative number')
            if key != 'source_full_scan_days':
                if value != int(value):
                    raise ValueError(f'{key} must be an integer')
                value = int(value)
        normalized[key] = value
    with CONFIG_LOCK:
        server = getConfig()['server']
        settings = {key: normalized.get(key, server[key]) for key in EDITABLE_SETTINGS}
        with edit_config_file() as parser:
            for key, value in settings.items():
                if key in normalized or not parser.has_option('tao', key):
                    parser.set('tao', key, str(value))
            parser.remove_option('tao', 'source_full_scan_hours')
            if 'timeout' in normalized and parser.has_option('tao', 'task_timeout'):
                parser.set('tao', 'task_timeout', str(settings['timeout']))
        server.update(settings)
        return settings
