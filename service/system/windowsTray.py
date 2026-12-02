"""Native Win32 system tray, HiDPI, theme, and single-instance helpers (stdlib ctypes only)."""
import ctypes
import hashlib
import logging
import os
import threading
from pathlib import Path

if os.name == 'nt':
    from ctypes import wintypes
    import winreg
else:  # pragma: no cover - non-Windows hosts
    wintypes = None
    winreg = None


def instance_id_for_dir(app_dir):
    normalized = os.path.normcase(os.path.normpath(os.path.abspath(str(app_dir))))
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]


def mutex_name_for_dir(app_dir):
    return f'Local\\TaoSyncDesktop_{instance_id_for_dir(app_dir)}'


def window_class_for_dir(app_dir):
    return f'TaoSyncDesktopTray_{instance_id_for_dir(app_dir)}'


def wake_message_name_for_dir(app_dir):
    return f'TaoSyncDesktopShow_{instance_id_for_dir(app_dir)}'


def enable_dpi_awareness():
    if os.name != 'nt':
        return
    try:
        user32 = ctypes.windll.user32
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def is_windows_dark_theme():
    if os.name != 'nt' or winreg is None:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize',
            0,
            winreg.KEY_READ,
        ) as key:
            value, _kind = winreg.QueryValueEx(key, 'AppsUseLightTheme')
            return int(value) == 0
    except Exception:
        return False


def apply_window_dark_titlebar(hwnd, dark):
    if os.name != 'nt' or not hwnd:
        return False
    try:
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
        value = wintypes.BOOL(1 if dark else 0)
        # Windows 10 2004+ / Windows 11 uses attribute 20; older Windows 10 builds use 19.
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                wintypes.DWORD(attr),
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if res == 0:
                try:
                    # Force non-client frame repaint so the titlebar updates immediately.
                    SWP_NOSIZE = 0x0001
                    SWP_NOMOVE = 0x0002
                    SWP_NOZORDER = 0x0004
                    SWP_NOACTIVATE = 0x0010
                    SWP_FRAMECHANGED = 0x0020
                    user32 = ctypes.windll.user32
                    user32.SetWindowPos.argtypes = [
                        wintypes.HWND, wintypes.HWND,
                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        wintypes.UINT,
                    ]
                    user32.SetWindowPos.restype = wintypes.BOOL
                    user32.SetWindowPos(
                        wintypes.HWND(hwnd),
                        wintypes.HWND(0),
                        0, 0, 0, 0,
                        SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                    )
                except Exception:
                    pass
                return True
    except Exception:
        pass
    return False


if os.name == 'nt':
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _user32 = ctypes.WinDLL('user32', use_last_error=True)
    _shell32 = ctypes.WinDLL('shell32', use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    ERROR_ALREADY_EXISTS = 183
    WM_NULL = 0x0000
    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_COMMAND = 0x0111
    WM_USER = 0x0400
    WM_TRAYICON = WM_USER + 20
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_CONTEXTMENU = 0x007B

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002

    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    NIF_INFO = 0x00000010
    NIIF_INFO = 0x00000001

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x00000010
    LR_DEFAULTSIZE = 0x00000040
    IDI_APPLICATION = 32512

    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    TPM_LEFTALIGN = 0x0000
    TPM_BOTTOMALIGN = 0x0020
    TPM_RIGHTBUTTON = 0x0002

    MENU_ID_SHOW = 1001
    MENU_ID_OPEN_WEB = 1002
    MENU_ID_RESTART = 1003
    MENU_ID_EXIT = 1004

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ('style', wintypes.UINT),
            ('lpfnWndProc', WNDPROC),
            ('cbClsExtra', ctypes.c_int),
            ('cbWndExtra', ctypes.c_int),
            ('hInstance', wintypes.HINSTANCE),
            ('hIcon', wintypes.HICON),
            ('hCursor', wintypes.HANDLE),
            ('hbrBackground', wintypes.HBRUSH),
            ('lpszMenuName', wintypes.LPCWSTR),
            ('lpszClassName', wintypes.LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ('cbSize', wintypes.DWORD),
            ('hWnd', wintypes.HWND),
            ('uID', wintypes.UINT),
            ('uFlags', wintypes.UINT),
            ('uCallbackMessage', wintypes.UINT),
            ('hIcon', wintypes.HICON),
            ('szTip', wintypes.WCHAR * 128),
            ('dwState', wintypes.DWORD),
            ('dwStateMask', wintypes.DWORD),
            ('szInfo', wintypes.WCHAR * 256),
            ('uTimeoutOrVersion', wintypes.UINT),
            ('szInfoTitle', wintypes.WCHAR * 64),
            ('dwInfoFlags', wintypes.DWORD),
        ]

    _kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.CreateMutexW.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

    _user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.DefWindowProcW.restype = LRESULT
    _user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    _user32.RegisterClassW.restype = wintypes.ATOM
    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.UnregisterClassW.restype = wintypes.BOOL
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.PostMessageW.restype = wintypes.BOOL
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = wintypes.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.TranslateMessage.restype = wintypes.BOOL
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = LRESULT
    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _user32.PostQuitMessage.restype = None
    _user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    _user32.RegisterWindowMessageW.restype = wintypes.UINT
    _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowW.restype = wintypes.HWND
    _user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    _user32.LoadImageW.restype = wintypes.HANDLE
    _user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    _user32.LoadIconW.restype = wintypes.HICON
    _user32.DestroyIcon.argtypes = [wintypes.HICON]
    _user32.DestroyIcon.restype = wintypes.BOOL
    _user32.CreatePopupMenu.argtypes = []
    _user32.CreatePopupMenu.restype = wintypes.HMENU
    _user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    _user32.AppendMenuW.restype = wintypes.BOOL
    _user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
    _user32.SetMenuDefaultItem.restype = wintypes.BOOL
    _user32.DestroyMenu.argtypes = [wintypes.HMENU]
    _user32.DestroyMenu.restype = wintypes.BOOL
    _user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
    ]
    _user32.TrackPopupMenu.restype = wintypes.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    _user32.AllowSetForegroundWindow.restype = wintypes.BOOL

    _shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    _shell32.Shell_NotifyIconW.restype = wintypes.BOOL


