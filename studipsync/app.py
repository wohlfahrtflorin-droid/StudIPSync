"""Modern Windows desktop interface for StudIPSync."""

import argparse
import ctypes
from datetime import datetime
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import webbrowser

import customtkinter as ctk
from dotenv import dotenv_values, set_key
from PIL import Image, ImageDraw
import tkinter as tk
from tkinter import BooleanVar, StringVar, TclError, filedialog, messagebox
import requests

from . import __version__
from .app_paths import PROJECT_DIR, bundled_credentials_path, clear_user_data, data_dir
from .config import (
    DEFAULT_LOG_TEXT,
    MAX_LOG_LINES,
    MLU_VPN_GUIDE_URL,
    append_log as _append_log_file,
    clear_log,
    file_signature as _file_signature,
    friendly_sync_error,
    is_vpn_required_error,
    new_files_by_date,
    new_files_detailed_by_date,
    read_log_text,
    sync_summary_stats,
)
from .feedback import FEEDBACK_CATEGORIES, FeedbackError, submit_feedback
from .notifications import notify_new_files, notify_update_installing
from .studip_client import StudIPClient, check_studip_vpn_required
from .task_scheduler import (
    create_daily_task,
    daily_task_is_enabled,
    daily_task_state,
    daily_task_time,
    delete_daily_task,
)
from .updater import check_for_update, download_and_launch_installer


def pick_drive_folder(*args, **kwargs):
    """Lazily import Google OAuth/Drive picker only when needed."""
    from .drive_client import pick_drive_folder as _pick_drive_folder

    return _pick_drive_folder(*args, **kwargs)


def synchronize(*args, **kwargs):
    """Lazily import sync engine (and Google API client) only when syncing."""
    from .sync import synchronize as _synchronize

    return _synchronize(*args, **kwargs)


APP_NAME = "Stud.IPSync"
STUDIP_AUTO_CHECK_DELAY_MS = 700
LOG_POLL_INTERVAL_MS = 1500
COLORS = {
    "background": ("#f6f5f0", "#111513"),
    "surface": ("#ffffff", "#181e1b"),
    "ink": ("#1b211e", "#edf2ef"),
    "ink_soft": ("#3c4640", "#c4d0c9"),
    "muted": ("#5c655f", "#8f9e95"),
    "muted_light": ("#7d8680", "#6c7b73"),
    "line": ("#e4e1d8", "#27312c"),
    "divider": ("#eae7df", "#232c28"),
    "input_bg": ("#faf9f6", "#131816"),
    "input_border": ("#cdc9be", "#34423b"),
    "track": ("#eeece5", "#202824"),
    "green": ("#1f5a40", "#3aa070"),
    "green_dark": ("#174531", "#2e845b"),
    "green_light": ("#e7f1ec", "#1e352a"),
    "log": ("#f8f7f3", "#131816"),
    "red_light": ("#fdeaea", "#361e20"),
    "red": ("#b3261e", "#e5736c"),
    "red_dark": ("#8f1e18", "#c85a53"),
    "red_hover": ("#f8d4d4", "#472528"),
    "amber_light": ("#fef6e4", "#332914"),
    "amber": ("#b86e00", "#e5a93c"),
    "amber_dark": ("#945700", "#c99028"),
}

SCHEDULE_TIME_PRESETS = [
    "06:00",
    "07:00",
    "08:00",
    "09:00",
    "10:00",
    "12:00",
    "14:00",
    "16:00",
    "18:00",
    "20:00",
    "22:00",
]

WINDOWS_VPN_CLIENT_PATHS = (
    Path(r"C:\Program Files (x86)\Cisco\Cisco Secure Client\UI\csc_ui.exe"),
    Path(r"C:\Program Files\Cisco\Cisco Secure Client\UI\csc_ui.exe"),
    Path(r"C:\Program Files (x86)\Cisco\Cisco AnyConnect Secure Mobility Client\vpnui.exe"),
    Path(r"C:\Program Files\Cisco\Cisco AnyConnect Secure Mobility Client\vpnui.exe"),
)


def detect_windows_theme():
    """Return 'dark' or 'light' matching the current Windows app theme."""
    if sys.platform != "win32":
        return "light"
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "light" if value else "dark"
    except OSError:
        return "light"


def resolve_theme_mode(directory):
    """Read saved THEME_MODE from .env or fall back to Windows system theme."""
    values = dotenv_values(Path(directory) / ".env")
    saved = (values.get("THEME_MODE") or "").strip().lower()
    if saved in ("light", "dark"):
        return saved
    return detect_windows_theme()


def save_theme_mode(directory, mode):
    """Persist user theme choice ('light' or 'dark') in .env."""
    if mode not in ("light", "dark"):
        return
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    set_key(str(directory / ".env"), "THEME_MODE", mode, quote_mode="always")


def _theme_color(color, mode=None):
    """Resolve a (light, dark) color pair to a single hex string for Tk widgets."""
    if isinstance(color, tuple):
        active = (mode or ctk.get_appearance_mode()).lower()
        return color[1] if active == "dark" else color[0]
    return color


def _lerp_rgb(c0, c1, t):
    t = max(0.0, min(1.0, t))
    return (
        round(c0[0] + (c1[0] - c0[0]) * t),
        round(c0[1] + (c1[1] - c0[1]) * t),
        round(c0[2] + (c1[2] - c0[2]) * t),
    )


def _strip_white_background(image, kind):
    """Make opaque white outer margins transparent so buttons hover cleanly."""
    src = image.convert("RGBA")
    raw_pixels = (
        src.get_flattened_data()
        if hasattr(src, "get_flattened_data")
        else src.getdata()
    )
    pixels = []
    for r, g, b, a in raw_pixels:
        if a == 0:
            pixels.append((0, 0, 0, 0))
            continue
        lum = (r + g + b) / 3.0
        if kind == "nav_active":
            # Outer white (255) -> transparent; pill (<=242) stays opaque
            if lum >= 248.0:
                alpha = round(max(0.0, (255.0 - lum) / 7.0) * a)
                pixels.append((233, 241, 236, alpha))
            else:
                pixels.append((r, g, b, a))
        elif kind in ("nav_inactive", "folder"):
            if lum >= 245.0:
                alpha = round(max(0.0, (255.0 - lum) / 10.0) * a)
                pixels.append((r, g, b, alpha))
            else:
                pixels.append((r, g, b, a))
        elif kind == "delete":
            if g >= 245 and r >= 245 and b >= 245:
                alpha = round(max(0.0, (255.0 - g) / 10.0) * a)
                pixels.append((r, g, b, alpha))
            else:
                pixels.append((r, g, b, a))
        else:
            pixels.append((r, g, b, a))
    out = Image.new("RGBA", src.size)
    out.putdata(pixels)
    return out


def _remap_ui_icon_dark(image, kind):
    """Create a smooth dark-mode variant with transparent outer background."""
    src = image.convert("RGBA")
    raw_pixels = (
        src.get_flattened_data()
        if hasattr(src, "get_flattened_data")
        else src.getdata()
    )
    pixels = []
    for r, g, b, a in raw_pixels:
        if a == 0:
            pixels.append((0, 0, 0, 0))
            continue
        if kind == "nav_active":
            # Outer white (255) -> transparent; pill (237) -> (30,53,42) -> green (72,191,136)
            lum = (r + g + b) / 3.0
            if lum >= 237.0:
                t = max(0.0, min(1.0, (255.0 - lum) / (255.0 - 237.0)))
                nr, ng, nb = (30, 53, 42)
                na = round(t * a)
            else:
                t = (237.0 - lum) / (237.0 - 77.7)
                nr, ng, nb = _lerp_rgb((30, 53, 42), (72, 191, 136), t)
                na = a
        elif kind == "nav_inactive":
            lum = (r + g + b) / 3.0
            t = max(0.0, min(1.0, (255.0 - lum) / (255.0 - 106.0)))
            nr, ng, nb = (156, 176, 165)
            na = round(t * a)
        elif kind == "folder":
            lum = (r + g + b) / 3.0
            t = max(0.0, min(1.0, (255.0 - lum) / (255.0 - 77.7)))
            nr, ng, nb = (62, 168, 118)
            na = round(t * a)
        elif kind == "delete":
            t = max(0.0, min(1.0, (255.0 - g) / (255.0 - 42.0)))
            nr, ng, nb = (229, 115, 108)
            na = round(t * a)
        else:
            nr, ng, nb, na = r, g, b, a
        pixels.append((nr, ng, nb, na))
    out = Image.new("RGBA", src.size)
    out.putdata(pixels)
    return out


def append_log(directory, message):
    """Append a timestamped status line to sync.log using module MAX_LOG_LINES."""
    _append_log_file(directory, message, max_lines=MAX_LOG_LINES)


def drive_folder_label(folder_id, folder_name):
    """Return a user-facing folder label without exposing the internal ID."""
    if not folder_id:
        return "Noch kein Ordner ausgewählt"
    if folder_name and folder_name.strip():
        return folder_name.strip()
    return "Ordnerauswahl erneut erforderlich"


def local_folder_label(local_folder):
    """Return a user-facing label for a local destination folder."""
    if local_folder and local_folder.strip():
        return local_folder.strip()
    return "Noch kein Ordner ausgewählt"


def asset_path(name):
    """Return a bundled asset path for source and packaged runs."""
    base = Path(getattr(sys, "_MEIPASS", PROJECT_DIR))
    return base / "assets" / name


def ui_asset_path(name):
    return asset_path(Path("ui") / name)


def open_vpn_client():
    """Launch an installed Cisco VPN client or open Windows VPN settings."""
    if sys.platform == "win32":
        for candidate in WINDOWS_VPN_CLIENT_PATHS:
            if candidate.is_file():
                subprocess.Popen([str(candidate)], close_fds=True)
                return
        os.startfile("ms-settings:network-vpn")
        return
    webbrowser.open(MLU_VPN_GUIDE_URL)


def studip_login_error(error):
    """Turn common Stud.IP authentication and connectivity errors into guidance."""
    if is_vpn_required_error(error):
        return (
            "Stud.IP ist aktuell nur über das MLU-VPN erreichbar. "
            "Bitte VPN verbinden und erneut versuchen."
        )
    if isinstance(error, requests.HTTPError):
        response = error.response
        status = response.status_code if response is not None else None
        if status in (401, 403):
            return "Stud.IP hat die Anmeldung abgelehnt. Bitte Kennung und Passwort prüfen."
        if status == 503:
            return (
                "Stud.IP ist momentan nicht erreichbar (HTTP 503 – Wartung oder "
                "MLU-VPN erforderlich)."
            )
        if status is not None:
            return f"Stud.IP antwortete mit HTTP {status}. Bitte später erneut versuchen."
        return "Stud.IP konnte die Anmeldung nicht bestätigen (HTTP-Fehler ohne Statuscode)."
    if isinstance(error, requests.Timeout):
        return "Zeitüberschreitung beim Verbindungsversuch zu Stud.IP. Bitte Internetverbindung prüfen und erneut versuchen."
    if isinstance(error, requests.ConnectionError):
        return "Stud.IP ist momentan nicht erreichbar. Bitte Internetverbindung prüfen und erneut versuchen."
    if isinstance(error, requests.RequestException):
        return f"Verbindungsfehler bei der Anmeldung: {error}"
    return "Stud.IP lieferte keine gültige Anmeldebestätigung. Bitte später erneut versuchen."


def runtime_command():
    """Return the command to run this app's non-interactive sync entry point."""
    if getattr(sys, "frozen", False):
        return sys.executable, None
    executable = Path(sys.executable)
    if sys.platform == "win32" and executable.name.lower() == "python.exe":
        pythonw = executable.with_name("pythonw.exe")
        if pythonw.is_file():
            executable = pythonw
    return str(executable), str(PROJECT_DIR / "run_app.py")


def save_configuration(
    username,
    password,
    folder_id="",
    folder_name="",
    sync_target="drive",
    local_folder="",
):
    """Save secrets and sync destination outside the packaged executable."""
    directory = data_dir()
    env_file = directory / ".env"
    normalized_target = "local" if sync_target == "local" else "drive"
    values = {
        "STUDIP_USER": username.strip(),
        "STUDIP_PASSWORD": password,
        "SYNC_TARGET": normalized_target,
        "DRIVE_ROOT_FOLDER_ID": (folder_id or "").strip(),
        "DRIVE_ROOT_FOLDER_NAME": (folder_name or "").strip(),
        "LOCAL_ROOT_FOLDER": (local_folder or "").strip(),
    }
    if not values["STUDIP_USER"] or not values["STUDIP_PASSWORD"]:
        raise ValueError("Bitte Stud.IP-Kennung und Passwort ausfüllen.")

    if normalized_target == "drive":
        credentials_target = directory / "credentials.json"
        source = credentials_target
        if not source.is_file():
            source = bundled_credentials_path()
        if source is None or not source.is_file():
            raise FileNotFoundError(
                "Die Google-OAuth-Konfiguration fehlt. Bitte die Produktions-EXE neu bauen."
            )
        if source.resolve() != credentials_target.resolve():
            shutil.copy2(source, credentials_target)

    existing = dotenv_values(env_file) if env_file.is_file() else {}
    for key, value in values.items():
        if existing.get(key) != value or key not in existing:
            set_key(str(env_file), key, value, quote_mode="always")
    return directory


