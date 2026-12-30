import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from dotenv import dotenv_values

import studipsync.app as app_module
from studipsync.app import COLORS, StudIPSyncApp


class StudIPAutoLoginTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()
        self.credentials = self.root / "credentials.json"
        self.credentials.write_text('{"installed": {}}', encoding="utf-8")

        self.patches = [
            patch("studipsync.app.data_dir", return_value=self.data_dir),
            patch(
                "studipsync.app.bundled_credentials_path",
                return_value=self.credentials,
            ),
            patch("studipsync.app.daily_task_state", return_value=(False, None)),
            patch("studipsync.app.check_for_update", return_value=None),
            patch("studipsync.app.check_studip_vpn_required", return_value=False),
            patch.object(app_module, "STUDIP_AUTO_CHECK_DELAY_MS", 30),
        ]
        for active_patch in self.patches:
            active_patch.start()

        self.app = StudIPSyncApp()
        self.app.withdraw()
        self.app.update()

    def tearDown(self):
        try:
            self.app.destroy()
        except Exception:
            pass
        for active_patch in reversed(self.patches):
            active_patch.stop()
        self.temp_dir.cleanup()

    def _pump_until(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.update()
            if predicate():
                return True
            time.sleep(0.01)
        self.app.update()
        return predicate()

    def test_auto_check_and_auto_save_on_valid_credentials(self):
        self.app.folder_id = "folder-123"
        self.app.folder_name = "Uni"
        self.app._show_page("account")
        checked = []

        def fake_verify(username, password):
            checked.append((username, password))
            return {"id": "u1"}

        with patch.object(self.app, "_verify_studip_login", side_effect=fake_verify):
            self.app.studip_username_var.set("  alice  ")
            self.app.studip_password_var.set("secret-pw")

            done = self._pump_until(
                lambda: self.app.studip_status_label.cget("text")
                == "Verbunden & gespeichert"
            )

        self.assertTrue(done)
        self.assertEqual(checked, [("alice", "secret-pw")])
        self.assertEqual(self.app.username, "alice")
        self.assertEqual(self.app.password, "secret-pw")
        self.assertEqual(
            self.app.studip_status_label.cget("text_color"), COLORS["green"]
        )
        self.assertEqual(self.app.studip_status_detail_label.cget("text"), "")

        saved = dotenv_values(self.data_dir / ".env")
        self.assertEqual(saved["STUDIP_USER"], "alice")
        self.assertEqual(saved["STUDIP_PASSWORD"], "secret-pw")
        self.assertEqual(saved["DRIVE_ROOT_FOLDER_ID"], "folder-123")
        self.assertEqual(saved["DRIVE_ROOT_FOLDER_NAME"], "Uni")

    def test_invalid_credentials_show_inline_error_and_preserve_saved_config(self):
        (self.data_dir / ".env").write_text(
            'STUDIP_USER="alice"\n'
            'STUDIP_PASSWORD="good-pw"\n'
            'DRIVE_ROOT_FOLDER_ID="folder-1"\n'
            'DRIVE_ROOT_FOLDER_NAME="Kurse"\n',
            encoding="utf-8",
        )
        self.app._load_configuration()
        self.app.update()

        response = requests.Response()
        response.status_code = 401
        auth_error = requests.HTTPError(response=response)

        with patch.object(
            self.app, "_verify_studip_login", side_effect=auth_error
        ):
            self.app.studip_password_var.set("wrong-pw")
            done = self._pump_until(
                lambda: self.app.studip_status_label.cget("text")
                == "Anmeldung fehlgeschlagen"
            )

        self.assertTrue(done)
        self.assertEqual(
            self.app.studip_status_label.cget("text_color"), COLORS["red"]
        )
        self.assertIn(
            "abgelehnt", self.app.studip_status_detail_label.cget("text")
        )
        self.assertEqual(self.app.username, "alice")
        self.assertEqual(self.app.password, "good-pw")
        saved = dotenv_values(self.data_dir / ".env")
        self.assertEqual(saved["STUDIP_PASSWORD"], "good-pw")

    def test_stale_check_result_is_ignored_when_user_continues_typing(self):
        self.app._show_page("account")
        self.app.studip_username_var.set("alice")
        self.app.studip_password_var.set("old-pw")
        self.app._cancel_studip_auto_check()
        generation = self.app._studip_check_generation

        self.app.studip_password_var.set("new-pw")
        self.app._cancel_studip_auto_check()

        # Simulate stale result arriving for the previous generation/password.
        self.app._on_studip_check_result(generation, "alice", "old-pw", None)

        self.assertNotEqual(self.app.password, "old-pw")
        self.assertNotEqual(self.app._verified_studip_credentials, ("alice", "old-pw"))

    def test_hidden_banners_and_progress_stay_ungridded_for_hidpi_scaling(self):
        self.assertEqual(self.app.update_banner.winfo_manager(), "")
        self.assertIsNone(self.app.update_banner._last_geometry_manager_call)
        self.assertEqual(self.app.vpn_banner.winfo_manager(), "")
        self.assertIsNone(self.app.vpn_banner._last_geometry_manager_call)
        self.assertEqual(self.app.progress_frame.winfo_manager(), "")
        self.assertIsNone(self.app.progress_frame._last_geometry_manager_call)

    def test_vpn_banner_toggles_visibility_and_clears_geometry_call(self):
        self.app._set_vpn_banner_visible(True)
        self.assertEqual(self.app.vpn_banner.winfo_manager(), "grid")
        self.app._set_vpn_banner_visible(False)
        self.assertEqual(self.app.vpn_banner.winfo_manager(), "")
        self.assertIsNone(self.app.vpn_banner._last_geometry_manager_call)

    def test_automatik_power_button_color_reflects_schedule_state(self):
        self.app._set_schedule_state(True, "09:00")
        self.assertEqual(self.app.schedule_toggle.cget("fg_color"), COLORS["green"])
        self.assertEqual(self.app.time_entry.get(), "09:00")
        self.app._set_schedule_state(False)
        self.assertEqual(self.app.schedule_toggle.cget("fg_color"), COLORS["red"])

    def test_toggle_schedule_runs_asynchronously_without_blocking(self):
        self.app._set_schedule_state(False)
        self.app.username = "alice"
        self.app.password = "secret"
        self.app.folder_id = "folder-1"
        self.app.folder_name = "Uni"

        with (
            patch("studipsync.app.create_daily_task") as mock_create,
            patch("studipsync.app.delete_daily_task") as mock_delete,
            patch("studipsync.app.messagebox.showinfo"),
        ):
            self.app._toggle_schedule()
            done = self._pump_until(
                lambda: bool(self.app.schedule_enabled.get()) and not self.app._schedule_busy
            )
            self.assertTrue(done)
            mock_create.assert_called_once()

            self.app._toggle_schedule()
            done = self._pump_until(
                lambda: not bool(self.app.schedule_enabled.get()) and not self.app._schedule_busy
            )
            self.assertTrue(done)
            mock_delete.assert_called_once()

    def test_opening_account_page_auto_checks_saved_credentials(self):
        (self.data_dir / ".env").write_text(
            'STUDIP_USER="alice"\n'
            'STUDIP_PASSWORD="good-pw"\n'
            'DRIVE_ROOT_FOLDER_ID="folder-1"\n'
            'DRIVE_ROOT_FOLDER_NAME="Kurse"\n',
            encoding="utf-8",
        )
        self.app._load_configuration()
        self.assertEqual(self.app.studip_status_label.cget("text"), "Gespeichert")

        checked = []

        def fake_verify(username, password):
            checked.append((username, password))
            return {"id": "u1"}

        with patch.object(self.app, "_verify_studip_login", side_effect=fake_verify):
            self.app._show_page("account")
            done = self._pump_until(
                lambda: self.app.studip_status_label.cget("text")
                == "Verbunden & gespeichert"
            )

        self.assertTrue(done)
        self.assertEqual(checked, [("alice", "good-pw")])

    def test_incomplete_credentials_do_not_trigger_check(self):
        with patch.object(self.app, "_verify_studip_login") as mock_verify:
            self.app.studip_username_var.set("alice")
            self._pump_until(lambda: False, timeout=0.1)

        mock_verify.assert_not_called()
        self.assertEqual(
            self.app.studip_status_label.cget("text"),
            "Kennung und Passwort erforderlich",
        )

    def test_return_key_triggers_immediate_check(self):
        checked = []

        def fake_verify(username, password):
            checked.append((username, password))
            return {"id": "u1"}

        with patch.object(self.app, "_verify_studip_login", side_effect=fake_verify):
            self.app.studip_username_var.set("alice")
            self.app.studip_password_var.set("secret")
            self.app._on_studip_entry_submit()

            done = self._pump_until(
                lambda: self.app.studip_status_label.cget("text")
                == "Verbunden & gespeichert"
            )

        self.assertTrue(done)
        self.assertEqual(checked, [("alice", "secret")])

    def test_focus_out_flushes_pending_check_immediately(self):
        checked = []

        def fake_verify(username, password):
            checked.append((username, password))
            return {"id": "u1"}

        with patch.object(
            app_module, "STUDIP_AUTO_CHECK_DELAY_MS", 10_000
        ), patch.object(self.app, "_verify_studip_login", side_effect=fake_verify):
            self.app.studip_username_var.set("alice")
            self.app.studip_password_var.set("secret")
            self.assertIsNotNone(self.app._studip_check_after_id)

            self.app._on_studip_entry_focus_out()
            self.assertIsNone(self.app._studip_check_after_id)

            done = self._pump_until(
                lambda: self.app.studip_status_label.cget("text")
                == "Verbunden & gespeichert"
            )

        self.assertTrue(done)
        self.assertEqual(checked, [("alice", "secret")])

    def test_clear_user_data_resets_studip_status_and_verified_state(self):
        self.app._verified_studip_credentials = ("alice", "secret")
        self.app._set_studip_entries("alice", "secret")
        self.app._set_studip_status("Verbunden & gespeichert", COLORS["green"])

        with patch("studipsync.app.messagebox.askyesno", return_value=True), patch(
            "studipsync.app.messagebox.showinfo"
        ), patch("studipsync.app.delete_daily_task"):
            self.app._clear_user_data()

        self.assertEqual(self.app.studip_username_var.get(), "")
        self.assertEqual(self.app.studip_password_var.get(), "")
        self.assertEqual(self.app.studip_status_label.cget("text"), "")
        self.assertIsNone(self.app._verified_studip_credentials)
        self.assertIsNone(self.app._studip_check_after_id)

    def test_drive_picker_reuses_verified_studip_credentials(self):
        self.app._show_page("account")
        with patch.object(
            self.app, "_verify_studip_login", return_value={"id": "u1"}
        ) as mock_verify:
            self.app.studip_username_var.set("alice")
            self.app.studip_password_var.set("secret")
            self.assertTrue(
                self._pump_until(
                    lambda: self.app.studip_status_label.cget("text")
                    == "Verbunden & gespeichert"
                )
            )
            self.assertEqual(mock_verify.call_count, 1)

            with patch(
                "studipsync.app.pick_drive_folder",
                return_value=("folder-42", "Studium"),
            ):
                self.app._setup_choose_drive_folder()
                self.assertTrue(
                    self._pump_until(lambda: self.app.folder_id == "folder-42")
                )

            self.assertEqual(mock_verify.call_count, 1)
            self.assertEqual(self.app.folder_name, "Studium")


if __name__ == "__main__":
    unittest.main()
