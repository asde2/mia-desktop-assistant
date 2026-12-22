"""Autostart shortcut management (Startup folder, no admin rights needed)."""
from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

from .config import ROOT

log = logging.getLogger("autostart")

STARTUP = (
    Path(os.environ.get("APPDATA", ""))
    / "Microsoft"
    / "Windows"
    / "Start Menu"
    / "Programs"
    / "Startup"
)
LNK = STARTUP / "Мия.lnk"


def _pythonw() -> Path:
    return ROOT / ".venv" / "Scripts" / "pythonw.exe"


def enabled() -> bool:
    return LNK.exists()


def set_enabled(value: bool) -> bool:
    """Create or remove the Startup shortcut. Returns the resulting state."""
    try:
        if value:
            STARTUP.mkdir(parents=True, exist_ok=True)
            target = _pythonw() if _pythonw().exists() else Path(os.sys.executable)
            script = (
                "$w = New-Object -ComObject WScript.Shell; "
                f"$s = $w.CreateShortcut('{LNK}'); "
                f"$s.TargetPath = '{target}'; "
                "$s.Arguments = '-m app.main'; "
                f"$s.WorkingDirectory = '{ROOT}'; "
                "$s.WindowStyle = 7; "
                "$s.Description = 'Мия — голосовой ассистент'; "
                "$s.Save()"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                timeout=30,
            )
            log.info("autostart shortcut %s", "created" if LNK.exists() else "failed")
        elif LNK.exists():
            LNK.unlink()
            log.info("autostart shortcut removed")
    except Exception:
        log.exception("autostart toggle failed")
    return LNK.exists()


def ensure(value: bool) -> None:
    if value != LNK.exists():
        set_enabled(value)
