"""Screen vision for the desktop assistant.

The mascot can look at what the user sees: capture the desktop (or just the
active window) and ask DeepSeek's vision-capable model about it.

Public API::

    from app.vision import look_at_screen

    text = look_at_screen("Что написано в ошибке?")
    text = look_at_screen("Опиши это окно", scope="window")
    text = look_at_screen("Что в этом окне?", window="Блокнот")

Окна: ``pick_target_window`` выбирает окно по подстроке заголовка/процесса
или активное НЕ-своё окно (облачко Мии не снимается), а
``format_window_context`` готовит для модели инвентарь видимых окон.
"""
from __future__ import annotations

from .capture import Shot, active_window, grab, grab_rect, save_debug
from .look import (
    VisionError,
    format_window_context,
    look_at_screen,
    pick_target_window,
    vision_available,
)

__all__ = [
    "Shot",
    "VisionError",
    "active_window",
    "format_window_context",
    "grab",
    "grab_rect",
    "look_at_screen",
    "pick_target_window",
    "save_debug",
    "vision_available",
]
