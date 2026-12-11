import unittest

from studipsync.drive_client import DriveClient


class FakeRequest:
    def __init__(self, response):
        self.response = response

    def execute(self):
        return self.response


class FakeFilesResource:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.list_parameters = []

    def list(self, **parameters):
        self.list_parameters.append(parameters)
        return FakeRequest(next(self.responses))


class FakeDriveService:
    def __init__(self, files_resource):
        self.files_resource = files_resource

    def files(self):
        return self.files_resource


class ListCourseFilesTests(unittest.TestCase):
    def test_reads_all_pages_and_excludes_subfolders(self):
        files_resource = FakeFilesResource(
            [
                {
                    "files": [
                        {"id": "file-1", "name": "lecture.pdf", "mimeType": "application/pdf"},
                        {
                            "id": "folder-1",
                            "name": "Subfolder",
                            "mimeType": "application/vnd.google-apps.folder",
                        },
                    ],
                    "nextPageToken": "next-page",
                },
                {
                    "files": [
                        {"id": "file-2", "name": "slides.pdf", "mimeType": "application/pdf"}
                    ]
                },
            ]
        )
        client = DriveClient.__new__(DriveClient)
        client.drive = FakeDriveService(files_resource)

        result = client.list_course_files("course-folder")

        self.assertEqual([item["id"] for item in result], ["file-1", "file-2"])
        self.assertNotIn("pageToken", files_resource.list_parameters[0])
        self.assertEqual(
            files_resource.list_parameters[1]["pageToken"],
            "next-page",
        )


if __name__ == "__main__":
    unittest.main()
