"""Windows per-user auto-start management via HKCU Run registry key."""
import os
import shlex
import sys
from pathlib import Path

from service.system import updateLauncher

RUN_KEY_PATH = r'Software\Microsoft\Windows\CurrentVersion\Run'
VALUE_NAME = 'TaoSync'
MINIMIZED_FLAG = '--minimized'

if os.name == 'nt':
    import winreg
else:  # pragma: no cover - non-Windows hosts
    winreg = None


class _WinRegStore:
    def __init__(self, key_path=RUN_KEY_PATH):
        self._key_path = key_path

    def get(self, name):
        if winreg is None:
            return None
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._key_path, 0, winreg.KEY_READ) as key:
                value, _kind = winreg.QueryValueEx(key, name)
                return value if isinstance(value, str) else None
        except FileNotFoundError:
            return None

    def set(self, name, value):
        if winreg is None:
            raise OSError('Windows registry is unavailable on this platform')
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            self._key_path,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, str(value))

    def delete(self, name):
        if winreg is None:
            return
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            return


def _default_store():
    return _WinRegStore()


def is_supported(store=None):
    return store is not None or (os.name == 'nt' and winreg is not None)


def resolve_launcher_target():
    """Return (executable_path, script_path_or_none) for auto-start registration."""
    launcher_env = (os.environ.get('TAO_LAUNCHER_EXE') or '').strip()
    if launcher_env:
        return str(Path(launcher_env).resolve()), None
    if getattr(sys, 'frozen', False):
        return str(updateLauncher.executable()), None
    exe = Path(sys.executable).resolve()
    pythonw = exe.with_name('pythonw.exe')
    if os.name == 'nt' and exe.name.lower() == 'python.exe' and pythonw.is_file():
        exe = pythonw
    script = Path(__file__).resolve().parents[2] / 'main_windows_desktop.py'
    return str(exe), str(script)


def _quote_windows_arg(arg):
    text = str(arg)
    if not text:
        return '""'
    if any(ch in text for ch in (' ', '\t', '"')):
        return '"' + text.replace('"', '\\"') + '"'
    return text


def build_startup_command(executable, *, minimized=True, script_path=None):
    parts = [f'"{executable}"']
    if script_path:
        parts.append(f'"{script_path}"')
    if minimized:
        parts.append(MINIMIZED_FLAG)
    return ' '.join(parts)


def parse_startup_command(command):
    if not isinstance(command, str) or not command.strip():
        return {'executable': None, 'script': None, 'minimized': False, 'args': []}
    try:
        tokens = shlex.split(command, posix=False)
    except ValueError:
        tokens = command.strip().split()
    cleaned = [tok[1:-1] if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"' else tok for tok in tokens]
    if not cleaned:
        return {'executable': None, 'script': None, 'minimized': False, 'args': []}
    executable = cleaned[0]
    rest = cleaned[1:]
    minimized = any(arg.lower() == MINIMIZED_FLAG for arg in rest)
    non_flags = [arg for arg in rest if not arg.startswith('-')]
    script = non_flags[0] if non_flags else None
    return {
        'executable': executable,
        'script': script,
        'minimized': minimized,
        'args': rest,
    }


def _normalize_path(path):
    if not path:
        return ''
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def get_autostart_status(executable=None, *, script_path=None, store=None):
    supported = is_supported(store)
    if executable is None:
        executable, default_script = resolve_launcher_target()
        if script_path is None:
            script_path = default_script
    active_store = _default_store() if store is None else store
    command = active_store.get(VALUE_NAME) if supported else None
    parsed = parse_startup_command(command) if command else None
    registered = bool(parsed and parsed['executable'])
    matches_target = False
    if registered:
        exe_match = _normalize_path(parsed['executable']) == _normalize_path(executable)
        if script_path:
            script_match = bool(parsed['script']) and _normalize_path(parsed['script']) == _normalize_path(script_path)
            matches_target = exe_match and script_match
        else:
            matches_target = exe_match and not parsed['script']
    return {
        'supported': supported,
        'enabled': registered and matches_target,
        'registered': registered,
        'path_mismatch': registered and not matches_target,
        'minimized': bool(parsed['minimized']) if registered else True,
        'command': command,
        'registered_exe': parsed['executable'] if registered else None,
        'expected_exe': executable,
    }


def set_autostart(enabled, *, minimized=True, executable=None, script_path=None, store=None):
    if not is_supported(store):
        raise OSError('Auto-start is only supported on Windows')
    if executable is None:
        executable, default_script = resolve_launcher_target()
        if script_path is None:
            script_path = default_script
    active_store = _default_store() if store is None else store
    if enabled:
        cmd = build_startup_command(executable, minimized=bool(minimized), script_path=script_path)
        active_store.set(VALUE_NAME, cmd)
    else:
        active_store.delete(VALUE_NAME)
    return get_autostart_status(executable=executable, script_path=script_path, store=active_store)
