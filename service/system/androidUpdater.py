"""Android APK online update staging, verification, and PackageInstaller bridge."""
import asyncio
import hashlib
import hmac
import json
import os
import time
import zipfile
from pathlib import Path

from common.androidPaths import resolve_android_data_root

ANDROID_TARGET = 'android-arm64-v8a+armeabi-v7a'
STAGED_APK_FILENAME = 'taosync-update.apk'
INSTALL_STATE_FILENAME = 'install_state.json'
ACTIVITY_HANDOFF_TIMEOUT = 1.5
INSTALL_RESULT_WAIT_TIMEOUT = 4.0
INSTALL_POLL_INTERVAL = 0.1
FINAL_OR_PROMPTED_STATES = frozenset({
    'prompted',
    'permission_required',
    'background_blocked',
    'install_cancelled',
    'installed',
    'failed',
})


def is_android(env=None):
    env_map = os.environ if env is None else env
    return bool((env_map.get('ANDROID_PRIVATE') or '').strip() and (env_map.get('ANDROID_ARGUMENT') or '').strip())


def update_dir(env=None):
    app_dir = str(Path(__file__).resolve().parents[2])
    data_root = resolve_android_data_root(app_dir, env=env)
    return Path(data_root) / 'data' / 'update'


def staged_apk_path(env=None):
    return update_dir(env=env) / STAGED_APK_FILENAME


def install_state_path(env=None):
    return update_dir(env=env) / INSTALL_STATE_FILENAME


def validate_apk_file(path, limit):
    apk_path = Path(path)
    try:
        size = apk_path.stat().st_size
    except OSError as exc:
        raise ValueError('update_apk_invalid') from exc
    if not 0 < size <= limit:
        raise ValueError('update_size')
    try:
        with zipfile.ZipFile(apk_path) as archive:
            if 'AndroidManifest.xml' not in archive.namelist():
                raise ValueError('update_apk_invalid')
    except zipfile.BadZipFile as exc:
        raise ValueError('update_apk_invalid') from exc
    return size


def stage_verified_apk(temporary, env=None):
    dest = staged_apk_path(env=env)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp_path = Path(temporary)
    try:
        temp_path.chmod(0o600)
    except OSError:
        pass
    os.replace(temp_path, dest)
    clear_install_state(env=env)
    return dest


def verify_staged_apk_digest(path, expected_digest, limit):
    apk_path = Path(path)
    if not apk_path.is_file() or not expected_digest:
        return False
    try:
        size = apk_path.stat().st_size
    except OSError:
        return False
    if not 0 < size <= limit:
        return False
    digest = hashlib.sha256()
    try:
        with apk_path.open('rb') as fp:
            while True:
                chunk = fp.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return False
    return hmac.compare_digest(digest.hexdigest(), expected_digest)


def clear_install_state(env=None):
    try:
        install_state_path(env=env).unlink(missing_ok=True)
    except OSError:
        pass


def read_install_state(expected_id=None, env=None):
    path = install_state_path(env=env)
    try:
        raw = path.read_text(encoding='utf-8')
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if expected_id is not None and data.get('id') != expected_id:
        return None
    status = data.get('status')
    if not isinstance(status, str) or not status:
        return None
    return {
        'id': data.get('id'),
        'status': status,
        'message': data.get('message') if isinstance(data.get('message'), str) else '',
    }


_CACHED_BRIDGE_CLASSES = None


class _ReflectiveApkInstaller:
    """Invoke ApkInstaller via Context.getClassLoader().loadClass() when JNI FindClass
    runs on a thread whose class loader cannot see packaged app DEX classes."""

    def __init__(self, java_class, context_cls, string_cls, caster=None):
        self._java_class = java_class
        self._context_cls = context_cls
        self._string_cls = string_cls
        self._caster = caster

    @classmethod
    def from_context(cls, ctx, autoclass_fn=None, cast_fn=None):
        if autoclass_fn is None or cast_fn is None:
            from jnius import autoclass as _autoclass, cast as _cast
            if autoclass_fn is None:
                autoclass_fn = _autoclass
            if cast_fn is None:
                cast_fn = _cast
        loader = ctx.getClassLoader()
        if loader is None:
            raise RuntimeError('Android ClassLoader unavailable')
        java_class = loader.loadClass('com.github.taosync.ApkInstaller')
        java_lang_class = autoclass_fn('java.lang.Class')
        context_cls = java_lang_class.forName('android.content.Context')
        string_cls = java_lang_class.forName('java.lang.String')
        return cls(java_class, context_cls, string_cls, caster=cast_fn)

    @staticmethod
    def _is_invoke_signature_error(exc):
        if isinstance(exc, TypeError):
            return True
        # Real Java runtime exceptions raised inside the invoked method carry a
        # JVM exception class name (e.g. InvocationTargetException) or message.
        if getattr(exc, 'classname', None):
            return False
        text = str(exc).lower()
        if 'jvm exception occurred' in text or 'invocationtargetexception' in text:
            return False
        return any(marker in text for marker in (
            'number of argument',
            'no methods matching',
            'invalid call',
            'invalid instance',
            'argument',
            'signature',
        ))

    def _to_python_str(self, value):
        if value is None or isinstance(value, str):
            return value
        if self._caster is not None:
            try:
                casted = self._caster('java.lang.String', value)
                if isinstance(casted, str):
                    return casted
                if hasattr(casted, 'toString'):
                    text = casted.toString()
                    if isinstance(text, str):
                        return text
            except Exception:
                pass
        if hasattr(value, 'toString'):
            text = value.toString()
            if isinstance(text, str):
                return text
        return str(value)

    def _invoke_static(self, name, *args):
        param_types = [self._context_cls] + [self._string_cls] * (len(args) - 1)
        method = self._java_class.getMethod(name, param_types)
        if not hasattr(method, 'invoke') and self._caster is not None:
            method = self._caster('java.lang.reflect.Method', method)
        try:
            return method.invoke(None, *args)
        except Exception as exc:
            if not self._is_invoke_signature_error(exc):
                raise
            return method.invoke(None, list(args))

    def installApk(self, context, apk_path, request_id, state_path):
        return self._to_python_str(self._invoke_static('installApk', context, apk_path, request_id, state_path))

    def requestInstallFromService(self, service_context, apk_path, request_id, state_path):
        return self._invoke_static('requestInstallFromService', service_context, apk_path, request_id, state_path)


def _load_android_classes():
    global _CACHED_BRIDGE_CLASSES
    if _CACHED_BRIDGE_CLASSES is not None:
        return _CACHED_BRIDGE_CLASSES

    from jnius import autoclass, cast

    py_activity = autoclass('org.kivy.android.PythonActivity')
    py_service = autoclass('org.kivy.android.PythonService')
    try:
        installer = autoclass('com.github.taosync.ApkInstaller')
    except Exception:
        ctx = getattr(py_activity, 'mActivity', None) or getattr(py_service, 'mService', None)
        if ctx is None:
            raise
        installer = _ReflectiveApkInstaller.from_context(ctx, autoclass_fn=autoclass, cast_fn=cast)

    _CACHED_BRIDGE_CLASSES = (py_activity, py_service, installer)
    return _CACHED_BRIDGE_CLASSES


def preload_android_bridge():
    """Preload pyjnius classes on the main Java/JNI thread so later calls avoid system-classloader lookup."""
    return _load_android_classes()


def _resolve_android_bridge():
    py_activity, py_service, installer = _load_android_classes()
    activity = getattr(py_activity, 'mActivity', None)
    service = getattr(py_service, 'mService', None)
    return activity, service, installer


async def _wait_for_state(request_id, targets, timeout, env=None):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        state = read_install_state(expected_id=request_id, env=env)
        if state is not None:
            last = state
            if state['status'] in targets:
                return state
        await asyncio.sleep(INSTALL_POLL_INTERVAL)
    return read_install_state(expected_id=request_id, env=env) or last


async def trigger_install(apk_path, request_id, env=None):
    """Trigger Android's system APK installer, preferring the foreground Activity process."""
    clear_install_state(env=env)
    state_file = install_state_path(env=env)
    state_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    # Resolve pyjnius classes directly on the event-loop (main) thread so JNI FindClass
    # uses the APK's PathClassLoader rather than a worker thread's system class loader.
    try:
        activity, service, installer = _resolve_android_bridge()
    except Exception as exc:
        return {'status': 'failed', 'message': str(exc)}

    apk_str = str(Path(apk_path))
    state_str = str(state_file)

    if activity is not None:
        try:
            outcome = await asyncio.to_thread(installer.installApk, activity, apk_str, request_id, state_str)
        except Exception as exc:
            return {'status': 'failed', 'message': str(exc)}
        if outcome == 'permission_required':
            return {'status': 'permission_required', 'message': ''}
        if outcome == 'failed':
            state = read_install_state(expected_id=request_id, env=env)
            return state or {'status': 'failed', 'message': ''}
        state = await _wait_for_state(request_id, FINAL_OR_PROMPTED_STATES, INSTALL_RESULT_WAIT_TIMEOUT, env=env)
        return state or {'status': 'prompted', 'message': ''}

    if service is None:
        return {'status': 'failed', 'message': 'Android context unavailable'}

    try:
        installer.requestInstallFromService(service, apk_str, request_id, state_str)
    except Exception as exc:
        return {'status': 'failed', 'message': str(exc)}
    handoff = await _wait_for_state(
        request_id,
        FINAL_OR_PROMPTED_STATES | {'accepted'},
        ACTIVITY_HANDOFF_TIMEOUT,
        env=env,
    )
    if handoff is not None:
        if handoff['status'] in FINAL_OR_PROMPTED_STATES:
            return handoff
        settled = await _wait_for_state(
            request_id,
            FINAL_OR_PROMPTED_STATES,
            INSTALL_RESULT_WAIT_TIMEOUT,
            env=env,
        )
        return settled or {'status': 'prompted', 'message': ''}

    try:
        outcome = await asyncio.to_thread(installer.installApk, service, apk_str, request_id, state_str)
    except Exception as exc:
        return {'status': 'failed', 'message': str(exc)}
    if outcome == 'permission_required':
        return {'status': 'permission_required', 'message': ''}
    if outcome == 'failed':
        state = read_install_state(expected_id=request_id, env=env)
        return state or {'status': 'failed', 'message': ''}
    settled = await _wait_for_state(
        request_id,
        FINAL_OR_PROMPTED_STATES,
        INSTALL_RESULT_WAIT_TIMEOUT,
        env=env,
    )
    return settled or {'status': 'prompted', 'message': ''}
