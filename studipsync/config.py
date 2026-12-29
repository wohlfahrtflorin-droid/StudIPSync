"""Persistent log, sync history, dashboard stats, and user-facing errors."""

from datetime import datetime
import json
from pathlib import Path
import requests


MAX_LOG_LINES = 500
DEFAULT_LOG_TEXT = "Bereit. Die Automatik läuft über die Windows-Aufgabenplanung.\n"
MLU_VPN_GUIDE_URL = "https://www.itz.uni-halle.de/dienstleistungen/virtual_private_network/"
_VPN_RESPONSE_KEYWORDS = (
    "vpn",
    "virtual private network",
    "uni-netz",
    "universitätsnetz",
    "campusnetz",
    "anyconnect",
    "cisco",
)


def is_vpn_required_response(response):
    """Return True if an HTTP response indicates Stud.IP requires a VPN connection."""
    if response is None:
        return False
    status = getattr(response, "status_code", None)
    if status not in (403, 503):
        return False
    text = getattr(response, "text", None)
    if not isinstance(text, str) or not text:
        return False
    lowered = text.lower()
    return any(keyword in lowered for keyword in _VPN_RESPONSE_KEYWORDS)


def is_vpn_required_error(error):
    """Return True if a requests HTTPError was caused by a Stud.IP VPN gate."""
    if isinstance(error, requests.HTTPError):
        return is_vpn_required_response(error.response)
    return False


def friendly_sync_error(error):
    """Turn technical sync exceptions into clear German guidance."""
    if isinstance(error, requests.HTTPError):
        response = error.response
        status = response.status_code if response is not None else None
        if is_vpn_required_response(response):
            return (
                "Stud.IP ist aktuell nur über das MLU-VPN erreichbar. "
                "Bitte VPN verbinden und erneut versuchen."
            )
        if status == 503:
            return (
                "Stud.IP ist momentan nicht erreichbar (HTTP 503 – Wartung, "
                "Überlastung oder ggf. MLU-VPN erforderlich). Bitte später erneut versuchen."
            )
        if status in (500, 502, 504):
            return (
                f"Der Stud.IP-Server meldet derzeit einen Fehler (HTTP {status}). "
                "Bitte später erneut versuchen."
            )
        if status in (401, 403):
            return (
                "Stud.IP hat die Anmeldung abgelehnt. Bitte Kennung und Passwort "
                "unter „Konto & Verbindung“ prüfen."
            )
        if status is not None:
            return f"Stud.IP antwortete mit HTTP {status}. Bitte später erneut versuchen."
        return "HTTP-Fehler bei der Verbindung zu Stud.IP."
    if isinstance(error, requests.Timeout):
        return (
            "Zeitüberschreitung bei der Verbindung zu Stud.IP. "
            "Bitte Internetverbindung prüfen und erneut versuchen."
        )
    if isinstance(error, requests.ConnectionError):
        return (
            "Keine Verbindung zu Stud.IP möglich. "
            "Bitte Internetverbindung prüfen und erneut versuchen."
        )
    return str(error)


def file_signature(path):
    """Return (mtime_ns, size) for a file, or None if it does not exist."""
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def trim_log_file(log_path, max_lines=None):
    """Keep sync.log bounded so UI reads stay fast."""
    if max_lines is None:
        max_lines = MAX_LOG_LINES
    try:
        lines = Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    if len(lines) > max_lines:
        Path(log_path).write_text("\n".join(lines[-max_lines:]) + "\n", encoding="utf-8")


def append_log(directory, message, max_lines=None):
    """Append a timestamped status line to the persistent application log."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "sync.log"
    with log_path.open("a", encoding="utf-8") as log_file:
        log_file.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}\n")
    trim_log_file(log_path, max_lines=max_lines)


def clear_log(directory):
    """Reset sync.log to an empty file."""
    log_path = Path(directory) / "sync.log"
    if log_path.is_file():
        log_path.write_text("", encoding="utf-8")


def read_log_text(directory, max_lines=150):
    """Return recent lines from sync.log for the overview log widget."""
    log_path = Path(directory) / "sync.log"
    if not log_path.is_file():
        return ""
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines:
        return ""
    return "\n".join(lines[-max_lines:]) + "\n"


def new_files_detailed_by_date(directory):
    """Return synced files grouped by date as (timestamp, file_name, course_name)."""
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
                course_name = (entry.get("course_name") or "").strip()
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
                        grouped.setdefault(date, []).append(
                            (timestamp, file_name, course_name)
                        )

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
                    grouped.setdefault(date, []).append((timestamp, cleaned_name, ""))

    for entries in grouped.values():
        entries.sort(key=lambda entry: (entry[0], entry[1].casefold()), reverse=True)
    return grouped


def new_files_by_date(directory):
    """Return successfully discovered new files grouped by date as (timestamp, name)."""
    detailed = new_files_detailed_by_date(directory)
    return {
        date: [(timestamp, file_name) for timestamp, file_name, _ in entries]
        for date, entries in detailed.items()
    }


def sync_summary_stats(directory):
    """Return total tracked files and formatted last sync timestamp for the dashboard."""
    directory = Path(directory)
    total_files = 0
    state_path = directory / "sync_state.json"
    if state_path.is_file():
        try:
            entries = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(entries, dict):
                total_files = len(entries)
        except (OSError, json.JSONDecodeError):
            pass

    last_sync = None
    log_path = directory / "sync.log"
    if log_path.is_file():
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            if "Synchronisation abgeschlossen" in line and len(line) >= 19:
                try:
                    parsed = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
                    last_sync = parsed.strftime("%d.%m.%Y · %H:%M")
                    break
                except ValueError:
                    pass

    return {"total_files": total_files, "last_sync": last_sync}
