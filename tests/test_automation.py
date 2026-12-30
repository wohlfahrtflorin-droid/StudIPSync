import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import studipsync.app as app_module
from studipsync.notifications import (
    build_new_files_notification,
    build_toast_powershell_script,
    notify_new_files,
)
from studipsync.task_scheduler import daily_task_state, daily_task_time


class RuntimeCommandTests(unittest.TestCase):
    def test_prefers_pythonw_on_windows_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp)
            python_exe = scripts / "python.exe"
            pythonw_exe = scripts / "pythonw.exe"
            python_exe.write_text("", encoding="utf-8")
            pythonw_exe.write_text("", encoding="utf-8")

            with (
                patch.object(app_module.sys, "executable", str(python_exe)),
                patch.object(app_module.sys, "platform", "win32"),
                patch.object(app_module.sys, "frozen", False, create=True),
            ):
                executable, script = app_module.runtime_command()

            self.assertEqual(executable, str(pythonw_exe))
            self.assertTrue(script.endswith("run_app.py"))

    def test_falls_back_to_python_when_pythonw_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            python_exe = Path(tmp) / "python.exe"
            python_exe.write_text("", encoding="utf-8")

            with (
                patch.object(app_module.sys, "executable", str(python_exe)),
                patch.object(app_module.sys, "platform", "win32"),
                patch.object(app_module.sys, "frozen", False, create=True),
            ):
                executable, _ = app_module.runtime_command()

            self.assertEqual(executable, str(python_exe))


class SchedulerTimeTests(unittest.TestCase):
    @patch("studipsync.task_scheduler._run_schtasks")
    def test_parses_enabled_task_and_time(self, run_schtasks):
        run_schtasks.return_value.returncode = 0
        run_schtasks.return_value.stdout = (
            '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
            "<Triggers><CalendarTrigger>"
            "<StartBoundary>2026-01-01T09:45:00</StartBoundary>"
            "<Enabled>true</Enabled>"
            "</CalendarTrigger></Triggers>"
            "<Settings><Enabled>true</Enabled></Settings>"
            "</Task>"
        )

        self.assertEqual(daily_task_state(), (True, "09:45"))
        self.assertEqual(daily_task_time(), "09:45")

    @patch("studipsync.task_scheduler._run_schtasks")
    def test_parses_disabled_task(self, run_schtasks):
        run_schtasks.return_value.returncode = 1
        run_schtasks.return_value.stdout = ""

        self.assertEqual(daily_task_state(), (False, None))
        self.assertIsNone(daily_task_time())


class NotificationTests(unittest.TestCase):
    def test_returns_none_when_no_new_files(self):
        self.assertIsNone(build_new_files_notification([]))

    def test_formats_single_file_notification(self):
        title, message = build_new_files_notification(
            [{"course_name": "Pathologie", "file_name": "Vorlesung_01.pdf"}]
        )
        self.assertEqual(title, "Stud.IPSync · 1 neue Datei")
        self.assertEqual(message, "Vorlesung_01.pdf (Pathologie)")

    def test_formats_multiple_files_notification_with_overflow(self):
        title, message = build_new_files_notification(
            [
                {"course_name": "A", "file_name": "eins.pdf"},
                {"course_name": "A", "file_name": "zwei.pdf"},
                {"course_name": "B", "file_name": "drei.pdf"},
                {"course_name": "B", "file_name": "vier.pdf"},
            ]
        )
        self.assertEqual(title, "Stud.IPSync · 4 neue Dateien")
        self.assertEqual(message, "eins.pdf, zwei.pdf, drei.pdf (+1 weitere)")

    def test_toast_script_escapes_xml_special_characters(self):
        script = build_toast_powershell_script(
            "Stud.IPSync & Co",
            "Skript <1>.pdf",
        )
        self.assertIn("Stud.IPSync &amp; Co", script)
        self.assertIn("Skript &lt;1&gt;.pdf", script)
        self.assertIn("ToastNotificationManager", script)

    @patch("studipsync.notifications.subprocess.run")
    def test_notify_new_files_skips_when_empty(self, run):
        self.assertFalse(notify_new_files([]))
        run.assert_not_called()

    @patch("studipsync.notifications.subprocess.run")
    def test_notify_new_files_runs_powershell_without_window(self, run):
        with patch("studipsync.notifications.sys.platform", "win32"):
            sent = notify_new_files([{"course_name": "Kurs", "file_name": "neu.pdf"}])

        self.assertTrue(sent)
        run.assert_called_once()
        self.assertEqual(
            run.call_args.kwargs["creationflags"],
            getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


class RunSyncNotificationTests(unittest.TestCase):
    def test_notifies_only_when_new_files_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_path = Path(tmp)
            with (
                patch("studipsync.app.data_dir", return_value=data_path),
                patch(
                    "studipsync.app.synchronize",
                    return_value=[{"course_name": "Kurs", "file_name": "neu.pdf"}],
                ),
                patch("studipsync.app.notify_new_files") as notify_mock,
            ):
                ok, _ = app_module.run_sync(lambda _msg: None, notify=True)

            self.assertTrue(ok)
            notify_mock.assert_called_once()

    def test_does_not_notify_when_no_new_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_path = Path(tmp)
            with (
                patch("studipsync.app.data_dir", return_value=data_path),
                patch("studipsync.app.synchronize", return_value=[]),
                patch("studipsync.app.notify_new_files") as notify_mock,
            ):
                ok, _ = app_module.run_sync(lambda _msg: None, notify=True)

            self.assertTrue(ok)
            notify_mock.assert_not_called()

    def test_does_not_notify_on_sync_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_path = Path(tmp)
            with (
                patch("studipsync.app.data_dir", return_value=data_path),
                patch("studipsync.app.synchronize", side_effect=RuntimeError("boom")),
                patch("studipsync.app.notify_new_files") as notify_mock,
            ):
                ok, _ = app_module.run_sync(lambda _msg: None, notify=True)

            self.assertFalse(ok)
            notify_mock.assert_not_called()


class PersistentLogAndHistoryTests(unittest.TestCase):
    def test_append_log_trims_and_reads_recent_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(app_module, "MAX_LOG_LINES", 5):
                for idx in range(8):
                    app_module.append_log(directory, f"Zeile {idx}")

            lines = (directory / "sync.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 5)
            self.assertTrue(lines[0].endswith("Zeile 3"))
            self.assertTrue(lines[-1].endswith("Zeile 7"))
            self.assertIn("Zeile 7", app_module.read_log_text(directory, max_lines=2))

    def test_new_files_by_date_combines_state_and_log_without_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "sync_state.json").write_text(
                json.dumps(
                    {
                        "c1:f1": {
                            "file_name": "Skript_1.pdf",
                            "synced_at": "2026-12-29 08:05:00",
                        },
                        "c1:f2": {
                            "file_name": "Skript_2.pdf",
                            "synced_at": "2026-12-28 08:00:00",
                        },
                    }
                ),
                encoding="utf-8",
            )
            (directory / "sync.log").write_text(
                "2026-12-29 08:05:00    Neu: Skript_1.pdf\n"
                "2026-12-27 08:00:00    Neu: Alt.pdf\n",
                encoding="utf-8",
            )

            grouped = app_module.new_files_by_date(directory)
            self.assertEqual([name for _, name in grouped["2026-12-29"]], ["Skript_1.pdf"])
            self.assertEqual([name for _, name in grouped["2026-12-28"]], ["Skript_2.pdf"])
            self.assertEqual([name for _, name in grouped["2026-12-27"]], ["Alt.pdf"])


if __name__ == "__main__":
    unittest.main()