class SingleInstanceGuard:
    """Prevent duplicate TaoSync Desktop instances for the same installation directory."""

    def __init__(self, app_dir):
        self.app_dir = str(app_dir)
        self.mutex_name = mutex_name_for_dir(app_dir)
        self.window_class = window_class_for_dir(app_dir)
        self.wake_message_name = wake_message_name_for_dir(app_dir)
        self._handle = None

    def acquire(self):
        if os.name != 'nt':
            return True
        ctypes.set_last_error(0)
        handle = _kernel32.CreateMutexW(None, False, self.mutex_name)
        last_error = ctypes.get_last_error()
        if not handle:
            return True
        if last_error == ERROR_ALREADY_EXISTS:
            _kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def notify_existing(self):
        if os.name != 'nt':
            return False
        hwnd = _user32.FindWindowW(self.window_class, None)
        if not hwnd:
            return False
        wm_show = _user32.RegisterWindowMessageW(self.wake_message_name)
        if not wm_show:
            return False
        # ASFW_ANY (-1) allows the existing instance to raise its window cleanly.
        _user32.AllowSetForegroundWindow(0xFFFFFFFF)
        return bool(_user32.PostMessageW(hwnd, wm_show, 0, 0))

    def release(self):
        if os.name == 'nt' and self._handle:
            try:
                _kernel32.CloseHandle(self._handle)
            finally:
                self._handle = None


