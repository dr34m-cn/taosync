"""Windows Desktop (GUI + system tray) entry point for TaoSync."""
import os
import sys
from pathlib import Path

os.environ['TAO_DESKTOP_MODE'] = '1'

from service.system import updateLauncher, windowsAutostart, windowsTray


def _resolve_app_dir():
    app_dir_env = (os.environ.get('TAO_APP_DIR') or '').strip()
    if app_dir_env:
        return Path(app_dir_env).resolve()
    if getattr(sys, 'frozen', False):
        return updateLauncher.executable().parent.resolve()
    return Path.cwd().resolve()


def _main():
    frozen = bool(getattr(sys, 'frozen', False))
    if frozen and sys.argv[1:2] != [updateLauncher.WORKER]:
        base = updateLauncher.executable()
        app_dir = base.parent.resolve()
        os.chdir(app_dir)
        guard = windowsTray.SingleInstanceGuard(app_dir)
        if not guard.acquire():
            guard.notify_existing()
            sys.exit(0)
        try:
            sys.exit(updateLauncher.supervise(base, sys.argv[1:], working_dir=app_dir))
        finally:
            guard.release()

    if frozen and sys.argv[1:2] == [updateLauncher.WORKER]:
        del sys.argv[1]

    app_dir = _resolve_app_dir()
    if frozen:
        os.chdir(app_dir)

    guard = None
    if not frozen:
        guard = windowsTray.SingleInstanceGuard(app_dir)
        if not guard.acquire():
            guard.notify_existing()
            sys.exit(0)

    try:
        from service.system.windowsDesktopApp import WindowsDesktopApp

        frontend_path = Path(sys._MEIPASS) if frozen else Path(__file__).resolve().parent
        start_minimized = any(arg.lower() == windowsAutostart.MINIMIZED_FLAG for arg in sys.argv[1:])
        app = WindowsDesktopApp(
            app_dir=app_dir,
            frontend_path=frontend_path,
            start_minimized=start_minimized,
        )
        sys.exit(app.run())
    finally:
        if guard is not None:
            guard.release()


if __name__ == '__main__':
    _main()
