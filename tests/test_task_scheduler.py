import subprocess
import unittest
from unittest.mock import patch

from studipsync.task_scheduler import (
    _run_powershell,
    _run_schtasks,
    build_task_xml,
    create_task_script,
    daily_task_is_enabled,
    daily_task_state,
)

SAMPLE_ENABLED_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2026-01-01T08:15:00</StartBoundary>
      <Enabled>true</Enabled>
    </CalendarTrigger>
  </Triggers>
  <Settings>
    <Enabled>true</Enabled>
  </Settings>
</Task>
"""

SAMPLE_DISABLED_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2026-01-01T08:15:00</StartBoundary>
      <Enabled>true</Enabled>
    </CalendarTrigger>
  </Triggers>
  <Settings>
    <Enabled>false</Enabled>
  </Settings>
</Task>
"""


class CreateTaskScriptTests(unittest.TestCase):
    def test_creates_daily_command_for_packaged_app(self):
        script = create_task_script(
            "08:15",
            r"C:\Apps\StudIPSync.exe",
        )

        self.assertIn("-Daily -At '08:15'", script)
        self.assertIn("-Execute 'C:\\Apps\\StudIPSync.exe' -Argument '--sync'", script)
        self.assertIn("-LogonType Interactive", script)
        self.assertIn("-WakeToRun", script)

    def test_creates_daily_command_for_development_app(self):
        script = create_task_script(
            "18:30",
            r"C:\Python\python.exe",
            r"C:\Project\app.py",
        )

        self.assertIn(
            "-Execute 'C:\\Python\\python.exe' -Argument "
            "'\"C:\\Project\\app.py\" --sync'",
            script,
        )

    def test_rejects_invalid_time(self):
        with self.assertRaises(ValueError):
            create_task_script("25:61", "StudIPSync.exe")

    def test_builds_task_xml_with_wake_and_battery_settings(self):
        xml = build_task_xml(
            "08:15",
            r"C:\Apps\StudIPSync.exe",
            user_id=r"PC\alice",
        )
        self.assertIn("<StartBoundary>2026-01-01T08:15:00</StartBoundary>", xml)
        self.assertIn("<Command>C:\\Apps\\StudIPSync.exe</Command>", xml)
        self.assertIn("<Arguments>--sync</Arguments>", xml)
        self.assertIn("<WakeToRun>true</WakeToRun>", xml)
        self.assertIn("<StartWhenAvailable>true</StartWhenAvailable>", xml)
        self.assertIn("<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>", xml)
        self.assertIn("<LogonType>InteractiveToken</LogonType>", xml)


class DailyTaskStatusTests(unittest.TestCase):
    @patch("studipsync.task_scheduler._run_schtasks")
    def test_reports_registered_task(self, run_schtasks):
        run_schtasks.return_value.returncode = 0
        run_schtasks.return_value.stdout = SAMPLE_ENABLED_XML

        self.assertTrue(daily_task_is_enabled())
        self.assertEqual(daily_task_state(), (True, "08:15"))

    @patch("studipsync.task_scheduler._run_schtasks")
    def test_reports_disabled_task(self, run_schtasks):
        run_schtasks.return_value.returncode = 0
        run_schtasks.return_value.stdout = SAMPLE_DISABLED_XML

        self.assertEqual(daily_task_state(), (False, None))

    @patch("studipsync.task_scheduler._run_schtasks")
    def test_reports_missing_task(self, run_schtasks):
        run_schtasks.return_value.returncode = 1
        run_schtasks.return_value.stdout = ""

        self.assertFalse(daily_task_is_enabled())

    @patch("studipsync.task_scheduler.subprocess.run")
    def test_schtasks_runs_without_a_console_window(self, run):
        _run_schtasks(["/Query"])

        self.assertEqual(
            run.call_args.kwargs["creationflags"],
            getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    @patch("studipsync.task_scheduler.subprocess.run")
    def test_powershell_runs_without_a_console_window(self, run):
        _run_powershell("test")

        self.assertEqual(
            run.call_args.kwargs["creationflags"],
            getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


if __name__ == "__main__":
    unittest.main()
