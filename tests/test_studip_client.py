import unittest
from unittest.mock import Mock

from studipsync.studip_client import BASE_URL, StudIPClient


class DownloadFileTests(unittest.TestCase):
    def test_requests_binary_content_and_returns_response_bytes(self):
        client = StudIPClient("user", "password")
        client.session = Mock()
        response = Mock()
        response.content = b"%PDF-1.7\nexample"
        client.session.get.return_value = response
        file_ref = {"meta": {"download-url": "/sendfile.php?file_id=123"}}

        content = client.download_file(file_ref)

        client.session.get.assert_called_once_with(
            f"{BASE_URL}/sendfile.php?file_id=123",
            headers={"Accept": "*/*"},
            timeout=60,
        )
        response.raise_for_status.assert_called_once_with()
        self.assertEqual(content, b"%PDF-1.7\nexample")


if __name__ == "__main__":
    unittest.main()
