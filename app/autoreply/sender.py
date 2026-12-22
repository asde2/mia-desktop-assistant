"""Отправка готового текста в конкретное видимое окно чата напрямую через Win32.

В отличие от ``app.chat.send_message("active", ...)`` этот модуль умеет писать
в фоновое окно: на время отправки он фокусирует целевое окно, вставляет текст,
нажимает Enter и возвращает прежний фокус. Никаких инструментов Мии, файлов и
памяти здесь нет — только Win32-ввод через ``app.desktop``.
"""
from __future__ import annotations

import logging
import math
import os
import re
from typing import Any

from ..chat.errors import ChatError
from ..chat.profiles import PROFILES, get_profile

log = logging.getLogger("autoreply.sender")

MAX_MESSAGE_CHARS = 4096


def _desktop_stub(name: str):
    def _stub(*args: Any, **kwargs: Any) -> Any:
        raise ChatError(f"Модуль app.desktop недоступен — действие «{name}» невозможно.")

    _stub.__name__ = name
    return _stub


try:
    from ..desktop import (
        click,
        focus_window,
        foreground_window,
        list_windows,
        press_key,
        type_text,
        virtual_screen_rect,
        wait,
    )
except ImportError:  # pragma: no cover - зависит от окружения
    click = _desktop_stub("click")
    focus_window = _desktop_stub("focus_window")
    foreground_window = _desktop_stub("foreground_window")
    list_windows = _desktop_stub("list_windows")
    press_key = _desktop_stub("press_key")
    type_text = _desktop_stub("type_text")
    virtual_screen_rect = _desktop_stub("virtual_screen_rect")
    wait = _desktop_stub("wait")


def _call(what: str, function: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return function(*args, **kwargs)
    except ChatError:
        raise
    except Exception as exc:  # noqa: BLE001 - причина должна дойти до пользователя
        raise ChatError(f"Не удалось {what}: {exc}") from exc


def _process_key(name: Any) -> str:
    value = str(name or "").strip().casefold().replace("\\", "/").rsplit("/", 1)[-1]
    if value.endswith(".exe"):
        value = value[:-4]
    return value


def _title_has_hint(title: Any, hints: Any) -> bool:
    text = str(title or "").casefold()
    if not text:
        return False
    for raw in hints or ():
        needle = str(raw or "").strip().casefold()
        if not needle:
            continue
        if len(needle) <= 3 and needle.isalnum():
            if re.search(rf"(?<![\w]){re.escape(needle)}(?![\w])", text):
                return True
        elif needle in text:
            return True
    return False


def _match_profile(window: Any):
    process = _process_key(getattr(window, "process_name", ""))
    for profile in PROFILES.values():
        if profile.key == "active":
            continue
        if process and any(process == _process_key(name) for name in profile.process_names):
            return profile
        if _title_has_hint(getattr(window, "title", ""), profile.title_hints):
            return profile
    return None


def _input_ratio(window: Any, cfg: Any, overrides: Any, explicit: Any) -> tuple[float, float] | None:
    if explicit is not None:
        ratio = explicit
    else:
        profile = _match_profile(window)
        if profile is None:
            return (0.5, 0.92)
        ratio = profile.input_ratio
        if overrides is None and cfg is not None:
            overrides = getattr(cfg, "chat_profiles", None)
        if overrides:
            try:
                ratio = get_profile(profile.key, overrides=overrides).input_ratio
            except Exception as exc:  # noqa: BLE001
                raise ChatError(f"Некорректные настройки профиля чата: {exc}") from exc
    if ratio is None:
        return None
    try:
        x, y = float(ratio[0]), float(ratio[1])
    except (TypeError, ValueError, IndexError) as exc:
        raise ChatError("input_ratio должен состоять из двух чисел 0..1.") from exc
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0) or not (math.isfinite(x) and math.isfinite(y)):
        raise ChatError("input_ratio должен быть в диапазоне 0..1.")
    return x, y


def _click_point(window: Any, ratio: tuple[float, float]) -> tuple[int, int]:
    try:
        left, top, right, bottom = (float(v) for v in window.rect)
    except Exception as exc:  # noqa: BLE001
        raise ChatError("Не удалось определить положение окна чата для клика.") from exc
    width, height = right - left, bottom - top
    if not (math.isfinite(width) and math.isfinite(height)) or width <= 0 or height <= 0:
        raise ChatError("Окно чата свёрнуто или имеет нулевой размер — нельзя кликнуть.")
    screen = _call("определить видимую область экрана", virtual_screen_rect)
    try:
        sl, st, sw, sh = (float(v) for v in screen)
    except Exception as exc:  # noqa: BLE001
        raise ChatError("Не удалось определить видимую область экрана.") from exc
    if not all(math.isfinite(v) for v in (sl, st, sw, sh)) or sw <= 0 or sh <= 0:
        raise ChatError("Не удалось определить видимую область экрана.")
    x_low = max(int(math.ceil(left)), int(math.ceil(sl)))
    y_low = max(int(math.ceil(top)), int(math.ceil(st)))
    x_high = min(int(math.floor(right)) - 1, int(math.floor(sl + sw)) - 1)
    y_high = min(int(math.floor(bottom)) - 1, int(math.floor(st + sh)) - 1)
    if x_high < x_low or y_high < y_low:
        raise ChatError(
            "Окно чата полностью вне видимой области экрана — верните его на экран и повторите."
        )
    desired_x = int(round(left + width * ratio[0]))
    desired_y = int(round(top + height * ratio[1]))
    return (
        min(max(desired_x, x_low), x_high),
        min(max(desired_y, y_low), y_high),
    )