def run_sync(log_callback, notify=False, progress_callback=None):
    """Run one sync and report failures with clear, user-friendly guidance."""
    directory = data_dir()

    def log(message):
        append_log(directory, message)
        log_callback(message)

    try:
        log("Synchronisation wird gestartet.")
        kwargs = {"log": log}
        if progress_callback is not None:
            kwargs["progress"] = progress_callback
        try:
            new_files = synchronize(directory, **kwargs) or []
        except TypeError:
            new_files = synchronize(directory, log=log) or []
        if notify and new_files:
            notify_new_files(new_files, icon_path=asset_path("icon-64.png"))
        return True, "Synchronisation abgeschlossen."
    except Exception as error:
        friendly = friendly_sync_error(error)
        log(f"Fehler: {friendly}")
        return False, friendly


class StudIPSyncApp(ctk.CTk):
    """Single-window desktop interface for Stud.IPSync."""

    def __init__(self):
        super().__init__()
        # Keep the window hidden until widgets, state, and centered geometry
        # are ready so no partial sidebar/layout fragments flash on startup.
        self.withdraw()
        self.title(APP_NAME)
        self.geometry("880x690")
        self.minsize(800, 630)
        self.resizable(True, True)
        self.configure(fg_color=COLORS["background"])
        self._set_window_icon()
        self._fullscreen_enabled = False
        self.bind("<F11>", self._toggle_fullscreen)
        self.bind("<Escape>", self._exit_fullscreen)

        self.event_queue = queue.Queue()
        self.is_syncing = False
        self._schedule_busy = False
        self._schedule_generation = 0
        self._available_update = None
        self._is_updating = False
        self._password_visible = False
        self.sidebar_expanded = False
        self.current_page = "overview"
        self._files_dirty = True

        self.schedule_enabled = BooleanVar(value=False)
        self.sync_target = "drive"
        self.folder_id = ""
        self.folder_name = ""
        self.local_folder = ""
        self.username = ""
        self.password = ""
        self._scheduled_time = "08:00"

        self.studip_username_var = StringVar()
        self.studip_password_var = StringVar()
        self.files_search_var = StringVar()
        self._suppress_studip_auto_check = False
        self._studip_check_after_id = None
        self._studip_check_generation = 0
        self._verified_studip_credentials = None
        self._checking_studip_credentials = None
        self.studip_username_var.trace_add("write", self._on_studip_credentials_changed)
        self.studip_password_var.trace_add("write", self._on_studip_credentials_changed)
        self.files_search_var.trace_add("write", lambda *_args: self._render_new_files())

        self._theme_mode = resolve_theme_mode(data_dir())
        ctk.set_appearance_mode(self._theme_mode)
        ctk.set_default_color_theme("green")

        self._build_ui()
        self._load_configuration()
        self._load_log_from_disk()
        self._refresh_dashboard_cards()
        self._load_schedule_state()
        self._check_for_updates()
        self._check_studip_vpn_status()
        self._show_page("overview")
        self._update_theme_toggle_ui()
        self._center_window()
        self.deiconify()
        self._event_queue_after_id = self.after(100, self._process_events)
        self._log_poll_after_id = self.after(
            LOG_POLL_INTERVAL_MS, self._poll_external_updates
        )

    def destroy(self):
        self._cancel_studip_auto_check()
        for attr in ("_event_queue_after_id", "_log_poll_after_id"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except (RuntimeError, TclError):
                    pass
                setattr(self, attr, None)
        super().destroy()

    def _center_window(self, window=None):
        """Center a window on the usable screen area."""
        target = window or self
        target.update_idletasks()
        work_left, work_top = 0, 0
        work_right = target.winfo_screenwidth()
        work_bottom = target.winfo_screenheight()
        window_scaling = 1
        native_work_area = None

        if sys.platform == "win32":
            class Rect(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            rect = Rect()
            if ctypes.windll.user32.SystemParametersInfoW(
                0x0030, 0, ctypes.byref(rect), 0
            ):
                window_scaling = target._get_window_scaling()
                native_work_area = (rect.left, rect.top, rect.right, rect.bottom)
                work_left = round(rect.left / window_scaling)
                work_top = round(rect.top / window_scaling)
                work_right = round(rect.right / window_scaling)
                work_bottom = round(rect.bottom / window_scaling)

        work_width = work_right - work_left
        work_height = work_bottom - work_top
        max_width = max(1, work_width)
        max_height = max(1, work_height)
        min_width = min(800, max_width)
        min_height = min(630, max_height)
        target.minsize(min_width, min_height)
        target.maxsize(max_width, max_height)

        width = min(max(round(target.winfo_width() / window_scaling), min_width), max_width)
        height = min(max(round(target.winfo_height() / window_scaling), min_height), max_height)
        if native_work_area:
            left, top, right, bottom = native_work_area
            outer_width = round((width + 16) * window_scaling)
            outer_height = round((height + 40) * window_scaling)
            x = left + max(0, (right - left - outer_width) // 2)
            y = top + max(0, (bottom - top - outer_height) // 2)
        else:
            x = work_left + max(0, (work_width - width) // 2)
            y = work_top + max(0, (work_height - height) // 2)
        target.geometry(f"{width}x{height}+{x}+{y}")

    def _set_window_icon(self, window=None):
        """Use the shared brand icon for the main and child windows."""
        base = Path(getattr(sys, "_MEIPASS", PROJECT_DIR))
        icon_path = base / "assets" / "studipsync.ico"
        if icon_path.is_file():
            try:
                (window or self).iconbitmap(str(icon_path))
            except Exception:
                pass

    def _toggle_fullscreen(self, _event=None):
        self._fullscreen_enabled = not self._fullscreen_enabled
        self.attributes("-fullscreen", self._fullscreen_enabled)
        return "break"

    def _exit_fullscreen(self, _event=None):
        if self._fullscreen_enabled:
            self._fullscreen_enabled = False
            self.attributes("-fullscreen", False)
            return "break"
        return None

    def _load_image(self, path, size, dark_kind=None):
        with Image.open(path) as image:
            base_img = image.copy()
            light_img = (
                _strip_white_background(base_img, dark_kind)
                if dark_kind
                else base_img
            )
            dark_img = (
                _remap_ui_icon_dark(base_img, dark_kind)
                if dark_kind
                else base_img
            )
            return ctk.CTkImage(
                light_image=light_img, dark_image=dark_img, size=size
            )

    def _load_ui_image(self, name, size, dark_kind=None):
        return self._load_image(ui_asset_path(name), size, dark_kind=dark_kind)

    def _bind_entry_focus(self, entry):
        """Highlight input border in brand green while focused."""
        entry.bind(
            "<FocusIn>",
            lambda _e: entry.configure(
                border_color=COLORS["green"], border_width=2, fg_color=COLORS["surface"]
            ),
            add="+",
        )
        entry.bind(
            "<FocusOut>",
            lambda _e: entry.configure(
                border_color=COLORS["input_border"],
                border_width=2,
                fg_color=COLORS["input_bg"],
            ),
            add="+",
        )

    def _make_card(self, parent, **grid_kwargs):
        """Create a crisp white surface card with complete rounded border."""
        card = ctk.CTkFrame(
            parent,
            corner_radius=14,
            fg_color=COLORS["surface"],
            border_width=2,
            border_color=COLORS["line"],
        )
        card.grid(**grid_kwargs)
        card.grid_columnconfigure(0, weight=1)
        return card

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.content = ctk.CTkFrame(self, fg_color=COLORS["background"], corner_radius=0)
        self.content.grid(row=0, column=0, sticky="nsew")
        self.content.grid_columnconfigure(0, weight=0)
        self.content.grid_columnconfigure(1, weight=0)
        self.content.grid_columnconfigure(2, weight=1)
        self.content.grid_rowconfigure(0, weight=1)

        self._nav_images = {
            "overview": {
                True: self._load_ui_image("nav-overview-active.png", (42, 42), "nav_active"),
                False: self._load_ui_image("nav-overview-inactive.png", (42, 42), "nav_inactive"),
            },
            "account": {
                True: self._load_ui_image("nav-account-active.png", (42, 42), "nav_active"),
                False: self._load_ui_image("nav-account-inactive.png", (42, 42), "nav_inactive"),
            },
            "files": {
                True: self._load_ui_image("nav-files-active.png", (42, 42), "nav_active"),
                False: self._load_ui_image("nav-files-inactive.png", (42, 42), "nav_inactive"),
            },
        }
        self._brand_image = self._load_image(asset_path("icon-64.png"), (30, 30))
        self._folder_image = self._load_ui_image("folder-button.png", (42, 42), "folder")
        self._delete_image = self._load_ui_image("delete-button.png", (42, 42), "delete")
        self._power_icon = self._build_power_icon(size=20)

        self._build_sidebar()

        self.pages = {}
        for page in ("overview", "account", "files"):
            frame = ctk.CTkFrame(self.content, fg_color="transparent", corner_radius=0)
            frame.grid_columnconfigure(0, weight=1)
            self.pages[page] = frame

        self._build_overview_page(self.pages["overview"])
        self._build_account_page(self.pages["account"])
        self._build_files_page(self.pages["files"])

    @staticmethod
    def _build_power_icon(size=20):
        """Render a crisp anti-aliased white IEC power symbol."""
        scale = 4
        canvas = size * scale
        image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        stroke = max(2, round(canvas * 0.12))
        margin = round(canvas * 0.16)
        bbox = (margin, margin, canvas - margin, canvas - margin)
        draw.arc(bbox, start=-50, end=230, fill=(255, 255, 255, 255), width=stroke)
        cx = canvas // 2
        top_y = round(canvas * 0.10)
        mid_y = round(canvas * 0.50)
        half = stroke // 2
        draw.rounded_rectangle(
            (cx - half, top_y, cx + half, mid_y),
            radius=half,
            fill=(255, 255, 255, 255),
        )
        resized = image.resize((size, size), Image.LANCZOS)
        return ctk.CTkImage(light_image=resized, dark_image=resized, size=(size, size))

    def _build_sidebar(self):
        self.sidebar = ctk.CTkFrame(
            self.content, fg_color=COLORS["surface"], corner_radius=0, width=68
        )
        self.sidebar.grid(row=0, column=0, sticky="nsw")
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_columnconfigure(0, weight=1)
        self.sidebar.grid_rowconfigure(2, weight=1)

        self.sidebar_divider = ctk.CTkFrame(
            self.content, fg_color=COLORS["divider"], corner_radius=0, width=1
        )
        self.sidebar_divider.grid(row=0, column=1, sticky="ns")

        self.brand_frame = ctk.CTkFrame(
            self.sidebar, fg_color="transparent", corner_radius=0, width=44, height=58
        )
        self.brand_frame.grid(row=0, column=0, sticky="ew", padx=12, pady=(22, 22))
        self.brand_frame.grid_propagate(False)
        self.brand_frame.grid_columnconfigure(0, weight=0)
        self.brand_image_label = ctk.CTkLabel(
            self.brand_frame, text="", image=self._brand_image
        )
        self.brand_image_label.grid(row=0, column=0, padx=7)
        self.brand_copy = ctk.CTkFrame(
            self.brand_frame, fg_color="transparent", corner_radius=0
        )
        ctk.CTkLabel(
            self.brand_copy,
            text=APP_NAME,
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.brand_subtitle_label = ctk.CTkLabel(
            self.brand_copy,
            text="Stud.IP → Google Drive",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=10),
        )
        self.brand_subtitle_label.grid(row=1, column=0, sticky="w")

        self.navigation = ctk.CTkFrame(
            self.sidebar, fg_color="transparent", corner_radius=0, width=68
        )
        self.navigation.grid(row=1, column=0, sticky="new")
        self.navigation.grid_propagate(False)
        self.navigation.grid_columnconfigure(0, weight=1)

        self._nav_font_normal = ctk.CTkFont(family="Segoe UI", size=12, weight="normal")
        self._nav_font_bold = ctk.CTkFont(family="Segoe UI", size=12, weight="bold")
        self._theme_font_collapsed = ctk.CTkFont(family="Segoe UI", size=16)
        self._theme_font_expanded = ctk.CTkFont(family="Segoe UI", size=12)

        self.page_buttons = {}
        self.nav_rows = {}
        self.nav_indicators = {}
        self.page_labels = {
            "overview": "Übersicht",
            "account": "Konto & Verbindung",
            "files": "Neue Dateien",
        }
        for row, (page, _label) in enumerate(self.page_labels.items()):
            nav_row = ctk.CTkFrame(
                self.navigation, fg_color="transparent", corner_radius=0, width=68, height=44
            )
            nav_row.grid(row=row, column=0, sticky="ew", pady=(0, 8))
            nav_row.grid_propagate(False)
            nav_row.grid_columnconfigure(1, weight=1)
            indicator = ctk.CTkFrame(
                nav_row, fg_color="transparent", corner_radius=2, width=3, height=36
            )
            indicator.grid(row=0, column=0, sticky="w", pady=4)
            button = ctk.CTkButton(
                nav_row,
                text="",
                image=self._nav_images[page][False],
                anchor="center",
                compound="left",
                border_spacing=0,
                width=44,
                height=44,
                corner_radius=8,
                fg_color="transparent",
                hover_color=COLORS["green_light"],
                text_color=COLORS["muted"],
                font=self._nav_font_normal,
                command=lambda selected_page=page: self._show_page(selected_page),
            )
            button.grid(row=0, column=1, sticky="ew", padx=(9, 12))
            self.page_buttons[page] = button
            self.nav_rows[page] = nav_row
            self.nav_indicators[page] = indicator

        self.feedback_button = ctk.CTkButton(
            self.sidebar,
            text="✉",
            width=44,
            height=40,
            corner_radius=8,
            fg_color="transparent",
            hover_color=COLORS["green_light"],
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=16),
            command=self._open_feedback_modal,
        )
        self.feedback_button.grid(row=3, column=0, sticky="sw", padx=12, pady=(0, 6))

        self.theme_toggle = ctk.CTkButton(
            self.sidebar,
            text="☾",
            width=44,
            height=40,
            corner_radius=8,
            fg_color="transparent",
            hover_color=COLORS["green_light"],
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=16),
            command=self._toggle_theme,
        )
        self.theme_toggle.grid(row=4, column=0, sticky="sw", padx=12, pady=(0, 6))

        self.sidebar_toggle = ctk.CTkButton(
            self.sidebar,
            text="›",
            width=44,
            height=40,
            corner_radius=8,
            fg_color="transparent",
            hover_color=COLORS["green_light"],
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=22),
            command=self._toggle_sidebar,
        )
        self.sidebar_toggle.grid(row=5, column=0, sticky="sw", padx=12, pady=(0, 16))

    def _build_overview_page(self, overview):
        overview.grid_rowconfigure(5, weight=1)

        # Page header + quick open folder button
        overview_heading = ctk.CTkFrame(overview, fg_color="transparent", corner_radius=0)
        overview_heading.grid(row=0, column=0, sticky="ew")
        overview_heading.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            overview_heading,
            text="Synchronisierung",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.overview_subtitle_label = ctk.CTkLabel(
            overview_heading,
            text="Neue Kursdateien aus Stud.IP – automatisch in deinem Google Drive.",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        )
        self.overview_subtitle_label.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.open_target_button = ctk.CTkButton(
            overview_heading,
            text="Zielordner öffnen",
            width=142,
            height=36,
            corner_radius=18,
            fg_color=COLORS["surface"],
            hover_color=COLORS["green_light"],
            border_width=2,
            border_color=COLORS["line"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._open_target_folder,
        )
        self.open_target_button.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        # Update banner (only gridded when an update is actually available)
        self.update_banner = ctk.CTkFrame(
            overview,
            corner_radius=12,
            fg_color=COLORS["green_light"],
            border_width=2,
            border_color=COLORS["green"],
        )
        self.update_banner.grid_columnconfigure(0, weight=1)
        self.update_banner_label = ctk.CTkLabel(
            self.update_banner,
            text="",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            anchor="w",
        )
        self.update_banner_label.grid(row=0, column=0, sticky="ew", padx=(16, 12), pady=11)
        self.update_action_button = ctk.CTkButton(
            self.update_banner,
            text="Update installieren",
            width=150,
            height=32,
            corner_radius=16,
            fg_color=COLORS["green"],
            hover_color=COLORS["green_dark"],
            text_color="#ffffff",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._start_update,
        )
        self.update_action_button.grid(row=0, column=1, sticky="e", padx=(0, 12), pady=9)

        # VPN notice banner (only gridded when Stud.IP requires MLU-VPN)
        self.vpn_banner = ctk.CTkFrame(
            overview,
            corner_radius=12,
            fg_color=COLORS["amber_light"],
            border_width=2,
            border_color=COLORS["amber"],
        )
        self.vpn_banner.grid_columnconfigure(0, weight=1)
        self.vpn_banner_label = ctk.CTkLabel(
            self.vpn_banner,
            text="Stud.IP ist aktuell nur über das MLU-VPN erreichbar.",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            anchor="w",
        )
        self.vpn_banner_label.grid(row=0, column=0, sticky="ew", padx=(16, 10), pady=10)
        vpn_actions = ctk.CTkFrame(self.vpn_banner, fg_color="transparent", corner_radius=0)
        vpn_actions.grid(row=0, column=1, sticky="e", padx=(0, 10), pady=8)
        ctk.CTkButton(
            vpn_actions,
            text="VPN öffnen",
            width=96,
            height=30,
            corner_radius=15,
            fg_color=COLORS["amber"],
            hover_color=COLORS["amber_dark"],
            text_color="#ffffff",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=open_vpn_client,
        ).grid(row=0, column=0, padx=(0, 6))
        ctk.CTkButton(
            vpn_actions,
            text="Anleitung",
            width=82,
            height=30,
            corner_radius=15,
            fg_color=COLORS["surface"],
            hover_color=COLORS["line"],
            border_width=1,
            border_color=COLORS["amber"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=lambda: webbrowser.open(MLU_VPN_GUIDE_URL),
        ).grid(row=0, column=1, padx=(0, 6))
        self.vpn_retry_button = ctk.CTkButton(
            vpn_actions,
            text="Erneut prüfen",
            width=102,
            height=30,
            corner_radius=15,
            fg_color=COLORS["surface"],
            hover_color=COLORS["line"],
            border_width=1,
            border_color=COLORS["line"],
            text_color=COLORS["ink_soft"],
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=self._check_studip_vpn_status,
        )
        self.vpn_retry_button.grid(row=0, column=2)

        # 3-Card Status Strip (with integrated Automatik controls in Card 3)
        stats_row = ctk.CTkFrame(overview, fg_color="transparent", corner_radius=0)
        stats_row.grid(row=3, column=0, sticky="ew", pady=(16, 0))
        stats_row.grid_columnconfigure((0, 1, 2), weight=1, uniform="stats")

        def make_stat_card(col, title):
            pad_left = 0 if col == 0 else 7
            pad_right = 0 if col == 2 else 7
            card = self._make_card(
                stats_row, row=0, column=col, sticky="nsew", padx=(pad_left, pad_right)
            )
            ctk.CTkLabel(
                card,
                text=title.upper(),
                text_color=COLORS["muted_light"],
                font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
                anchor="w",
            ).grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 3))
            value_label = ctk.CTkLabel(
                card,
                text="—",
                text_color=COLORS["ink"],
                font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
                anchor="w",
            )
            value_label.grid(row=1, column=0, sticky="ew", padx=16)
            sub_label = ctk.CTkLabel(
                card,
                text="",
                text_color=COLORS["muted"],
                font=ctk.CTkFont(family="Segoe UI", size=11),
                anchor="w",
            )
            sub_label.grid(row=2, column=0, sticky="ew", padx=16, pady=(1, 12))
            return value_label, sub_label

        self.stat_target_value, self.stat_target_sub = make_stat_card(0, "Speicherziel")
        self.stat_files_value, self.stat_files_sub = make_stat_card(1, "Synchronisiert")

        # Card 3: Automatik (Power button + Uhrzeit selector)
        auto_card = self._make_card(
            stats_row, row=0, column=2, sticky="nsew", padx=(7, 0)
        )
        auto_header = ctk.CTkFrame(auto_card, fg_color="transparent", corner_radius=0)
        auto_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 4))
        auto_header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            auto_header,
            text="AUTOMATIK",
            text_color=COLORS["muted_light"],
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.schedule_status_label = ctk.CTkLabel(
            auto_header,
            text="Aus",
            text_color=COLORS["red"],
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
            anchor="e",
        )
        self.schedule_status_label.grid(row=0, column=1, sticky="e")

        auto_controls = ctk.CTkFrame(auto_card, fg_color="transparent", corner_radius=0)
        auto_controls.grid(row=1, column=0, sticky="ew", padx=16, pady=(2, 12))
        auto_controls.grid_columnconfigure(1, weight=1)

        self.schedule_toggle = ctk.CTkButton(
            auto_controls,
            text="",
            image=self._power_icon,
            width=42,
            height=42,
            corner_radius=21,
            fg_color=COLORS["red"],
            hover_color=COLORS["red_dark"],
            command=self._toggle_schedule,
        )
        self.schedule_toggle.grid(row=0, column=0, sticky="w", padx=(0, 12))

        self.time_entry = ctk.CTkComboBox(
            auto_controls,
            values=SCHEDULE_TIME_PRESETS,
            width=108,
            height=36,
            corner_radius=10,
            border_width=2,
            fg_color=COLORS["input_bg"],
            border_color=COLORS["input_border"],
            button_color=COLORS["line"],
            button_hover_color=COLORS["green_light"],
            dropdown_fg_color=COLORS["surface"],
            dropdown_hover_color=COLORS["green_light"],
            dropdown_text_color=COLORS["ink"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            justify="center",
            command=self._on_schedule_time_selected,
        )
        self.time_entry.set("08:00")
        self.time_entry.grid(row=0, column=1, sticky="ew")
        self.time_entry._entry.bind("<Return>", self._on_schedule_time_changed, add="+")
        self.time_entry._entry.bind("<FocusOut>", self._on_schedule_time_changed, add="+")

        # Compact Sync Action Bar (button + conditional progress bar only)
        sync_bar = ctk.CTkFrame(overview, fg_color="transparent", corner_radius=0)
        sync_bar.grid(row=4, column=0, sticky="ew", pady=(14, 0))
        sync_bar.grid_columnconfigure(0, weight=1)

        self.sync_button = ctk.CTkButton(
            sync_bar,
            text="Jetzt synchronisieren",
            height=42,
            corner_radius=21,
            fg_color=COLORS["green"],
            hover_color=COLORS["green_dark"],
            text_color="#ffffff",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            command=self._start_sync,
        )
        self.sync_button.grid(row=0, column=0, sticky="ew")

        # Progress bar (only gridded while a sync is actively running)
        self.progress_frame = ctk.CTkFrame(sync_bar, fg_color="transparent", corner_radius=0)
        self.progress_frame.grid_columnconfigure(0, weight=1)
        self.sync_progress_label = ctk.CTkLabel(
            self.progress_frame,
            text="",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
            anchor="w",
        )
        self.sync_progress_label.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self.sync_progress_bar = ctk.CTkProgressBar(
            self.progress_frame,
            height=8,
            corner_radius=4,
            fg_color=COLORS["green_light"],
            progress_color=COLORS["green"],
        )
        self.sync_progress_bar.grid(row=1, column=0, sticky="ew")
        self.sync_progress_bar.set(0)

        # Activity Log Card (expands to fill remaining space)
        log_card = self._make_card(overview, row=5, column=0, sticky="nsew", pady=(14, 0))
        log_card.grid_rowconfigure(1, weight=1)

        log_header = ctk.CTkFrame(log_card, fg_color="transparent", corner_radius=0)
        log_header.grid(row=0, column=0, sticky="ew", padx=20, pady=(14, 8))
        log_header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            log_header,
            text="Protokoll",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            log_header,
            text="Leeren",
            width=66,
            height=28,
            corner_radius=8,
            fg_color=COLORS["track"],
            hover_color=COLORS["green_light"],
            text_color=COLORS["ink_soft"],
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=self._clear_log_view,
        ).grid(row=0, column=1, sticky="e")

        self.log_box = ctk.CTkTextbox(
            log_card,
            corner_radius=10,
            fg_color=COLORS["log"],
            text_color=COLORS["ink_soft"],
            border_width=2,
            border_color=COLORS["divider"],
            font=ctk.CTkFont(family="Consolas", size=12),
            wrap="word",
        )
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 16))
        self._apply_log_theme_tags()
        self._set_log_box_text(DEFAULT_LOG_TEXT)
        self._last_log_signature = None
        self._last_state_signature = None

    def _build_account_page(self, account):
        account_heading = ctk.CTkFrame(account, fg_color="transparent", corner_radius=0)
        account_heading.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            account_heading,
            text="Konto & Verbindung",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            account_heading,
            text="Stud.IP-Zugang, Speicherziel und App-Einstellungen verwalten.",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))

        # Stud.IP Card
        studip_card = self._make_card(account, row=1, column=0, sticky="ew", pady=(18, 0))
        studip_heading = ctk.CTkFrame(studip_card, fg_color="transparent", corner_radius=0)
        studip_heading.grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 12))
        studip_heading.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            studip_heading,
            text="Stud.IP",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
        ).grid(row=0, column=0, sticky="w")

        self.studip_status_pill = ctk.CTkFrame(
            studip_heading, fg_color=COLORS["track"], corner_radius=12
        )
        self.studip_status_label = ctk.CTkLabel(
            self.studip_status_pill,
            text="",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            anchor="e",
        )
        self.studip_status_label.grid(row=0, column=0, padx=10, pady=3)

        credentials = ctk.CTkFrame(studip_card, fg_color="transparent", corner_radius=0)
        credentials.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 20))
        credentials.grid_columnconfigure(0, weight=1, uniform="cred-cols")
        credentials.grid_columnconfigure(1, weight=1, uniform="cred-cols")

        ctk.CTkLabel(
            credentials,
            text="Stud.IP-Kennung",
            text_color=COLORS["ink_soft"],
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 10), pady=(0, 6))
        ctk.CTkLabel(
            credentials,
            text="Stud.IP-Passwort",
            text_color=COLORS["ink_soft"],
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        ).grid(row=0, column=1, sticky="w", padx=(10, 0), pady=(0, 6))

        self.setup_username_entry = ctk.CTkEntry(
            credentials,
            width=0,
            height=42,
            corner_radius=8,
            border_width=2,
            textvariable=self.studip_username_var,
            fg_color=COLORS["input_bg"],
            border_color=COLORS["input_border"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        )
        self.setup_username_entry.grid(row=1, column=0, sticky="ew", padx=(0, 10))
        self._bind_entry_focus(self.setup_username_entry)

        pw_wrapper = ctk.CTkFrame(credentials, fg_color="transparent", corner_radius=0)
        pw_wrapper.grid(row=1, column=1, sticky="ew", padx=(10, 0))
        pw_wrapper.grid_columnconfigure(0, weight=1)
        pw_wrapper.grid_columnconfigure(1, weight=0)
        self.setup_password_entry = ctk.CTkEntry(
            pw_wrapper,
            width=0,
            height=42,
            corner_radius=8,
            border_width=2,
            show="•",
            textvariable=self.studip_password_var,
            fg_color=COLORS["input_bg"],
            border_color=COLORS["input_border"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        )
        self.setup_password_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._bind_entry_focus(self.setup_password_entry)

        self.password_toggle_button = ctk.CTkButton(
            pw_wrapper,
            text="Zeigen",
            width=74,
            height=42,
            corner_radius=8,
            fg_color=COLORS["surface"],
            hover_color=COLORS["green_light"],
            border_width=2,
            border_color=COLORS["input_border"],
            text_color=COLORS["ink_soft"],
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._toggle_password_visibility,
        )
        self.password_toggle_button.grid(row=0, column=1, sticky="e")

        for entry in (self.setup_username_entry, self.setup_password_entry):
            entry.bind("<Return>", self._on_studip_entry_submit, add="+")
            entry.bind("<FocusOut>", self._on_studip_entry_focus_out, add="+")

        self.studip_status_detail_label = ctk.CTkLabel(
            studip_card,
            text="",
            text_color=COLORS["red"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
            anchor="w",
            justify="left",
            wraplength=560,
        )

        # Target Card with custom high-contrast pill switcher
        drive_card = self._make_card(account, row=2, column=0, sticky="ew", pady=(16, 0))
        target_heading = ctk.CTkFrame(drive_card, fg_color="transparent", corner_radius=0)
        target_heading.grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 12))
        target_heading.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            target_heading,
            text="Speicherziel",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
        ).grid(row=0, column=0, sticky="w")

        switcher_track = ctk.CTkFrame(
            target_heading,
            fg_color=COLORS["track"],
            corner_radius=10,
            border_width=0,
        )
        switcher_track.grid(row=0, column=1, sticky="e")
        self.target_drive_button = ctk.CTkButton(
            switcher_track,
            text="Google Drive",
            width=114,
            height=30,
            corner_radius=8,
            fg_color=COLORS["green"],
            hover_color=COLORS["green_dark"],
            text_color="#ffffff",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=lambda: self._on_sync_target_changed("Google Drive"),
        )
        self.target_drive_button.grid(row=0, column=0, padx=(3, 2), pady=3)
        self.target_local_button = ctk.CTkButton(
            switcher_track,
            text="Lokaler Ordner",
            width=118,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=COLORS["green_light"],
            text_color=COLORS["ink_soft"],
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=lambda: self._on_sync_target_changed("Lokaler Ordner"),
        )
        self.target_local_button.grid(row=0, column=1, padx=(2, 3), pady=3)

        folder_row = ctk.CTkFrame(drive_card, fg_color="transparent", corner_radius=0)
        folder_row.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 8))
        folder_row.grid_columnconfigure(0, weight=1)
        folder_value = ctk.CTkFrame(
            folder_row,
            fg_color=COLORS["input_bg"],
            corner_radius=8,
            border_width=2,
            border_color=COLORS["input_border"],
            height=44,
        )
        folder_value.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        folder_value.grid_propagate(False)
        folder_value.grid_columnconfigure(0, weight=1)
        folder_value.grid_rowconfigure(0, weight=1)
        self.setup_folder_label = ctk.CTkLabel(
            folder_value,
            text=drive_folder_label(self.folder_id, self.folder_name),
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
            anchor="w",
        )
        self.setup_folder_label.grid(row=0, column=0, sticky="ew", padx=14, pady=4)

        self.setup_connect_button = ctk.CTkButton(
            folder_row,
            text="",
            image=self._folder_image,
            width=44,
            height=44,
            corner_radius=8,
            border_spacing=0,
            fg_color="transparent",
            hover_color=COLORS["green_light"],
            command=self._setup_choose_target_folder,
        )
        self.setup_connect_button.grid(row=0, column=1, sticky="e")

        self.target_hint_label = ctk.CTkLabel(
            drive_card,
            text="Dateien werden nach Kursen sortiert in deinen Google-Drive-Ordner hochgeladen.",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=11),
            anchor="w",
        )
        self.target_hint_label.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 16))

        # App & Data Card
        data_card = self._make_card(account, row=3, column=0, sticky="ew", pady=(16, 0))
        data_info = ctk.CTkFrame(data_card, fg_color="transparent", corner_radius=0)
        data_info.grid(row=0, column=0, sticky="w", padx=20, pady=18)
        ctk.CTkLabel(
            data_info,
            text="App & Daten",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.version_status_label = ctk.CTkLabel(
            data_info,
            text=f"Version {__version__}",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        self.version_status_label.grid(row=1, column=0, sticky="w", pady=(2, 0))

        data_actions = ctk.CTkFrame(data_card, fg_color="transparent", corner_radius=0)
        data_actions.grid(row=0, column=1, sticky="e", padx=20, pady=18)
        self.check_update_button = ctk.CTkButton(
            data_actions,
            text="Nach Updates suchen",
            width=160,
            height=40,
            corner_radius=8,
            fg_color=COLORS["surface"],
            hover_color=COLORS["green_light"],
            border_width=2,
            border_color=COLORS["line"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._manual_check_for_updates,
        )
        self.check_update_button.grid(row=0, column=0, padx=(0, 10))
        self.clear_data_button = ctk.CTkButton(
            data_actions,
            text="",
            image=self._delete_image,
            width=44,
            height=44,
            corner_radius=8,
            border_spacing=0,
            fg_color="transparent",
            hover_color=COLORS["red_light"],
            command=self._clear_user_data,
        )
        self.clear_data_button.grid(row=0, column=1)

    def _build_files_page(self, files):
        files.grid_rowconfigure(1, weight=1)
        files_heading = ctk.CTkFrame(files, fg_color="transparent", corner_radius=0)
        files_heading.grid(row=0, column=0, sticky="ew")
        files_heading.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            files_heading,
            text="Neue Dateien",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.files_subtitle_label = ctk.CTkLabel(
            files_heading,
            text="Nach Synchronisationsdatum sortiert",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        )
        self.files_subtitle_label.grid(row=1, column=0, sticky="w", pady=(4, 0))

        self.files_search_entry = ctk.CTkEntry(
            files_heading,
            width=240,
            height=38,
            corner_radius=19,
            border_width=2,
            placeholder_text="Dateien oder Kurse filtern …",
            textvariable=self.files_search_var,
            fg_color=COLORS["surface"],
            border_color=COLORS["input_border"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        self.files_search_entry.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))
        self._bind_entry_focus(self.files_search_entry)

        files_card = self._make_card(files, row=1, column=0, sticky="nsew", pady=(18, 0))
        files_card.grid_rowconfigure(0, weight=1)

        self.files_box = ctk.CTkTextbox(
            files_card,
            fg_color="transparent",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
            wrap="word",
            border_width=0,
        )
        self.files_box.grid(row=0, column=0, sticky="nsew", padx=20, pady=18)
        self._apply_files_theme_tags()
        self.files_empty_label = ctk.CTkLabel(
            files_card,
            text="Noch keine neuen Dateien synchronisiert.",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=14),
        )
        self._files_dirty = True

    # ------------------------------------------------------------------
    # Navigation & Display Helpers
    # ------------------------------------------------------------------

    def _apply_log_theme_tags(self):
        tb = self.log_box._textbox
        tb.tag_configure("timestamp", foreground=_theme_color(COLORS["muted_light"], self._theme_mode))
        tb.tag_configure("new_file", foreground=_theme_color(COLORS["green"], self._theme_mode))
        tb.tag_configure("error", foreground=_theme_color(COLORS["red"], self._theme_mode))
        tb.tag_configure("normal", foreground=_theme_color(COLORS["ink_soft"], self._theme_mode))

    def _apply_files_theme_tags(self):
        tb = self.files_box._textbox
        tb.tag_configure(
            "date",
            foreground=_theme_color(COLORS["green"], self._theme_mode),
            font=("Segoe UI", 11, "bold"),
            spacing1=8,
            spacing3=4,
        )
        tb.tag_configure(
            "file",
            foreground=_theme_color(COLORS["ink"], self._theme_mode),
            font=("Segoe UI", 10),
            spacing1=2,
            spacing3=2,
        )
        tb.tag_configure(
            "course",
            foreground=_theme_color(COLORS["muted"], self._theme_mode),
            font=("Segoe UI", 9),
        )

    def _update_theme_toggle_ui(self):
        is_dark = self._theme_mode == "dark"
        if self.sidebar_expanded:
            self.feedback_button.configure(
                text="✉  Feedback",
                width=180,
                anchor="w",
                font=ctk.CTkFont(family="Segoe UI", size=12),
            )
            self.feedback_button.grid_configure(padx=16)
            self.theme_toggle.configure(
                text="☀  Hellmodus" if is_dark else "☾  Dunkelmodus",
                width=180,
                anchor="w",
                font=self._theme_font_expanded,
            )
            self.theme_toggle.grid_configure(padx=16)
        else:
            self.feedback_button.configure(
                text="✉",
                width=44,
                anchor="center",
                font=ctk.CTkFont(family="Segoe UI", size=16),
            )
            self.feedback_button.grid_configure(padx=12)
            self.theme_toggle.configure(
                text="☀" if is_dark else "☾",
                width=44,
                anchor="center",
                font=self._theme_font_collapsed,
            )
            self.theme_toggle.grid_configure(padx=12)

    def _toggle_theme(self):
        self._theme_mode = "light" if self._theme_mode == "dark" else "dark"
        ctk.set_appearance_mode(self._theme_mode)
        self._apply_log_theme_tags()
        self._apply_files_theme_tags()
        self._update_theme_toggle_ui()
        try:
            save_theme_mode(data_dir(), self._theme_mode)
        except OSError:
            pass

    def _set_target_switcher_ui(self, target):
        is_local = target == "local"
        if is_local:
            self.target_drive_button.configure(
                fg_color="transparent",
                hover_color=COLORS["green_light"],
                text_color=COLORS["ink_soft"],
            )
            self.target_local_button.configure(
                fg_color=COLORS["green"],
                hover_color=COLORS["green_dark"],
                text_color="#ffffff",
            )
        else:
            self.target_drive_button.configure(
                fg_color=COLORS["green"],
                hover_color=COLORS["green_dark"],
                text_color="#ffffff",
            )
            self.target_local_button.configure(
                fg_color="transparent",
                hover_color=COLORS["green_light"],
                text_color=COLORS["ink_soft"],
            )

    def _toggle_password_visibility(self):
        self._password_visible = not self._password_visible
        self.setup_password_entry.configure(show="" if self._password_visible else "•")
        self.password_toggle_button.configure(
            text="Verbergen" if self._password_visible else "Zeigen"
        )

    def _update_folder_label(self, folder_id, folder_name):
        if self.sync_target == "local":
            selected = bool(self.local_folder and self.local_folder.strip())
            self.setup_folder_label.configure(
                text=local_folder_label(self.local_folder),
                text_color=COLORS["ink"] if selected else COLORS["muted"],
            )
            return
        selected = bool(folder_id and folder_name and folder_name.strip())
        self.setup_folder_label.configure(
            text=drive_folder_label(folder_id, folder_name),
            text_color=COLORS["ink"] if selected else COLORS["muted"],
        )

    def _update_target_copy(self):
        self._set_target_switcher_ui(self.sync_target)
        if self.sync_target == "local":
            self.brand_subtitle_label.configure(text="Stud.IP → Lokaler Ordner")
            self.overview_subtitle_label.configure(
                text="Neue Kursdateien aus Stud.IP – automatisch in deinem lokalen Ordner."
            )
            self.target_hint_label.configure(
                text="Dateien werden lokal gespeichert – ideal auch für OneDrive-, Dropbox- oder iCloud-Ordner."
            )
        else:
            self.brand_subtitle_label.configure(text="Stud.IP → Google Drive")
            self.overview_subtitle_label.configure(
                text="Neue Kursdateien aus Stud.IP – automatisch in deinem Google Drive."
            )
            self.target_hint_label.configure(
                text="Dateien werden nach Kursen sortiert in deinen Google-Drive-Ordner hochgeladen."
            )
        self._refresh_dashboard_cards()

    def _target_is_configured(self):
        if self.sync_target == "local":
            return bool(self.local_folder and self.local_folder.strip())
        return bool(
            self.folder_id and self.folder_id.strip()
            and self.folder_name and self.folder_name.strip()
        )

    def _refresh_dashboard_cards(self):
        if not hasattr(self, "stat_target_value"):
            return
        if self.sync_target == "local":
            self.stat_target_value.configure(text="Lokaler Ordner")
            folder_display = (
                Path(self.local_folder).name or self.local_folder
                if self.local_folder
                else "Nicht gewählt"
            )
        else:
            self.stat_target_value.configure(text="Google Drive")
            folder_display = self.folder_name or "Nicht gewählt"
        if len(folder_display) > 24:
            folder_display = folder_display[:21] + "…"
        self.stat_target_sub.configure(text=folder_display)

        stats = sync_summary_stats(data_dir())
        total = stats["total_files"]
        self.stat_files_value.configure(
            text=f"{total} Datei" if total == 1 else f"{total} Dateien"
        )
        self.stat_files_sub.configure(
            text=stats["last_sync"] or "Noch kein abgeschlossener Lauf"
        )

        self._update_schedule_button_appearance()

        self.open_target_button.configure(
            state="normal" if self._target_is_configured() else "disabled"
        )

    def _update_schedule_button_appearance(self):
        if not hasattr(self, "schedule_toggle"):
            return
        enabled = bool(self.schedule_enabled.get())
        self.schedule_toggle.configure(
            fg_color=COLORS["green"] if enabled else COLORS["red"],
            hover_color=COLORS["green_dark"] if enabled else COLORS["red_dark"],
        )
        self.schedule_status_label.configure(
            text="Aktiv" if enabled else "Aus",
            text_color=COLORS["green"] if enabled else COLORS["red"],
        )

    def _open_target_folder(self):
        if not self._target_is_configured():
            self._show_page("account")
            return
        if self.sync_target == "local":
            path = Path(self.local_folder)
            if not path.exists():
                messagebox.showwarning(
                    "Zielordner",
                    f"Der Ordner existiert nicht mehr:\n{path}",
                    parent=self,
                )
                return
            if sys.platform == "win32":
                os.startfile(str(path))
            else:
                webbrowser.open(path.resolve().as_uri())
        else:
            webbrowser.open(f"https://drive.google.com/drive/folders/{self.folder_id}")

    def _show_page(self, page):
        for frame in self.pages.values():
            frame.grid_forget()
        self.pages[page].grid(
            row=0, column=2, sticky="nsew", padx=(28, 32), pady=(30, 28)
        )
        self.current_page = page
        self._update_navigation()
        if page == "files":
            if self._files_dirty:
                self._render_new_files()
        elif page == "overview":
            self._refresh_dashboard_cards()
        elif page == "account":
            self._check_saved_studip_credentials_on_open()

    def _update_navigation(self):
        expanded = self.sidebar_expanded
        for page, button in self.page_buttons.items():
            active = page == self.current_page
            button.configure(
                image=self._nav_images[page][active],
                text=f"  {self.page_labels[page]}" if expanded else "",
                anchor="w" if expanded else "center",
                width=180 if expanded else 44,
                fg_color=COLORS["green_light"] if active and expanded else "transparent",
                hover_color=COLORS["green_light"],
                text_color=COLORS["green"] if active else COLORS["ink_soft"],
                font=self._nav_font_bold if active else self._nav_font_normal,
            )
            button.grid_configure(padx=(11, 14) if expanded else (9, 12))
            self.nav_indicators[page].configure(
                fg_color=COLORS["green"] if active else "transparent"
            )

    def _toggle_sidebar(self):
        self.sidebar_expanded = not self.sidebar_expanded
        width = 212 if self.sidebar_expanded else 68
        self.sidebar.configure(width=width)
        self.navigation.configure(width=width)
        self.brand_frame.configure(width=180 if self.sidebar_expanded else 44)
        self.brand_frame.grid_configure(padx=16 if self.sidebar_expanded else 12)
        self.brand_image_label.grid_configure(
            padx=(0, 9) if self.sidebar_expanded else 7
        )
        if self.sidebar_expanded:
            self.brand_copy.grid(row=0, column=1, sticky="w")
        else:
            self.brand_copy.grid_forget()
        for nav_row in self.nav_rows.values():
            nav_row.configure(width=width)
        self.sidebar_toggle.configure(
            text="‹" if self.sidebar_expanded else "›",
            width=44,
            anchor="center",
        )
        self.sidebar_toggle.grid_configure(padx=16 if self.sidebar_expanded else 12)
        self._update_theme_toggle_ui()
        self._update_navigation()

    def _render_new_files(self):
        self._files_dirty = False
        self.files_box.configure(state="normal")
        self.files_box.delete("1.0", "end")
        grouped = new_files_detailed_by_date(data_dir())
        query = self.files_search_var.get().strip().casefold()

        filtered = {}
        total_shown = 0
        for date, entries in grouped.items():
            matched = [
                entry
                for entry in entries
                if not query
                or query in entry[1].casefold()
                or query in entry[2].casefold()
            ]
            if matched:
                filtered[date] = matched
                total_shown += len(matched)

        if total_shown:
            self.files_subtitle_label.configure(
                text=f"{total_shown} synchronisierte Dateien · nach Datum sortiert"
            )
        else:
            self.files_subtitle_label.configure(
                text="Nach Synchronisationsdatum sortiert"
            )

        if not filtered:
            self.files_empty_label.configure(
                text=(
                    "Keine passenden Dateien gefunden."
                    if query
                    else "Noch keine neuen Dateien synchronisiert."
                )
            )
            self.files_empty_label.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self.files_empty_label.place_forget()
            tb = self.files_box._textbox
            for date in sorted(filtered, reverse=True):
                try:
                    heading = datetime.strptime(date, "%Y-%m-%d").strftime("%d.%m.%Y")
                except ValueError:
                    heading = date
                tb.insert("end", f"{heading}\n", "date")
                for _, file_name, course_name in filtered[date]:
                    tb.insert("end", f"  •  {file_name}", "file")
                    if course_name:
                        tb.insert("end", f"   —   {course_name}", "course")
                    tb.insert("end", "\n", "file")
                tb.insert("end", "\n")
        self.files_box.configure(state="disabled")

    def _insert_styled_log_line(self, line):
        tb = self.log_box._textbox
        if len(line) >= 21 and line[4:5] == "-" and line[19:21] == "  ":
            tb.insert("end", line[:19] + "  ", "timestamp")
            body = line[21:]
        else:
            body = line

        stripped = body.lstrip()
        if stripped.startswith("Neu:"):
            tag = "new_file"
        elif stripped.startswith("Fehler:"):
            tag = "error"
        else:
            tag = "normal"
        tb.insert("end", body + "\n", tag)

    def _set_log_box_text(self, text):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        for line in text.splitlines():
            self._insert_styled_log_line(line)
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _show_log(self):
        self._show_page("files")

    def _clear_log_view(self):
        clear_log(data_dir())
        self._load_log_from_disk()

    # ------------------------------------------------------------------
    # Configuration & Stud.IP Credentials
    # ------------------------------------------------------------------

    def _clear_user_data(self):
        if self.is_syncing:
            messagebox.showwarning(
                "Daten löschen",
                "Bitte warte, bis die laufende Synchronisierung abgeschlossen ist.",
                parent=self,
            )
            return
        confirmed = messagebox.askyesno(
            "Alle App-Daten löschen?",
            "Gespeicherte Stud.IP-Anmeldedaten, Google-Anmeldung und Ordnerauswahl, "
            "Synchronisationshistorie, Logs und lokale temporäre Downloads werden "
            "gelöscht. Die tägliche Aufgabe wird ebenfalls entfernt.\n\n"
            "Bereits synchronisierte Dateien im Zielordner bleiben erhalten.\n\n"
            "Möchtest du fortfahren?",
            icon="warning",
            parent=self,
        )
        if not confirmed:
            return

        try:
            delete_daily_task()
            clear_user_data(data_dir())
        except (OSError, subprocess.CalledProcessError) as error:
            details = (
                getattr(error, "stderr", None)
                or getattr(error, "stdout", None)
                or str(error)
            )
            messagebox.showerror("Daten löschen", details, parent=self)
            return

        self._set_schedule_state(False)
        self._cancel_studip_auto_check()
        self._studip_check_generation += 1
        self._verified_studip_credentials = None
        self._checking_studip_credentials = None
        self.username = ""
        self.password = ""
        self.sync_target = "drive"
        self.folder_id = ""
        self.folder_name = ""
        self.local_folder = ""
        self.setup_folder_id = ""
        self.setup_folder_name = ""
        self.needs_setup = True
        self._set_studip_entries("", "")
        self._set_studip_status("")
        self._update_folder_label(self.folder_id, self.folder_name)
        self._update_target_copy()
        self._render_new_files()
        self._set_log_box_text("App-Daten gelöscht. Bitte neu einrichten.\n")
        messagebox.showinfo(
            "Daten gelöscht",
            "Die App-Daten wurden gelöscht. Bitte gib deine Stud.IP-Daten ein "
            "und wähle deinen Zielordner erneut aus.",
            parent=self,
        )
        self._show_initial_setup()

    def _load_configuration(self):
        directory = data_dir()
        values = dotenv_values(directory / ".env")
        self.username = values.get("STUDIP_USER") or ""
        self.password = values.get("STUDIP_PASSWORD") or ""
        saved_target = (values.get("SYNC_TARGET") or "drive").strip().lower()
        self.sync_target = "local" if saved_target == "local" else "drive"
        self.folder_id = (values.get("DRIVE_ROOT_FOLDER_ID") or "").strip()
        self.folder_name = (values.get("DRIVE_ROOT_FOLDER_NAME") or "").strip()
        self.local_folder = (values.get("LOCAL_ROOT_FOLDER") or "").strip()
        credentials_file = directory / "credentials.json"
        self.credentials_available = credentials_file.is_file() or bool(
            bundled_credentials_path()
        )
        self.needs_setup = not (
            self.username and self.password and self._target_is_configured()
        )
        self._set_studip_entries(self.username, self.password)
        if self.username and self.password:
            self._set_studip_status("Gespeichert", COLORS["muted"])
        elif self.username or self.password:
            self._set_studip_status("Kennung und Passwort erforderlich", COLORS["muted"])
        else:
            self._set_studip_status("")
        self._update_folder_label(self.folder_id, self.folder_name)
        self._update_target_copy()
        self.setup_folder_id = self.folder_id
        self.setup_folder_name = self.folder_name

    def _current_studip_credentials(self):
        return self.studip_username_var.get().strip(), self.studip_password_var.get()

    def _set_studip_entries(self, username, password):
        self._suppress_studip_auto_check = True
        try:
            self.studip_username_var.set(username)
            self.studip_password_var.set(password)
        finally:
            self._suppress_studip_auto_check = False

    def _set_studip_status(self, text, color=None, detail="", detail_color=None):
        resolved_color = color or COLORS["muted"]
        self.studip_status_label.configure(text=text, text_color=resolved_color)
        if text:
            if resolved_color == COLORS["green"]:
                pill_bg = COLORS["green_light"]
            elif resolved_color == COLORS["red"]:
                pill_bg = COLORS["red_light"]
            else:
                pill_bg = COLORS["track"]
            self.studip_status_pill.configure(fg_color=pill_bg)
            self.studip_status_pill.grid(row=0, column=1, sticky="e")
        else:
            self.studip_status_pill.grid_forget()

        if detail:
            self.studip_status_detail_label.configure(
                text=detail, text_color=detail_color or COLORS["red"]
            )
            self.studip_status_detail_label.grid(
                row=2, column=0, sticky="ew", padx=20, pady=(0, 16)
            )
        else:
            self.studip_status_detail_label.configure(text="")
            self.studip_status_detail_label.grid_forget()

    def _cancel_studip_auto_check(self):
        if self._studip_check_after_id is not None:
            try:
                self.after_cancel(self._studip_check_after_id)
            except (RuntimeError, TclError):
                pass
            self._studip_check_after_id = None

    def _verify_studip_login(self, username, password):
        return StudIPClient(username, password).current_user()

    def _auto_save_studip_credentials(self, username, password):
        credentials_changed = (username, password) != (self.username, self.password)
        if credentials_changed:
            try:
                save_configuration(
                    username,
                    password,
                    self.folder_id,
                    self.folder_name,
                    sync_target=self.sync_target,
                    local_folder=self.local_folder,
                )
            except (OSError, ValueError) as error:
                self._set_studip_status(
                    "Anmeldung gültig, Speichern fehlgeschlagen",
                    COLORS["red"],
                    detail=str(error),
                    detail_color=COLORS["red"],
                )
                return False
            self.username = username
            self.password = password
            self.needs_setup = not (
                self.username and self.password and self._target_is_configured()
            )
            self._append_log("Stud.IP-Anmeldedaten gespeichert.")
        self._set_studip_status("Verbunden & gespeichert", COLORS["green"])
        return True

    def _check_saved_studip_credentials_on_open(self):
        username, password = self._current_studip_credentials()
        if not username or not password:
            return
        if (username, password) == self._verified_studip_credentials:
            self._auto_save_studip_credentials(username, password)
            return
        if (username, password) == self._checking_studip_credentials:
            return
        if self._studip_check_after_id is None:
            self._start_studip_check()

    def _on_studip_credentials_changed(self, *_args):
        if self._suppress_studip_auto_check:
            return
        self._cancel_studip_auto_check()
        username, password = self._current_studip_credentials()
        if (username, password) == self._verified_studip_credentials:
            self._auto_save_studip_credentials(username, password)
            return
        self._studip_check_generation += 1
        self._checking_studip_credentials = None
        if not username and not password:
            self._set_studip_status("")
            return
        if not username or not password:
            self._set_studip_status("Kennung und Passwort erforderlich", COLORS["muted"])
            return
        self._set_studip_status("Wird geprüft …", COLORS["muted"])
        self._studip_check_after_id = self.after(
            STUDIP_AUTO_CHECK_DELAY_MS, self._run_pending_studip_check
        )

    def _run_pending_studip_check(self):
        self._studip_check_after_id = None
        self._start_studip_check()

    def _on_studip_entry_submit(self, _event=None):
        username, password = self._current_studip_credentials()
        if username and password:
            self._start_studip_check()

    def _on_studip_entry_focus_out(self, _event=None):
        if self._studip_check_after_id is not None:
            self._cancel_studip_auto_check()
            self._start_studip_check()

    def _start_studip_check(self):
        self._cancel_studip_auto_check()
        username, password = self._current_studip_credentials()
        if not username or not password:
            return
        if (username, password) == self._verified_studip_credentials:
            self._auto_save_studip_credentials(username, password)
            return
        if (username, password) == self._checking_studip_credentials:
            return
        self._studip_check_generation += 1
        generation = self._studip_check_generation
        self._checking_studip_credentials = (username, password)
        self._set_studip_status("Anmeldung wird geprüft …", COLORS["muted"])

        def worker():
            try:
                self._verify_studip_login(username, password)
            except Exception as error:
                message = studip_login_error(error)
                self.event_queue.put(
                    ("studip_check_result", generation, username, password, message)
                )
            else:
                self.event_queue.put(
                    ("studip_check_result", generation, username, password, None)
                )

        threading.Thread(target=worker, daemon=True).start()

    def _on_studip_check_result(self, generation, username, password, error):
        try:
            if not self.winfo_exists():
                return
        except (RuntimeError, TclError):
            return
        if (
            generation != self._studip_check_generation
            or self._current_studip_credentials() != (username, password)
        ):
            return
        self._checking_studip_credentials = None
        if error is not None:
            if self._verified_studip_credentials == (username, password):
                self._verified_studip_credentials = None
            self._set_studip_status(
                "Anmeldung fehlgeschlagen",
                COLORS["red"],
                detail=error,
                detail_color=COLORS["red"],
            )
            return
        self._verified_studip_credentials = (username, password)
        self._auto_save_studip_credentials(username, password)

    def _show_initial_setup(self):
        self._show_page("account")

    # ------------------------------------------------------------------
    # Target Folder Selection
    # ------------------------------------------------------------------

    def _on_sync_target_changed(self, selected_label):
        self.sync_target = "local" if selected_label == "Lokaler Ordner" else "drive"
        self.needs_setup = not (
            self.username and self.password and self._target_is_configured()
        )
        self._update_folder_label(self.folder_id, self.folder_name)
        self._update_target_copy()
        if self.username and self.password:
            self._save_settings(show_confirmation=False)

    def _setup_choose_target_folder(self):
        if self.sync_target == "local":
            self._setup_choose_local_folder()
        else:
            self._setup_choose_drive_folder()

    def _setup_choose_local_folder(self):
        chosen = filedialog.askdirectory(
            title="Zielordner für Stud.IP-Dateien auswählen",
            initialdir=self.local_folder or str(Path.home()),
            parent=self,
        )
        if not chosen:
            return
        self.local_folder = chosen.strip()
        self._update_folder_label(self.folder_id, self.folder_name)
        self._refresh_dashboard_cards()
        username, password = self._current_studip_credentials()
        if username and password:
            try:
                save_configuration(
                    username,
                    password,
                    self.folder_id,
                    self.folder_name,
                    sync_target="local",
                    local_folder=self.local_folder,
                )
            except (OSError, ValueError) as error:
                messagebox.showerror("Einrichtung", str(error), parent=self)
                return
            self.username = username
            self.password = password
            self.needs_setup = False
            self._append_log(f"Lokaler Zielordner gespeichert: {self.local_folder}")

    def _setup_choose_drive_folder(self):
        username, password = self._current_studip_credentials()
        if not username or not password:
            messagebox.showerror(
                "Stud.IP-Anmeldung", "Bitte Kennung und Passwort eintragen.", parent=self
            )
            return
        self._cancel_studip_auto_check()
        self.setup_connect_button.configure(state="disabled")
        if self._verified_studip_credentials == (username, password):
            self._auto_save_studip_credentials(username, password)
            self._setup_login_result(username, password, None)
            return
        self._studip_check_generation += 1
        generation = self._studip_check_generation
        self._checking_studip_credentials = (username, password)
        self._set_studip_status("Anmeldung wird geprüft …", COLORS["muted"])
        self.setup_folder_label.configure(text="Stud.IP-Anmeldung wird geprüft ...")

        def worker():
            try:
                self._verify_studip_login(username, password)
            except Exception as error:
                message = studip_login_error(error)
                self.event_queue.put(
                    ("setup_login_result", username, password, message, generation)
                )
            else:
                self.event_queue.put(
                    ("setup_login_result", username, password, None, generation)
                )

        threading.Thread(target=worker, daemon=True).start()

    def _setup_login_result(self, username, password, error, generation=None):
        is_current = generation is None or generation == self._studip_check_generation
        if is_current:
            self._checking_studip_credentials = None
        if error:
            self.setup_connect_button.configure(state="normal")
            self._update_folder_label(self.setup_folder_id, self.setup_folder_name)
            if is_current:
                self._set_studip_status(
                    "Anmeldung fehlgeschlagen",
                    COLORS["red"],
                    detail=error,
                    detail_color=COLORS["red"],
                )
            messagebox.showerror("Stud.IP-Anmeldung fehlgeschlagen", error, parent=self)
            return
        if is_current:
            self._verified_studip_credentials = (username, password)
            if not self._auto_save_studip_credentials(username, password):
                self.setup_connect_button.configure(state="normal")
                self._update_folder_label(self.setup_folder_id, self.setup_folder_name)
                return
        self.setup_folder_label.configure(text="Browser wird geöffnet …")

        def worker():
            try:
                result = pick_drive_folder(data_dir())
            except Exception as error:
                self.event_queue.put(("setup_folder_result", None, None, str(error)))
            else:
                self.event_queue.put(("setup_folder_result", *result, None))

        threading.Thread(target=worker, daemon=True).start()

    def _setup_folder_result(self, folder_id, folder_name, error):
        self.setup_connect_button.configure(state="normal")
        self._update_folder_label(self.setup_folder_id, self.setup_folder_name)
        if error:
            messagebox.showerror("Google-Ordnerauswahl", error, parent=self)
            return
        if not folder_id or not folder_name or not folder_name.strip():
            messagebox.showerror(
                "Google-Ordnerauswahl",
                "Google hat keinen gültigen Ordnernamen zurückgegeben. Bitte erneut auswählen.",
                parent=self,
            )
            return
        self.setup_folder_id = folder_id
        self.setup_folder_name = folder_name
        self._update_folder_label(folder_id, folder_name)
        self._finish_initial_setup()

    def _finish_initial_setup(self):
        if not self.setup_folder_id or not self.setup_folder_name.strip():
            messagebox.showerror(
                "Einrichtung",
                "Bitte zuerst einen Google-Drive-Ordner auswählen.",
                parent=self,
            )
            return
        username = self.setup_username_entry.get().strip()
        password = self.setup_password_entry.get()
        try:
            save_configuration(
                username,
                password,
                self.setup_folder_id,
                self.setup_folder_name,
                sync_target="drive",
                local_folder=self.local_folder,
            )
        except (OSError, ValueError) as error:
            messagebox.showerror("Einrichtung", str(error), parent=self)
            return

        self.username = username
        self.password = password
        self.sync_target = "drive"
        self.folder_id = self.setup_folder_id
        self.folder_name = self.setup_folder_name
        self.needs_setup = False
        self._verified_studip_credentials = (username, password)
        self._set_studip_status("Verbunden & gespeichert", COLORS["green"])
        self._append_log("Einstellungen wurden gespeichert.")
        self._refresh_dashboard_cards()
        self._show_page("overview")

    def _save_settings(self, show_confirmation=True):
        try:
            directory = save_configuration(
                self.username,
                self.password,
                self.folder_id,
                self.folder_name,
                sync_target=self.sync_target,
                local_folder=self.local_folder,
            )
        except (OSError, ValueError) as error:
            messagebox.showerror("Einstellungen", str(error), parent=self)
            return None

        if show_confirmation:
            messagebox.showinfo(
                "Einstellungen", "Einstellungen wurden gespeichert.", parent=self
            )
        return directory

    # ------------------------------------------------------------------
    # Sync, Schedule & Live Log Polling
    # ------------------------------------------------------------------

    def _start_sync(self):
        if self.is_syncing:
            return
        if self.needs_setup or not self.username or not self.password:
            self._show_initial_setup()
            return
        if self._save_settings(show_confirmation=False) is None:
            return
        if not self._target_is_configured():
            messagebox.showerror(
                "Einstellungen", "Bitte zuerst einen Zielordner auswählen.", parent=self
            )
            return
        self.is_syncing = True
        self.sync_button.configure(state="disabled", text="Synchronisierung läuft …")
        self.sync_progress_label.configure(text="Verbinde mit Stud.IP …")
        self.sync_progress_bar.configure(mode="indeterminate")
        self.sync_progress_bar.start()
        self.progress_frame.grid(row=1, column=0, sticky="ew", pady=(10, 0))

        def on_progress(current, total, text):
            self.event_queue.put(("sync_progress", current, total, text))

        def worker():
            success, message = run_sync(
                self.event_queue.put, progress_callback=on_progress
            )
            self.event_queue.put(("finished", success, message))

        threading.Thread(target=worker, daemon=True).start()

    def _load_schedule_state(self):
        self._schedule_busy = True
        self._schedule_generation += 1
        generation = self._schedule_generation
        self.schedule_toggle.configure(state="disabled")
        self.time_entry.configure(state="disabled")

        def worker():
            try:
                enabled, schedule_time = daily_task_state()
            except (OSError, subprocess.CalledProcessError) as error:
                details = (
                    getattr(error, "stderr", None)
                    or getattr(error, "stdout", None)
                    or str(error)
                )
                self.event_queue.put(("schedule_state_error", generation, details))
            else:
                self.event_queue.put(
                    ("schedule_state", generation, enabled, schedule_time)
                )

        threading.Thread(target=worker, daemon=True).start()

    def _show_schedule_state_error(self, details):
        self._schedule_busy = False
        messagebox.showerror("Automatik", details, parent=self)
        self.schedule_toggle.configure(state="disabled")
        self.time_entry.configure(state="disabled")

    def _set_schedule_state(self, enabled, schedule_time=None):
        self._schedule_busy = False
        self._schedule_generation += 1
        self.schedule_enabled.set(enabled)
        self.schedule_toggle.configure(state="normal")
        self.time_entry.configure(state="normal")
        if schedule_time:
            self.time_entry.set(schedule_time)
            self._scheduled_time = schedule_time
        self._update_schedule_button_appearance()
        self._refresh_dashboard_cards()

    def _set_schedule_busy_ui(self, status_text="Speichere …"):
        self._schedule_busy = True
        self._schedule_generation += 1
        self.schedule_toggle.configure(state="disabled")
        self.time_entry.configure(state="disabled")
        self.schedule_status_label.configure(
            text=status_text, text_color=COLORS["muted"]
        )
        return self._schedule_generation

    def _on_schedule_time_selected(self, _value):
        self._on_schedule_time_changed()

    def _on_schedule_time_changed(self, _event=None):
        if self._schedule_busy or not self.schedule_enabled.get():
            return
        new_time = self.time_entry.get().strip()
        if not new_time or new_time == self._scheduled_time:
            return
        self._enable_schedule(show_confirmation=False, revert_time_on_error=True)

    def _toggle_schedule(self):
        if self._schedule_busy:
            return
        target_enabled = not bool(self.schedule_enabled.get())
        if target_enabled:
            self._enable_schedule(show_confirmation=True)
        else:
            self._disable_schedule()

    def _enable_schedule(self, show_confirmation=True, revert_time_on_error=False):
        if self._schedule_busy:
            return False
        if not self.username or not self.password:
            self._show_initial_setup()
            return False
        if self._save_settings(show_confirmation=False) is None:
            return False
        if not self._target_is_configured():
            messagebox.showerror(
                "Einstellungen", "Bitte zuerst einen Zielordner auswählen.", parent=self
            )
            return False
        schedule_time = self.time_entry.get().strip()
        executable, script = runtime_command()
        generation = self._set_schedule_busy_ui("Aktiviere …")

        def worker():
            try:
                create_daily_task(schedule_time, executable, script)
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                details = (
                    getattr(error, "stderr", None)
                    or getattr(error, "stdout", None)
                    or str(error)
                )
                self.event_queue.put(
                    (
                        "schedule_update_done",
                        generation,
                        True,
                        schedule_time,
                        show_confirmation,
                        revert_time_on_error,
                        details,
                    )
                )
            else:
                self.event_queue.put(
                    (
                        "schedule_update_done",
                        generation,
                        True,
                        schedule_time,
                        show_confirmation,
                        revert_time_on_error,
                        None,
                    )
                )

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _disable_schedule(self):
        if self._schedule_busy:
            return False
        generation = self._set_schedule_busy_ui("Deaktiviere …")

        def worker():
            try:
                delete_daily_task()
            except (OSError, subprocess.CalledProcessError) as error:
                details = (
                    getattr(error, "stderr", None)
                    or getattr(error, "stdout", None)
                    or str(error)
                )
                if (
                    "cannot find" not in details.lower()
                    and "nicht finden" not in details.lower()
                ):
                    self.event_queue.put(
                        (
                            "schedule_update_done",
                            generation,
                            False,
                            None,
                            False,
                            False,
                            details,
                        )
                    )
                    return
            self.event_queue.put(
                ("schedule_update_done", generation, False, None, False, False, None)
            )

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _on_schedule_update_done(
        self,
        target_enabled,
        schedule_time,
        show_confirmation,
        revert_time_on_error,
        error_details,
    ):
        if error_details:
            if revert_time_on_error:
                self.time_entry.set(self._scheduled_time)
            self._set_schedule_state(bool(self.schedule_enabled.get()))
            messagebox.showerror("Automatik", error_details, parent=self)
            return

        if target_enabled:
            self._scheduled_time = schedule_time
            self._set_schedule_state(True, schedule_time)
            self._append_log(
                f"Tägliche Synchronisierung für {schedule_time} eingerichtet."
            )
            if show_confirmation:
                messagebox.showinfo(
                    "Automatik aktiviert",
                    "Die tägliche Aufgabe wurde eingerichtet. Sie läuft im Hintergrund ohne Terminal, "
                    "solange du in Windows angemeldet bist. Aus dem Energiesparmodus kann Windows ihn wecken.",
                    parent=self,
                )
        else:
            self._set_schedule_state(False)
            self._append_log("Tägliche Synchronisierung wurde deaktiviert.")

    def _load_log_from_disk(self):
        directory = data_dir()
        self._last_log_signature = _file_signature(directory / "sync.log")
        self._last_state_signature = _file_signature(directory / "sync_state.json")
        log_text = read_log_text(directory) or DEFAULT_LOG_TEXT
        self._set_log_box_text(log_text)

    def _poll_external_updates(self):
        try:
            if not self.winfo_exists():
                return
        except (RuntimeError, TclError):
            return
        if not self.is_syncing:
            directory = data_dir()
            log_sig = _file_signature(directory / "sync.log")
            state_sig = _file_signature(directory / "sync_state.json")
            if log_sig != self._last_log_signature:
                self._load_log_from_disk()
                if self.current_page == "files":
                    self._render_new_files()
                else:
                    self._files_dirty = True
                self._refresh_dashboard_cards()
            elif state_sig != self._last_state_signature:
                self._last_state_signature = state_sig
                if self.current_page == "files":
                    self._render_new_files()
                else:
                    self._files_dirty = True
                self._refresh_dashboard_cards()
        self._log_poll_after_id = self.after(
            LOG_POLL_INTERVAL_MS, self._poll_external_updates
        )

    def _append_log(self, message):
        self.log_box.configure(state="normal")
        self._insert_styled_log_line(message)
        self.log_box.see("end")
        self.log_box.configure(state="disabled")
        self._last_log_signature = _file_signature(data_dir() / "sync.log")

    # ------------------------------------------------------------------
    # Updates
    # ------------------------------------------------------------------

    def _check_for_updates(self, manual=False):
        def worker():
            try:
                update = check_for_update(__version__)
            except Exception as error:
                if manual:
                    self.event_queue.put(("manual_update_check_done", None, str(error)))
                return
            if update:
                self.event_queue.put(("update_available", update))
            if manual:
                self.event_queue.put(("manual_update_check_done", update, None))

        threading.Thread(target=worker, daemon=True).start()

    def _manual_check_for_updates(self):
        self.check_update_button.configure(state="disabled", text="Prüfe …")
        self._check_for_updates(manual=True)

    def _check_studip_vpn_status(self):
        if hasattr(self, "vpn_retry_button"):
            self.vpn_retry_button.configure(state="disabled", text="Prüfe …")

        def worker():
            required = check_studip_vpn_required()
            self.event_queue.put(("vpn_status", required))

        threading.Thread(target=worker, daemon=True).start()

    def _set_vpn_banner_visible(self, visible):
        if hasattr(self, "vpn_retry_button"):
            self.vpn_retry_button.configure(state="normal", text="Erneut prüfen")
        if visible:
            self.vpn_banner.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        else:
            self.vpn_banner.grid_forget()

    def _show_update_banner(self, update):
        self._available_update = update
        self.update_banner_label.configure(
            text=f"Neue Version {update['version']} verfügbar (aktuell v{__version__})"
        )
        has_installer = bool(sys.platform == "win32" and update.get("installer_url"))
        self.update_action_button.configure(
            state="normal",
            text="Update installieren" if has_installer else "Download öffnen",
        )
        self.update_banner.grid(row=1, column=0, sticky="ew", pady=(14, 0))
        if getattr(sys, "frozen", False) and has_installer and not self._is_updating:
            self.update_banner_label.configure(
                text=f"Update auf v{update['version']} wird automatisch installiert …"
            )
            self._start_update(silent=True)

    def _start_update(self, silent=None):
        if self._is_updating or not self._available_update:
            return
        update = self._available_update
        installer_url = update.get("installer_url")
        if sys.platform != "win32" or not installer_url:
            webbrowser.open(update["release_url"])
            return

        use_silent = (
            bool(getattr(sys, "frozen", False)) if silent is None else bool(silent)
        )
        relaunch_path = sys.executable if getattr(sys, "frozen", False) else None

        self._is_updating = True
        self.update_banner_label.configure(
            text=f"Update auf v{update['version']} wird geladen – App startet gleich neu …"
        )
        self.update_action_button.configure(state="disabled", text="Wird geladen …")

        def worker():
            try:
                download_and_launch_installer(
                    installer_url,
                    update.get("installer_name"),
                    silent=use_silent,
                    relaunch_path=relaunch_path,
                )
            except Exception as error:
                self.event_queue.put(("update_download_error", str(error)))
            else:
                if use_silent:
                    notify_update_installing(
                        update.get("version"), icon_path=asset_path("icon-64.png")
                    )
                self.event_queue.put(("update_download_ready", None))

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Event Loop Dispatch
    # ------------------------------------------------------------------

    def _process_events(self):
        try:
            while True:
                event = self.event_queue.get_nowait()
                if isinstance(event, tuple) and event[0] == "finished":
                    _, success, message = event
                    self.is_syncing = False
                    self.sync_button.configure(state="normal", text="Jetzt synchronisieren")
                    self.sync_progress_bar.stop()
                    self.progress_frame.grid_forget()
                    if success:
                        self._set_vpn_banner_visible(False)
                    elif "MLU-VPN" in (message or ""):
                        self._set_vpn_banner_visible(True)
                    self._load_log_from_disk()
                    if self.current_page == "files":
                        self._render_new_files()
                    else:
                        self._files_dirty = True
                    self._refresh_dashboard_cards()
                    if not success:
                        messagebox.showerror(
                            "Synchronisierung fehlgeschlagen", message, parent=self
                        )
                elif isinstance(event, tuple) and event[0] == "sync_progress":
                    _, current, total, text = event
                    self.sync_progress_label.configure(text=text)
                    if total and total > 0:
                        self.sync_progress_bar.stop()
                        self.sync_progress_bar.configure(mode="determinate")
                        self.sync_progress_bar.set(min(1.0, current / total))
                elif isinstance(event, tuple) and event[0] == "update_available":
                    self._show_update_banner(event[1])
                elif isinstance(event, tuple) and event[0] == "vpn_status":
                    self._set_vpn_banner_visible(bool(event[1]))
                elif isinstance(event, tuple) and event[0] == "manual_update_check_done":
                    _, update, error = event
                    self.check_update_button.configure(
                        state="normal", text="Nach Updates suchen"
                    )
                    if error:
                        self.version_status_label.configure(
                            text=f"Version {__version__} · Update-Prüfung fehlgeschlagen"
                        )
                    elif update:
                        self.version_status_label.configure(
                            text=f"Version {__version__} · v{update['version']} verfügbar"
                        )
                    else:
                        self.version_status_label.configure(
                            text=f"Version {__version__} · Auf dem neuesten Stand"
                        )
                elif isinstance(event, tuple) and event[0] == "update_download_ready":
                    self._is_updating = False
                    self.destroy()
                    return
                elif isinstance(event, tuple) and event[0] == "update_download_error":
                    self._is_updating = False
                    self.update_action_button.configure(
                        state="normal", text="Update installieren"
                    )
                    messagebox.showerror(
                        "Update fehlgeschlagen",
                        f"Der Installer konnte nicht geladen werden: {event[1]}",
                        parent=self,
                    )
                elif isinstance(event, tuple) and event[0] == "schedule_state":
                    _, generation, enabled, schedule_time = event
                    if generation == self._schedule_generation:
                        self._set_schedule_state(enabled, schedule_time)
                elif isinstance(event, tuple) and event[0] == "schedule_state_error":
                    _, generation, details = event
                    if generation == self._schedule_generation:
                        self._show_schedule_state_error(details)
                elif isinstance(event, tuple) and event[0] == "schedule_update_done":
                    (
                        _,
                        generation,
                        target_enabled,
                        schedule_time,
                        show_confirmation,
                        revert_time_on_error,
                        error_details,
                    ) = event
                    if generation == self._schedule_generation:
                        self._on_schedule_update_done(
                            target_enabled,
                            schedule_time,
                            show_confirmation,
                            revert_time_on_error,
                            error_details,
                        )
                elif isinstance(event, tuple) and event[0] == "studip_check_result":
                    _, generation, username, password, error = event
                    self._on_studip_check_result(generation, username, password, error)
                elif isinstance(event, tuple) and event[0] == "setup_login_result":
                    _, username, password, error, generation = event
                    self._setup_login_result(username, password, error, generation)
                elif isinstance(event, tuple) and event[0] == "setup_folder_result":
                    _, folder_id, folder_name, error = event
                    self._setup_folder_result(folder_id, folder_name, error)
                elif isinstance(event, tuple) and event[0] == "feedback_result":
                    _, issue_number, error = event
                    self._on_feedback_result(issue_number, error)
                else:
                    self._append_log(event)
        except queue.Empty:
            pass
        self._event_queue_after_id = self.after(100, self._process_events)

    # ------------------------------------------------------------------
    # Feedback modal & optional visual area selector
    # ------------------------------------------------------------------

    _FEEDBACK_PLACEHOLDER = "Was ist dir aufgefallen oder was wünschst du dir?"

    def _open_feedback_modal(self):
        existing = getattr(self, "_feedback_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    return
            except TclError:
                pass

        self._feedback_selection = None
        self._feedback_submitting = False
        self._feedback_has_placeholder = True

        dialog = ctk.CTkToplevel(self)
        dialog.title("Feedback – Stud.IPSync")
        dialog.configure(fg_color=COLORS["surface"])
        dialog.resizable(False, False)
        dialog.transient(self)
        self._feedback_dialog = dialog

        width, height = 500, 490
        self.update_idletasks()
        x = self.winfo_rootx() + max(20, (self.winfo_width() - width) // 2)
        y = self.winfo_rooty() + max(20, (self.winfo_height() - height) // 2)
        dialog.geometry(f"{width}x{height}+{x}+{y}")

        container = ctk.CTkFrame(dialog, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=22, pady=18)
        container.grid_columnconfigure(0, weight=1)
        container.grid_rowconfigure(3, weight=1)

        # Header
        header = ctk.CTkFrame(container, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header,
            text="Feedback",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            header,
            text="✕",
            width=30,
            height=30,
            corner_radius=6,
            fg_color="transparent",
            hover_color=COLORS["track"],
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
            command=self._close_feedback_modal,
        ).grid(row=0, column=1, sticky="e")

        # Category selector
        self._feedback_cat_map = {label: key for key, label in FEEDBACK_CATEGORIES}
        cat_labels = [label for _key, label in FEEDBACK_CATEGORIES]
        self._feedback_category_var = StringVar(value=cat_labels[0])
        cat_row = ctk.CTkSegmentedButton(
            container,
            values=cat_labels,
            variable=self._feedback_category_var,
            fg_color=COLORS["track"],
            selected_color=COLORS["green"],
            selected_hover_color=COLORS["green_dark"],
            unselected_color=COLORS["track"],
            unselected_hover_color=COLORS["green_light"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        cat_row.grid(row=1, column=0, sticky="ew", pady=(0, 10))

        # Optional selected area chip (hidden until user marks an area)
        self._feedback_sel_frame = ctk.CTkFrame(
            container,
            fg_color=COLORS["green_light"],
            border_width=1,
            border_color=COLORS["line"],
            corner_radius=8,
        )
        self._feedback_sel_frame.grid_columnconfigure(0, weight=1)
        self._feedback_sel_title = ctk.CTkLabel(
            self._feedback_sel_frame,
            text="Markierter Bereich",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            anchor="w",
        )
        self._feedback_sel_title.grid(row=0, column=0, sticky="ew", padx=(10, 6), pady=(6, 0))
        self._feedback_sel_excerpt = ctk.CTkLabel(
            self._feedback_sel_frame,
            text="",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=11),
            anchor="w",
            wraplength=310,
            justify="left",
        )
        self._feedback_sel_excerpt.grid(row=1, column=0, sticky="ew", padx=(10, 6), pady=(0, 6))
        sel_actions = ctk.CTkFrame(self._feedback_sel_frame, fg_color="transparent")
        sel_actions.grid(row=0, column=1, rowspan=2, sticky="e", padx=(0, 8), pady=6)
        ctk.CTkButton(
            sel_actions,
            text="Neu markieren",
            width=96,
            height=26,
            corner_radius=6,
            fg_color="transparent",
            hover_color=COLORS["track"],
            text_color=COLORS["green"],
            font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._start_feedback_area_select,
        ).pack(side="left", padx=(0, 4))
        ctk.CTkButton(
            sel_actions,
            text="✕",
            width=26,
            height=26,
            corner_radius=6,
            fg_color="transparent",
            hover_color=COLORS["track"],
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._clear_feedback_selection,
        ).pack(side="left")

        # Message textbox with placeholder
        self._feedback_textbox = ctk.CTkTextbox(
            container,
            height=135,
            corner_radius=8,
            fg_color=COLORS["input_bg"],
            border_width=1,
            border_color=COLORS["input_border"],
            text_color=COLORS["muted_light"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
            wrap="word",
        )
        self._feedback_textbox.grid(row=3, column=0, sticky="nsew", pady=(0, 10))
        self._feedback_textbox.insert("1.0", self._FEEDBACK_PLACEHOLDER)
        self._feedback_textbox.bind("<FocusIn>", self._on_feedback_focus_in)
        self._feedback_textbox.bind("<FocusOut>", self._on_feedback_focus_out)

        # Optional anonymized sync log checkbox
        self._feedback_include_log_var = BooleanVar(value=False)
        ctk.CTkCheckBox(
            container,
            text="Letzte Sync-Log-Zeilen anhängen (Pfade & Zugangsdaten anonymisiert)",
            variable=self._feedback_include_log_var,
            text_color=COLORS["ink_soft"],
            fg_color=COLORS["green"],
            hover_color=COLORS["green_dark"],
            border_color=COLORS["input_border"],
            font=ctk.CTkFont(family="Segoe UI", size=11),
            checkbox_width=18,
            checkbox_height=18,
        ).grid(row=4, column=0, sticky="w", pady=(0, 10))

        # Privacy note
        ctk.CTkLabel(
            container,
            text=(
                "Hinweis: Deine Meldung wird automatisch als öffentliches GitHub-Issue "
                "gespeichert – bitte gib keine persönlichen Daten (wie Name, Kennung "
                "oder E-Mail-Adresse) ein."
            ),
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=11),
            wraplength=456,
            justify="left",
            anchor="w",
        ).grid(row=5, column=0, sticky="ew", pady=(0, 10))

        # Status banner (hidden initially)
        self._feedback_status_label = ctk.CTkLabel(
            container,
            text="",
            corner_radius=6,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            wraplength=440,
            justify="left",
            anchor="w",
            padx=10,
            pady=6,
        )

        # Footer row
        footer = ctk.CTkFrame(container, fg_color="transparent")
        footer.grid(row=7, column=0, sticky="ew", pady=(4, 0))
        footer.grid_columnconfigure(1, weight=1)

        self._feedback_select_area_btn = ctk.CTkButton(
            footer,
            text="Bereich markieren",
            width=132,
            height=34,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=COLORS["input_border"],
            hover_color=COLORS["track"],
            text_color=COLORS["ink_soft"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._start_feedback_area_select,
        )
        self._feedback_select_area_btn.grid(row=0, column=0, sticky="w")

        right_btns = ctk.CTkFrame(footer, fg_color="transparent")
        right_btns.grid(row=0, column=2, sticky="e")
        ctk.CTkButton(
            right_btns,
            text="Abbrechen",
            width=96,
            height=34,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=COLORS["input_border"],
            hover_color=COLORS["track"],
            text_color=COLORS["ink_soft"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._close_feedback_modal,
        ).pack(side="left", padx=(0, 8))

        self._feedback_submit_btn = ctk.CTkButton(
            right_btns,
            text="Absenden",
            width=104,
            height=34,
            corner_radius=8,
            fg_color=COLORS["green"],
            hover_color=COLORS["green_dark"],
            text_color="#ffffff",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._submit_feedback_form,
        )
        self._feedback_submit_btn.pack(side="left")

        dialog.protocol("WM_DELETE_WINDOW", self._close_feedback_modal)
        dialog.bind("<Escape>", lambda _e: self._close_feedback_modal())
        dialog.grab_set()
        dialog.focus_force()

    def _on_feedback_focus_in(self, _event=None):
        if self._feedback_has_placeholder:
            self._feedback_textbox.delete("1.0", "end")
            self._feedback_textbox.configure(text_color=COLORS["ink"])
            self._feedback_has_placeholder = False

    def _on_feedback_focus_out(self, _event=None):
        content = self._feedback_textbox.get("1.0", "end").strip()
        if not content:
            self._feedback_textbox.delete("1.0", "end")
            self._feedback_textbox.insert("1.0", self._FEEDBACK_PLACEHOLDER)
            self._feedback_textbox.configure(text_color=COLORS["muted_light"])
            self._feedback_has_placeholder = True

    def _set_feedback_status(self, kind, text):
        label = getattr(self, "_feedback_status_label", None)
        if label is None:
            return
        if not text:
            label.grid_forget()
            return
        if kind == "ok":
            label.configure(
                text=text,
                fg_color=COLORS["green_light"],
                text_color=COLORS["green"],
            )
        else:
            label.configure(
                text=text,
                fg_color=COLORS["red_light"],
                text_color=COLORS["red"],
            )
        label.grid(row=6, column=0, sticky="ew", pady=(0, 8))

    def _render_feedback_selection(self):
        sel = self._feedback_selection
        if not sel:
            self._feedback_sel_frame.grid_forget()
            self._feedback_select_area_btn.grid(row=0, column=0, sticky="w")
            return
        elements = sel.get("elements") or []
        rect = sel.get("rect") or {}
        area_name = ", ".join(elements[:2]) if elements else "Bereich"
        self._feedback_sel_title.configure(
            text=f"Markierter Bereich ({area_name} · {rect.get('w', 0)}×{rect.get('h', 0)} px)"
        )
        excerpt = sel.get("textExcerpt") or ""
        if len(excerpt) > 120:
            excerpt = excerpt[:117] + "…"
        self._feedback_sel_excerpt.configure(
            text=f"„{excerpt}“" if excerpt else "Visueller Bereich erfasst"
        )
        self._feedback_sel_frame.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        self._feedback_select_area_btn.grid_forget()

    def _clear_feedback_selection(self):
        self._feedback_selection = None
        self._render_feedback_selection()

    def _close_feedback_modal(self):
        self._stop_feedback_area_select()
        dialog = getattr(self, "_feedback_dialog", None)
        if dialog is not None:
            try:
                if dialog.winfo_exists():
                    dialog.grab_release()
                    dialog.destroy()
            except TclError:
                pass
        self._feedback_dialog = None

    def _stop_feedback_area_select(self):
        overlay = getattr(self, "_feedback_overlay", None)
        if overlay is not None:
            try:
                if overlay.winfo_exists():
                    overlay.destroy()
            except TclError:
                pass
        self._feedback_overlay = None

    def _start_feedback_area_select(self):
        dialog = getattr(self, "_feedback_dialog", None)
        if dialog is None or not dialog.winfo_exists():
            return
        self._stop_feedback_area_select()
        dialog.grab_release()
        dialog.withdraw()

        self.update_idletasks()
        win_x = self.winfo_rootx()
        win_y = self.winfo_rooty()
        win_w = max(200, self.winfo_width())
        win_h = max(200, self.winfo_height())

        overlay = tk.Toplevel(self)
        overlay.overrideredirect(True)
        overlay.geometry(f"{win_w}x{win_h}+{win_x}+{win_y}")
        overlay.attributes("-topmost", True)
        try:
            overlay.attributes("-alpha", 0.28)
        except TclError:
            pass
        self._feedback_overlay = overlay

        canvas = tk.Canvas(
            overlay,
            bg="#1b211e",
            highlightthickness=0,
            cursor="crosshair",
        )
        canvas.pack(fill="both", expand=True)
        canvas.create_text(
            win_w // 2,
            24,
            text="Ziehe ein Rechteck über den gewünschten Bereich  ·  Esc zum Abbrechen",
            fill="#ffffff",
            font=("Segoe UI", 11, "bold"),
        )

        drag_state = {"start": None, "rect_id": None}

        def cancel_select(_event=None):
            self._stop_feedback_area_select()
            if dialog.winfo_exists():
                dialog.deiconify()
                dialog.lift()
                dialog.grab_set()
                dialog.focus_force()

        def on_press(event):
            drag_state["start"] = (event.x, event.y)
            if drag_state["rect_id"] is not None:
                canvas.delete(drag_state["rect_id"])
            drag_state["rect_id"] = canvas.create_rectangle(
                event.x,
                event.y,
                event.x,
                event.y,
                outline="#3aa070",
                fill="#3aa070",
                stipple="gray25",
                width=2,
            )

        def on_drag(event):
            if drag_state["start"] is None or drag_state["rect_id"] is None:
                return
            sx, sy = drag_state["start"]
            canvas.coords(drag_state["rect_id"], sx, sy, event.x, event.y)

        def on_release(event):
            if drag_state["start"] is None:
                cancel_select()
                return
            sx, sy = drag_state["start"]
            left = min(sx, event.x)
            top = min(sy, event.y)
            width = max(8, abs(event.x - sx))
            height = max(8, abs(event.y - sy))
            self._stop_feedback_area_select()
            self._feedback_selection = self._capture_selection_from_rect(
                win_x + left, win_y + top, width, height, rel_x=left, rel_y=top
            )
            if dialog.winfo_exists():
                self._render_feedback_selection()
                dialog.deiconify()
                dialog.lift()
                dialog.grab_set()
                dialog.focus_force()

        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_release)
        canvas.bind("<ButtonPress-3>", cancel_select)
        overlay.bind("<Escape>", cancel_select)
        overlay.focus_force()

    def _capture_selection_from_rect(self, abs_left, abs_top, width, height, rel_x=0, rel_y=0):
        abs_right = abs_left + width
        abs_bottom = abs_top + height
        page_label = self.page_labels.get(self.current_page, self.current_page)
        elements = [page_label] if page_label else []
        snippets = []
        seen = set()

        def walk(widget):
            for child in widget.winfo_children():
                if child is getattr(self, "_feedback_dialog", None) or child is getattr(
                    self, "_feedback_overlay", None
                ):
                    continue
                try:
                    if not child.winfo_ismapped():
                        continue
                    cx = child.winfo_rootx()
                    cy = child.winfo_rooty()
                    cw = child.winfo_width()
                    ch = child.winfo_height()
                except TclError:
                    continue
                if cw <= 0 or ch <= 0:
                    continue
                intersects = (
                    cx + cw >= abs_left
                    and cx <= abs_right
                    and cy + ch >= abs_top
                    and cy <= abs_bottom
                )
                if intersects:
                    text = ""
                    try:
                        raw = child.cget("text")
                        if isinstance(raw, str):
                            text = " ".join(raw.split()).strip()
                    except (TclError, ValueError, KeyError):
                        pass
                    if text and len(text) >= 2 and text not in seen:
                        # Skip sensitive entry values (only cget("text") on labels/buttons)
                        seen.add(text)
                        snippets.append(text)
                        if len(elements) < 8 and len(text) <= 40:
                            elements.append(text)
                walk(child)

        walk(self.content)
        return {
            "rect": {
                "x": int(round(rel_x)),
                "y": int(round(rel_y)),
                "w": int(round(width)),
                "h": int(round(height)),
            },
            "elements": elements[:8],
            "textExcerpt": " · ".join(snippets)[:420],
        }

    def _submit_feedback_form(self):
        if self._feedback_submitting:
            return
        raw_text = "" if self._feedback_has_placeholder else self._feedback_textbox.get("1.0", "end").strip()
        if len(raw_text) < 5:
            self._set_feedback_status("err", "Bitte gib mindestens 5 Zeichen ein.")
            self._feedback_textbox.focus_set()
            return

        category = self._feedback_cat_map.get(self._feedback_category_var.get(), "feedback")
        include_log = bool(self._feedback_include_log_var.get())
        log_excerpt = read_log_text(data_dir()) if include_log else ""
        selection = self._feedback_selection
        meta = {
            "appVersion": __version__,
            "view": self.current_page,
            "syncTarget": self.sync_target,
            "windowSize": f"{self.winfo_width()}×{self.winfo_height()}",
        }

        self._feedback_submitting = True
        self._set_feedback_status("", "")
        self._feedback_submit_btn.configure(state="disabled", text="Sende…")

        def worker():
            try:
                result = submit_feedback(
                    message=raw_text,
                    category=category,
                    selection=selection,
                    log_excerpt=log_excerpt,
                    meta=meta,
                )
                self.event_queue.put(("feedback_result", result.get("issueNumber"), None))
            except FeedbackError as exc:
                self.event_queue.put(("feedback_result", None, str(exc)))
            except Exception as exc:
                self.event_queue.put(("feedback_result", None, f"Unerwarteter Fehler: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_feedback_result(self, issue_number, error):
        self._feedback_submitting = False
        dialog = getattr(self, "_feedback_dialog", None)
        if dialog is None or not dialog.winfo_exists():
            return
        self._feedback_submit_btn.configure(state="normal", text="Absenden")
        if error:
            self._set_feedback_status("err", error)
            return
        suffix = f" (Issue #{issue_number})" if issue_number else ""
        self._set_feedback_status("ok", f"Danke! Deine Meldung wurde erfolgreich übermittelt{suffix}.")
        self._feedback_textbox.delete("1.0", "end")
        self._feedback_selection = None
        self._render_feedback_selection()
        self.after(1200, self._close_feedback_modal)


def main():
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Synchronisiert ohne grafische Oberfläche (für die Aufgabenplanung).",
    )
    args = parser.parse_args()

    if args.sync:
        success, _ = run_sync(lambda _message: None, notify=True)
        return 0 if success else 1

    app = StudIPSyncApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