class WindowsTrayController:
    """Background Win32 message-window system tray controller."""

    def __init__(
        self,
        *,
        app_dir,
        icon_path=None,
        tooltip='TaoSync',
        labels=None,
        on_show=None,
        on_open_web=None,
        on_restart=None,
        on_exit=None,
    ):
        self._app_dir = str(app_dir)
        self._class_name = window_class_for_dir(app_dir)
        self._wake_msg_name = wake_message_name_for_dir(app_dir)
        self._icon_path = str(icon_path) if icon_path else None
        self._tooltip = str(tooltip or 'TaoSync')[:127]
        self._labels = dict(labels or {
            'show': 'Show TaoSync',
            'open_web': 'Open Web UI',
            'restart': 'Restart Service',
            'exit': 'Exit',
        })
        self._callbacks = {
            'show': on_show,
            'open_web': on_open_web,
            'restart': on_restart,
            'exit': on_exit,
        }
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread = None
        self._hwnd = None
        self._hicon = None
        self._owns_icon = False
        self._hinstance = None
        self._wm_taskbar_created = 0
        self._wm_wake = 0
        self._wndproc_ref = None
        self._stopped = False

    def start(self):
        if os.name != 'nt':
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stopped = False
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name='taosync-tray', daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)
        return self._hwnd is not None

    def update_labels(self, labels):
        with self._lock:
            self._labels.update(labels)

    def update_tooltip(self, tooltip):
        clipped = str(tooltip or 'TaoSync')[:127]
        with self._lock:
            self._tooltip = clipped
            hwnd = self._hwnd
            hicon = self._hicon
        if os.name == 'nt' and hwnd:
            self._modify_icon(hwnd, hicon, clipped)

    def show_balloon(self, title, message):
        with self._lock:
            hwnd = self._hwnd
            hicon = self._hicon
            tooltip = self._tooltip
        if os.name != 'nt' or not hwnd:
            return
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_INFO
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = hicon
        nid.szTip = tooltip[:127]
        nid.szInfoTitle = str(title or 'TaoSync')[:63]
        nid.szInfo = str(message or '')[:255]
        nid.dwInfoFlags = NIIF_INFO
        _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def stop(self):
        if os.name != 'nt':
            return
        with self._lock:
            self._stopped = True
            hwnd = self._hwnd
        if hwnd:
            try:
                _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        self._thread = None

    def _dispatch(self, action):
        callback = self._callbacks.get(action)
        if callback is None:
            return
        try:
            callback()
        except Exception:
            logging.getLogger(__name__).exception('Tray action %s failed', action)

    def _load_icon(self):
        if self._icon_path and Path(self._icon_path).is_file():
            handle = _user32.LoadImageW(
                None,
                self._icon_path,
                IMAGE_ICON,
                0,
                0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE,
            )
            if handle:
                return handle, True
        return _user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION)), False

    def _add_icon(self, hwnd, hicon, tooltip):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = hicon
        nid.szTip = tooltip[:127]
        _shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def _modify_icon(self, hwnd, hicon, tooltip):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = hicon
        nid.szTip = tooltip[:127]
        _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _delete_icon(self, hwnd):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))

    def _show_context_menu(self, hwnd):
        with self._lock:
            labels = dict(self._labels)
        menu = _user32.CreatePopupMenu()
        if not menu:
            return
        try:
            _user32.AppendMenuW(menu, MF_STRING, MENU_ID_SHOW, labels.get('show', 'Show TaoSync'))
            _user32.AppendMenuW(menu, MF_STRING, MENU_ID_OPEN_WEB, labels.get('open_web', 'Open Web UI'))
            _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, MF_STRING, MENU_ID_RESTART, labels.get('restart', 'Restart Service'))
            _user32.AppendMenuW(menu, MF_STRING, MENU_ID_EXIT, labels.get('exit', 'Exit'))
            _user32.SetMenuDefaultItem(menu, MENU_ID_SHOW, False)
            pt = wintypes.POINT()
            _user32.GetCursorPos(ctypes.byref(pt))
            _user32.SetForegroundWindow(hwnd)
            _user32.TrackPopupMenu(
                menu,
                TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON,
                pt.x,
                pt.y,
                0,
                hwnd,
                None,
            )
            _user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            _user32.DestroyMenu(menu)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == self._wm_taskbar_created and self._wm_taskbar_created:
            with self._lock:
                tooltip = self._tooltip
                hicon = self._hicon
            self._add_icon(hwnd, hicon, tooltip)
            return 0
        if msg == self._wm_wake and self._wm_wake:
            self._dispatch('show')
            return 0
        if msg == WM_TRAYICON:
            event = lparam & 0xFFFF
            if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._dispatch('show')
            elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_context_menu(hwnd)
            return 0
        if msg == WM_COMMAND:
            cmd = wparam & 0xFFFF
            if cmd == MENU_ID_SHOW:
                self._dispatch('show')
            elif cmd == MENU_ID_OPEN_WEB:
                self._dispatch('open_web')
            elif cmd == MENU_ID_RESTART:
                self._dispatch('restart')
            elif cmd == MENU_ID_EXIT:
                self._dispatch('exit')
            return 0
        if msg == WM_CLOSE:
            self._delete_icon(hwnd)
            _user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            self._delete_icon(hwnd)
            _user32.PostQuitMessage(0)
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run_loop(self):
        hinstance = _kernel32.GetModuleHandleW(None)
        self._hinstance = hinstance
        self._wm_taskbar_created = _user32.RegisterWindowMessageW('TaskbarCreated')
        self._wm_wake = _user32.RegisterWindowMessageW(self._wake_msg_name)
        self._wndproc_ref = WNDPROC(self._wndproc)

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = self._class_name
        atom = _user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            self._ready.set()
            return

        hwnd = None
        hicon = None
        owns_icon = False
        try:
            hwnd = _user32.CreateWindowExW(
                0,
                self._class_name,
                'TaoSyncTray',
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinstance,
                None,
            )
            if not hwnd:
                return
            hicon, owns_icon = self._load_icon()
            with self._lock:
                self._hwnd = hwnd
                self._hicon = hicon
                self._owns_icon = owns_icon
                tooltip = self._tooltip
            self._add_icon(hwnd, hicon, tooltip)
            self._ready.set()

            msg = wintypes.MSG()
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._ready.set()
            with self._lock:
                self._hwnd = None
                self._hicon = None
            if hwnd:
                try:
                    self._delete_icon(hwnd)
                except Exception:
                    pass
            if hicon and owns_icon:
                try:
                    _user32.DestroyIcon(hicon)
                except Exception:
                    pass
            try:
                _user32.UnregisterClassW(self._class_name, hinstance)
            except Exception:
                pass