def _require_foreground(hwnd: int, stage: str) -> None:
    current = _call("определить активное окно", foreground_window)
    if current is None or getattr(current, "hwnd", None) != hwnd:
        log.warning(
            "autoreply focus mismatch at %s: expected hwnd=%s, actual hwnd=%s (%s, %r)",
            stage,
            hwnd,
            getattr(current, "hwnd", None),
            getattr(current, "process_name", ""),
            str(getattr(current, "title", ""))[:80],
        )
        raise ChatError(
            f"Фокус перехватило другое окно ({stage}) — сообщение не отправлено."
        )
    if getattr(current, "process_id", None) == os.getpid():
        raise ChatError("Активное окно принадлежит самой Мие — отправка отменена.")


def send_to_window(
    window: Any,
    text: str,
    *,
    input_ratio: Any = None,
    cfg: Any = None,
    overrides: Any = None,
) -> None:
    """Send ``text`` to a specific chat window and restore the previous focus.

    Raises :class:`app.chat.errors.ChatError` on any failure. The message body is
    never included in logs or errors.
    """
    if not isinstance(text, str) or not text.strip():
        raise ChatError("Пустое сообщение — отправлять нечего.")
    if len(text) > MAX_MESSAGE_CHARS:
        raise ChatError(f"Сообщение слишком длинное: максимум {MAX_MESSAGE_CHARS} символов.")
    try:
        target_hwnd = int(getattr(window, "hwnd", 0))
    except (TypeError, ValueError):
        target_hwnd = 0
    if not target_hwnd:
        raise ChatError("Не удалось определить окно чата для отправки.")
    if getattr(window, "process_id", None) == os.getpid():
        raise ChatError("Окно чата принадлежит самой Мие — отправка отменена.")

    # Освежаем WindowInfo: окно могло переместиться/измениться после наблюдения.
    target = window
    try:
        for candidate in list_windows() or []:
            if int(getattr(candidate, "hwnd", 0)) == target_hwnd:
                target = candidate
                break
    except Exception:
        target = window
    if getattr(target, "minimized", False):
        raise ChatError("Окно чата свёрнуто — верните его на экран и повторите.")

    ratio = _input_ratio(target, cfg, overrides, input_ratio)
    prev = None
    try:
        prev = foreground_window()
    except Exception:
        prev = None
    changed_focus = prev is None or getattr(prev, "hwnd", None) != target_hwnd

    try:
        try:
            focused = focus_window(hwnd=target_hwnd, timeout=2.0)
        except ChatError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ChatError(f"Не удалось сфокусировать окно чата: {exc}") from exc
        if (
            focused is not None
            and getattr(focused, "hwnd", None) == target_hwnd
            and hasattr(focused, "rect")
        ):
            target = focused
        _call("выдержать паузу после переключения окна", wait, 0.2)
        _require_foreground(target_hwnd, "после переключения окна")

        if ratio is not None:
            rx, ry = ratio
            last_click_error: ChatError | None = None
            # Питомец Мии — отдельное окно поверх всех; он может перекрыть поле
            # ввода в момент клика. Если после клика фокус оказался у нашего же
            # процесса, пробуем соседние точки по ширине поля ввода.
            for dx in (0.0, -0.14, 0.14, -0.28, 0.28):
                cx = min(0.92, max(0.08, rx + dx))
                point = _click_point(target, (cx, ry))
                _call("кликнуть по полю ввода", click, point[0], point[1])
                _call("выдержать паузу после клика", wait, 0.12)
                try:
                    _require_foreground(target_hwnd, "после клика по полю ввода")
                    last_click_error = None
                    break
                except ChatError as exc:
                    last_click_error = exc
                    try:
                        current = foreground_window()
                    except Exception:
                        current = None
                    if current is None or getattr(current, "process_id", None) != os.getpid():
                        break
            if last_click_error is not None:
                raise last_click_error

        _call("вставить текст сообщения", type_text, text, method="paste")
        _call("выдержать паузу после вставки", wait, 0.25)
        _require_foreground(target_hwnd, "перед отправкой")
        _call("нажать Enter", press_key, "enter")
        _call("выдержать паузу после отправки", wait, 0.2)
    finally:
        if changed_focus and prev is not None and getattr(prev, "hwnd", None) != target_hwnd:
            try:
                focus_window(hwnd=prev.hwnd, timeout=1.0)
            except Exception as exc:  # noqa: BLE001
                log.warning("autoreply: не удалось вернуть прежний фокус: %s", exc)


__all__ = ["MAX_MESSAGE_CHARS", "send_to_window"]
