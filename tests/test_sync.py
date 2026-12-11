import os
import tempfile
import unittest
from unittest.mock import patch

from studipsync.sync import synchronize


class FakeStudIPClient:
    def __init__(self, _username, _password):
        pass

    def current_user(self):
        return {"id": "user-1"}

    def semester_courses(self, _user_id, _semester):
        return [("course-1", "Course")]

    def file_refs(self, _course_id):
        return [
            {
                "id": "file-1",
                "attributes": {
                    "name": "lecture.pdf",
                    "mime-type": "application/pdf",
                    "is-downloadable": True,
                    "chdate": "2026-12-01",
                },
            }
        ]

    def download_file(self, _file_ref):
        return b"%PDF-1.7"


class FakeDriveClient:
    def __init__(self, _project_dir, _root_folder_id):
        self.files = []
        self.uploads = []

    def ensure_course_folder(self, _course_name):
        return "course-folder"

    def list_course_files(self, _folder_id):
        return list(self.files)

    def upload(self, local_path, filename, _mime_type, _parent_id):
        with open(local_path, "rb") as file:
            self.uploads.append((filename, file.read()))
        drive_file_id = f"drive-file-{len(self.uploads)}"
        self.files.append({"id": drive_file_id, "name": filename})
        return drive_file_id


class SynchronizeDriveReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.project_dir = self.temporary_directory.name
        self.drive = FakeDriveClient(self.project_dir, "root-folder")
        self.log_messages = []
        self.environment = patch.dict(
            os.environ,
            {
                "STUDIP_USER": "student",
                "STUDIP_PASSWORD": "password",
                "DRIVE_ROOT_FOLDER_ID": "root-folder",
            },
        )
        self.environment.start()
        self.patches = [
            patch("studipsync.sync.StudIPClient", FakeStudIPClient),
            patch("studipsync.sync.DriveClient", return_value=self.drive),
            patch("studipsync.sync.load_dotenv"),
        ]
        for active_patch in self.patches:
            active_patch.start()
        self.addCleanup(self.temporary_directory.cleanup)
        self.addCleanup(self.environment.stop)
        for active_patch in self.patches:
            self.addCleanup(active_patch.stop)

    def test_reuploads_previously_synced_file_missing_from_current_folder(self):
        from studipsync.sync_state import SyncState

        SyncState(
            os.path.join(self.project_dir, "sync_state.json")
        ).remember(
            "course-1:file-1",
            {
                "course_id": "course-1",
                "course_name": "Course",
                "file_ref_id": "file-1",
                "file_name": "lecture.pdf",
                "drive_file_id": "old-folder-file",
                "studip_changed": "2026-12-01",
            },
        )

        synchronize(self.project_dir, log=self.log_messages.append)

        self.assertEqual(self.drive.uploads, [("lecture.pdf", b"%PDF-1.7")])
        state = SyncState(os.path.join(self.project_dir, "sync_state.json"))
        self.assertEqual(
            state.entries["course-1:file-1"]["drive_file_id"],
            "drive-file-1",
        )

    def test_does_not_duplicate_file_already_in_current_folder(self):
        from studipsync.sync_state import SyncState

        self.drive.files.append({"id": "current-folder-file", "name": "lecture.pdf"})
        SyncState(
            os.path.join(self.project_dir, "sync_state.json")
        ).remember(
            "course-1:file-1",
            {
                "course_id": "course-1",
                "course_name": "Course",
                "file_ref_id": "file-1",
                "file_name": "lecture.pdf",
                "drive_file_id": "old-folder-file",
                "studip_changed": "2026-12-01",
            },
        )

        synchronize(self.project_dir, log=self.log_messages.append)

        self.assertEqual(self.drive.uploads, [])
        state = SyncState(os.path.join(self.project_dir, "sync_state.json"))
        self.assertEqual(
            state.entries["course-1:file-1"]["drive_file_id"],
            "current-folder-file",
        )


if __name__ == "__main__":
    unittest.main()
