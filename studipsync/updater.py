"""GitHub Releases update check and Windows installer launcher."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile
import webbrowser

import requests


GITHUB_REPO = "wohlfahrtflorin-droid/StudIPSync"
LATEST_RELEASE_API_URL = (
    f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
)
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"


def parse_version(version_text):
    """Parse version strings like 'v1.2.0', 'v.1.0.1', or '1.1.0' into int tuples."""
    if not version_text:
        return (0,)
    cleaned = str(version_text).strip().lstrip("vV.")
    parts = re.findall(r"\d+", cleaned.split("-", 1)[0])
    if not parts:
        return (0,)
    return tuple(int(part) for part in parts)


def is_newer_version(candidate_version, current_version):
    """Return True if candidate_version is strictly newer than current_version."""
    cand = parse_version(candidate_version)
    curr = parse_version(current_version)
    length = max(len(cand), len(curr))
    cand_padded = cand + (0,) * (length - len(cand))
    curr_padded = curr + (0,) * (length - len(curr))
    return cand_padded > curr_padded


def select_windows_installer_asset(assets):
    """Pick the best Windows installer asset from a GitHub release asset list."""
    if not isinstance(assets, list):
        return None
    exe_assets = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = (asset.get("name") or "").strip()
        url = (asset.get("browser_download_url") or "").strip()
        if name.lower().endswith(".exe") and url:
            exe_assets.append({"name": name, "download_url": url})
    for asset in exe_assets:
        if "setup" in asset["name"].lower():
            return asset
    return exe_assets[0] if exe_assets else None


def check_for_update(current_version, timeout=5):
    """Query GitHub Releases and return update metadata if a newer release exists."""
    response = requests.get(
        LATEST_RELEASE_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"StudIPSync/{current_version}",
        },
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    tag_name = (payload.get("tag_name") or "").strip()
    if not tag_name or not is_newer_version(tag_name, current_version):
        return None

    installer = select_windows_installer_asset(payload.get("assets"))
    clean_version = ".".join(str(part) for part in parse_version(tag_name))
    return {
        "version": clean_version,
        "tag": tag_name,
        "release_url": (payload.get("html_url") or RELEASES_PAGE_URL).strip(),
        "installer_name": installer["name"] if installer else None,
        "installer_url": installer["download_url"] if installer else None,
    }


def _powershell_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def build_silent_update_handoff_script(
    installer_path,
    process_name="StudIPSync",
    relaunch_path=None,
):
    """Build a PowerShell script that waits for exit, installs silently, and relaunches."""
    installer_lit = _powershell_literal(installer_path)
    process_lit = _powershell_literal(process_name)
    relaunch_expr = (
        _powershell_literal(relaunch_path)
        if relaunch_path
        else "(Join-Path $env:LOCALAPPDATA 'Programs\\StudIPSync\\StudIPSync.exe')"
    )
    return (
        "$deadline = (Get-Date).AddSeconds(20); "
        f"while ((Get-Process -Name {process_lit} -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) "
        "{ Start-Sleep -Milliseconds 250 }; "
        f"Start-Process -FilePath {installer_lit} "
        "-ArgumentList '/SILENT','/SUPPRESSMSGBOXES','/NORESTART','/FORCECLOSEAPPLICATIONS' -Wait; "
        f"$relaunch = {relaunch_expr}; "
        f"if (-not (Get-Process -Name {process_lit} -ErrorAction SilentlyContinue) -and (Test-Path -LiteralPath $relaunch)) "
        "{ Start-Process -FilePath $relaunch }"
    )


def download_and_launch_installer(
    installer_url,
    installer_name,
    download_dir=None,
    silent=False,
    relaunch_path=None,
):
    """Download a Windows setup executable to temp and launch it."""
    target_dir = Path(download_dir) if download_dir else Path(tempfile.gettempdir())
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(installer_name or "StudIPSync-Setup.exe").name
    target_path = target_dir / safe_name

    with requests.get(installer_url, stream=True, timeout=60) as response:
        response.raise_for_status()
        with target_path.open("wb") as file_handle:
            for chunk in response.iter_content(chunk_size=65536):
                if chunk:
                    file_handle.write(chunk)

    if sys.platform == "win32":
        if silent:
            script = build_silent_update_handoff_script(
                target_path,
                relaunch_path=relaunch_path,
            )
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    script,
                ],
                close_fds=True,
                creationflags=creationflags,
            )
        else:
            subprocess.Popen([str(target_path)], close_fds=True)
    else:
        webbrowser.open(target_path.resolve().as_uri())
    return target_path
