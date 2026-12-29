import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values

import studipsync.app as app_module
from studipsync.local_target import LocalFolderTarget
from studipsync.sync import synchronize


class FakeStudIPClient:
    def __init__(self, _username, _password):
        pass

    def current_user(self):
        return {"id": "user-1"}

    def semester_courses(self, _user_id, _semester):
        return [("course-1", "Biochemie: Seminar")]

    def file_refs(self, _course_id):
        return [
            {
                "id": "file-1",
                "attributes": {
                    "name": "Skript 1.pdf",
                    "mime-type": "application/pdf",
                    "is-downloadable": True,
                    "chdate": "2026-12-20",
                },
            }
        ]

    def download_file(self, _file_ref):
        return b"%PDF-1.7-local"


class LocalFolderTargetTests(unittest.TestCase):
    def test_copies_files_and_avoids_overwriting_existing_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dest"
            source = Path(tmp) / "src.pdf"
            source.write_bytes(b"hello")

            target = LocalFolderTarget(root)
            course_dir = target.ensure_course_folder("Mathe: I")
            first = target.upload(source, "Skript.pdf", "application/pdf", course_dir)
            second = target.upload(source, "Skript.pdf", "application/pdf", course_dir)

            self.assertEqual(Path(first).name, "Skript.pdf")
            self.assertEqual(Path(second).name, "Skript (2).pdf")
            listed = [item["name"] for item in target.list_course_files(course_dir)]
            self.assertEqual(listed, ["Skript (2).pdf", "Skript.pdf"])


class LocalSyncIntegrationTests(unittest.TestCase):
    def test_synchronize_writes_to_local_folder_without_drive_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "app"
            project_dir.mkdir()
            local_dest = Path(tmp) / "StudIP-Dateien"
            logs = []

            with (
                patch.dict(
                    os.environ,
                    {
                        "STUDIP_USER": "student",
                        "STUDIP_PASSWORD": "secret",
                        "SYNC_TARGET": "local",
                        "LOCAL_ROOT_FOLDER": str(local_dest),
                    },
                    clear=False,
                ),
                patch("studipsync.sync.StudIPClient", FakeStudIPClient),
                patch("studipsync.sync.DriveClient") as drive_cls,
                patch("studipsync.sync.load_dotenv"),
            ):
                new_files = synchronize(project_dir, log=logs.append)
                second_run = synchronize(project_dir, log=logs.append)

            drive_cls.assert_not_called()
            self.assertEqual(
                new_files,
                [{"course_name": "Biochemie: Seminar", "file_name": "Skript 1.pdf"}],
            )
            self.assertEqual(second_run, [])
            saved_file = local_dest / "Biochemie_ Seminar" / "Skript 1.pdf"
            self.assertTrue(saved_file.is_file())
            self.assertEqual(saved_file.read_bytes(), b"%PDF-1.7-local")

    def test_save_configuration_for_local_target_does_not_require_google_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_path = Path(tmp)
            with (
                patch("studipsync.app.data_dir", return_value=data_path),
                patch("studipsync.app.bundled_credentials_path", return_value=None),
            ):
                app_module.save_configuration(
                    "alice",
                    "secret",
                    sync_target="local",
                    local_folder=r"C:\StudIP",
                )

            values = dotenv_values(data_path / ".env")
            self.assertEqual(values["SYNC_TARGET"], "local")
            self.assertEqual(values["LOCAL_ROOT_FOLDER"], r"C:\StudIP")


if __name__ == "__main__":
    unittest.main()
