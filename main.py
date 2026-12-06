import asyncio
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path

from service.system import programUpdate, updateLauncher


def _env_flag(name):
    return (os.getenv(name) or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _reset_password_cli(args):
    from common import dataPaths, locales
    from service.system import userService

    def _emit(payload, code):
        print(json.dumps(payload, ensure_ascii=True))
        return code

    db_path = dataPaths.data_path('taoSync.db')
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return _emit({
            'ok': False,
            'code': 'db_not_found',
            'error': 'TaoSync database not found.',
        }, 1)

    custom_password = None
    if '--password-stdin' in args:
        raw_input = sys.stdin.read()
        trimmed_eol = raw_input.rstrip('\r\n')
        if trimmed_eol.strip():
            custom_password = trimmed_eol

    try:
        conn = sqlite3.connect(str(db_path), timeout=30)
        try:
            cur = conn.cursor()
            has_users = cur.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='user_list'"
            ).fetchone()[0]
            if not has_users or cur.execute("SELECT count(*) FROM user_list").fetchone()[0] == 0:
                return _emit({
                    'ok': False,
                    'code': 'db_not_found',
                    'error': 'TaoSync database is not initialized yet.',
                }, 1)
        finally:
            conn.close()
    except Exception as exc:
        return _emit({
            'ok': False,
            'code': 'reset_failed',
            'error': str(exc),
        }, 1)

    try:
        locales.initLang()
        result = userService.resetPrimaryPasswd(custom_password)
    except ValueError as exc:
        return _emit({
            'ok': False,
            'code': 'invalid_password',
            'error': str(exc),
        }, 1)
    except Exception as exc:
        return _emit({
            'ok': False,
            'code': 'reset_failed',
            'error': str(exc),
        }, 1)

    return _emit({
        'ok': True,
        'userName': result['userName'],
        'password': result['passwd'],
        'generated': custom_password is None,
    }, 0)


def _handle_cli_flags(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if '--version' in args:
        version = programUpdate.current_version() or 'unknown'
        target = programUpdate.platform_target()
        print(f'taoSync {version} ({target})')
        return 0
    if '--reset-password' in args:
        return _reset_password_cli(args)
    if '--read-openwrt-config' in args or '--write-openwrt-config' in args:
        from common.openwrtConfig import run_cli
        return run_cli('--write-openwrt-config' in args)
    if '--check-runtime' in args:
        from zoneinfo import ZoneInfo
        import apscheduler  # noqa: F401
        import cryptography  # noqa: F401
        import httpx  # noqa: F401
        import paramiko  # noqa: F401
        import smbprotocol  # noqa: F401
        import tornado  # noqa: F401
        import yaml  # noqa: F401

        ZoneInfo('Asia/Shanghai')
        root = Path(getattr(sys, '_MEIPASS', '.'))
        if not (root / 'front' / 'index.html').is_file():
            raise RuntimeError(f'Missing frontend entry under {root}')
        if not (root / 'locales' / 'zh_CN.yaml').is_file():
            raise RuntimeError(f'Missing locale data under {root}')
        version = programUpdate.current_version() or 'unknown'
        target = programUpdate.platform_target()
        print(f'taoSync runtime OK: {version} ({target})')
        return 0
    return None


def _should_supervise(argv=None):
    if not getattr(sys, 'frozen', False):
        return False
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] == [updateLauncher.WORKER]:
        return False
    if _env_flag('TAO_NO_SUPERVISOR') or programUpdate.is_openwrt():
        return False
    return True


if __name__ == '__main__':
    _cli_exit = _handle_cli_flags()
    if _cli_exit is not None:
        sys.exit(_cli_exit)
    if getattr(sys, 'frozen', False):
        if _should_supervise():
            sys.exit(updateLauncher.supervise(updateLauncher.executable(), sys.argv[1:]))
        if sys.argv[1:2] == [updateLauncher.WORKER]:
            del sys.argv[1]

from tornado.web import Application, RequestHandler, StaticFileHandler

from common.config import getConfig
from common.LNG import G
from controller import systemController, jobController, notifyController, updateController
from service.system import onStart
from service.system.httpsListener import HttpsListener


class MainIndex(RequestHandler):
    def initialize(self, frontend_path=None):
        self._frontend_path = frontend_path

    def get(self):
        self.set_header('Cache-Control', 'no-store')
        root = self._frontend_path if self._frontend_path is not None else frontendPath
        self.render(os.path.join(root, "front/index.html"))


def make_app(server_cfg=None, frontend_path=None):
    srv = server if server_cfg is None else server_cfg
    front_root = frontendPath if frontend_path is None else frontend_path
    # 以/svr/noAuth开头的请求无需鉴权，例如登录等
    return Application([
        (r"/svr/noAuth/login", systemController.Login),
        (r"/svr/user", systemController.User),
        (r"/svr/settings", systemController.Settings),
        (r"/svr/settings/https", systemController.Https),
        (r"/svr/settings/api-key", systemController.ApiKey),
        (r"/svr/settings/update", updateController.UpdateInfo),
        (r"/svr/settings/update/check", updateController.UpdateCheck),
        (r"/svr/settings/update/releases", updateController.UpdateReleases),
        (r"/svr/settings/update/online", updateController.OnlineUpdate),
        (r"/svr/settings/update/online/install", updateController.AndroidInstallTrigger),
        (r"/svr/settings/update/online/package", updateController.OnlineUpdatePackage),
        (r"/svr/settings/update/upload", updateController.ProgramUpload),
        (r"/svr/language", systemController.Language),
        (r"/svr/alist", jobController.Alist),
        (r"/svr/storage", jobController.Storage),
        (r"/svr/job", jobController.Job),
        (r"/svr/job/groups", jobController.JobGroups),
        (r"/svr/job/links", jobController.JobLinks),
        (r"/svr/notify", notifyController.Notify),
        (r"/(?:index\.html)?", MainIndex, {"frontend_path": front_root}),
        (r"/(.*)", StaticFileHandler,
         {"path": os.path.join(front_root, "front")})
    ], cookie_secret=srv['passwdStr'])


async def main():
    app = make_app()
    logger = logging.getLogger()
    restart = asyncio.Event()
    http = app.listen(server['port'])
    https = app.settings['https_listener'] = HttpsListener(app, http_port=int(server['port']))
    https.restore()
    if getattr(sys, 'frozen', False) and os.getenv('TAO_UPDATE_CHANNEL') and not programUpdate.is_openwrt():
        app.settings['restart_for_update'] = restart.set
        (Path(os.environ['TAO_UPDATE_CHANNEL']) / 'ready').touch()
    successMsg = G('running_success').format(url=f"http://127.0.0.1:{server['port']}/")
    logger.critical(successMsg)
    await restart.wait()
    http.stop()
    if https.server:
        https.server.stop()
        await https.server.close_all_connections()
    await http.close_all_connections()
    logging.shutdown()
    os._exit(updateLauncher.RESTART)  # Do not wait for idle scheduler/executor threads.


if __name__ == "__main__":
    onStart.init()
    cfg = getConfig()
    frontendPath = sys._MEIPASS if getattr(sys, 'frozen', False) else '.'
    # 后端配置
    server = cfg['server']
    asyncio.run(main())
