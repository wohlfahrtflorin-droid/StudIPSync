"""Client für die Stud.IP-JSON-API.

Dieses Modul kennt nur Stud.IP. Es kümmert sich um Authentifizierung, Kurse,
Semester und Dateien, aber nicht um Google Drive oder den lokalen Status.
Dadurch kann der Stud.IP-Zugriff unabhängig getestet und erklärt werden.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import threading
import time

import requests

from .config import is_vpn_required_response

BASE_URL = "https://studip.uni-halle.de"
API_URL = f"{BASE_URL}/jsonapi.php/v1"
TARGET_SEMESTER = "WiSe 2026/27"


def check_studip_vpn_required(timeout=5):
    """Return True if Stud.IP currently responds with a VPN-required notice."""
    try:
        response = requests.get(BASE_URL, timeout=timeout)
    except requests.RequestException:
        return False
    return is_vpn_required_response(response)


class StudIPClient:
    """Stellt authentifizierte Lesezugriffe auf die Stud.IP-JSON-API bereit."""

    def __init__(self, username, password):
        """Erzeugt eine API-Sitzung mit HTTP Basic Auth."""
        self.session = requests.Session()
        self.session.auth = (username, password)
        # Dieser Header fordert die JSON:API-Repräsentation an. Ohne ihn kann
        # Stud.IP mit HTTP 406 (Not Acceptable) antworten.
        self.session.headers.update({"Accept": "application/vnd.api+json"})

    @staticmethod
    def _get_response(session, url, params=None, timeout=30):
        """Wiederholt vorübergehende Serverfehler begrenzt."""
        for attempt in range(3):
            response = session.get(url, params=params, timeout=timeout)
            if response.status_code < 500 or attempt == 2:
                response.raise_for_status()
                return response
            time.sleep(0.5 * (2**attempt))

    def get_json(self, url, params=None):
        """Sendet einen GET-Request und gibt die JSON-Nutzdaten zurück."""
        return self._get_response(self.session, url, params=params).json()

    def current_user(self):
        """Liefert die Daten des aktuell angemeldeten Stud.IP-Benutzers."""
        return self.get_json(f"{API_URL}/users/me")["data"]

    @staticmethod
    def resolve_semester(semester_data, semester_title=None, now=None):
        """Return target semester attributes, supporting 'auto' for current semester."""
        if not semester_data:
            raise ValueError("Stud.IP lieferte keine Semesterinformationen.")

        if semester_title and semester_title.lower() != "auto":
            for item in semester_data:
                if item["attributes"].get("title") == semester_title:
                    return item["attributes"]

        reference = now or datetime.now()
        parsed = []
        for item in semester_data:
            attrs = item["attributes"]
            try:
                start = datetime.fromisoformat(attrs["start"])
                end = datetime.fromisoformat(attrs["end"])
            except (KeyError, TypeError, ValueError):
                continue
            ref = reference.replace(tzinfo=start.tzinfo) if start.tzinfo else reference.replace(tzinfo=None)
            parsed.append((start, end, attrs))
            if start <= ref <= end:
                return attrs

        if parsed:
            ref = reference.replace(tzinfo=parsed[0][0].tzinfo) if parsed[0][0].tzinfo else reference.replace(tzinfo=None)
            started = [entry for entry in parsed if entry[0] <= ref]
            if started:
                started.sort(key=lambda entry: entry[0], reverse=True)
                return started[0][2]
            parsed.sort(key=lambda entry: entry[0])
            return parsed[0][2]

        return semester_data[0]["attributes"]

    def semester_courses(self, user_id, semester_title=TARGET_SEMESTER):
        """Liefert die eigenen Kurse, die ein bestimmtes Semester berühren.

        Die Kursmitgliedschaft liefert zunächst nur IDs. Für jede ID werden
        Start- und Endsemester geladen. Ein Kurs wird aufgenommen, wenn sein
        Zeitraum den Zeitraum des Zielsemesters überschneidet.
        """
        semester_data = self.get_json(
            f"{API_URL}/semesters",
            params={"page[limit]": 100},
        )["data"]
        semesters = {item["id"]: item["attributes"] for item in semester_data}
        target = self.resolve_semester(semester_data, semester_title)
        target_start = datetime.fromisoformat(target["start"])
        target_end = datetime.fromisoformat(target["end"])

        memberships = self.get_json(
            f"{API_URL}/users/{user_id}/course-memberships",
            params={"page[limit]": 100},
        )["data"]
        course_ids = [
            membership["relationships"]["course"]["data"]["id"]
            for membership in memberships
        ]

        thread_local = threading.local()

        def get_thread_session():
            session = getattr(thread_local, "session", None)
            if session is None:
                session = requests.Session()
                session.auth = self.session.auth
                session.headers.update({"Accept": "application/vnd.api+json"})
                thread_local.session = session
            return session

        def inspect_course(course_id):
            # requests.Session ist nicht für parallele Nutzung vorgesehen.
            # Jeder Worker-Thread behält aber eine eigene Keep-Alive-Sitzung.
            course_session = get_thread_session()
            data = self._get_response(
                course_session,
                f"{API_URL}/courses/{course_id}",
                timeout=30,
            )
            course = data.json()["data"]

            relationships = course["relationships"]
            start_data = relationships.get("start-semester", {}).get("data")
            end_data = relationships.get("end-semester", {}).get("data")
            if not start_data or not end_data:
                return None

            start_attributes = semesters.get(start_data["id"])
            end_attributes = semesters.get(end_data["id"])
            if not start_attributes or not end_attributes:
                return None

            course_start = datetime.fromisoformat(start_attributes["start"])
            course_end = datetime.fromisoformat(end_attributes["end"])
            if course_start <= target_end and course_end >= target_start:
                title = course["attributes"].get("title") or "(ohne Titel)"
                return course_id, title
            return None

        # Die Kursdetails können unabhängig voneinander gelesen werden.
        with ThreadPoolExecutor(max_workers=10) as executor:
            return [
                course
                for course in executor.map(inspect_course, course_ids)
                if course is not None
            ]

    def _file_refs_with_session(self, session, course_id):
        """Lädt alle Datei-Referenzen eines Kurses über eine gegebene Session."""
        file_refs = []
        offset = 0
        while True:
            payload = self._get_response(
                session,
                f"{API_URL}/courses/{course_id}/file-refs",
                params={"page[limit]": 100, "page[offset]": offset},
            ).json()
            page = payload.get("data", [])
            file_refs.extend(page)
            total = payload.get("meta", {}).get("page", {}).get("total")
            if not page or (total is not None and len(file_refs) >= total):
                return file_refs
            offset += len(page)

    def file_refs(self, course_id):
        """Lädt alle Datei-Referenzen eines Kurses, inklusive Pagination."""
        return self._file_refs_with_session(self.session, course_id)

    def file_refs_for_courses(self, course_ids, max_workers=6):
        """Lädt die Datei-Referenzen mehrerer Kurse parallel mit Keep-Alive-Sessions."""
        course_ids = list(course_ids)
        if len(course_ids) <= 1:
            return {cid: self.file_refs(cid) for cid in course_ids}

        thread_local = threading.local()

        def fetch(course_id):
            session = getattr(thread_local, "session", None)
            if session is None:
                session = requests.Session()
                session.auth = self.session.auth
                session.headers.update({"Accept": "application/vnd.api+json"})
                thread_local.session = session
            return course_id, self._file_refs_with_session(session, course_id)

        with ThreadPoolExecutor(max_workers=min(max_workers, len(course_ids))) as executor:
            return dict(executor.map(fetch, course_ids))

    def course_events(self, course_id):
        """Lädt alle Termine eines Kurses, inklusive Pagination."""
        events = []
        offset = 0
        while True:
            payload = self.get_json(
                f"{API_URL}/courses/{course_id}/events",
                params={"page[limit]": 100, "page[offset]": offset},
            )
            page = payload.get("data", [])
            events.extend(page)
            total = payload.get("meta", {}).get("page", {}).get("total")
            if not page or (total is not None and len(events) >= total):
                return events
            offset += len(page)

    def download_file(self, file_ref):
        """Lädt den Inhalt einer Stud.IP-Datei als Bytes herunter."""
        download_url = f"{API_URL}/file-refs/{file_ref['id']}/content"
        response = None
        for attempt in range(3):
            response = self.session.get(
                download_url,
                headers={"Accept": "*/*"},
                timeout=60,
            )
            status = response.status_code
            if not isinstance(status, int) or status < 500 or attempt == 2:
                response.raise_for_status()
                break
            time.sleep(0.5 * (2**attempt))
        content = response.content
        # Stud.IP may redirect expired/invalid sessions to its HTML login page
        # with HTTP 200. Never let that page be saved under the original name.
        attributes = file_ref.get("attributes", {})
        is_pdf = (
            "pdf" in attributes.get("mime-type", "").lower()
            or attributes.get("name", "").lower().endswith(".pdf")
        )
        if content.lstrip().lower().startswith((b"<!doctype html", b"<html")):
            raise ValueError("Stud.IP lieferte eine HTML-Seite statt einer Datei (Login erforderlich?).")
        if is_pdf and b"%PDF-" not in content[:1024]:
            raise ValueError("Stud.IP-Antwort ist keine gültige PDF-Datei.")
        return content
