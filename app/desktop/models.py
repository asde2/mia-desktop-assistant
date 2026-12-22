"""Публичные типы пакета :mod:`app.desktop`."""
from __future__ import annotations

from dataclasses import dataclass


class DesktopError(RuntimeError):
    """Прямое действие с рабочим столом выполнить не удалось."""


@dataclass(frozen=True)
class WindowInfo:
    """Сведения о top-level окне Windows."""

    hwnd: int
    title: str
    class_name: str
    process_id: int
    process_name: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom
    minimized: bool = False
    foreground: bool = False
