"""Native Windows toast notifications for newly synchronized Stud.IP files."""

from pathlib import Path
import subprocess
import sys
from xml.sax.saxutils import escape as xml_escape


POWERSHELL_APP_ID = (
    "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}"
    "\\WindowsPowerShell\\v1.0\\powershell.exe"
)


def build_new_files_notification(new_files):
    """Build (title, message) for new files, or None when nothing is new."""
    if not new_files:
        return None

    normalized = []
    for entry in new_files:
        if isinstance(entry, dict):
            file_name = (entry.get("file_name") or "").strip()
            course_name = (entry.get("course_name") or "").strip()
        else:
            file_name = str(entry).strip()
            course_name = ""
        if file_name:
            normalized.append((file_name, course_name))

    if not normalized:
        return None

    count = len(normalized)
    if count == 1:
        file_name, course_name = normalized[0]
        title = "Stud.IPSync · 1 neue Datei"
        message = f"{file_name} ({course_name})" if course_name else file_name
        return title, message

    title = f"Stud.IPSync · {count} neue Dateien"
    preview = [file_name for file_name, _ in normalized[:3]]
    message = ", ".join(preview)
    if count > 3:
        message += f" (+{count - 3} weitere)"
    return title, message


def build_toast_powershell_script(title, message, icon_path=None):
    """Return a PowerShell script that displays a Windows toast notification."""
    escaped_title = xml_escape(title)
    escaped_message = xml_escape(message)
    image_xml = ""
    if icon_path:
        icon_file = Path(icon_path)
        if icon_file.is_file():
            icon_uri = xml_escape(icon_file.resolve().as_uri())
            image_xml = f'<image placement="appLogoOverride" src="{icon_uri}"/>'

    toast_xml = (
        "<toast><visual><binding template=\"ToastGeneric\">"
        f"{image_xml}"
        f"<text>{escaped_title}</text>"
        f"<text>{escaped_message}</text>"
        "</binding></visual></toast>"
    )
    ps_xml = toast_xml.replace("'", "''")
    ps_app_id = POWERSHELL_APP_ID.replace("'", "''")

    return "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null",
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null",
            "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument",
            f"$xml.LoadXml('{ps_xml}')",
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)",
            f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{ps_app_id}').Show($toast)",
        ]
    )


def _send_windows_toast(title, message, icon_path=None):
    """Send a Windows toast notification via PowerShell without a console window."""
    if sys.platform != "win32":
        return False

    script = build_toast_powershell_script(title, message, icon_path=icon_path)
    try:
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            check=True,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def notify_new_files(new_files, icon_path=None):
    """Show a Windows toast notification when new files were uploaded."""
    payload = build_new_files_notification(new_files)
    if payload is None:
        return False
    title, message = payload
    return _send_windows_toast(title, message, icon_path=icon_path)


def notify_update_installing(version, icon_path=None):
    """Inform the user that the app is closing briefly to install an update."""
    clean_version = str(version or "").strip().lstrip("vV")
    label = f"v{clean_version}" if clean_version else "die neue Version"
    return _send_windows_toast(
        "Stud.IPSync · Update wird installiert",
        f"Update auf {label} läuft – die App startet gleich automatisch neu.",
        icon_path=icon_path,
    )
