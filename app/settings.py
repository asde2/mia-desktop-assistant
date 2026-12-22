"""Settings dialog (placeholder until the QML settings panel lands)."""
from __future__ import annotations

import logging
import os
import subprocess

from .config import CONFIG_PATH

log = logging.getLogger("settings")


def open_settings_window(app) -> None:  # noqa: ANN001 - avoids a cycle
    """Open config.json in the default editor as a stop-gap."""
    if CONFIG_PATH.exists():
        try:
            os.startfile(str(CONFIG_PATH))  # type: ignore[attr-defined]
            return
        except Exception:
            log.exception("cannot open config")
    subprocess.Popen(["notepad.exe", str(CONFIG_PATH)])
