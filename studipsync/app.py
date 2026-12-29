"""Modern Windows desktop interface for StudIPSync."""

import argparse
import ctypes
from datetime import datetime
import json
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import webbrowser

import customtkinter as ctk
from dotenv import dotenv_values, set_key
from PIL import Image
from tkinter import BooleanVar, StringVar, TclError, filedialog, messagebox
import requests

from . import __version__
from .app_paths import PROJECT_DIR, bundled_credentials_path, clear_user_data, data_dir
from .drive_client import pick_drive_folder
from .notifications import notify_new_files
from .sync import synchronize
from .studip_client import StudIPClient
from .task_scheduler import (
    create_daily_task,
    daily_task_is_enabled,
    daily_task_time,
    delete_daily_task,
)
from .updater import check_for_update, download_and_launch_installer


APP_NAME = "Stud.IPSync"
STUDIP_AUTO_CHECK_DELAY_MS = 700
LOG_POLL_INTERVAL_MS = 1500
MAX_LOG_LINES = 500
DEFAULT_LOG_TEXT = "Bereit. Die Automatik läuft über die Windows-Aufgabenplanung.\n"
COLORS = {
    "background": "#f8f9f8",
    "surface": "#ffffff",
    "ink": "#202622",
    "muted": "#657069",
    "line": "#dee4df",
    "input_border": "#b8c4bc",
    "green": "#2f6b4f",
    "green_dark": "#1f513a",
    "green_light": "#e9f1ec",
    "log": "#f8f9f8",
    "red_light": "#fde3e3",
    "red": "#a52a2a",
    "red_hover": "#f8caca",
}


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


def studip_login_error(error):
    """Turn common Stud.IP authentication and connectivity errors into guidance."""
    if isinstance(error, requests.HTTPError):
        response = error.response
        status = response.status_code if response is not None else None
        if status in (401, 403):
            return "Stud.IP hat die Anmeldung abgelehnt. Bitte Kennung und Passwort prüfen."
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

    for key, value in values.items():
        set_key(str(env_file), key, value, quote_mode="always")
    return directory


