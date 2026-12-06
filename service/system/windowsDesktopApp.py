"""Tkinter/ttk graphical control shell for TaoSync Windows Desktop builds."""
import asyncio
import base64
from collections import deque
from datetime import datetime
import logging
import math
import os
from pathlib import Path
import queue
import struct
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser
import zlib

import main as server_main
from common import LNG, locales
from common.config import getConfig
from service.syncJob import jobClient
from service.system import (
    desktopConfig,
    onStart,
    programUpdate,
    updateLauncher,
    userService,
    windowsAutostart,
    windowsTray,
)
from common.dataPaths import data_dir
from service.system.httpsListener import HttpsListener

MAX_LOG_ENTRIES = 1500

LIGHT_THEME = {
    'dark': False,
    'bg': '#f4f6fa',
    'surface': '#ffffff',
    'sub_bg': '#f7f8fb',
    'border': '#dfe4ee',
    'text': '#1f2937',
    'text_secondary': '#526070',
    'text_muted': '#7b8794',
    'accent': '#2563eb',
    'accent_hover': '#1d4ed8',
    'accent_soft': '#eff6ff',
    'success': '#2f9e44',
    'success_soft': '#ecfdf3',
    'warning': '#d97706',
    'warning_soft': '#fffbeb',
    'danger': '#dc2626',
    'danger_soft': '#fef2f2',
    'input_bg': '#ffffff',
    'button_bg': '#ffffff',
    'button_hover': '#f1f5f9',
    'switch_off': '#cbd5e1',
    'switch_off_hover': '#94a3b8',
    'switch_disabled_on': '#93c5fd',
    'switch_disabled_off': '#e2e8f0',
    'switch_thumb': '#ffffff',
    'log_bg': '#161b22',
    'log_fg': '#d4d4d4',
}

DARK_THEME = {
    'dark': True,
    'bg': '#10141b',
    'surface': '#171d26',
    'sub_bg': '#151a22',
    'border': '#303847',
    'text': '#eef2f7',
    'text_secondary': '#c4ccd8',
    'text_muted': '#94a3b8',
    'accent': '#3b82f6',
    'accent_hover': '#2563eb',
    'accent_soft': '#172554',
    'success': '#40c057',
    'success_soft': '#12261c',
    'warning': '#f59e0b',
    'warning_soft': '#2b2111',
    'danger': '#f87171',
    'danger_soft': '#2c1619',
    'input_bg': '#11161f',
    'button_bg': '#1f2733',
    'button_hover': '#2a3444',
    'switch_off': '#475569',
    'switch_off_hover': '#64748b',
    'switch_disabled_on': '#1e3a5f',
    'switch_disabled_off': '#2a3342',
    'switch_thumb': '#ffffff',
    'log_bg': '#0d1117',
    'log_fg': '#d4d4d4',
}

LOG_LEVEL_LABELS = {
    0: '0 - DEBUG',
    1: '1 - INFO',
    2: '2 - WARNING',
    3: '3 - ERROR',
    4: '4 - CRITICAL',
}

LOG_FILTER_LEVELS = (
    ('ALL', 0),
    ('INFO+', logging.INFO),
    ('WARNING+', logging.WARNING),
    ('ERROR+', logging.ERROR),
)


class DesktopLogBuffer:
    """Thread-safe ring buffer holding recent log lines for the GUI Logs tab."""

    def __init__(self, maxlen=MAX_LOG_ENTRIES):
        self._lock = threading.Lock()
        self._entries = deque(maxlen=maxlen)
        self._seq = 0

    def append(self, level_no, level_name, message):
        text = str(message).rstrip('\r\n')
        if not text:
            return
        stamp = datetime.now().strftime('%H:%M:%S')
        with self._lock:
            self._seq += 1
            self._entries.append((self._seq, stamp, int(level_no), str(level_name), text))

    def since(self, last_seq):
        with self._lock:
            if last_seq <= 0:
                return list(self._entries), self._seq
            items = [entry for entry in self._entries if entry[0] > last_seq]
            return items, self._seq

    def clear(self):
        with self._lock:
            self._entries.clear()


class DesktopLogHandler(logging.Handler):
    """Logging handler preserved across midnight log rotation."""

    def __init__(self, buffer):
        super().__init__(level=logging.DEBUG)
        self._buffer = buffer
        self._taosync_external_handler = True

    def emit(self, record):
        try:
            msg = record.getMessage()
            if record.exc_info:
                formatter = self.formatter or logging.Formatter()
                exc_text = formatter.formatException(record.exc_info)
                msg = f'{msg}\n{exc_text}' if msg else exc_text
            self._buffer.append(record.levelno, record.levelname, msg)
        except Exception:
            pass


class _NullSafeStream:
    """Fallback stdout/stderr for console=False Windows builds where stdio is None."""

    encoding = 'utf-8'
    _taosync_log_sink = True

    def __init__(self, buffer=None, level_no=logging.INFO, level_name='INFO'):
        self._buffer = buffer
        self._level_no = level_no
        self._level_name = level_name
        self._partial = ''
        self._lock = threading.Lock()

    def write(self, data):
        if not data:
            return 0
        text = str(data)
        if self._buffer is None:
            return len(text)
        with self._lock:
            self._partial += text
            while '\n' in self._partial:
                line, self._partial = self._partial.split('\n', 1)
                if line.strip():
                    self._buffer.append(self._level_no, self._level_name, line)
        return len(text)

    def flush(self):
        if self._buffer is None:
            return
        with self._lock:
            if self._partial.strip():
                self._buffer.append(self._level_no, self._level_name, self._partial)
            self._partial = ''

    def isatty(self):
        return False


def install_stdio_guards(log_buffer=None):
    if sys.stdout is None:
        sys.stdout = _NullSafeStream(log_buffer, logging.INFO, 'INFO')
    if sys.stderr is None:
        sys.stderr = _NullSafeStream(log_buffer, logging.ERROR, 'ERROR')


def resolve_resource_path(filename):
    candidates = []
    frozen_root = getattr(sys, '_MEIPASS', None)
    if frozen_root:
        candidates.append(Path(frozen_root) / filename)
    project_root = Path(__file__).resolve().parents[2]
    candidates.append(project_root / filename)
    candidates.append(Path.cwd() / filename)
    for path in candidates:
        if path.is_file():
            return path
    return None


def _open_folder(path):
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        os.startfile(str(target))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', str(target)])
    else:
        subprocess.Popen(['xdg-open', str(target)])


def _hex_to_rgb(color):
    text = str(color).lstrip('#')
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def _png_chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)


def render_toggle_switch_png(w, h, *, bg_hex, track_hex, thumb_hex, on, focused=False, focus_hex='#93c5fd'):
    """Render a smooth SDF anti-aliased pill toggle switch PNG using stdlib only."""
    bg_r, bg_g, bg_b = _hex_to_rgb(bg_hex)
    tr_r, tr_g, tr_b = _hex_to_rgb(track_hex)
    th_r, th_g, th_b = _hex_to_rgb(thumb_hex)
    fc_r, fc_g, fc_b = _hex_to_rgb(focus_hex)

    pad = max(2.0, h * 0.08)
    cy = (h - 1) / 2.0
    pill_r = (h - 2.0 * pad) / 2.0
    x0 = pad + pill_r
    x1 = w - 1.0 - pad - pill_r
    thumb_inset = max(2.0, pill_r * 0.22)
    thumb_r = max(2.0, pill_r - thumb_inset)
    tx = x1 if on else x0
    shadow_dy = max(0.6, h * 0.03)
    shadow_blur = max(1.2, h * 0.06)

    rows = bytearray()
    for y in range(h):
        rows.append(0)
        dy = y - cy
        dy_sh = y - (cy + shadow_dy)
        for x in range(w):
            dx_pill = (x0 - x) if x < x0 else ((x - x1) if x > x1 else 0.0)
            dist_pill = math.hypot(dx_pill, dy) - pill_r

            r, g, b = float(bg_r), float(bg_g), float(bg_b)

            if focused:
                a_fc = max(0.0, min(1.0, 0.5 - (dist_pill - 1.8))) * 0.75
                if a_fc > 0.0:
                    r += (fc_r - r) * a_fc
                    g += (fc_g - g) * a_fc
                    b += (fc_b - b) * a_fc

            a_tr = max(0.0, min(1.0, 0.5 - dist_pill))
            if a_tr > 0.0:
                r += (tr_r - r) * a_tr
                g += (tr_g - g) * a_tr
                b += (tr_b - b) * a_tr
                d_sh = math.hypot(x - tx, dy_sh) - thumb_r
                if d_sh < shadow_blur:
                    a_sh = max(0.0, min(1.0, (shadow_blur - d_sh) / (shadow_blur * 1.6))) * 0.20 * a_tr
                    r *= 1.0 - a_sh
                    g *= 1.0 - a_sh
                    b *= 1.0 - a_sh

            d_th = math.hypot(x - tx, dy) - thumb_r
            a_th = max(0.0, min(1.0, 0.5 - d_th))
            if a_th > 0.0:
                r += (th_r - r) * a_th
                g += (th_g - g) * a_th
                b += (th_b - b) * a_th

            rows.append(int(r + 0.5))
            rows.append(int(g + 0.5))
            rows.append(int(b + 0.5))

    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return b'\x89PNG\r\n\x1a\n' + _png_chunk(b'IHDR', ihdr) + _png_chunk(b'IDAT', idat) + _png_chunk(b'IEND', b'')


