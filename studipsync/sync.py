"""Programmstart und Ablaufsteuerung für StudIPSync.

Die eigentliche Kommunikation ist in drei spezialisierte Module ausgelagert:

* ``studip_client.py`` liest Kurse und Dateien aus der Stud.IP-JSON-API.
* ``drive_client.py`` verwaltet Google-OAuth, Kursordner und Uploads.
* ``sync_state.py`` merkt sich erfolgreich synchronisierte Dateien.

Dieses Modul verbindet die drei Bausteine und legt die Synchronisationsrichtung
fest: ausschließlich von Stud.IP nach Google Drive.
"""

from datetime import datetime
import os
from pathlib import Path

from dotenv import load_dotenv

from .app_paths import PROJECT_DIR
from .drive_client import DriveClient
from .local_target import LocalFolderTarget
from .studip_client import StudIPClient, TARGET_SEMESTER
from .sync_paths import temp_path_for
from .sync_state import SyncState


def download_to_temp(studip, file_ref, course_name, project_dir=PROJECT_DIR):
    """Speichert eine Stud.IP-Datei im lokalen, kursbezogenen Zwischenspeicher.

    Die File-Ref-ID wird dem lokalen Namen vorangestellt. So können zwei
    gleichnamige Dateien aus verschiedenen Stud.IP-Unterordnern gleichzeitig
    gespeichert werden, ohne sich gegenseitig zu überschreiben.
    """
    attributes = file_ref["attributes"]
    local_name = f"{file_ref['id']}_{attributes['name']}"
    local_path = Path(
        temp_path_for(
            course_name,
            local_name,
            temp_root=str(project_dir / "temp"),
        )
    )
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_bytes(studip.download_file(file_ref))
    return local_path


def synchronize(project_dir=PROJECT_DIR, log=print, progress=None):
    """Führt eine vollständige, einseitige Synchronisationsrunde aus.

    Für jede neue Stud.IP-Datei gilt die Reihenfolge:

    1. Datei-Referenzen aus Stud.IP lesen.
    2. Datei nach ``temp/`` herunterladen.
    3. Datei in den passenden Google-Drive-Kursordner hochladen.
    4. Erst nach einem erfolgreichen Upload den Status speichern.

    Es gibt absichtlich keinen Zugriff, der Dateien im Drive löscht oder nach
    Stud.IP zurückschreibt.
    """
    project_dir = Path(project_dir)
    load_dotenv(project_dir / ".env", override=True)
    username = os.environ["STUDIP_USER"]
    password = os.environ["STUDIP_PASSWORD"]
    sync_target = (os.environ.get("SYNC_TARGET") or "drive").strip().lower()
    if sync_target not in ("drive", "local"):
        sync_target = "drive"

    studip = StudIPClient(username, password)
    if progress:
        progress(0, 0, "Verbinde mit Stud.IP …")
    user = studip.current_user()
    semester_setting = (os.environ.get("STUDIP_SEMESTER") or "auto").strip()
    courses = studip.semester_courses(user["id"], semester_setting)
    semester_label = (
        "aktuellen Semester"
        if semester_setting.lower() == "auto"
        else semester_setting
    )
    log(f"{len(courses)} Kurse im {semester_label} gefunden.")

    if sync_target == "local":
        local_root = (os.environ.get("LOCAL_ROOT_FOLDER") or "").strip()
        if not local_root:
            raise ValueError("Kein lokaler Zielordner konfiguriert.")
        drive = LocalFolderTarget(local_root)
        target_label = "Lokaler Ordner"
    else:
        root_folder_id = os.environ["DRIVE_ROOT_FOLDER_ID"]
        drive = DriveClient(project_dir, root_folder_id)
        target_label = "Google Drive"
    state = SyncState(project_dir / "sync_state.json")
    new_files = []

    total_courses = len(courses)
    if total_courses > 1 and hasattr(studip, "file_refs_for_courses"):
        if progress:
            progress(0, total_courses, f"Lade Dateilisten für {total_courses} Kurse …")
        prefetched_refs = studip.file_refs_for_courses(
            [course_id for course_id, _ in courses]
        )
    else:
        prefetched_refs = None

    for course_index, (course_id, course_name) in enumerate(courses, start=1):
        if progress:
            progress(course_index, total_courses, f"Prüfe Kurs {course_index}/{total_courses}: {course_name}")
        log(f"Kurs: {course_name}")
        drive_folder_id = drive.ensure_course_folder(course_name)
        drive_files = drive.list_course_files(drive_folder_id)
        drive_file_ids = {item["id"] for item in drive_files}
        claimed_drive_file_ids = set()
        present_state_keys = set()
        raw_refs = (
            prefetched_refs[course_id]
            if prefetched_refs is not None
            else studip.file_refs(course_id)
        )
        file_refs = [
            file_ref
            for file_ref in raw_refs
            if file_ref["attributes"].get("is-downloadable", True)
        ]

        for file_ref in file_refs:
            state_key = f"{course_id}:{file_ref['id']}"
            state_entry = state.entries.get(state_key, {})
            drive_file_id = state_entry.get("drive_file_id")
            if drive_file_id in drive_file_ids and drive_file_id not in claimed_drive_file_ids:
                claimed_drive_file_ids.add(drive_file_id)
                present_state_keys.add(state_key)

        for file_ref in file_refs:
            attributes = file_ref["attributes"]
            # Die Kombination aus Kurs-ID und File-Ref-ID bleibt stabil, auch
            # wenn sich der sichtbare Dateiname in Stud.IP ändert.
            state_key = f"{course_id}:{file_ref['id']}"
            if state_key in present_state_keys:
                continue

            existing_file = next(
                (
                    item
                    for item in drive_files
                    if item["id"] not in claimed_drive_file_ids
                    and item.get("name") == attributes["name"]
                ),
                None,
            )
            if existing_file:
                claimed_drive_file_ids.add(existing_file["id"])
                state.remember(
                    state_key,
                    {
                        "course_id": course_id,
                        "course_name": course_name,
                        "file_ref_id": file_ref["id"],
                        "file_name": attributes["name"],
                        "drive_file_id": existing_file["id"],
                        "studip_changed": attributes.get("chdate"),
                    },
                )
                exists_label = (
                    "Bereits im Zielordner"
                    if sync_target == "local"
                    else "Bereits in Drive"
                )
                log(f"  {exists_label}: {attributes['name']}")
                continue

            local_path = download_to_temp(studip, file_ref, course_name, project_dir)
            drive_file_id = drive.upload(
                str(local_path),
                attributes["name"],
                attributes.get("mime-type", "application/octet-stream"),
                drive_folder_id,
            )
            claimed_drive_file_ids.add(drive_file_id)

            # Der Status wird erst hier gespeichert. Bei einem Fehler vorher
            # wird die Datei beim nächsten täglichen Lauf erneut versucht.
            state.remember(
                state_key,
                {
                    "course_id": course_id,
                    "course_name": course_name,
                    "file_ref_id": file_ref["id"],
                    "file_name": attributes["name"],
                    "drive_file_id": drive_file_id,
                    "studip_changed": attributes.get("chdate"),
                    "synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            new_files.append(
                {
                    "course_name": course_name,
                    "file_name": attributes["name"],
                }
            )
            log(f"  Neu: {attributes['name']}")

    log(f"Synchronisation abgeschlossen. Richtung: Stud.IP -> {target_label}")
    return new_files


if __name__ == "__main__":
    synchronize()