def append_log(directory, message):
    """Append a timestamped status line to the persistent application log."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "sync.log"
    with log_path.open("a", encoding="utf-8") as log_file:
        log_file.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}\n")
    _trim_log_file(log_path)


def _trim_log_file(log_path, max_lines=None):
    """Keep sync.log bounded so UI reads stay fast."""
    if max_lines is None:
        max_lines = MAX_LOG_LINES
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    if len(lines) > max_lines:
        log_path.write_text("\n".join(lines[-max_lines:]) + "\n", encoding="utf-8")


def read_log_text(directory, max_lines=150):
    """Return recent lines from sync.log for the overview log widget."""
    log_path = Path(directory) / "sync.log"
    if not log_path.is_file():
        return ""
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines:
        return ""
    return "\n".join(lines[-max_lines:]) + "\n"


def _file_signature(path):
    """Return (mtime_ns, size) for a file, or None if it does not exist."""
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def new_files_by_date(directory):
    """Return successfully discovered new files grouped by their sync date."""
    directory = Path(directory)
    grouped = {}
    seen = set()

    state_path = directory / "sync_state.json"
    if state_path.is_file():
        try:
            entries = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            entries = {}
        if isinstance(entries, dict):
            for entry in entries.values():
                if not isinstance(entry, dict):
                    continue
                synced_at = (entry.get("synced_at") or "").strip()
                file_name = (entry.get("file_name") or "").strip()
                if len(synced_at) >= 10 and file_name:
                    date = synced_at[:10]
                    try:
                        timestamp = datetime.strptime(
                            synced_at[:19], "%Y-%m-%d %H:%M:%S"
                        )
                    except ValueError:
                        timestamp = datetime.min
                    key = (date, file_name.casefold())
                    if key not in seen:
                        seen.add(key)
                        grouped.setdefault(date, []).append((timestamp, file_name))

    log_path = directory / "sync.log"
    if log_path.is_file():
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "  Neu:" not in line:
                continue
            date = line[:10]
            _, _, file_name = line.partition("  Neu:")
            cleaned_name = file_name.strip()
            if len(date) == 10 and cleaned_name:
                try:
                    timestamp = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    timestamp = datetime.min
                key = (date, cleaned_name.casefold())
                if key not in seen:
                    seen.add(key)
                    grouped.setdefault(date, []).append((timestamp, cleaned_name))

    for entries in grouped.values():
        entries.sort(key=lambda entry: (entry[0], entry[1].casefold()), reverse=True)
    return grouped


def run_sync(log_callback, notify=False):
    """Run one sync and report failures without hiding them."""
    directory = data_dir()

    def log(message):
        append_log(directory, message)
        log_callback(message)

    try:
        log("Synchronisation wird gestartet.")
        new_files = synchronize(directory, log=log) or []
        if notify and new_files:
            notify_new_files(new_files, icon_path=asset_path("icon-64.png"))
        return True, "Synchronisation abgeschlossen."
    except Exception as error:
        log(f"Fehler: {error}")
        return False, str(error)


class StudIPSyncApp(ctk.CTk):
    """Single-window interface for configuration, sync, and daily scheduling."""

    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("800x624")
        self.minsize(760, 600)
        self.resizable(True, True)
        self.configure(fg_color=COLORS["background"])
        self._set_window_icon()
        self._fullscreen_enabled = False
        self.bind("<F11>", self._toggle_fullscreen)
        self.bind("<Escape>", self._exit_fullscreen)
        self.event_queue = queue.Queue()
        self.is_syncing = False
        self._available_update = None
        self._is_updating = False
        self.sidebar_expanded = False
        self.current_page = "overview"
        self.schedule_enabled = BooleanVar(value=False)
        self.sync_target = "drive"
        self.folder_id = ""
        self.folder_name = ""
        self.local_folder = ""
        self.username = ""
        self.password = ""
        self.studip_username_var = StringVar()
        self.studip_password_var = StringVar()
        self._suppress_studip_auto_check = False
        self._studip_check_after_id = None
        self._studip_check_generation = 0
        self._verified_studip_credentials = None
        self._checking_studip_credentials = None
        self.studip_username_var.trace_add("write", self._on_studip_credentials_changed)
        self.studip_password_var.trace_add("write", self._on_studip_credentials_changed)

        ctk.set_appearance_mode("light")
        ctk.set_default_color_theme("green")

        self._build_ui()
        self._load_configuration()
        self._load_log_from_disk()
        self._load_schedule_state()
        self._check_for_updates()
        self.after_idle(self._center_window)
        self._show_page("overview")
        self._event_queue_after_id = self.after(100, self._process_events)
        self._log_poll_after_id = self.after(
            LOG_POLL_INTERVAL_MS, self._poll_external_updates
        )

    def destroy(self):
        self._cancel_studip_auto_check()
        if getattr(self, "_event_queue_after_id", None) is not None:
            try:
                self.after_cancel(self._event_queue_after_id)
            except (RuntimeError, TclError):
                pass
            self._event_queue_after_id = None
        if getattr(self, "_log_poll_after_id", None) is not None:
            try:
                self.after_cancel(self._log_poll_after_id)
            except (RuntimeError, TclError):
                pass
            self._log_poll_after_id = None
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
                native_work_area = (
                    rect.left,
                    rect.top,
                    rect.right,
                    rect.bottom,
                )
                work_left = round(rect.left / window_scaling)
                work_top = round(rect.top / window_scaling)
                work_right = round(rect.right / window_scaling)
                work_bottom = round(rect.bottom / window_scaling)

        work_width = work_right - work_left
        work_height = work_bottom - work_top
        max_width = max(1, work_width)
        max_height = max(1, work_height)
        min_width = min(760, max_width)
        min_height = min(600, max_height)
        target.minsize(min_width, min_height)
        target.maxsize(max_width, max_height)

        width = min(
            max(round(target.winfo_width() / window_scaling), min_width),
            max_width,
        )
        height = min(
            max(round(target.winfo_height() / window_scaling), min_height),
            max_height,
        )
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
        """Toggle native fullscreen with F11."""
        self._fullscreen_enabled = not self._fullscreen_enabled
        self.attributes("-fullscreen", self._fullscreen_enabled)
        return "break"

    def _exit_fullscreen(self, _event=None):
        """Leave native fullscreen with Escape."""
        if self._fullscreen_enabled:
            self._fullscreen_enabled = False
            self.attributes("-fullscreen", False)
            return "break"
        return None

    def _load_image(self, path, size):
        with Image.open(path) as image:
            return ctk.CTkImage(light_image=image.copy(), size=size)

    def _load_ui_image(self, name, size):
        return self._load_image(ui_asset_path(name), size)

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
        if self.sync_target == "local":
            self.brand_subtitle_label.configure(text="Stud.IP → Lokaler Ordner")
            self.overview_subtitle_label.configure(
                text="Neue Kursdateien aus Stud.IP – automatisch in deinem lokalen Ordner."
            )
        else:
            self.brand_subtitle_label.configure(text="Stud.IP → Google Drive")
            self.overview_subtitle_label.configure(
                text="Neue Kursdateien aus Stud.IP – automatisch in deinem Google Drive."
            )

    def _target_is_configured(self):
        if self.sync_target == "local":
            return bool(self.local_folder and self.local_folder.strip())
        return bool(
            self.folder_id and self.folder_id.strip()
            and self.folder_name and self.folder_name.strip()
        )

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.content = ctk.CTkFrame(
            self, fg_color=COLORS["background"], corner_radius=0
        )
        self.content.grid(row=0, column=0, sticky="nsew")
        self.content.grid_columnconfigure(0, weight=0)
        self.content.grid_columnconfigure(1, weight=0)
        self.content.grid_columnconfigure(2, weight=1)
        self.content.grid_rowconfigure(0, weight=1)

        self._nav_images = {
            "overview": {
                True: self._load_ui_image("nav-overview-active.png", (44, 44)),
                False: self._load_ui_image("nav-overview-inactive.png", (44, 44)),
            },
            "account": {
                True: self._load_ui_image("nav-account-active.png", (44, 44)),
                False: self._load_ui_image("nav-account-inactive.png", (44, 44)),
            },
            "files": {
                True: self._load_ui_image("nav-files-active.png", (44, 44)),
                False: self._load_ui_image("nav-files-inactive.png", (44, 44)),
            },
        }
        self._brand_image = self._load_image(asset_path("icon-64.png"), (30, 30))
        self._folder_image = self._load_ui_image("folder-button.png", (44, 44))
        self._delete_image = self._load_ui_image("delete-button.png", (44, 44))

        self.sidebar = ctk.CTkFrame(
            self.content, fg_color=COLORS["surface"], corner_radius=0, width=64
        )
        self.sidebar.grid(row=0, column=0, sticky="nsw")
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_columnconfigure(0, weight=1)
        self.sidebar.grid_rowconfigure(2, weight=1)

        self.sidebar_divider = ctk.CTkFrame(
            self.content, fg_color=COLORS["line"], corner_radius=0, width=1
        )
        self.sidebar_divider.grid(row=0, column=1, sticky="ns")

        self.brand_frame = ctk.CTkFrame(
            self.sidebar,
            fg_color="transparent",
            corner_radius=0,
            width=44,
            height=60,
        )
        self.brand_frame.grid(
            row=0, column=0, sticky="ew", padx=10, pady=(22, 24)
        )
        self.brand_frame.grid_propagate(False)
        self.brand_frame.grid_columnconfigure(0, weight=0)
        self.brand_image_label = ctk.CTkLabel(
            self.brand_frame, text="", image=self._brand_image
        )
        self.brand_image_label.grid(row=0, column=0, padx=7)
        self.brand_copy = ctk.CTkFrame(
            self.brand_frame, fg_color="transparent", corner_radius=0
        )
        self.brand_copy.grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(
            self.brand_copy,
            text=APP_NAME,
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.brand_subtitle_label = ctk.CTkLabel(
            self.brand_copy,
            text="Stud.IP → Google Drive",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=10),
        )
        self.brand_subtitle_label.grid(row=1, column=0, sticky="w")
        self.brand_copy.grid_remove()

        self.navigation = ctk.CTkFrame(
            self.sidebar, fg_color="transparent", corner_radius=0, width=64
        )
        self.navigation.grid(row=1, column=0, sticky="new")
        self.navigation.grid_propagate(False)
        self.navigation.grid_columnconfigure(0, weight=1)

        self.page_buttons = {}
        self.nav_rows = {}
        self.nav_indicators = {}
        self.page_labels = {
            "overview": "Übersicht",
            "account": "Konto & Verbindung",
            "files": "Neue Dateien",
        }
        for row, (page, label) in enumerate(self.page_labels.items()):
            nav_row = ctk.CTkFrame(
                self.navigation,
                fg_color="transparent",
                corner_radius=0,
                width=64,
                height=44,
            )
            nav_row.grid(row=row, column=0, sticky="ew", pady=(0, 8))
            nav_row.grid_propagate(False)
            nav_row.grid_columnconfigure(1, weight=1)
            indicator = ctk.CTkFrame(
                nav_row,
                fg_color="transparent",
                corner_radius=0,
                width=3,
                height=44,
            )
            indicator.grid(row=0, column=0, sticky="nsw")
            button = ctk.CTkButton(
                nav_row,
                text="",
                image=self._nav_images[page][False],
                anchor="center",
                compound="left",
                border_spacing=0,
                width=44,
                height=44,
                corner_radius=6,
                fg_color="transparent",
                hover_color=COLORS["green_light"],
                text_color=COLORS["muted"],
                font=ctk.CTkFont(family="Segoe UI", size=12),
                command=lambda selected_page=page: self._show_page(selected_page),
            )
            button.grid(row=0, column=1, sticky="ew", padx=(7, 10))
            self.page_buttons[page] = button
            self.nav_rows[page] = nav_row
            self.nav_indicators[page] = indicator

        self.sidebar_toggle = ctk.CTkButton(
            self.sidebar,
            text=">",
            width=44,
            height=44,
            corner_radius=6,
            fg_color="transparent",
            hover_color=COLORS["green_light"],
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=20),
            command=self._toggle_sidebar,
        )
        self.sidebar_toggle.grid(row=3, column=0, sticky="sw", padx=10, pady=16)

        self.pages = {}
        for page in ("overview", "account", "files"):
            frame = ctk.CTkFrame(self.content, fg_color="transparent", corner_radius=0)
            frame.grid(row=0, column=2, sticky="nsew", padx=(16, 32), pady=(42, 32))
            frame.grid_columnconfigure(0, weight=1)
            self.pages[page] = frame
            frame.grid_remove()
        overview = self.pages["overview"]
        overview.grid_rowconfigure(3, weight=1)
        overview_heading = ctk.CTkFrame(
            overview, fg_color="transparent", corner_radius=0
        )
        overview_heading.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            overview_heading,
            text="Synchronisierung",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=25, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.overview_subtitle_label = ctk.CTkLabel(
            overview_heading,
            text="Neue Kursdateien aus Stud.IP – automatisch in deinem Google Drive.",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        )
        self.overview_subtitle_label.grid(row=1, column=0, sticky="w", pady=(8, 0))

        self.update_banner = ctk.CTkFrame(
            overview,
            corner_radius=12,
            fg_color=COLORS["green_light"],
            border_width=1,
            border_color=COLORS["green"],
        )
        self.update_banner.grid(row=1, column=0, sticky="ew", pady=(16, 0))
        self.update_banner.grid_columnconfigure(0, weight=1)
        self.update_banner_label = ctk.CTkLabel(
            self.update_banner,
            text="",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            anchor="w",
        )
        self.update_banner_label.grid(row=0, column=0, sticky="ew", padx=(16, 12), pady=12)
        self.update_action_button = ctk.CTkButton(
            self.update_banner,
            text="Update installieren",
            width=148,
            height=34,
            corner_radius=17,
            fg_color=COLORS["green"],
            hover_color=COLORS["green_dark"],
            text_color="white",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._start_update,
        )
        self.update_action_button.grid(row=0, column=1, sticky="e", padx=(0, 14), pady=10)
        self.update_banner.grid_remove()

        actions = ctk.CTkFrame(
            overview,
            corner_radius=14,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["line"],
        )
        actions.grid(row=2, column=0, sticky="ew", pady=(24, 0))
        actions.grid_columnconfigure(0, weight=1)
        manual_sync = ctk.CTkFrame(
            actions, fg_color="transparent", corner_radius=0
        )
        manual_sync.grid(row=0, column=0, sticky="ew", padx=20, pady=20)
        manual_sync.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            manual_sync,
            text="Synchronisierung",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.sync_button = ctk.CTkButton(
            manual_sync,
            text="Jetzt synchronisieren",
            width=168,
            height=40,
            corner_radius=20,
            fg_color=COLORS["green"],
            hover_color=COLORS["green_dark"],
            text_color="white",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=self._start_sync,
        )
        self.sync_button.grid(row=0, column=1, sticky="e")
        ctk.CTkFrame(
            actions, fg_color=COLORS["line"], corner_radius=0, height=1
        ).grid(row=1, column=0, sticky="ew")

        schedule_controls = ctk.CTkFrame(
            actions, fg_color="transparent", corner_radius=0
        )
        schedule_controls.grid(
            row=2, column=0, sticky="ew", padx=20, pady=20
        )
        schedule_controls.grid_columnconfigure(4, weight=1)
        ctk.CTkLabel(
            schedule_controls,
            text="Täglich um",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        ).grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.time_entry = ctk.CTkEntry(
            schedule_controls,
            width=86,
            height=36,
            corner_radius=8,
            placeholder_text="08:00",
            fg_color=COLORS["surface"],
            border_color=COLORS["input_border"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        )
        self.time_entry.insert(0, "08:00")
        self.time_entry.grid(row=0, column=1, sticky="w")
        self.time_entry.bind("<Return>", self._on_schedule_time_changed)
        self.time_entry.bind("<FocusOut>", self._on_schedule_time_changed)
        self._scheduled_time = "08:00"
        self.schedule_toggle = ctk.CTkSwitch(
            schedule_controls,
            text="",
            variable=self.schedule_enabled,
            onvalue=True,
            offvalue=False,
            progress_color=COLORS["green"],
            fg_color=COLORS["input_border"],
            button_color=COLORS["surface"],
            button_hover_color=COLORS["line"],
            switch_width=36,
            switch_height=20,
            width=36,
            height=20,
            command=self._toggle_schedule,
        )
        self.schedule_toggle.grid(
            row=0, column=2, sticky="w", padx=(34, 0)
        )
        self.schedule_status_label = ctk.CTkLabel(
            schedule_controls,
            text="Deaktiviert",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        self.schedule_status_label.grid(
            row=0, column=3, sticky="w", padx=(12, 0)
        )

        log_card = ctk.CTkFrame(
            overview,
            corner_radius=14,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["line"],
            height=234,
        )
        log_card.grid(row=3, column=0, sticky="nsew", pady=(24, 0))
        log_card.grid_propagate(False)
        log_card.grid_columnconfigure(0, weight=1)
        log_card.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            log_card,
            text="Protokoll",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=20, pady=(20, 16))
        self.log_box = ctk.CTkTextbox(
            log_card,
            corner_radius=8,
            fg_color=COLORS["log"],
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
            wrap="word",
            height=160,
            border_width=0,
        )
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 20))
        self.log_box.insert("end", DEFAULT_LOG_TEXT)
        self.log_box.configure(state="disabled")
        self._last_log_signature = None
        self._last_state_signature = None

        account = self.pages["account"]
        account_heading = ctk.CTkFrame(
            account, fg_color="transparent", corner_radius=0
        )
        account_heading.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            account_heading,
            text="Konto & Verbindung",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=25, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            account_heading,
            text="Zugangsdaten und Google-Drive-Zielordner verwalten.",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        ).grid(row=1, column=0, sticky="w", pady=(8, 0))

        studip_card = ctk.CTkFrame(
            account,
            corner_radius=14,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["line"],
        )
        studip_card.grid(row=1, column=0, sticky="ew", pady=(20, 0))
        studip_card.grid_columnconfigure(0, weight=1)
        studip_heading = ctk.CTkFrame(
            studip_card, fg_color="transparent", corner_radius=0
        )
        studip_heading.grid(
            row=0, column=0, sticky="ew", padx=20, pady=(20, 16)
        )
        studip_heading.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            studip_heading,
            text="Stud.IP",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.studip_status_label = ctk.CTkLabel(
            studip_heading,
            text="",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
            anchor="e",
        )
        self.studip_status_label.grid(row=0, column=1, sticky="e", padx=(12, 0))

        credentials = ctk.CTkFrame(
            studip_card, fg_color="transparent", corner_radius=0
        )
        credentials.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 20))
        credentials.grid_columnconfigure((0, 1), weight=1, uniform="account-fields")
        ctk.CTkLabel(
            credentials,
            text="Stud.IP-Kennung",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        ).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 8))
        ctk.CTkLabel(
            credentials,
            text="Stud.IP-Passwort",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        ).grid(row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 8))
        self.setup_username_entry = ctk.CTkEntry(
            credentials,
            height=44,
            corner_radius=8,
            textvariable=self.studip_username_var,
            fg_color=COLORS["surface"],
            border_color=COLORS["input_border"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=14),
        )
        self.setup_username_entry.grid(
            row=1, column=0, sticky="ew", padx=(0, 8)
        )
        self.setup_password_entry = ctk.CTkEntry(
            credentials,
            height=44,
            corner_radius=8,
            show="•",
            textvariable=self.studip_password_var,
            fg_color=COLORS["surface"],
            border_color=COLORS["input_border"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=14),
        )
        self.setup_password_entry.grid(
            row=1, column=1, sticky="ew", padx=(8, 0)
        )
        for entry in (self.setup_username_entry, self.setup_password_entry):
            entry.bind("<Return>", self._on_studip_entry_submit)
            entry.bind("<FocusOut>", self._on_studip_entry_focus_out)

        self.studip_status_detail_label = ctk.CTkLabel(
            studip_card,
            text="",
            text_color=COLORS["red"],
            font=ctk.CTkFont(family="Segoe UI", size=12),
            anchor="w",
            justify="left",
            wraplength=460,
        )
        self.studip_status_detail_label.grid(
            row=2, column=0, sticky="ew", padx=20, pady=(0, 16)
        )
        self.studip_status_detail_label.grid_remove()

        drive_card = ctk.CTkFrame(
            account,
            corner_radius=14,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["line"],
        )
        drive_card.grid(row=2, column=0, sticky="ew", pady=(20, 0))
        drive_card.grid_columnconfigure(0, weight=1)
        target_heading = ctk.CTkFrame(
            drive_card, fg_color="transparent", corner_radius=0
        )
        target_heading.grid(row=0, column=0, sticky="ew", padx=20, pady=(20, 16))
        target_heading.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            target_heading,
            text="Speicherziel",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.target_switcher = ctk.CTkSegmentedButton(
            target_heading,
            values=["Google Drive", "Lokaler Ordner"],
            height=30,
            corner_radius=8,
            fg_color=COLORS["line"],
            selected_color=COLORS["green"],
            selected_hover_color=COLORS["green_dark"],
            unselected_color=COLORS["log"],
            unselected_hover_color=COLORS["green_light"],
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._on_sync_target_changed,
        )
        self.target_switcher.set("Google Drive")
        self.target_switcher.grid(row=0, column=1, sticky="e")
        folder_row = ctk.CTkFrame(
            drive_card, fg_color="transparent", corner_radius=0
        )
        folder_row.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 20))
        folder_row.grid_columnconfigure(0, weight=1)
        folder_value = ctk.CTkFrame(
            folder_row,
            fg_color=COLORS["surface"],
            corner_radius=8,
            border_width=1,
            border_color=COLORS["input_border"],
            height=44,
        )
        folder_value.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        folder_value.grid_propagate(False)
        folder_value.grid_columnconfigure(0, weight=1)
        self.setup_folder_label = ctk.CTkLabel(
            folder_value,
            text=drive_folder_label(self.folder_id, self.folder_name),
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
            anchor="w",
        )
        self.setup_folder_label.grid(row=0, column=0, sticky="ew", padx=12)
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

        data_card = ctk.CTkFrame(
            account,
            corner_radius=14,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["line"],
        )
        data_card.grid(row=3, column=0, sticky="ew", pady=(20, 0))
        data_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            data_card,
            text="App-Daten",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=20, pady=20)
        self.clear_data_button = ctk.CTkButton(
            data_card,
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
        self.clear_data_button.grid(row=0, column=1, sticky="e", padx=20, pady=20)

        files = self.pages["files"]
        files_heading = ctk.CTkFrame(
            files, fg_color="transparent", corner_radius=0
        )
        files_heading.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            files_heading,
            text="Neue Dateien",
            text_color=COLORS["ink"],
            font=ctk.CTkFont(family="Segoe UI", size=25, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            files_heading,
            text="Nach Synchronisationsdatum sortiert",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=13),
        ).grid(row=1, column=0, sticky="w", pady=(8, 0))
        files_card = ctk.CTkFrame(
            files,
            corner_radius=14,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["line"],
            height=312,
        )
        files_card.grid(row=1, column=0, sticky="ew", pady=(24, 0))
        files_card.grid_propagate(False)
        files_card.grid_columnconfigure(0, weight=1)
        files_card.grid_rowconfigure(0, weight=1)
        self.files_box = ctk.CTkTextbox(
            files_card,
            fg_color="transparent",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=14),
            wrap="word",
            border_width=0,
        )
        self.files_box.grid(row=0, column=0, sticky="nsew", padx=24, pady=24)
        self.files_empty_label = ctk.CTkLabel(
            files_card,
            text="Noch keine neuen Dateien synchronisiert.",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(family="Segoe UI", size=14),
        )
        files.grid_rowconfigure(1, weight=1)
        self._render_new_files()

    def _show_page(self, page):
        for frame in self.pages.values():
            frame.grid_remove()
        self.pages[page].grid()
        self.current_page = page
        self._update_navigation()
        if page == "files":
            self._render_new_files()
        elif page == "account":
            self._check_saved_studip_credentials_on_open()

    def _update_navigation(self):
        expanded = self.sidebar_expanded
        for page, button in self.page_buttons.items():
            active = page == self.current_page
            button.configure(
                image=self._nav_images[page][active],
                text=self.page_labels[page] if expanded else "",
                anchor="w" if expanded else "center",
                width=172 if expanded else 44,
                fg_color=COLORS["green_light"] if active and expanded else "transparent",
                hover_color=COLORS["green_light"],
                text_color=COLORS["green"] if active else COLORS["muted"],
                font=ctk.CTkFont(
                    family="Segoe UI",
                    size=12,
                    weight="bold" if active else "normal",
                ),
            )
            button.grid_configure(
                padx=(13, 16) if expanded else (7, 10)
            )
            self.nav_indicators[page].configure(
                fg_color=COLORS["green"] if active else "transparent"
            )

    def _toggle_sidebar(self):
        self.sidebar_expanded = not self.sidebar_expanded
        width = 204 if self.sidebar_expanded else 64
        self.sidebar.configure(width=width)
        self.navigation.configure(width=width)
        self.brand_frame.configure(width=172 if self.sidebar_expanded else 44)
        self.brand_frame.grid_configure(
            padx=16 if self.sidebar_expanded else 10
        )
        self.brand_image_label.grid_configure(
            padx=(0, 9) if self.sidebar_expanded else 7
        )
        if self.sidebar_expanded:
            self.brand_copy.grid()
        else:
            self.brand_copy.grid_remove()
        for nav_row in self.nav_rows.values():
            nav_row.configure(width=width)
        self.sidebar_toggle.configure(
            text="<" if self.sidebar_expanded else ">",
            width=44,
            anchor="center",
        )
        self.sidebar_toggle.grid_configure(
            padx=16 if self.sidebar_expanded else 10
        )
        self._update_navigation()

    def _render_new_files(self):
        self.files_box.configure(state="normal")
        self.files_box.delete("1.0", "end")
        grouped = new_files_by_date(data_dir())
        if not grouped:
            self.files_empty_label.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self.files_empty_label.place_forget()
            for date in sorted(grouped, reverse=True):
                try:
                    heading = datetime.strptime(date, "%Y-%m-%d").strftime("%d.%m.%Y")
                except ValueError:
                    heading = date
                self.files_box.insert("end", f"{heading}\n", "date")
                for _, file_name in grouped[date]:
                    self.files_box.insert("end", f"  • {file_name}\n")
                self.files_box.insert("end", "\n")
        self.files_box.configure(state="disabled")

    def _show_log(self):
        """Open the integrated view of successfully added files."""
        self._show_page("files")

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
            "Bereits hochgeladene Dateien in Google Drive bleiben erhalten. "
            "Die App-OAuth-Konfiguration bleibt bestehen.\n\n"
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

        if getattr(self, "log_dialog", None) is not None and self.log_dialog.winfo_exists():
            self.log_dialog.destroy()
            self.log_dialog = None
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
        self.target_switcher.set("Google Drive")
        self._set_studip_entries("", "")
        self._set_studip_status("")
        self._update_folder_label(self.folder_id, self.folder_name)
        self._update_target_copy()
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.insert("end", "App-Daten gelöscht. Bitte neu einrichten.\n")
        self.log_box.configure(state="disabled")
        messagebox.showinfo(
            "Daten gelöscht",
            "Die App-Daten wurden gelöscht. Bitte gib deine Stud.IP-Daten ein "
            "und wähle deinen Google-Drive-Ordner erneut aus.",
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
        self.target_switcher.set(
            "Lokaler Ordner" if self.sync_target == "local" else "Google Drive"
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
        self.studip_status_label.configure(
            text=text, text_color=color or COLORS["muted"]
        )
        if detail:
            self.studip_status_detail_label.configure(
                text=detail, text_color=detail_color or COLORS["red"]
            )
            self.studip_status_detail_label.grid()
        else:
            self.studip_status_detail_label.configure(text="")
            self.studip_status_detail_label.grid_remove()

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
            self._set_studip_status(
                "Kennung und Passwort erforderlich", COLORS["muted"]
            )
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
        """Navigate to account setup and connection settings."""
        self._show_page("account")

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
            messagebox.showerror(
                "Stud.IP-Anmeldung fehlgeschlagen", error, parent=self
            )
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
                self.event_queue.put(
                    ("setup_folder_result", None, None, str(error))
                )
            else:
                self.event_queue.put(
                    ("setup_folder_result", *result, None)
                )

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
            messagebox.showinfo("Einstellungen", "Einstellungen wurden gespeichert.", parent=self)
        return directory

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
                "Einstellungen",
                "Bitte zuerst einen Zielordner auswählen.",
                parent=self,
            )
            return
        self.is_syncing = True
        self.sync_button.configure(state="disabled", text="Synchronisierung läuft …")
        self._append_log("Synchronisierung läuft …")
        def worker():
            success, message = run_sync(self.event_queue.put)
            self.event_queue.put(("finished", success, message))

        threading.Thread(target=worker, daemon=True).start()

    def _load_schedule_state(self):
        self.schedule_toggle.configure(state="disabled")

        def worker():
            try:
                enabled = daily_task_is_enabled()
                schedule_time = daily_task_time() if enabled else None
            except (OSError, subprocess.CalledProcessError) as error:
                details = (
                    getattr(error, "stderr", None)
                    or getattr(error, "stdout", None)
                    or str(error)
                )
                self.event_queue.put(("schedule_state_error", details))
            else:
                self.event_queue.put(("schedule_state", enabled, schedule_time))

        threading.Thread(target=worker, daemon=True).start()

    def _show_schedule_state_error(self, details):
        messagebox.showerror("Automatik", details, parent=self)
        self.schedule_toggle.configure(state="disabled")

    def _set_schedule_state(self, enabled, schedule_time=None):
        self.schedule_enabled.set(enabled)
        self.schedule_toggle.configure(state="normal")
        self.schedule_status_label.configure(
            text="Aktiviert" if enabled else "Deaktiviert"
        )
        if schedule_time:
            self.time_entry.delete(0, "end")
            self.time_entry.insert(0, schedule_time)
            self._scheduled_time = schedule_time

    def _on_schedule_time_changed(self, _event=None):
        if not self.schedule_enabled.get():
            return
        new_time = self.time_entry.get().strip()
        if not new_time or new_time == self._scheduled_time:
            return
        if not self._enable_schedule(show_confirmation=False):
            self.time_entry.delete(0, "end")
            self.time_entry.insert(0, self._scheduled_time)

    def _toggle_schedule(self):
        enabled = bool(self.schedule_enabled.get())
        succeeded = self._enable_schedule() if enabled else self._disable_schedule()
        self._set_schedule_state(enabled if succeeded else not enabled)

    def _enable_schedule(self, show_confirmation=True):
        if not self.username or not self.password:
            self._show_initial_setup()
            return False
        if self._save_settings(show_confirmation=False) is None:
            return False
        if not self._target_is_configured():
            messagebox.showerror(
                "Einstellungen",
                "Bitte zuerst einen Zielordner auswählen.",
                parent=self,
            )
            return False
        schedule_time = self.time_entry.get().strip()
        executable, script = runtime_command()
        try:
            create_daily_task(schedule_time, executable, script)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            details = (
                getattr(error, "stderr", None)
                or getattr(error, "stdout", None)
                or str(error)
            )
            messagebox.showerror("Automatik", details, parent=self)
            return False
        self._scheduled_time = schedule_time
        self._append_log(f"Tägliche Synchronisierung für {schedule_time} eingerichtet.")
        if show_confirmation:
            messagebox.showinfo(
                "Automatik aktiviert",
                "Die tägliche Aufgabe wurde eingerichtet. Sie läuft im Hintergrund ohne Terminal, "
                "solange du in Windows angemeldet bist. Aus dem Energiesparmodus kann Windows ihn wecken.",
                parent=self,
            )
        return True

    def _disable_schedule(self):
        try:
            delete_daily_task()
        except (OSError, subprocess.CalledProcessError) as error:
            details = (
                getattr(error, "stderr", None)
                or getattr(error, "stdout", None)
                or str(error)
            )
            if "cannot find" not in details.lower() and "nicht finden" not in details.lower():
                messagebox.showerror("Automatik", details, parent=self)
                return False
        self._append_log("Tägliche Synchronisierung wurde deaktiviert.")
        return True

    def _load_log_from_disk(self):
        directory = data_dir()
        self._last_log_signature = _file_signature(directory / "sync.log")
        self._last_state_signature = _file_signature(directory / "sync_state.json")
        log_text = read_log_text(directory) or DEFAULT_LOG_TEXT
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.insert("end", log_text)
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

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
                self._render_new_files()
            elif state_sig != self._last_state_signature:
                self._last_state_signature = state_sig
                self._render_new_files()
        self._log_poll_after_id = self.after(
            LOG_POLL_INTERVAL_MS, self._poll_external_updates
        )

    def _append_log(self, message):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"{message}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")
        self._last_log_signature = _file_signature(data_dir() / "sync.log")

    def _check_for_updates(self):
        def worker():
            try:
                update = check_for_update(__version__)
            except Exception:
                return
            if update:
                self.event_queue.put(("update_available", update))

        threading.Thread(target=worker, daemon=True).start()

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
        self.update_banner.grid()

    def _start_update(self):
        if self._is_updating or not self._available_update:
            return
        update = self._available_update
        installer_url = update.get("installer_url")
        if sys.platform != "win32" or not installer_url:
            webbrowser.open(update["release_url"])
            return

        self._is_updating = True
        self.update_action_button.configure(
            state="disabled", text="Wird geladen …"
        )

        def worker():
            try:
                download_and_launch_installer(
                    installer_url,
                    update.get("installer_name"),
                )
            except Exception as error:
                self.event_queue.put(("update_download_error", str(error)))
            else:
                self.event_queue.put(("update_download_ready", None))

        threading.Thread(target=worker, daemon=True).start()

    def _process_events(self):
        try:
            while True:
                event = self.event_queue.get_nowait()
                if isinstance(event, tuple) and event[0] == "finished":
                    _, success, message = event
                    self.is_syncing = False
                    self.sync_button.configure(state="normal", text="Jetzt synchronisieren")
                    self._load_log_from_disk()
                    self._render_new_files()
                    if not success:
                        messagebox.showerror("Synchronisierung fehlgeschlagen", message, parent=self)
                elif isinstance(event, tuple) and event[0] == "update_available":
                    self._show_update_banner(event[1])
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
                    schedule_time = event[2] if len(event) > 2 else None
                    self._set_schedule_state(event[1], schedule_time)
                elif isinstance(event, tuple) and event[0] == "schedule_state_error":
                    self._show_schedule_state_error(event[1])
                elif isinstance(event, tuple) and event[0] == "studip_check_result":
                    _, generation, username, password, error = event
                    self._on_studip_check_result(generation, username, password, error)
                elif isinstance(event, tuple) and event[0] == "setup_login_result":
                    _, username, password, error, generation = event
                    self._setup_login_result(username, password, error, generation)
                elif isinstance(event, tuple) and event[0] == "setup_folder_result":
                    _, folder_id, folder_name, error = event
                    self._setup_folder_result(folder_id, folder_name, error)
                else:
                    self._append_log(event)
        except queue.Empty:
            pass
        self._event_queue_after_id = self.after(100, self._process_events)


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

    ctk.set_appearance_mode("light")
    app = StudIPSyncApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
