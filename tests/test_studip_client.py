import unittest
from unittest.mock import Mock

from studipsync.studip_client import API_URL, StudIPClient


class DownloadFileTests(unittest.TestCase):
    def test_requests_binary_content_and_returns_response_bytes(self):
        client = StudIPClient("user", "password")
        client.session = Mock()
        response = Mock()
        response.content = b"%PDF-1.7\nexample"
        client.session.get.return_value = response
        file_ref = {
            "id": "123",
            "attributes": {"mime-type": "application/pdf", "name": "x.pdf"},
        }

        content = client.download_file(file_ref)

        client.session.get.assert_called_once_with(
            f"{API_URL}/file-refs/123/content",
            headers={"Accept": "*/*"},
            timeout=60,
        )
        response.raise_for_status.assert_called_once_with()
        self.assertEqual(content, b"%PDF-1.7\nexample")

    def test_rejects_html_login_page_instead_of_pdf(self):
        client = StudIPClient("user", "password")
        client.session = Mock()
        response = Mock()
        response.content = b"<!DOCTYPE html><title>Login</title>"
        client.session.get.return_value = response
        file_ref = {
            "id": "123",
            "attributes": {"mime-type": "application/pdf", "name": "x.pdf"},
        }

        with self.assertRaisesRegex(ValueError, "HTML-Seite"):
            client.download_file(file_ref)


if __name__ == "__main__":
    unittest.main()
