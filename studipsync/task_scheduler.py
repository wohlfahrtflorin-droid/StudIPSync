"""Create and remove the user's daily Windows synchronization task."""

from datetime import datetime
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape


TASK_NAME = "StudIPSync Daily"


def _powershell_literal(value):
    return "'" + value.replace("'", "''") + "'"


def _validate_schedule_time(schedule_time):
    try:
        parsed_time = datetime.strptime(schedule_time, "%H:%M")
    except ValueError as error:
        raise ValueError("Bitte eine Uhrzeit im Format HH:MM eingeben.") from error
    if parsed_time.strftime("%H:%M") != schedule_time:
        raise ValueError("Bitte eine Uhrzeit im Format HH:MM eingeben.")
    return parsed_time


def create_task_script(schedule_time, executable, script=None):
    """Build a PowerShell script for a daily, interactive-user task."""
    _validate_schedule_time(schedule_time)
    arguments = f'"{script}" --sync' if script else "--sync"
    return "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            f"$action = New-ScheduledTaskAction -Execute {_powershell_literal(executable)} "
            f"-Argument {_powershell_literal(arguments)}",
            f"$trigger = New-ScheduledTaskTrigger -Daily -At {_powershell_literal(schedule_time)}",
            "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun "
            "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries",
            '$principal = New-ScheduledTaskPrincipal '
            '-UserId "$env:USERDOMAIN\\$env:USERNAME" '
            '-LogonType Interactive -RunLevel Limited',
            f"Register-ScheduledTask -TaskName {_powershell_literal(TASK_NAME)} "
            "-Action $action -Trigger $trigger -Settings $settings "
            "-Principal $principal -Force | Out-Null",
        ]
    )


def build_task_xml(schedule_time, executable, script=None, user_id=None):
    """Build a Windows Task Scheduler 1.2 XML definition for schtasks /Create /XML."""
    _validate_schedule_time(schedule_time)
    arguments = f'"{script}" --sync' if script else "--sync"
    if user_id is None:
        domain = os.environ.get("USERDOMAIN", "").strip()
        username = os.environ.get("USERNAME", "").strip()
        if domain and username:
            user_id = f"{domain}\\{username}"
        elif username:
            user_id = username

    user_element = (
        f"      <UserId>{xml_escape(user_id)}</UserId>\n" if user_id else ""
    )
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <Triggers>\n"
        "    <CalendarTrigger>\n"
        f"      <StartBoundary>2026-01-01T{schedule_time}:00</StartBoundary>\n"
        "      <Enabled>true</Enabled>\n"
        "      <ScheduleByDay>\n"
        "        <DaysInterval>1</DaysInterval>\n"
        "      </ScheduleByDay>\n"
        "    </CalendarTrigger>\n"
        "  </Triggers>\n"
        "  <Principals>\n"
        '    <Principal id="Author">\n'
        f"{user_element}"
        "      <LogonType>InteractiveToken</LogonType>\n"
        "      <RunLevel>LeastPrivilege</RunLevel>\n"
        "    </Principal>\n"
        "  </Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
        "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
        "    <Enabled>true</Enabled>\n"
        "    <Hidden>false</Hidden>\n"
        "    <WakeToRun>true</WakeToRun>\n"
        "    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>\n"
        "  </Settings>\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{xml_escape(str(executable))}</Command>\n"
        f"      <Arguments>{xml_escape(arguments)}</Arguments>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


def _run_powershell(script):
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        check=True,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _run_schtasks(args, check=True):
    return subprocess.run(
        ["schtasks.exe", *args],
        check=check,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _parse_task_xml_state(xml_text):
    """Parse enabled state and HH:MM schedule time from Task Scheduler XML."""
    if not xml_text or not xml_text.strip():
        return False, None
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return False, None

    def find_local(element, *names):
        current = element
        for name in names:
            if current is None:
                return None
            found = None
            for child in current:
                tag = child.tag.rsplit("}", 1)[-1]
                if tag == name:
                    found = child
                    break
            current = found
        return current

    settings_enabled = find_local(root, "Settings", "Enabled")
    if settings_enabled is not None and (settings_enabled.text or "").strip().lower() == "false":
        return False, None

    triggers = find_local(root, "Triggers")
    schedule_time = None
    if triggers is not None:
        for trigger in triggers:
            trig_enabled = find_local(trigger, "Enabled")
            if trig_enabled is not None and (trig_enabled.text or "").strip().lower() == "false":
                continue
            start_boundary = find_local(trigger, "StartBoundary")
            if start_boundary is not None and start_boundary.text:
                raw = start_boundary.text.strip()
                if "T" in raw:
                    time_part = raw.split("T", 1)[1]
                    if len(time_part) >= 5 and time_part[2] == ":":
                        schedule_time = time_part[:5]
                        break
    return True, schedule_time


def create_daily_task(schedule_time, executable, script=None):
    """Register or replace the daily task for the current Windows user."""
    xml_content = build_task_xml(schedule_time, executable, script)
    xml_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".xml", delete=False
        ) as handle:
            handle.write(xml_content.encode("utf-16"))
            xml_path = handle.name
        _run_schtasks(["/Create", "/TN", TASK_NAME, "/XML", xml_path, "/F"], check=True)
    finally:
        if xml_path:
            try:
                Path(xml_path).unlink(missing_ok=True)
            except OSError:
                pass


def daily_task_state():
    """Return whether the daily task is enabled and its configured HH:MM time."""
    result = _run_schtasks(["/Query", "/TN", TASK_NAME, "/XML"], check=False)
    if result.returncode != 0:
        return False, None
    return _parse_task_xml_state(result.stdout)


def daily_task_is_enabled():
    """Return whether the daily synchronization task is enabled."""
    enabled, _ = daily_task_state()
    return enabled


def daily_task_time():
    """Return the configured HH:MM time of the daily task, or None."""
    _, schedule_time = daily_task_state()
    return schedule_time


def delete_daily_task():
    """Remove the daily task if it exists."""
    result = _run_schtasks(["/Delete", "/TN", TASK_NAME, "/F"], check=False)
    if result.returncode != 0:
        details = f"{result.stderr or ''} {result.stdout or ''}".lower()
        if (
            "cannot find" in details
            or "nicht finden" in details
            or "does not exist" in details
            or "existiert nicht" in details
        ):
            return
        raise subprocess.CalledProcessError(
            result.returncode,
            result.args,
            output=result.stdout,
            stderr=result.stderr,
        )