class ToggleSwitch(tk.Frame):
    """Crisp anti-aliased pill toggle switch replacing ambiguous clam-theme checkbuttons."""

    def __init__(
        self,
        master,
        *,
        variable,
        theme,
        bg=None,
        text=None,
        font=None,
        command=None,
    ):
        self._bg = bg or theme['surface']
        super().__init__(master, bg=self._bg)
        self._var = variable
        self._theme = theme
        self._command = command
        self._state = 'normal'
        self._hover = False
        self._focused = False
        self._trace_id = None
        self._current_image = None

        try:
            scale = max(1.0, float(self.winfo_fpixels('1i')) / 96.0)
        except Exception:
            scale = 1.0
        h = max(22, int(round(24 * scale)))
        if h % 2 != 0:
            h += 1
        w = max(40, int(round(44 * scale)))
        if w % 2 != 0:
            w += 1
        self._sw_width = w
        self._sw_height = h

        self._switch_lbl = tk.Label(
            self,
            bg=self._bg,
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
            takefocus=1,
            cursor='hand2',
        )
        self._switch_lbl.pack(side='left')

        self._label = None
        if text is not None:
            self._label = tk.Label(
                self,
                text=text,
                bg=self._bg,
                fg=theme['text'],
                font=font,
                cursor='hand2',
            )
            self._label.pack(side='left', padx=(8, 0))

        for target in (self._switch_lbl, self._label):
            if target is None:
                continue
            target.bind('<Button-1>', self._on_click)
            target.bind('<Enter>', self._on_enter)
            target.bind('<Leave>', self._on_leave)
        self._switch_lbl.bind('<space>', self._on_click)
        self._switch_lbl.bind('<Return>', self._on_click)
        self._switch_lbl.bind('<FocusIn>', self._on_focus_in)
        self._switch_lbl.bind('<FocusOut>', self._on_focus_out)

        self._trace_id = self._var.trace_add('write', self._on_var_changed)
        self._draw()

    def _on_var_changed(self, *_args):
        if self.winfo_exists():
            self._draw()

    def _on_click(self, _event=None):
        if self._state == 'disabled':
            return 'break'
        self._var.set(not bool(self._var.get()))
        if self._command is not None:
            self._command()
        return 'break'

    def _on_enter(self, _event=None):
        if self._state != 'disabled':
            self._hover = True
            self._draw()

    def _on_leave(self, _event=None):
        self._hover = False
        self._draw()

    def _on_focus_in(self, _event=None):
        self._focused = True
        self._draw()

    def _on_focus_out(self, _event=None):
        self._focused = False
        self._draw()

    def _get_sprite(self, track_hex, on, focused):
        top = self.winfo_toplevel()
        cache = getattr(top, '_taosync_switch_images', None)
        if cache is None:
            cache = {}
            top._taosync_switch_images = cache
        key = (
            self._sw_width,
            self._sw_height,
            self._bg,
            track_hex,
            self._theme['switch_thumb'],
            bool(on),
            bool(focused),
            self._theme['accent'],
        )
        image = cache.get(key)
        if image is None:
            png = render_toggle_switch_png(
                self._sw_width,
                self._sw_height,
                bg_hex=self._bg,
                track_hex=track_hex,
                thumb_hex=self._theme['switch_thumb'],
                on=bool(on),
                focused=bool(focused),
                focus_hex=self._theme['accent'],
            )
            image = tk.PhotoImage(master=top, data=base64.b64encode(png).decode('ascii'))
            cache[key] = image
        return image

    def _draw(self):
        c = self._theme
        on = bool(self._var.get())
        disabled = self._state == 'disabled'
        if disabled:
            track = c['switch_disabled_on'] if on else c['switch_disabled_off']
        elif on:
            track = c['accent_hover'] if self._hover else c['accent']
        else:
            track = c['switch_off_hover'] if self._hover else c['switch_off']

        image = self._get_sprite(track, on, self._focused and not disabled)
        self._current_image = image
        self._switch_lbl.configure(image=image)

    def configure(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        if 'text' in kw:
            text = kw.pop('text')
            if self._label is not None:
                self._label.configure(text=text)
        if 'state' in kw:
            state = kw.pop('state')
            self._state = 'disabled' if str(state) == 'disabled' else 'normal'
            cursor = '' if self._state == 'disabled' else 'hand2'
            self._switch_lbl.configure(cursor=cursor)
            if self._label is not None:
                fg = self._theme['text_muted'] if self._state == 'disabled' else self._theme['text']
                self._label.configure(cursor=cursor, fg=fg)
            self._draw()
        if kw:
            super().configure(**kw)

    config = configure

    def apply_theme(self, theme, *, bg=None):
        self._theme = theme
        if bg is not None:
            self._bg = bg
        super().configure(bg=self._bg)
        self._switch_lbl.configure(bg=self._bg)
        if self._label is not None:
            fg = self._theme['text_muted'] if self._state == 'disabled' else self._theme['text']
            self._label.configure(bg=self._bg, fg=fg)
        self._draw()

    def destroy(self):
        if self._trace_id is not None:
            try:
                self._var.trace_remove('write', self._trace_id)
            except Exception:
                pass
            self._trace_id = None
        super().destroy()


class DesktopBackendRunner:
    """Runs TaoSync initialization and Tornado HTTP/HTTPS servers on a background thread."""

    def __init__(self, *, frontend_path, on_event):
        self._frontend_path = str(frontend_path)
        self._on_event = on_event
        self._thread = None
        self._loop = None
        self._stop_event = None
        self._lock = threading.Lock()
        self._exit_code = None
        self._https_listener = None
        self._http_port = None
        self._started = False
        self._db_ready = False

    def start(self):
        self._thread = threading.Thread(target=self._run_thread, name='taosync-server', daemon=True)
        self._thread.start()

    def request_stop(self, exit_code=0):
        with self._lock:
            if self._exit_code is None:
                self._exit_code = exit_code
            loop = self._loop
            stop_event = self._stop_event
        if loop is not None and stop_event is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop_event.set)
                return True
            except RuntimeError:
                pass
        return False

    def get_https_status(self):
        listener = self._https_listener
        if listener is not None:
            try:
                return listener.status()
            except Exception:
                pass
        return desktopConfig.read_https_info()

    def _touch_ready(self):
        channel = os.getenv('TAO_UPDATE_CHANNEL')
        if getattr(sys, 'frozen', False) and channel:
            try:
                (Path(channel) / 'ready').touch()
            except OSError:
                pass

    def _run_thread(self):
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            logging.getLogger(__name__).exception('TaoSync desktop server failed to start')
            verify_update = os.getenv('TAO_UPDATE_VERIFY') == '1'
            if verify_update:
                self._on_event('update_verify_failed', {'error': str(exc)})
                return
            self._touch_ready()
            fallback_port = self._http_port
            if fallback_port is None:
                try:
                    fallback_port = desktopConfig.load_server_settings()['values']['port']
                except Exception:
                    fallback_port = desktopConfig.SERVER_DEFAULTS['port']
            self._on_event('server_error', {
                'error': str(exc),
                'port': fallback_port,
                'db_ready': self._db_ready,
            })

    async def _serve(self):
        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()
        with self._lock:
            self._loop = loop
            self._stop_event = stop_event
            if self._exit_code is not None:
                stop_event.set()

        init_info = await asyncio.to_thread(onStart.init)
        self._db_ready = True
        cfg = getConfig()
        server = cfg['server']
        self._http_port = int(server['port'])
        app = server_main.make_app(server_cfg=server, frontend_path=self._frontend_path)
        logger = logging.getLogger()

        http = app.listen(self._http_port)
        https = app.settings['https_listener'] = HttpsListener(app, http_port=self._http_port)
        https.restore()
        self._https_listener = https

        if getattr(sys, 'frozen', False) and os.getenv('TAO_UPDATE_CHANNEL'):
            app.settings['restart_for_update'] = lambda: self._trigger_update_restart()
            self._touch_ready()

        web_url = f'http://127.0.0.1:{self._http_port}/'
        logger.critical(LNG.G('running_success').format(url=web_url))
        self._started = True

        self._on_event('server_running', {
            'port': self._http_port,
            'web_url': web_url,
            'https': self.get_https_status(),
            'generated_password': (init_info or {}).get('generated_password'),
        })

        await stop_event.wait()
        http.stop()
        if https.server:
            https.server.stop()
            await https.server.close_all_connections()
        await http.close_all_connections()
        logging.shutdown()

        with self._lock:
            code = 0 if self._exit_code is None else self._exit_code
        self._on_event('server_stopped', {'code': code})
        # Safety fallback in case a modal Win32 dialog blocks the Tk event loop during a remote update.
        await asyncio.sleep(3.0)
        os._exit(code)

    def _trigger_update_restart(self):
        self._on_event('update_restarting', {})
        self.request_stop(updateLauncher.RESTART)


