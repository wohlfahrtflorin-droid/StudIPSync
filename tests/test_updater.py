import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from studipsync.updater import (
    check_for_update,
    download_and_launch_installer,
    is_newer_version,
    parse_version,
    select_windows_installer_asset,
)


class VersionParsingTests(unittest.TestCase):
    def test_parses_standard_and_prefixed_versions(self):
        self.assertEqual(parse_version("v1.1.0"), (1, 1, 0))
        self.assertEqual(parse_version("v.1.0.1"), (1, 0, 1))
        self.assertEqual(parse_version("2.0"), (2, 0))

    def test_compares_versions_accurately(self):
        self.assertTrue(is_newer_version("v1.2.0", "1.1.0"))
        self.assertTrue(is_newer_version("1.1.1", "1.1"))
        self.assertFalse(is_newer_version("v1.1.0", "1.1.0"))
        self.assertFalse(is_newer_version("v1.0.9", "1.1.0"))


class AssetSelectionTests(unittest.TestCase):
    def test_prefers_setup_exe_over_plain_exe(self):
        assets = [
            {"name": "StudIPSync.exe", "browser_download_url": "https://example.com/app.exe"},
            {
                "name": "StudIPSync-Setup-1.2.0.exe",
                "browser_download_url": "https://example.com/setup.exe",
            },
        ]
        chosen = select_windows_installer_asset(assets)
        self.assertEqual(chosen["name"], "StudIPSync-Setup-1.2.0.exe")
        self.assertEqual(chosen["download_url"], "https://example.com/setup.exe")


class CheckForUpdateTests(unittest.TestCase):
    @patch("studipsync.updater.requests.get")
    def test_returns_update_info_when_newer_release_exists(self, mock_get):
        response = MagicMock()
        response.json.return_value = {
            "tag_name": "v1.2.0",
            "html_url": "https://github.com/wohlfahrtflorin-droid/StudIPSync/releases/tag/v1.2.0",
            "assets": [
                {
                    "name": "StudIPSync-Setup-1.2.0.exe",
                    "browser_download_url": "https://github.com/example/StudIPSync-Setup-1.2.0.exe",
                }
            ],
        }
        mock_get.return_value = response

        update = check_for_update("1.1.0")
        self.assertIsNotNone(update)
        self.assertEqual(update["version"], "1.2.0")
        self.assertEqual(update["installer_name"], "StudIPSync-Setup-1.2.0.exe")

    @patch("studipsync.updater.requests.get")
    def test_returns_none_when_already_up_to_date(self, mock_get):
        response = MagicMock()
        response.json.return_value = {"tag_name": "v1.1.0", "assets": []}
        mock_get.return_value = response

        self.assertIsNone(check_for_update("1.1.0"))


class DownloadAndLaunchInstallerTests(unittest.TestCase):
    @patch("studipsync.updater.subprocess.Popen")
    @patch("studipsync.updater.requests.get")
    def test_downloads_installer_and_launches_on_windows(self, mock_get, mock_popen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = [b"MZ", b"setup-bytes"]
        mock_get.return_value = response

        with tempfile.TemporaryDirectory() as tmp:
            with patch("studipsync.updater.sys.platform", "win32"):
                path = download_and_launch_installer(
                    "https://example.com/StudIPSync-Setup-1.2.0.exe",
                    "StudIPSync-Setup-1.2.0.exe",
                    download_dir=tmp,
                )

            self.assertEqual(path, Path(tmp) / "StudIPSync-Setup-1.2.0.exe")
            self.assertEqual(path.read_bytes(), b"MZsetup-bytes")
            mock_popen.assert_called_once_with([str(path)], close_fds=True)

    @patch("studipsync.updater.subprocess.Popen")
    @patch("studipsync.updater.requests.get")
    def test_launches_installer_silently_via_exit_waiter(self, mock_get, mock_popen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = [b"MZ"]
        mock_get.return_value = response

        with tempfile.TemporaryDirectory() as tmp:
            with patch("studipsync.updater.sys.platform", "win32"):
                path = download_and_launch_installer(
                    "https://example.com/StudIPSync-Setup-1.7.exe",
                    "StudIPSync-Setup-1.7.exe",
                    download_dir=tmp,
                    silent=True,
                )

            mock_popen.assert_called_once()
            cmd = mock_popen.call_args.args[0]
            self.assertEqual(cmd[0], "powershell.exe")
            self.assertIn("Get-Process -Name 'StudIPSync'", cmd[-1])
            self.assertIn(str(path), cmd[-1])
            self.assertIn("/SILENT", cmd[-1])
            self.assertIn("/FORCECLOSEAPPLICATIONS", cmd[-1])
            self.assertIn("-Wait", cmd[-1])
            self.assertIn("Start-Process -FilePath $relaunch", cmd[-1])

    @patch("studipsync.updater.subprocess.Popen")
    @patch("studipsync.updater.requests.get")
    def test_silent_handoff_uses_explicit_relaunch_path(self, mock_get, mock_popen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = [b"MZ"]
        mock_get.return_value = response

        with tempfile.TemporaryDirectory() as tmp:
            with patch("studipsync.updater.sys.platform", "win32"):
                download_and_launch_installer(
                    "https://example.com/StudIPSync-Setup-1.9.exe",
                    "StudIPSync-Setup-1.9.exe",
                    download_dir=tmp,
                    silent=True,
                    relaunch_path=r"C:\Custom\StudIPSync.exe",
                )

            cmd = mock_popen.call_args.args[0]
            self.assertIn(r"C:\Custom\StudIPSync.exe", cmd[-1])


if __name__ == "__main__":
    unittest.main()
