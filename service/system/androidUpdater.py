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


def _resolve_android_bridge():
    from jnius import autoclass

    activity = getattr(autoclass('org.kivy.android.PythonActivity'), 'mActivity', None)
    service = getattr(autoclass('org.kivy.android.PythonService'), 'mService', None)
    installer = autoclass('com.github.taosync.ApkInstaller')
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

    try:
        activity, service, installer = await asyncio.to_thread(_resolve_android_bridge)
    except Exception as exc:
        return {'status': 'failed', 'message': str(exc)}

    apk_str = str(Path(apk_path))
    state_str = str(state_file)

    if activity is not None:
        outcome = await asyncio.to_thread(installer.installApk, activity, apk_str, request_id, state_str)
        if outcome == 'permission_required':
            return {'status': 'permission_required', 'message': ''}
        if outcome == 'failed':
            state = read_install_state(expected_id=request_id, env=env)
            return state or {'status': 'failed', 'message': ''}
        state = await _wait_for_state(request_id, FINAL_OR_PROMPTED_STATES, INSTALL_RESULT_WAIT_TIMEOUT, env=env)
        return state or {'status': 'prompted', 'message': ''}

    if service is None:
        return {'status': 'failed', 'message': 'Android context unavailable'}

    await asyncio.to_thread(installer.requestInstallFromService, service, apk_str, request_id, state_str)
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

    outcome = await asyncio.to_thread(installer.installApk, service, apk_str, request_id, state_str)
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