class WindowsDesktopApp:
    """Graphical desktop shell hosting status, config editor, password reset, autostart, and logs."""

    def __init__(self, *, app_dir, frontend_path, start_minimized=False):
        self.app_dir = Path(app_dir).resolve()
        self.frontend_path = Path(frontend_path).resolve()
        self.start_minimized = bool(start_minimized)
        self.frozen = bool(getattr(sys, 'frozen', False))
        self.can_self_restart = bool(self.frozen and os.getenv('TAO_UPDATE_CHANNEL'))

        self.log_buffer = DesktopLogBuffer()
        install_stdio_guards(self.log_buffer)
        self.log_handler = DesktopLogHandler(self.log_buffer)
        logging.getLogger().addHandler(self.log_handler)

        locales.initLang()
        self.lang = self._initial_language()
        self.prefs = desktopConfig.load_desktop_prefs()
        self.theme = self._resolve_theme(self.prefs.get('theme', 'system'))

        self.version = programUpdate.current_version() or 'dev'
        self.target = programUpdate.platform_target()
        self.service_state = 'starting'
        self.service_error = ''
        self.db_ready = False
        self.http_port = desktopConfig.load_server_settings()['values']['port']
        self.https_info = desktopConfig.read_https_info()
        self.generated_password = None
        self.reset_result = None
        self.pending_restart = False
        self.current_tab = 'overview'
        self._last_log_seq = 0
        self._log_min_level = 0
        self._tray_hint_shown = False
        self._window_centered = False
        self._shutting_down = False
        self._pending_exit_code = None

        self._ui_queue = queue.SimpleQueue()
        self.root = None
        self.tray = None
        self.backend = DesktopBackendRunner(
            frontend_path=self.frontend_path,
            on_event=self._post_event,
        )

        self._logo_photo = None
        self._tab_frames = {}
        self._tab_buttons = {}
        self._tab_indicators = {}
        self._cfg_vars = {}
        self._cfg_loaded_snapshot = None
        self._cfg_feedback_error = False
        self._theme_bindings = []
        self._switch_bindings = []
        self._cfg_status_timer = None
        self._copy_url_timer = None
        self._copy_init_pwd_timer = None
        self._copy_pwd_timer = None

    @staticmethod
    def _resolve_theme(pref):
        if pref == 'dark':
            return DARK_THEME
        if pref == 'light':
            return LIGHT_THEME
        return DARK_THEME if windowsTray.is_windows_dark_theme() else LIGHT_THEME

    def _bind_theme(self, widget, **roles):
        self._theme_bindings.append((widget, roles))
        return widget

    def _bind_switch(self, switch, bg_role='surface'):
        self._switch_bindings.append((switch, bg_role))
        return switch

    def _apply_titlebar_theme(self):
        if os.name == 'nt' and self.root is not None:
            try:
                hwnd = int(self.root.frame(), 16)
                windowsTray.apply_window_dark_titlebar(hwnd, bool(self.theme['dark']))
            except Exception:
                pass

    def _initial_language(self):
        lang_file = self.app_dir / data_dir() / 'language.txt'
        if lang_file.is_file():
            try:
                stored = lang_file.read_text(encoding='utf-8').strip()
                if stored:
                    return locales.getOrSetDefaultLang(stored)
            except OSError:
                pass
        return locales.getOrSetDefaultLang(locales.getSysLang())

    def _t(self, key, **kwargs):
        text = locales.t(key, self.lang)
        return text.format(**kwargs) if kwargs else text

    def _font(self, size=10, weight='normal', family=None):
        font_family = family or ('Microsoft YaHei UI' if os.name == 'nt' else 'TkDefaultFont')
        return (font_family, size, weight)

    def _post_event(self, kind, payload):
        self._ui_queue.put((kind, payload))

    def _web_url(self):
        return f'http://127.0.0.1:{self.http_port}/'

    def _tray_labels(self):
        return {
            'show': self._t('desktop_tray_show'),
            'open_web': self._t('desktop_tray_open_web'),
            'restart': self._t('desktop_tray_restart'),
            'exit': self._t('desktop_tray_exit'),
        }

    def _tray_tooltip(self):
        if self.service_state == 'running':
            return f'TaoSync ({self._web_url()})'
        return 'TaoSync'

    def run(self):
        windowsTray.enable_dpi_awareness()
        self.root = tk.Tk()
        self._configure_window()
        self._configure_styles()
        self._build_ui()
        self._apply_texts()
        self._refresh_overview()
        self._reload_config_form(silent=True)

        icon_path = resolve_resource_path('logo.ico')
        self.tray = windowsTray.WindowsTrayController(
            app_dir=self.app_dir,
            icon_path=icon_path,
            tooltip=self._tray_tooltip(),
            labels=self._tray_labels(),
            on_show=lambda: self._post_event('tray_show', {}),
            on_open_web=lambda: self._post_event('tray_open_web', {}),
            on_restart=lambda: self._post_event('tray_restart', {}),
            on_exit=lambda: self._post_event('tray_exit', {}),
        )
        tray_ok = self.tray.start()
        if not tray_ok:
            self.tray = None

        if self.start_minimized and tray_ok:
            self.root.withdraw()
        else:
            self._center_window()
            self.root.deiconify()

        self.backend.start()
        self.root.after(80, self._poll_ui_queue)
        self.root.after(300, self._poll_logs)
        self.root.after(5000, self._poll_runtime_status)

        try:
            self.root.mainloop()
        finally:
            self._cleanup_tray()

        if self._pending_exit_code is not None:
            os._exit(self._pending_exit_code)
        return 0

    def _window_title(self):
        base = self._t('desktop_window_title')
        return f'{base} {self.version}' if self.version else base

    def _configure_window(self):
        self.root.title(self._window_title())
        self.root.configure(bg=self.theme['bg'])
        self.root.geometry('800x640')
        self.root.minsize(700, 540)
        self.root.protocol('WM_DELETE_WINDOW', self._on_window_close)

        icon_path = resolve_resource_path('logo.ico')
        if icon_path is not None:
            try:
                self.root.iconbitmap(default=str(icon_path))
            except Exception:
                pass
        logo_png = resolve_resource_path('logo.png')
        if logo_png is not None:
            try:
                raw = tk.PhotoImage(file=str(logo_png))
                factor = max(1, raw.width() // 34)
                self._logo_photo = raw.subsample(factor, factor)
            except Exception:
                self._logo_photo = None

        self.root.update_idletasks()
        self._apply_titlebar_theme()

    def _center_window(self):
        self.root.update_idletasks()
        width = max(self.root.winfo_width(), 800)
        height = max(self.root.winfo_height(), 640)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - 20)
        self.root.geometry(f'{width}x{height}+{x}+{y}')
        self._window_centered = True

    def _configure_styles(self):
        c = self.theme
        style = ttk.Style(self.root)
        try:
            style.theme_use('clam')
        except tk.TclError:
            pass

        style.configure('.', font=self._font(10), background=c['bg'], foreground=c['text'])
        style.configure('TFrame', background=c['bg'])
        style.configure('Card.TFrame', background=c['surface'])
        style.configure('Sub.TFrame', background=c['sub_bg'])
        style.configure('TLabel', background=c['surface'], foreground=c['text'], font=self._font(10))
        style.configure('Bg.TLabel', background=c['bg'], foreground=c['text'], font=self._font(10))
        style.configure('Muted.TLabel', background=c['surface'], foreground=c['text_secondary'], font=self._font(9))
        style.configure('BgMuted.TLabel', background=c['bg'], foreground=c['text_secondary'], font=self._font(9))
        style.configure('CardTitle.TLabel', background=c['surface'], foreground=c['text'], font=self._font(11, 'bold'))
        style.configure('FieldLabel.TLabel', background=c['surface'], foreground=c['text'], font=self._font(10))
        style.configure('FieldHint.TLabel', background=c['surface'], foreground=c['text_muted'], font=self._font(8))

        style.configure(
            'Primary.TButton',
            background=c['accent'],
            foreground='#ffffff',
            borderwidth=0,
            focusthickness=0,
            padding=(14, 7),
            font=self._font(10, 'bold'),
        )
        style.map(
            'Primary.TButton',
            background=[('active', c['accent_hover']), ('disabled', c['border'])],
            foreground=[('disabled', c['text_muted'])],
        )

        style.configure(
            'Secondary.TButton',
            background=c['button_bg'],
            foreground=c['text'],
            bordercolor=c['border'],
            lightcolor=c['button_bg'],
            darkcolor=c['button_bg'],
            borderwidth=1,
            focusthickness=0,
            padding=(12, 6),
            font=self._font(9),
        )
        style.map(
            'Secondary.TButton',
            background=[('active', c['button_hover']), ('disabled', c['sub_bg'])],
            foreground=[('disabled', c['text_muted'])],
        )

        style.configure(
            'Danger.TButton',
            background=c['danger_soft'],
            foreground=c['danger'],
            bordercolor=c['danger'],
            lightcolor=c['danger_soft'],
            darkcolor=c['danger_soft'],
            borderwidth=1,
            focusthickness=0,
            padding=(12, 6),
            font=self._font(9, 'bold'),
        )
        style.map(
            'Danger.TButton',
            background=[('active', c['danger']), ('disabled', c['sub_bg'])],
            foreground=[('active', '#ffffff'), ('disabled', c['text_muted'])],
        )

        style.configure(
            'TEntry',
            fieldbackground=c['input_bg'],
            foreground=c['text'],
            bordercolor=c['border'],
            lightcolor=c['border'],
            darkcolor=c['border'],
            insertcolor=c['text'],
            padding=(8, 5),
        )
        style.map('TEntry', bordercolor=[('focus', c['accent'])])

        style.configure(
            'TCombobox',
            fieldbackground=c['input_bg'],
            background=c['button_bg'],
            foreground=c['text'],
            arrowcolor=c['text_secondary'],
            bordercolor=c['border'],
            padding=(8, 5),
        )
        style.map(
            'TCombobox',
            fieldbackground=[('readonly', c['input_bg'])],
            foreground=[('readonly', c['text'])],
            bordercolor=[('focus', c['accent'])],
        )
        self.root.option_add('*TCombobox*Listbox.background', c['surface'])
        self.root.option_add('*TCombobox*Listbox.foreground', c['text'])
        self.root.option_add('*TCombobox*Listbox.selectBackground', c['accent'])
        self.root.option_add('*TCombobox*Listbox.selectForeground', '#ffffff')

        style.configure(
            'Vertical.TScrollbar',
            background=c['border'],
            troughcolor=c['bg'],
            borderwidth=0,
            arrowsize=12,
        )

    def _make_card(self, parent, padx=16, pady=14):
        c = self.theme
        outer = self._bind_theme(tk.Frame(parent, bg=c['border'], padx=1, pady=1), bg='border')
        inner = self._bind_theme(tk.Frame(outer, bg=c['surface'], padx=padx, pady=pady), bg='surface')
        inner.pack(fill='both', expand=True)
        return outer, inner

    def _build_ui(self):
        c = self.theme
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        # 1. Header bar
        header_wrap = self._bind_theme(tk.Frame(self.root, bg=c['surface']), bg='surface')
        header_wrap.grid(row=0, column=0, sticky='ew')
        header_inner = self._bind_theme(tk.Frame(header_wrap, bg=c['surface'], padx=20, pady=14), bg='surface')
        header_inner.pack(fill='x')

        left_brand = self._bind_theme(tk.Frame(header_inner, bg=c['surface']), bg='surface')
        left_brand.pack(side='left', fill='y')
        if self._logo_photo is not None:
            self._bind_theme(tk.Label(left_brand, image=self._logo_photo, bg=c['surface']), bg='surface').pack(
                side='left', padx=(0, 12)
            )
        title_box = self._bind_theme(tk.Frame(left_brand, bg=c['surface']), bg='surface')
        title_box.pack(side='left')
        title_row = self._bind_theme(tk.Frame(title_box, bg=c['surface']), bg='surface')
        title_row.pack(anchor='w')
        self._bind_theme(
            tk.Label(
                title_row,
                text='TaoSync',
                bg=c['surface'],
                fg=c['text'],
                font=self._font(15, 'bold'),
            ),
            bg='surface',
            fg='text',
        ).pack(side='left')
        self.lbl_meta_badge = self._bind_theme(
            tk.Label(
                title_row,
                text=self.target,
                bg=c['sub_bg'],
                fg=c['text_secondary'],
                font=self._font(8),
                padx=8,
                pady=2,
            ),
            bg='sub_bg',
            fg='text_secondary',
        )
        self.lbl_meta_badge.pack(side='left', padx=(10, 0))
        self.lbl_subtitle = self._bind_theme(
            tk.Label(
                title_box,
                text='',
                bg=c['surface'],
                fg=c['text_muted'],
                font=self._font(9),
            ),
            bg='surface',
            fg='text_muted',
        )
        self.lbl_subtitle.pack(anchor='w', pady=(2, 0))

        right_controls = self._bind_theme(tk.Frame(header_inner, bg=c['surface']), bg='surface')
        right_controls.pack(side='right')
        self.lbl_status_pill = tk.Label(
            right_controls,
            text='',
            bg=c['warning_soft'],
            fg=c['warning'],
            font=self._font(9, 'bold'),
            padx=10,
            pady=4,
        )
        self.lbl_status_pill.pack(side='left', padx=(0, 10))
        self.btn_theme = ttk.Button(
            right_controls,
            text='',
            style='Secondary.TButton',
            command=self._toggle_theme,
        )
        self.btn_theme.pack(side='left', padx=(0, 6))
        self.btn_lang = ttk.Button(
            right_controls,
            text='',
            style='Secondary.TButton',
            command=self._toggle_language,
        )
        self.btn_lang.pack(side='left')

        self._bind_theme(tk.Frame(self.root, bg=c['border'], height=1), bg='border').grid(row=0, column=0, sticky='sew')

        # 2. Tab bar
        tab_bar_wrap = self._bind_theme(tk.Frame(self.root, bg=c['surface']), bg='surface')
        tab_bar_wrap.grid(row=1, column=0, sticky='ew')
        tab_bar = self._bind_theme(tk.Frame(tab_bar_wrap, bg=c['surface'], padx=20), bg='surface')
        tab_bar.pack(fill='x')
        for key in ('overview', 'config', 'logs'):
            tab_holder = self._bind_theme(tk.Frame(tab_bar, bg=c['surface']), bg='surface')
            tab_holder.pack(side='left', padx=(0, 8))
            btn = self._bind_theme(
                tk.Button(
                    tab_holder,
                    text='',
                    bd=0,
                    relief='flat',
                    cursor='hand2',
                    bg=c['surface'],
                    activebackground=c['surface'],
                    fg=c['text_secondary'],
                    activeforeground=c['accent'],
                    font=self._font(10, 'bold'),
                    padx=12,
                    pady=10,
                    command=lambda k=key: self._select_tab(k),
                ),
                bg='surface',
                activebackground='surface',
                activeforeground='accent',
            )
            btn.pack(fill='x')
            indicator = tk.Frame(tab_holder, bg=c['surface'], height=3)
            indicator.pack(fill='x')
            self._tab_buttons[key] = btn
            self._tab_indicators[key] = indicator
        self._bind_theme(tk.Frame(tab_bar_wrap, bg=c['border'], height=1), bg='border').pack(fill='x')

        # 3. Main content container
        self.content_host = self._bind_theme(tk.Frame(self.root, bg=c['bg']), bg='bg')
        self.content_host.grid(row=2, column=0, sticky='nsew')
        self.content_host.columnconfigure(0, weight=1)
        self.content_host.rowconfigure(0, weight=1)

        self._build_overview_tab()
        self._build_config_tab()
        self._build_logs_tab()

        # 4. Footer bar
        footer_wrap = self._bind_theme(tk.Frame(self.root, bg=c['surface']), bg='surface')
        footer_wrap.grid(row=3, column=0, sticky='ew')
        self._bind_theme(tk.Frame(footer_wrap, bg=c['border'], height=1), bg='border').pack(fill='x')
        footer = self._bind_theme(tk.Frame(footer_wrap, bg=c['surface'], padx=20, pady=10), bg='surface')
        footer.pack(fill='x')
        self.lbl_footer_hint = self._bind_theme(
            tk.Label(
                footer,
                text='',
                bg=c['surface'],
                fg=c['text_muted'],
                font=self._font(9),
            ),
            bg='surface',
            fg='text_muted',
        )
        self.lbl_footer_hint.pack(side='left')
        self.btn_exit = ttk.Button(footer, text='', style='Danger.TButton', command=self._confirm_and_exit)
        self.btn_exit.pack(side='right', padx=(8, 0))
        self.btn_minimize_tray = ttk.Button(
            footer,
            text='',
            style='Secondary.TButton',
            command=self._minimize_to_tray,
        )
        self.btn_minimize_tray.pack(side='right')

        self._select_tab('overview')

    def _make_scrollable_tab(self, parent=None):
        c = self.theme
        outer = self._bind_theme(tk.Frame(self.content_host if parent is None else parent, bg=c['bg']), bg='bg')
        canvas = self._bind_theme(tk.Canvas(outer, bg=c['bg'], highlightthickness=0, bd=0), bg='bg')
        scrollbar = ttk.Scrollbar(outer, orient='vertical', command=canvas.yview)
        body = self._bind_theme(tk.Frame(canvas, bg=c['bg'], padx=20, pady=16), bg='bg')
        win_id = canvas.create_window((0, 0), window=body, anchor='nw')

        def on_body_configure(_event):
            canvas.configure(scrollregion=canvas.bbox('all'))

        def on_canvas_configure(event):
            canvas.itemconfigure(win_id, width=event.width)

        def on_mousewheel(event):
            if canvas.winfo_height() < body.winfo_reqheight():
                delta = -1 if event.delta > 0 else 1
                canvas.yview_scroll(delta * 3, 'units')

        body.bind('<Configure>', on_body_configure)
        canvas.bind('<Configure>', on_canvas_configure)
        canvas.bind('<Enter>', lambda _e: canvas.bind_all('<MouseWheel>', on_mousewheel))
        canvas.bind('<Leave>', lambda _e: canvas.unbind_all('<MouseWheel>'))

        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')
        return outer, body

    def _build_overview_tab(self):
        c = self.theme
        tab_outer, body = self._make_scrollable_tab()
        self._tab_frames['overview'] = tab_outer

        # Error alert banner (hidden unless startup fails)
        self.error_banner = self._bind_theme(
            tk.Frame(body, bg=c['danger_soft'], highlightbackground=c['danger'], highlightthickness=1, padx=14, pady=10),
            bg='danger_soft',
            highlightbackground='danger',
        )
        self.lbl_error_banner = self._bind_theme(
            tk.Label(
                self.error_banner,
                text='',
                bg=c['danger_soft'],
                fg=c['danger'],
                font=self._font(9),
                justify='left',
                wraplength=680,
            ),
            bg='danger_soft',
            fg='danger',
        )
        self.lbl_error_banner.pack(anchor='w', fill='x')

        # Initial random password banner (hidden unless generated on first run)
        self.init_pwd_banner = self._bind_theme(
            tk.Frame(
                body,
                bg=c['accent_soft'],
                highlightbackground=c['accent'],
                highlightthickness=1,
                padx=14,
                pady=12,
            ),
            bg='accent_soft',
            highlightbackground='accent',
        )
        self.lbl_init_pwd_title = self._bind_theme(
            tk.Label(
                self.init_pwd_banner,
                text='',
                bg=c['accent_soft'],
                fg=c['accent'],
                font=self._font(10, 'bold'),
            ),
            bg='accent_soft',
            fg='accent',
        )
        self.lbl_init_pwd_title.pack(anchor='w')
        self.lbl_init_pwd_desc = self._bind_theme(
            tk.Label(
                self.init_pwd_banner,
                text='',
                bg=c['accent_soft'],
                fg=c['text_secondary'],
                font=self._font(9),
            ),
            bg='accent_soft',
            fg='text_secondary',
        )
        self.lbl_init_pwd_desc.pack(anchor='w', pady=(2, 8))
        init_pwd_row = self._bind_theme(tk.Frame(self.init_pwd_banner, bg=c['accent_soft']), bg='accent_soft')
        init_pwd_row.pack(fill='x')
        self.lbl_init_pwd_code = self._bind_theme(
            tk.Label(
                init_pwd_row,
                text='',
                bg=c['surface'],
                fg=c['text'],
                font=self._font(12, 'bold', family='Consolas'),
                padx=12,
                pady=5,
                highlightbackground=c['accent'],
                highlightthickness=1,
            ),
            bg='surface',
            fg='text',
            highlightbackground='accent',
        )
        self.lbl_init_pwd_code.pack(side='left')
        self.btn_copy_init_pwd = ttk.Button(
            init_pwd_row,
            text='',
            style='Primary.TButton',
            command=self._copy_initial_password,
        )
        self.btn_copy_init_pwd.pack(side='left', padx=(10, 6))
        self.btn_hide_init_pwd = ttk.Button(
            init_pwd_row,
            text='',
            style='Secondary.TButton',
            command=self._hide_initial_password,
        )
        self.btn_hide_init_pwd.pack(side='left')

        # Card 1: Service Status & Access
        service_outer, service_card = self._make_card(body)
        service_outer.pack(fill='x', pady=(0, 14))
        self._overview_first_card = service_outer
        self.lbl_service_section = ttk.Label(service_card, text='', style='CardTitle.TLabel')
        self.lbl_service_section.pack(anchor='w', pady=(0, 10))

        info_grid = self._bind_theme(tk.Frame(service_card, bg=c['surface']), bg='surface')
        info_grid.pack(fill='x')
        info_grid.columnconfigure(1, weight=1)

        self.lbl_web_url_title = ttk.Label(info_grid, text='', style='Muted.TLabel')
        self.lbl_web_url_title.grid(row=0, column=0, sticky='w', pady=4, padx=(0, 16))
        self.lbl_web_url = self._bind_theme(
            tk.Label(
                info_grid,
                text=self._web_url(),
                bg=c['surface'],
                fg=c['accent'],
                cursor='hand2',
                font=self._font(10, 'bold', family='Consolas'),
            ),
            bg='surface',
            fg='accent',
        )
        self.lbl_web_url.grid(row=0, column=1, sticky='w', pady=4)
        self.lbl_web_url.bind('<Button-1>', lambda _e: self._open_web_ui())

        self.lbl_https_url_title = ttk.Label(info_grid, text='', style='Muted.TLabel')
        self.lbl_https_url = self._bind_theme(
            tk.Label(
                info_grid,
                text='',
                bg=c['surface'],
                fg=c['accent'],
                cursor='hand2',
                font=self._font(10, 'normal', family='Consolas'),
            ),
            bg='surface',
            fg='accent',
        )
        self.lbl_https_url.bind('<Button-1>', lambda _e: self._open_https_ui())

        self.lbl_data_dir_title = ttk.Label(info_grid, text='', style='Muted.TLabel')
        self.lbl_data_dir_title.grid(row=2, column=0, sticky='w', pady=4, padx=(0, 16))
        self.lbl_data_dir_val = self._bind_theme(
            tk.Label(
                info_grid,
                text=str(self.app_dir / data_dir()),
                bg=c['surface'],
                fg=c['text'],
                font=self._font(9, family='Consolas'),
            ),
            bg='surface',
            fg='text',
        )
        self.lbl_data_dir_val.grid(row=2, column=1, sticky='w', pady=4)

        action_row = self._bind_theme(tk.Frame(service_card, bg=c['surface']), bg='surface')
        action_row.pack(fill='x', pady=(14, 0))
        self.btn_open_web = ttk.Button(action_row, text='', style='Primary.TButton', command=self._open_web_ui)
        self.btn_open_web.pack(side='left', padx=(0, 8))
        self.btn_copy_url = ttk.Button(action_row, text='', style='Secondary.TButton', command=self._copy_web_url)
        self.btn_copy_url.pack(side='left', padx=(0, 8))
        self.btn_open_data = ttk.Button(
            action_row,
            text='',
            style='Secondary.TButton',
            command=lambda: _open_folder(self.app_dir / data_dir()),
        )
        self.btn_open_data.pack(side='left', padx=(0, 8))
        self.btn_restart = ttk.Button(
            action_row,
            text='',
            style='Secondary.TButton',
            command=self._confirm_and_restart,
        )
        self.btn_restart.pack(side='left')

        # Card 2: Startup & Tray Behavior
        startup_outer, startup_card = self._make_card(body)
        startup_outer.pack(fill='x', pady=(0, 14))
        self.lbl_startup_section = ttk.Label(startup_card, text='', style='CardTitle.TLabel')
        self.lbl_startup_section.pack(anchor='w', pady=(0, 8))

        self.var_autostart = tk.BooleanVar(value=False)
        self.var_start_minimized = tk.BooleanVar(value=bool(self.prefs.get('start_minimized', True)))
        self.var_close_to_tray = tk.BooleanVar(value=bool(self.prefs.get('close_to_tray', True)))

        # Row 1: Auto-start
        autostart_row = self._bind_theme(tk.Frame(startup_card, bg=c['surface'], pady=4), bg='surface')
        autostart_row.pack(fill='x')
        autostart_row.columnconfigure(0, weight=1)
        autostart_text = self._bind_theme(tk.Frame(autostart_row, bg=c['surface']), bg='surface')
        autostart_text.grid(row=0, column=0, sticky='w', padx=(0, 16))
        self.lbl_autostart_title = ttk.Label(autostart_text, text='', style='FieldLabel.TLabel')
        self.lbl_autostart_title.pack(anchor='w')
        self.lbl_autostart_hint = self._bind_theme(
            tk.Label(
                autostart_text,
                text='',
                bg=c['surface'],
                fg=c['text_muted'],
                font=self._font(8),
                justify='left',
                wraplength=580,
            ),
            bg='surface',
            fg='text_muted',
        )
        self.lbl_autostart_hint.pack(anchor='w', pady=(2, 0))
        self.chk_autostart = self._bind_switch(
            ToggleSwitch(
                autostart_row,
                variable=self.var_autostart,
                theme=c,
                bg=c['surface'],
                command=self._on_toggle_autostart,
            ),
            'surface',
        )
        self.chk_autostart.grid(row=0, column=1, sticky='e')

        self.autostart_mismatch_row = self._bind_theme(
            tk.Frame(startup_card, bg=c['warning_soft'], padx=10, pady=6),
            bg='warning_soft',
        )
        self.lbl_autostart_mismatch = self._bind_theme(
            tk.Label(
                self.autostart_mismatch_row,
                text='',
                bg=c['warning_soft'],
                fg=c['warning'],
                font=self._font(8),
                justify='left',
                wraplength=520,
            ),
            bg='warning_soft',
            fg='warning',
        )
        self.lbl_autostart_mismatch.pack(side='left', fill='x', expand=True)
        self.btn_fix_autostart = ttk.Button(
            self.autostart_mismatch_row,
            text='',
            style='Secondary.TButton',
            command=self._fix_autostart_path,
        )
        self.btn_fix_autostart.pack(side='right', padx=(8, 0))

        # Row 2: Start minimized on auto-start
        self._start_minimized_row = self._bind_theme(tk.Frame(startup_card, bg=c['surface'], pady=5), bg='surface')
        self._start_minimized_row.pack(fill='x')
        self._start_minimized_row.columnconfigure(0, weight=1)
        self.lbl_start_minimized = ttk.Label(self._start_minimized_row, text='', style='FieldLabel.TLabel')
        self.lbl_start_minimized.grid(row=0, column=0, sticky='w', padx=(0, 16))
        self.chk_start_minimized = self._bind_switch(
            ToggleSwitch(
                self._start_minimized_row,
                variable=self.var_start_minimized,
                theme=c,
                bg=c['surface'],
                command=self._on_toggle_start_minimized,
            ),
            'surface',
        )
        self.chk_start_minimized.grid(row=0, column=1, sticky='e')

        # Row 3: Close to tray
        close_tray_row = self._bind_theme(tk.Frame(startup_card, bg=c['surface'], pady=5), bg='surface')
        close_tray_row.pack(fill='x')
        close_tray_row.columnconfigure(0, weight=1)
        self.lbl_close_to_tray = ttk.Label(close_tray_row, text='', style='FieldLabel.TLabel')
        self.lbl_close_to_tray.grid(row=0, column=0, sticky='w', padx=(0, 16))
        self.chk_close_to_tray = self._bind_switch(
            ToggleSwitch(
                close_tray_row,
                variable=self.var_close_to_tray,
                theme=c,
                bg=c['surface'],
                command=self._on_toggle_close_to_tray,
            ),
            'surface',
        )
        self.chk_close_to_tray.grid(row=0, column=1, sticky='e')

        # Card 3: Account & Password Reset
        account_outer, account_card = self._make_card(body)
        account_outer.pack(fill='x', pady=(0, 6))
        self.lbl_account_section = ttk.Label(account_card, text='', style='CardTitle.TLabel')
        self.lbl_account_section.pack(anchor='w', pady=(0, 6))
        self.lbl_account_desc = self._bind_theme(
            tk.Label(
                account_card,
                text='',
                bg=c['surface'],
                fg=c['text_secondary'],
                font=self._font(9),
                justify='left',
                wraplength=680,
            ),
            bg='surface',
            fg='text_secondary',
        )
        self.lbl_account_desc.pack(anchor='w', pady=(0, 10))

        pwd_btn_row = self._bind_theme(tk.Frame(account_card, bg=c['surface']), bg='surface')
        pwd_btn_row.pack(fill='x')
        self.btn_reset_pwd = ttk.Button(
            pwd_btn_row,
            text='',
            style='Secondary.TButton',
            command=self._open_reset_password_dialog,
        )
        self.btn_reset_pwd.pack(side='left')

        self.reset_result_frame = self._bind_theme(
            tk.Frame(
                account_card,
                bg=c['success_soft'],
                highlightbackground=c['success'],
                highlightthickness=1,
                padx=12,
                pady=10,
            ),
            bg='success_soft',
            highlightbackground='success',
        )
        self.lbl_reset_result = self._bind_theme(
            tk.Label(
                self.reset_result_frame,
                text='',
                bg=c['success_soft'],
                fg=c['success'],
                font=self._font(9, 'bold'),
            ),
            bg='success_soft',
            fg='success',
        )
        self.lbl_reset_result.pack(anchor='w', pady=(0, 6))
        reset_code_row = self._bind_theme(tk.Frame(self.reset_result_frame, bg=c['success_soft']), bg='success_soft')
        reset_code_row.pack(fill='x')
        self.lbl_reset_pwd_code = self._bind_theme(
            tk.Label(
                reset_code_row,
                text='',
                bg=c['surface'],
                fg=c['text'],
                font=self._font(12, 'bold', family='Consolas'),
                padx=12,
                pady=4,
                highlightbackground=c['success'],
                highlightthickness=1,
            ),
            bg='surface',
            fg='text',
            highlightbackground='success',
        )
        self.lbl_reset_pwd_code.pack(side='left')
        self.btn_copy_reset_pwd = ttk.Button(
            reset_code_row,
            text='',
            style='Primary.TButton',
            command=self._copy_reset_password,
        )
        self.btn_copy_reset_pwd.pack(side='left', padx=(10, 6))
        self.btn_hide_reset_pwd = ttk.Button(
            reset_code_row,
            text='',
            style='Secondary.TButton',
            command=self._hide_reset_result,
        )
        self.btn_hide_reset_pwd.pack(side='left')

    def _build_config_tab(self):
        c = self.theme
        tab_outer = self._bind_theme(tk.Frame(self.content_host, bg=c['bg']), bg='bg')
        tab_outer.columnconfigure(0, weight=1)
        tab_outer.rowconfigure(1, weight=1)
        self._tab_frames['config'] = tab_outer

        # Sticky top action bar inside config tab
        bar_wrap = self._bind_theme(tk.Frame(tab_outer, bg=c['sub_bg']), bg='sub_bg')
        bar_wrap.grid(row=0, column=0, sticky='ew')
        self._config_action_bar = bar_wrap
        action_bar = self._bind_theme(tk.Frame(bar_wrap, bg=c['sub_bg'], padx=20, pady=10), bg='sub_bg')
        action_bar.pack(fill='x')
        self._bind_theme(tk.Frame(bar_wrap, bg=c['border'], height=1), bg='border').pack(fill='x')

        self.lbl_cfg_feedback = self._bind_theme(
            tk.Label(
                action_bar,
                text='',
                bg=c['sub_bg'],
                fg=c['success'],
                font=self._font(9),
                anchor='w',
                justify='left',
                wraplength=380,
            ),
            bg='sub_bg',
        )
        self.lbl_cfg_feedback.pack(side='left', fill='x', expand=True, padx=(0, 12))

        self.btn_cfg_save_restart = ttk.Button(
            action_bar,
            text='',
            style='Primary.TButton',
            command=lambda: self._save_config(restart_after=True),
        )
        self.btn_cfg_save_restart.pack(side='right', padx=(8, 0))
        self.btn_cfg_save = ttk.Button(
            action_bar,
            text='',
            style='Secondary.TButton',
            command=lambda: self._save_config(restart_after=False),
        )
        self.btn_cfg_save.pack(side='right', padx=(8, 0))
        self.btn_cfg_reload = ttk.Button(
            action_bar,
            text='',
            style='Secondary.TButton',
            command=lambda: self._reload_config_form(silent=False),
        )
        self.btn_cfg_reload.pack(side='right')

        scroll_wrap, body = self._make_scrollable_tab(tab_outer)
        scroll_wrap.grid(row=1, column=0, sticky='nsew')
        self._config_scroll_wrap = scroll_wrap

        self.lbl_config_desc = self._bind_theme(
            tk.Label(
                body,
                text='',
                bg=c['bg'],
                fg=c['text_secondary'],
                font=self._font(9),
                justify='left',
                wraplength=700,
            ),
            bg='bg',
            fg='text_secondary',
        )
        self.lbl_config_desc.pack(anchor='w', pady=(0, 10))

        self.pending_restart_banner = self._bind_theme(
            tk.Frame(
                body,
                bg=c['warning_soft'],
                highlightbackground=c['warning'],
                highlightthickness=1,
                padx=12,
                pady=8,
            ),
            bg='warning_soft',
            highlightbackground='warning',
        )
        self.lbl_pending_restart = self._bind_theme(
            tk.Label(
                self.pending_restart_banner,
                text='',
                bg=c['warning_soft'],
                fg=c['warning'],
                font=self._font(9),
                justify='left',
                wraplength=680,
            ),
            bg='warning_soft',
            fg='warning',
        )
        self.lbl_pending_restart.pack(anchor='w')

        # Group 1: Restart-required settings
        srv_outer, srv_card = self._make_card(body)
        srv_outer.pack(fill='x', pady=(0, 14))
        self._config_first_card = srv_outer
        self.lbl_cfg_group_service = ttk.Label(srv_card, text='', style='CardTitle.TLabel')
        self.lbl_cfg_group_service.pack(anchor='w', pady=(0, 10))

        self._cfg_label_widgets = {}
        self._cfg_hint_widgets = {}

        level_choices = [LOG_LEVEL_LABELS[i] for i in desktopConfig.LOG_LEVEL_VALUES]
        self._add_config_row(srv_card, 'port', kind='entry', width=16)
        self._add_config_row(srv_card, 'expires', kind='entry', width=16)
        self._add_config_row(srv_card, 'log_level', kind='combo', choices=level_choices, width=18)
        self._add_config_row(srv_card, 'console_level', kind='combo', choices=level_choices, width=18)
        self._add_config_row(srv_card, 'log_save', kind='entry', width=16)

        # Group 2: Live-effective settings
        sync_outer, sync_card = self._make_card(body)
        sync_outer.pack(fill='x', pady=(0, 8))
        self.lbl_cfg_group_sync = ttk.Label(sync_card, text='', style='CardTitle.TLabel')
        self.lbl_cfg_group_sync.pack(anchor='w', pady=(0, 10))

        self._add_config_row(sync_card, 'task_save', kind='entry', width=16)
        self._add_config_row(sync_card, 'timeout', kind='entry', width=16)
        self._add_config_row(sync_card, 'source_full_scan_days', kind='entry', width=16)
        self._add_config_row(sync_card, 'aliyun_auth_server', kind='entry', width=34)
        self._add_config_row(sync_card, 'anonymous_stats', kind='check')

    def _add_config_row(self, parent, key, *, kind='entry', width=18, choices=None):
        c = self.theme
        row = self._bind_theme(tk.Frame(parent, bg=c['surface'], pady=6), bg='surface')
        row.pack(fill='x')
        row.columnconfigure(0, weight=1)

        text_col = self._bind_theme(tk.Frame(row, bg=c['surface']), bg='surface')
        text_col.grid(row=0, column=0, sticky='w', padx=(0, 16))
        lbl = ttk.Label(text_col, text='', style='FieldLabel.TLabel')
        lbl.pack(anchor='w')
        hint = ttk.Label(text_col, text='', style='FieldHint.TLabel')
        hint.pack(anchor='w', pady=(2, 0))
        self._cfg_label_widgets[key] = lbl
        self._cfg_hint_widgets[key] = hint

        if kind == 'entry':
            var = tk.StringVar()
            widget = ttk.Entry(row, textvariable=var, width=width)
            widget.grid(row=0, column=1, sticky='e')
        elif kind == 'combo':
            var = tk.StringVar()
            widget = ttk.Combobox(row, textvariable=var, values=choices or [], state='readonly', width=width)
            widget.grid(row=0, column=1, sticky='e')
        else:
            var = tk.BooleanVar(value=True)
            widget = self._bind_switch(ToggleSwitch(row, variable=var, theme=c, bg=c['surface']), 'surface')
            widget.grid(row=0, column=1, sticky='e')
        self._cfg_vars[key] = (kind, var, widget)

    def _build_logs_tab(self):
        c = self.theme
        tab_outer = self._bind_theme(tk.Frame(self.content_host, bg=c['bg'], padx=20, pady=14), bg='bg')
        tab_outer.columnconfigure(0, weight=1)
        tab_outer.rowconfigure(1, weight=1)
        self._tab_frames['logs'] = tab_outer

        toolbar = self._bind_theme(tk.Frame(tab_outer, bg=c['bg']), bg='bg')
        toolbar.grid(row=0, column=0, sticky='ew', pady=(0, 10))

        self.lbl_logs_filter = self._bind_theme(
            tk.Label(toolbar, text='', bg=c['bg'], fg=c['text_secondary'], font=self._font(9)),
            bg='bg',
            fg='text_secondary',
        )
        self.lbl_logs_filter.pack(side='left', padx=(0, 6))

        self.var_log_filter = tk.StringVar(value='ALL')
        self.cmb_log_filter = ttk.Combobox(
            toolbar,
            textvariable=self.var_log_filter,
            values=[item[0] for item in LOG_FILTER_LEVELS],
            state='readonly',
            width=12,
        )
        self.cmb_log_filter.pack(side='left', padx=(0, 12))
        self.cmb_log_filter.bind('<<ComboboxSelected>>', self._on_log_filter_change)

        self.var_autoscroll = tk.BooleanVar(value=True)
        self.chk_autoscroll = self._bind_switch(
            ToggleSwitch(
                toolbar,
                variable=self.var_autoscroll,
                theme=c,
                bg=c['bg'],
                text='',
                font=self._font(9),
            ),
            'bg',
        )
        self.chk_autoscroll.pack(side='left')

        self.btn_open_log_dir = ttk.Button(
            toolbar,
            text='',
            style='Secondary.TButton',
            command=lambda: _open_folder(self.app_dir / data_dir() / 'log'),
        )
        self.btn_open_log_dir.pack(side='right', padx=(8, 0))
        self.btn_clear_logs = ttk.Button(
            toolbar,
            text='',
            style='Secondary.TButton',
            command=self._clear_logs,
        )
        self.btn_clear_logs.pack(side='right')

        log_frame = self._bind_theme(tk.Frame(tab_outer, bg=c['border'], padx=1, pady=1), bg='border')
        log_frame.grid(row=1, column=0, sticky='nsew')
        log_inner = self._bind_theme(tk.Frame(log_frame, bg=c['log_bg']), bg='log_bg')
        log_inner.pack(fill='both', expand=True)

        self.txt_logs = self._bind_theme(
            tk.Text(
                log_inner,
                bg=c['log_bg'],
                fg=c['log_fg'],
                insertbackground=c['log_fg'],
                selectbackground=c['accent'],
                selectforeground='#ffffff',
                bd=0,
                padx=10,
                pady=8,
                wrap='word',
                font=self._font(9, family='Consolas'),
                state='disabled',
            ),
            bg='log_bg',
            fg='log_fg',
            insertbackground='log_fg',
            selectbackground='accent',
        )
        log_scroll = ttk.Scrollbar(log_inner, orient='vertical', command=self.txt_logs.yview)
        self.txt_logs.configure(yscrollcommand=log_scroll.set)
        self.txt_logs.pack(side='left', fill='both', expand=True)
        log_scroll.pack(side='right', fill='y')

        self.txt_logs.tag_configure('TS', foreground='#8b949e')
        self.txt_logs.tag_configure('DEBUG', foreground='#60a5fa')
        self.txt_logs.tag_configure('INFO', foreground='#34d399')
        self.txt_logs.tag_configure('WARNING', foreground='#fbbf24')
        self.txt_logs.tag_configure('ERROR', foreground='#f87171')
        self.txt_logs.tag_configure('CRITICAL', foreground='#f472b6')

    def _select_tab(self, key, *, reload_config=True):
        c = self.theme
        self.current_tab = key
        for name, frame in self._tab_frames.items():
            if name == key:
                frame.grid(row=0, column=0, sticky='nsew')
                self._tab_buttons[name].configure(fg=c['accent'])
                self._tab_indicators[name].configure(bg=c['accent'])
            else:
                frame.grid_forget()
                self._tab_buttons[name].configure(fg=c['text_secondary'])
                self._tab_indicators[name].configure(bg=c['surface'])
        if key == 'config' and reload_config:
            self._reload_config_if_clean()

    def _apply_texts(self):
        self.root.title(self._window_title())
        self.lbl_subtitle.configure(text=self._t('desktop_subtitle'))
        self.btn_theme.configure(text=self._t('desktop_theme_to_light' if self.theme['dark'] else 'desktop_theme_to_dark'))
        self.btn_lang.configure(text=self._t('desktop_lang_switch'))

        self._tab_buttons['overview'].configure(text=self._t('desktop_tab_overview'))
        self._tab_buttons['config'].configure(text=self._t('desktop_tab_config'))
        self._tab_buttons['logs'].configure(text=self._t('desktop_tab_logs'))

        self.lbl_service_section.configure(text=self._t('desktop_service_section'))
        self.lbl_web_url_title.configure(text=self._t('desktop_web_url_label'))
        self.lbl_https_url_title.configure(text=self._t('desktop_https_url_label'))
        self.lbl_data_dir_title.configure(text=self._t('desktop_data_dir_label'))
        self.btn_open_web.configure(text=self._t('desktop_open_web'))
        self.btn_copy_url.configure(text=self._t('desktop_copy_url'))
        self.btn_open_data.configure(text=self._t('desktop_open_data_dir'))
        self.btn_restart.configure(text=self._t('desktop_restart_service'))

        self.lbl_init_pwd_title.configure(text=self._t('desktop_initial_pwd_title'))
        self.btn_copy_init_pwd.configure(text=self._t('desktop_reset_pwd_copy'))
        self.btn_hide_init_pwd.configure(text=self._t('desktop_reset_pwd_hide'))

        self.lbl_startup_section.configure(text=self._t('desktop_startup_section'))
        self.lbl_autostart_title.configure(text=self._t('desktop_autostart'))
        self.lbl_start_minimized.configure(text=self._t('desktop_autostart_minimized'))
        self.lbl_close_to_tray.configure(text=self._t('desktop_close_to_tray'))
        self.btn_fix_autostart.configure(text=self._t('desktop_autostart_fix'))

        self.lbl_account_section.configure(text=self._t('desktop_account_section'))
        self.lbl_account_desc.configure(text=self._t('desktop_account_desc'))
        self.btn_reset_pwd.configure(text=self._t('desktop_reset_password'))
        self.btn_copy_reset_pwd.configure(text=self._t('desktop_reset_pwd_copy'))
        self.btn_hide_reset_pwd.configure(text=self._t('desktop_reset_pwd_hide'))

        self.lbl_config_desc.configure(text=self._t('desktop_config_desc'))
        self.lbl_pending_restart.configure(text=self._t('desktop_config_pending_restart'))
        self.lbl_cfg_group_service.configure(text=self._t('desktop_config_group_service'))
        self.lbl_cfg_group_sync.configure(text=self._t('desktop_config_group_sync'))
        for key, lbl in self._cfg_label_widgets.items():
            lbl.configure(text=self._t(f'desktop_cfg_{key}'))
        for key, hint in self._cfg_hint_widgets.items():
            hint.configure(text=self._t(f'desktop_cfg_{key}_hint'))
        self.btn_cfg_reload.configure(text=self._t('desktop_config_reload'))
        self.btn_cfg_save.configure(text=self._t('desktop_config_save'))
        self.btn_cfg_save_restart.configure(text=self._t('desktop_config_save_restart'))

        self.lbl_logs_filter.configure(text=self._t('desktop_logs_filter'))
        filter_idx = max(0, self.cmb_log_filter.current())
        filter_labels = [
            self._t('desktop_logs_filter_all') if code == 'ALL' else code
            for code, _level in LOG_FILTER_LEVELS
        ]
        self.cmb_log_filter.configure(values=filter_labels)
        if filter_idx < len(filter_labels):
            self.cmb_log_filter.current(filter_idx)
        self.chk_autoscroll.configure(text=self._t('desktop_logs_autoscroll'))
        self.btn_clear_logs.configure(text=self._t('desktop_logs_clear'))
        self.btn_open_log_dir.configure(text=self._t('desktop_logs_open_dir'))

        self.lbl_footer_hint.configure(text=self._t('desktop_tray_hint'))
        self.btn_minimize_tray.configure(text=self._t('desktop_minimize_tray'))
        self.btn_exit.configure(text=self._t('desktop_exit'))

        self._refresh_status_badge()
        self._refresh_banners()
        self._refresh_autostart_ui()
        if self.tray is not None:
            self.tray.update_labels(self._tray_labels())

    def _toggle_theme(self):
        self.theme = LIGHT_THEME if self.theme['dark'] else DARK_THEME
        mode = 'dark' if self.theme['dark'] else 'light'
        try:
            self.prefs = desktopConfig.save_desktop_prefs({'theme': mode})
        except Exception:
            self.prefs['theme'] = mode
        self._apply_theme()

    def _apply_theme(self):
        c = self.theme
        self.root.configure(bg=c['bg'])
        self._apply_titlebar_theme()
        self._configure_styles()
        for widget, roles in self._theme_bindings:
            try:
                if not widget.winfo_exists():
                    continue
                widget.configure(**{opt: c[role] for opt, role in roles.items()})
            except Exception:
                pass
        for switch, bg_role in self._switch_bindings:
            try:
                if switch.winfo_exists():
                    switch.apply_theme(c, bg=c[bg_role])
            except Exception:
                pass
        self.btn_theme.configure(text=self._t('desktop_theme_to_light' if c['dark'] else 'desktop_theme_to_dark'))
        self.lbl_cfg_feedback.configure(fg=c['danger'] if self._cfg_feedback_error else c['success'])
        self._select_tab(self.current_tab, reload_config=False)
        self._refresh_status_badge()

    def _toggle_language(self):
        self.lang = 'en' if self.lang == 'zh_CN' else 'zh_CN'
        try:
            (self.app_dir / data_dir()).mkdir(parents=True, exist_ok=True)
            LNG.language(self.lang)
        except Exception:
            pass
        self._apply_texts()

    def _can_reset_password(self):
        return bool(self.db_ready) and self.service_state not in ('starting', 'restarting')

    def _refresh_status_badge(self):
        c = self.theme
        if self.service_state == 'running':
            bg, fg, key = c['success_soft'], c['success'], 'desktop_status_running'
        elif self.service_state == 'error':
            bg, fg, key = c['danger_soft'], c['danger'], 'desktop_status_error'
        elif self.service_state == 'restarting':
            bg, fg, key = c['warning_soft'], c['warning'], 'desktop_status_restarting'
        else:
            bg, fg, key = c['warning_soft'], c['warning'], 'desktop_status_starting'
        self.lbl_status_pill.configure(text=f'●  {self._t(key)}', bg=bg, fg=fg)
        self.btn_open_web.configure(state='normal' if self.service_state == 'running' else 'disabled')
        self.btn_reset_pwd.configure(state='normal' if self._can_reset_password() else 'disabled')
        if self.tray is not None:
            self.tray.update_tooltip(self._tray_tooltip())

    def _refresh_banners(self):
        if self.service_state == 'error' and self.service_error:
            self.lbl_error_banner.configure(text=self._t('desktop_start_error_hint', error=self.service_error))
            self.error_banner.pack(fill='x', pady=(0, 12), before=self._overview_first_card)
        else:
            self.error_banner.pack_forget()

        if self.generated_password:
            self.lbl_init_pwd_desc.configure(text=self._t('desktop_initial_pwd_desc', userName='admin'))
            self.lbl_init_pwd_code.configure(text=self.generated_password)
            self.init_pwd_banner.pack(fill='x', pady=(0, 12), before=self._overview_first_card)
        else:
            self.init_pwd_banner.pack_forget()

        if self.reset_result:
            self.lbl_reset_result.configure(
                text=self._t('desktop_reset_pwd_result', userName=self.reset_result['userName'])
            )
            self.lbl_reset_pwd_code.configure(text=self.reset_result['passwd'])
            self.reset_result_frame.pack(fill='x', pady=(10, 0))
        else:
            self.reset_result_frame.pack_forget()

        if self.pending_restart:
            self.pending_restart_banner.pack(fill='x', pady=(0, 12), before=self._config_first_card)
        else:
            self.pending_restart_banner.pack_forget()

    def _refresh_overview(self):
        self.lbl_web_url.configure(text=self._web_url())
        https_enabled = bool(self.https_info.get('enabled'))
        https_port = self.https_info.get('port', 8025)
        if https_enabled:
            self.lbl_https_url.configure(text=f'https://127.0.0.1:{https_port}/')
            self.lbl_https_url_title.grid(row=1, column=0, sticky='w', pady=4, padx=(0, 16))
            self.lbl_https_url.grid(row=1, column=1, sticky='w', pady=4)
        else:
            self.lbl_https_url_title.grid_forget()
            self.lbl_https_url.grid_forget()
        self._refresh_status_badge()
        self._refresh_banners()
        self._refresh_autostart_ui()

    def _refresh_autostart_ui(self):
        status = windowsAutostart.get_autostart_status()
        if not status['supported']:
            self.chk_autostart.configure(state='disabled')
            self.var_autostart.set(False)
            self.lbl_autostart_hint.configure(text=self._t('desktop_autostart_disabled_hint'))
            self.autostart_mismatch_row.pack_forget()
            return
        self.chk_autostart.configure(state='normal')
        self.var_autostart.set(bool(status['enabled']))
        if status['enabled']:
            reg_minimized = bool(status['minimized'])
            if bool(self.var_start_minimized.get()) != reg_minimized:
                self.var_start_minimized.set(reg_minimized)
                try:
                    self.prefs = desktopConfig.save_desktop_prefs({'start_minimized': reg_minimized})
                except Exception:
                    self.prefs['start_minimized'] = reg_minimized
            self.lbl_autostart_hint.configure(
                text=self._t('desktop_autostart_enabled_hint', path=status['expected_exe'])
            )
        else:
            self.lbl_autostart_hint.configure(text=self._t('desktop_autostart_disabled_hint'))
        if status['path_mismatch']:
            self.lbl_autostart_mismatch.configure(
                text=self._t('desktop_autostart_mismatch', path=status['registered_exe'] or '')
            )
            self.autostart_mismatch_row.pack(fill='x', pady=(4, 6), before=self._start_minimized_row)
        else:
            self.autostart_mismatch_row.pack_forget()

    def _on_toggle_autostart(self):
        enabled = bool(self.var_autostart.get())
        minimized = bool(self.var_start_minimized.get())
        try:
            windowsAutostart.set_autostart(enabled, minimized=minimized)
        except Exception as exc:
            messagebox.showerror(
                self._t('desktop_window_title'),
                self._t('desktop_autostart_error', error=str(exc)),
                parent=self.root,
            )
        self._refresh_autostart_ui()

    def _fix_autostart_path(self):
        try:
            windowsAutostart.set_autostart(True, minimized=bool(self.var_start_minimized.get()))
        except Exception as exc:
            messagebox.showerror(
                self._t('desktop_window_title'),
                self._t('desktop_autostart_error', error=str(exc)),
                parent=self.root,
            )
        self._refresh_autostart_ui()

    def _on_toggle_start_minimized(self):
        minimized = bool(self.var_start_minimized.get())
        try:
            self.prefs = desktopConfig.save_desktop_prefs({'start_minimized': minimized})
            status = windowsAutostart.get_autostart_status()
            if status['supported'] and status['enabled']:
                windowsAutostart.set_autostart(True, minimized=minimized)
        except Exception as exc:
            messagebox.showerror(
                self._t('desktop_window_title'),
                self._t('desktop_autostart_error', error=str(exc)),
                parent=self.root,
            )
        self._refresh_autostart_ui()

    def _on_toggle_close_to_tray(self):
        close_to_tray = bool(self.var_close_to_tray.get())
        try:
            self.prefs = desktopConfig.save_desktop_prefs({'close_to_tray': close_to_tray})
        except Exception:
            pass

    def _open_web_ui(self):
        if self.service_state != 'running':
            return
        webbrowser.open(self._web_url())

    def _open_https_ui(self):
        if self.service_state != 'running' or not self.https_info.get('enabled'):
            return
        port = self.https_info.get('port', 8025)
        webbrowser.open(f'https://127.0.0.1:{port}/')

    def _copy_to_clipboard(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()

    def _copy_web_url(self):
        self._copy_to_clipboard(self._web_url())
        self.btn_copy_url.configure(text=self._t('desktop_copied'))
        if self._copy_url_timer is not None:
            self.root.after_cancel(self._copy_url_timer)
        self._copy_url_timer = self.root.after(1800, lambda: self.btn_copy_url.configure(text=self._t('desktop_copy_url')))

    def _copy_initial_password(self):
        if not self.generated_password:
            return
        self._copy_to_clipboard(self.generated_password)
        self.btn_copy_init_pwd.configure(text=self._t('desktop_copied'))
        if self._copy_init_pwd_timer is not None:
            self.root.after_cancel(self._copy_init_pwd_timer)
        self._copy_init_pwd_timer = self.root.after(
            1800,
            lambda: self.btn_copy_init_pwd.configure(text=self._t('desktop_reset_pwd_copy')),
        )

    def _hide_initial_password(self):
        self.generated_password = None
        self._refresh_banners()

    def _copy_reset_password(self):
        if not self.reset_result:
            return
        self._copy_to_clipboard(self.reset_result['passwd'])
        self.btn_copy_reset_pwd.configure(text=self._t('desktop_copied'))
        if self._copy_pwd_timer is not None:
            self.root.after_cancel(self._copy_pwd_timer)
        self._copy_pwd_timer = self.root.after(
            1800,
            lambda: self.btn_copy_reset_pwd.configure(text=self._t('desktop_reset_pwd_copy')),
        )

    def _hide_reset_result(self):
        self.reset_result = None
        self._refresh_banners()

    def _open_reset_password_dialog(self):
        if not self._can_reset_password():
            return
        c = self.theme
        dialog = tk.Toplevel(self.root)
        dialog.title(self._t('desktop_reset_pwd_title'))
        dialog.configure(bg=c['surface'])
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)

        icon_path = resolve_resource_path('logo.ico')
        if icon_path is not None:
            try:
                dialog.iconbitmap(default=str(icon_path))
            except Exception:
                pass

        frame = tk.Frame(dialog, bg=c['surface'], padx=20, pady=18)
        frame.pack(fill='both', expand=True)

        tk.Label(
            frame,
            text=self._t('desktop_reset_pwd_prompt'),
            bg=c['surface'],
            fg=c['text'],
            font=self._font(10),
            justify='left',
            wraplength=380,
        ).pack(anchor='w', pady=(0, 10))

        pwd_var = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=pwd_var, width=36)
        entry.pack(fill='x', pady=(0, 6))
        entry.focus_set()

        tk.Label(
            frame,
            text=self._t('desktop_reset_pwd_placeholder'),
            bg=c['surface'],
            fg=c['text_muted'],
            font=self._font(8),
        ).pack(anchor='w', pady=(0, 14))

        err_lbl = tk.Label(frame, text='', bg=c['surface'], fg=c['danger'], font=self._font(9), wraplength=380, justify='left')
        err_lbl.pack(anchor='w', pady=(0, 8))

        btns = tk.Frame(frame, bg=c['surface'])
        btns.pack(fill='x')

        def submit(_event=None):
            raw_pwd = pwd_var.get()
            btn_confirm.configure(state='disabled')
            err_lbl.configure(text='')

            def work():
                try:
                    LNG.set_context_lang(self.lang)
                    result = userService.resetPrimaryPasswd(raw_pwd if raw_pwd.strip() else None)
                    logging.getLogger().info(
                        locales.t('desktop_shell_password_reset_log', self.lang).format(userName=result['userName'])
                    )
                    self._post_event('pwd_reset_ok', {'result': result, 'dialog': dialog})
                except Exception as exc:
                    self._post_event('pwd_reset_err', {'error': str(exc), 'dialog': dialog, 'err_lbl': err_lbl, 'btn': btn_confirm})

            threading.Thread(target=work, daemon=True).start()

        btn_cancel = ttk.Button(btns, text=self._t('desktop_reset_pwd_cancel'), style='Secondary.TButton', command=dialog.destroy)
        btn_cancel.pack(side='right', padx=(8, 0))
        btn_confirm = ttk.Button(btns, text=self._t('desktop_reset_pwd_confirm'), style='Primary.TButton', command=submit)
        btn_confirm.pack(side='right')
        entry.bind('<Return>', submit)

        dialog.update_idletasks()
        if os.name == 'nt' and c['dark']:
            try:
                windowsTray.apply_window_dark_titlebar(int(dialog.frame(), 16), True)
            except Exception:
                pass
        px = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_reqwidth()) // 2
        py = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry(f'+{max(0, px)}+{max(0, py)}')

    def _snapshot_config_form(self):
        return {key: var.get() for key, (_kind, var, _widget) in self._cfg_vars.items()}

    def _apply_config_values(self, values):
        for key, (kind, var, _widget) in self._cfg_vars.items():
            if key not in values:
                continue
            val = values[key]
            if kind == 'combo':
                var.set(LOG_LEVEL_LABELS.get(int(val), LOG_LEVEL_LABELS[1]))
            elif kind == 'check':
                var.set(bool(val))
            else:
                var.set(str(val))
        self._cfg_loaded_snapshot = self._snapshot_config_form()

    def _is_config_dirty(self):
        if self._cfg_loaded_snapshot is None:
            return False
        return self._snapshot_config_form() != self._cfg_loaded_snapshot

    def _reload_config_if_clean(self):
        if self._is_config_dirty():
            try:
                loaded = desktopConfig.load_server_settings()
                self.pending_restart = bool(loaded['pending_restart'])
            except Exception:
                pass
            self._refresh_banners()
            return False
        self._reload_config_form(silent=True)
        return True

    def _reload_config_form(self, *, silent=False):
        loaded = desktopConfig.load_server_settings()
        values = loaded['values']
        self.pending_restart = bool(loaded['pending_restart'])
        self._apply_config_values(values)
        if not silent:
            self._set_config_feedback('', is_error=False)
        self._refresh_banners()

    def _collect_config_form(self):
        raw = {}
        for key, (kind, var, _widget) in self._cfg_vars.items():
            if kind == 'combo':
                selected = var.get()
                raw[key] = int(selected.split('-', 1)[0].strip())
            elif kind == 'check':
                raw[key] = bool(var.get())
            else:
                raw[key] = var.get().strip()
        return raw

    def _set_config_feedback(self, message, *, is_error=False):
        c = self.theme
        self._cfg_feedback_error = bool(is_error)
        self.lbl_cfg_feedback.configure(text=message, fg=c['danger'] if is_error else c['success'])
        if self._cfg_status_timer is not None:
            self.root.after_cancel(self._cfg_status_timer)
            self._cfg_status_timer = None
        if message and not is_error:
            self._cfg_status_timer = self.root.after(4000, lambda: self.lbl_cfg_feedback.configure(text=''))

    def _save_config(self, *, restart_after=False):
        try:
            raw = self._collect_config_form()
            result = desktopConfig.save_server_settings(raw, lang=self.lang)
        except Exception as exc:
            self._set_config_feedback(self._t('desktop_config_save_failed', error=str(exc)), is_error=True)
            return

        if isinstance(result.get('settings'), dict):
            self._apply_config_values(result['settings'])
        else:
            self._cfg_loaded_snapshot = self._snapshot_config_form()

        self.pending_restart = bool(result['restart_required'])
        self._refresh_banners()

        if restart_after:
            if not self.can_self_restart:
                self._set_config_feedback(self._t('desktop_source_restart_notice'), is_error=False)
                return
            if self._confirm_and_restart(skip_idle_confirm=True):
                return

        if self.pending_restart:
            self._set_config_feedback(self._t('desktop_config_saved_restart'), is_error=False)
        else:
            self._set_config_feedback(self._t('desktop_config_saved'), is_error=False)

    def _on_log_filter_change(self, _event=None):
        idx = self.cmb_log_filter.current()
        if 0 <= idx < len(LOG_FILTER_LEVELS):
            self._log_min_level = LOG_FILTER_LEVELS[idx][1]
        else:
            self._log_min_level = 0
        self.txt_logs.configure(state='normal')
        self.txt_logs.delete('1.0', 'end')
        self.txt_logs.configure(state='disabled')
        self._last_log_seq = 0
        self._flush_logs()

    def _clear_logs(self):
        self.log_buffer.clear()
        self.txt_logs.configure(state='normal')
        self.txt_logs.delete('1.0', 'end')
        self.txt_logs.configure(state='disabled')

    def _flush_logs(self):
        entries, seq = self.log_buffer.since(self._last_log_seq)
        self._last_log_seq = seq
        if not entries:
            return
        self.txt_logs.configure(state='normal')
        for _seq, stamp, level_no, level_name, msg in entries:
            if level_no < self._log_min_level:
                continue
            tag = level_name if level_name in ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL') else 'INFO'
            self.txt_logs.insert('end', f'[{stamp}] ', 'TS')
            self.txt_logs.insert('end', f'{level_name:<8} ', tag)
            self.txt_logs.insert('end', f'{msg}\n')
        line_count = int(self.txt_logs.index('end-1c').split('.')[0])
        if line_count > MAX_LOG_ENTRIES:
            self.txt_logs.delete('1.0', f'{line_count - MAX_LOG_ENTRIES}.0')
        if self.var_autoscroll.get():
            self.txt_logs.see('end')
        self.txt_logs.configure(state='disabled')

    def _poll_logs(self):
        if self._shutting_down:
            return
        try:
            self._flush_logs()
        except Exception:
            pass
        self.root.after(350, self._poll_logs)

    def _poll_runtime_status(self):
        if self._shutting_down:
            return
        try:
            new_https = self.backend.get_https_status()
            if new_https != self.https_info:
                self.https_info = new_https
                self._refresh_overview()
        except Exception:
            pass
        self.root.after(5000, self._poll_runtime_status)

    def _poll_ui_queue(self):
        if self._shutting_down:
            return
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            self._handle_event(kind, payload)
        if not self._shutting_down:
            self.root.after(100, self._poll_ui_queue)

    def _handle_event(self, kind, payload):
        if kind == 'server_running':
            self.service_state = 'running'
            self.service_error = ''
            self.db_ready = True
            self.http_port = int(payload['port'])
            self.https_info = payload.get('https') or desktopConfig.read_https_info()
            if payload.get('generated_password'):
                self.generated_password = payload['generated_password']
                self._show_window()
            self._refresh_overview()
            self._reload_config_if_clean()
        elif kind == 'server_error':
            self.service_state = 'error'
            self.service_error = payload.get('error') or 'Unknown error'
            self.db_ready = bool(payload.get('db_ready', False))
            if payload.get('port'):
                self.http_port = int(payload['port'])
            self._refresh_overview()
            self._show_window()
        elif kind == 'update_verify_failed':
            self._finish_process(1)
        elif kind == 'update_restarting':
            self.service_state = 'restarting'
            self.db_ready = False
            self._refresh_status_badge()
        elif kind == 'server_stopped':
            self._finish_process(int(payload.get('code', 0)))
        elif kind == 'tray_show':
            self._show_window()
        elif kind == 'tray_open_web':
            self._open_web_ui()
        elif kind == 'tray_restart':
            self._show_window()
            self._confirm_and_restart()
        elif kind == 'tray_exit':
            self._show_window()
            self._confirm_and_exit()
        elif kind == 'pwd_reset_ok':
            self.reset_result = payload['result']
            dialog = payload.get('dialog')
            if dialog is not None and dialog.winfo_exists():
                dialog.destroy()
            self._refresh_banners()
        elif kind == 'pwd_reset_err':
            dialog = payload.get('dialog')
            if dialog is not None and dialog.winfo_exists():
                payload['err_lbl'].configure(text=self._t('desktop_reset_pwd_failed', error=payload['error']))
                payload['btn'].configure(state='normal')

    def _show_window(self):
        if self.root is None:
            return
        if not self._window_centered:
            self._center_window()
        self.root.deiconify()
        try:
            self.root.state('normal')
        except tk.TclError:
            pass
        self.root.lift()
        self.root.attributes('-topmost', True)
        self.root.after(120, lambda: self.root.attributes('-topmost', False))
        self.root.focus_force()

    def _minimize_to_tray(self):
        if self.tray is None:
            self.root.iconify()
            return
        self.root.withdraw()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.tray.show_balloon(
                self._t('desktop_tray_minimized_title'),
                self._t('desktop_tray_minimized_msg'),
            )

    def _on_window_close(self):
        if self.var_close_to_tray.get() and self.tray is not None:
            self._minimize_to_tray()
        else:
            self._confirm_and_exit()

    def _confirm_and_restart(self, *, skip_idle_confirm=False):
        if not self.can_self_restart:
            messagebox.showinfo(
                self._t('desktop_window_title'),
                self._t('desktop_source_restart_only_notice'),
                parent=self.root,
            )
            return False
        busy = jobClient.hasRunningJobs()
        if busy or not skip_idle_confirm:
            msg_key = 'desktop_confirm_restart_busy' if busy else 'desktop_confirm_restart'
            if not messagebox.askyesno(self._t('desktop_confirm_title'), self._t(msg_key), parent=self.root):
                return False
        self.service_state = 'restarting'
        self.db_ready = False
        self._refresh_status_badge()
        channel = os.getenv('TAO_UPDATE_CHANNEL')
        if channel:
            try:
                updateLauncher.write_json(Path(channel) / 'reload.json', {'args': []})
            except OSError:
                pass
        if not self.backend.request_stop(updateLauncher.RELOAD):
            self._finish_process(updateLauncher.RELOAD)
        else:
            # Force clean restart if Tornado doesn't complete shutdown within 5s.
            self.root.after(5000, lambda: self._finish_process(updateLauncher.RELOAD))
        return True

    def _confirm_and_exit(self):
        busy = jobClient.hasRunningJobs()
        msg_key = 'desktop_confirm_exit_busy' if busy else 'desktop_confirm_exit'
        if not messagebox.askyesno(self._t('desktop_confirm_title'), self._t(msg_key), parent=self.root):
            return
        if not self.backend.request_stop(0):
            self._finish_process(0)
        else:
            # Force clean exit if Tornado doesn't complete shutdown within 5s.
            self.root.after(5000, lambda: self._finish_process(0))

    def _cleanup_tray(self):
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
            self.tray = None

    def _finish_process(self, exit_code):
        if self._shutting_down:
            return
        self._shutting_down = True
        self._pending_exit_code = int(exit_code)
        self._cleanup_tray()
        try:
            logging.shutdown()
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass
