from datetime import datetime
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import requests

from studipsync.config import (
    friendly_sync_error,
    is_vpn_required_response,
    new_files_detailed_by_date,
    sync_summary_stats,
)
from studipsync.studip_client import StudIPClient, check_studip_vpn_required


class SemesterResolutionTests(unittest.TestCase):
    def setUp(self):
        self.semesters = [
            {
                "id": "s1",
                "attributes": {
                    "title": "SoSe 2026",
                    "start": "2026-04-01T00:00:00+02:00",
                    "end": "2026-09-30T23:59:59+02:00",
                },
            },
            {
                "id": "s2",
                "attributes": {
                    "title": "WiSe 2026/27",
                    "start": "2026-10-01T00:00:00+02:00",
                    "end": "2027-03-31T23:59:59+02:00",
                },
            },
        ]

    def test_auto_selects_active_semester_for_current_date(self):
        resolved = StudIPClient.resolve_semester(
            self.semesters,
            "auto",
            now=datetime(2026, 12, 29, 12, 0),
        )
        self.assertEqual(resolved["title"], "WiSe 2026/27")

    def test_explicit_semester_title_is_respected(self):
        resolved = StudIPClient.resolve_semester(
            self.semesters,
            "SoSe 2026",
            now=datetime(2026, 12, 29, 12, 0),
        )
        self.assertEqual(resolved["title"], "SoSe 2026")


class FriendlyErrorAndStatsTests(unittest.TestCase):
    def test_turns_503_into_clear_german_message(self):
        response = Mock(status_code=503)
        error = requests.HTTPError("503 Server Error", response=response)
        message = friendly_sync_error(error)
        self.assertIn("503", message)
        self.assertIn("Wartung", message)

    def test_detects_vpn_notice_in_503_response(self):
        response = requests.Response()
        response.status_code = 503
        response._content = (
            b"<html><body>Stud.IP ist derzeit nur ueber das MLU-VPN erreichbar.</body></html>"
        )
        self.assertTrue(is_vpn_required_response(response))
        error = requests.HTTPError("503 Server Error", response=response)
        message = friendly_sync_error(error)
        self.assertIn("MLU-VPN", message)

    def test_check_studip_vpn_required_handles_network_errors(self):
        with unittest.mock.patch(
            "studipsync.studip_client.requests.get",
            side_effect=requests.ConnectionError("offline"),
        ):
            self.assertFalse(check_studip_vpn_required())

    def test_computes_dashboard_summary_stats_and_course_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "sync_state.json").write_text(
                json.dumps(
                    {
                        "c1:f1": {
                            "course_name": "Pathologie",
                            "file_name": "VL01.pdf",
                            "synced_at": "2026-12-29 08:10:00",
                        },
                        "c2:f2": {
                            "course_name": "Pharmakologie",
                            "file_name": "VL02.pdf",
                            "synced_at": "2026-12-29 08:12:00",
                        },
                    }
                ),
                encoding="utf-8",
            )
            (directory / "sync.log").write_text(
                "2026-12-29 08:12:30  Synchronisation abgeschlossen. Richtung: Stud.IP -> Google Drive\n",
                encoding="utf-8",
            )

            stats = sync_summary_stats(directory)
            self.assertEqual(stats["total_files"], 2)
            self.assertEqual(stats["last_sync"], "29.12.2026 · 08:12")

            detailed = new_files_detailed_by_date(directory)
            self.assertEqual(
                [(name, course) for _, name, course in detailed["2026-12-29"]],
                [("VL02.pdf", "Pharmakologie"), ("VL01.pdf", "Pathologie")],
            )


if __name__ == "__main__":
    unittest.main()
