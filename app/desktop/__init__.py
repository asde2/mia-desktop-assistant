"""Прямое управление мышью, клавиатурой, буфером обмена и окнами Windows.

Пакет работает только на Windows и использует ctypes/Win32 API (``user32.SendInput``,
буфер обмена CF_UNICODETEXT, ``EnumWindows``/``SetForegroundWindow``) — без PowerShell,
cmd и subprocess. На других платформах :func:`available` возвращает ``False``, а
остальные действия поднимают :class:`DesktopError`.

Публичный API — имена из ``__all__``. Для тестов без реального ввода достаточно
подменить функции модуля :mod:`app.desktop.winapi` (например ``send_inputs``,
``get_cursor_pos``, ``enum_windows``) или публичные ``clipboard_set``/``hotkey``/
``list_windows``/``foreground_window``.
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time

from . import input as _input
from . import winapi
from .models import DesktopError, WindowInfo

log = logging.getLogger("desktop")

__all__ = [
    "DesktopError",
    "WindowInfo",
    "available",
    "virtual_screen_rect",
    "screen_size",
    "cursor_position",
    "move_mouse",
    "click",
    "drag",
    "scroll",
    "type_text",
    "press_key",
    "hotkey",
    "clipboard_get",
    "clipboard_set",
    "wait",
    "list_windows",
    "foreground_window",
    "focus_window",
]

# Тонкие обёртки ожидания: их можно подменить в тестах как в app.desktop._sleep,
# так и через monkeypatch time.sleep / time.monotonic (вызов идёт на лету).
def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _monotonic() -> float:
    return time.monotonic()


# Ввод из разных потоков не должен перемешиваться.
_ACTION_LOCK = threading.RLock()

# DPI awareness желательно включить до первого обращения к координатам.
try:
    winapi.enable_dpi_awareness()
except Exception:  # pragma: no cover - импорт не должен падать из-за DPI
    log.debug("не удалось включить DPI awareness при импорте", exc_info=True)


# --------------------------------------------------------------------------- #
# Проверки и валидация
# --------------------------------------------------------------------------- #
def _require() -> None:
    """Убедиться, что прямое управление доступно (Windows + загруженные DLL)."""
    if not winapi.WINDOWS_READY:
        raise DesktopError(
            winapi.LOAD_ERROR or "прямое управление рабочим столом доступно только в Windows"
        )
    try:
        winapi.enable_dpi_awareness()
    except Exception:  # pragma: no cover - DPI не должен ломать действия
        pass


def available() -> bool:
    """``True``, если прямое управление рабочим столом доступно (Windows)."""
    return bool(winapi.WINDOWS_READY)


def _to_int(value, what: str) -> int:
    if isinstance(value, bool):
        raise DesktopError(f"{what}: ожидается целое число")
    try:
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError
            return int(value)
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise DesktopError(f"{what}: ожидается целое число") from None


def _as_seconds(value, what: str) -> float:
    if isinstance(value, bool):
        raise DesktopError(f"{what}: ожидается число секунд")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise DesktopError(f"{what}: ожидается число секунд") from None
    if not math.isfinite(result) or result < 0:
        raise DesktopError(f"{what}: ожидается неотрицательное конечное число секунд")
    return result


def _virtual_screen() -> tuple[int, int, int, int]:
    left = int(winapi.get_system_metrics(winapi.SM_XVIRTUALSCREEN))
    top = int(winapi.get_system_metrics(winapi.SM_YVIRTUALSCREEN))
    width = int(winapi.get_system_metrics(winapi.SM_CXVIRTUALSCREEN))
    height = int(winapi.get_system_metrics(winapi.SM_CYVIRTUALSCREEN))
    if width <= 0 or height <= 0:
        raise DesktopError("не удалось определить размеры виртуального экрана")
    return left, top, width, height


def _check_point(x, y, screen: tuple[int, int, int, int] | None = None) -> tuple[int, int]:
    """Проверить целые координаты на попадание в виртуальный экран."""
    xi = _to_int(x, "x")
    yi = _to_int(y, "y")
    left, top, width, height = screen if screen is not None else _virtual_screen()
    if not (left <= xi <= left + width - 1 and top <= yi <= top + height - 1):
        raise DesktopError(
            f"точка ({xi}, {yi}) вне виртуального экрана "
            f"(допустимо x: {left}..{left + width - 1}, y: {top}..{top + height - 1})"
        )
    return xi, yi


_BUTTON_FLAGS: dict[str, tuple[int, int]] = {
    "left": (winapi.MOUSEEVENTF_LEFTDOWN, winapi.MOUSEEVENTF_LEFTUP),
    "lmb": (winapi.MOUSEEVENTF_LEFTDOWN, winapi.MOUSEEVENTF_LEFTUP),
    "лкм": (winapi.MOUSEEVENTF_LEFTDOWN, winapi.MOUSEEVENTF_LEFTUP),
    "right": (winapi.MOUSEEVENTF_RIGHTDOWN, winapi.MOUSEEVENTF_RIGHTUP),
    "rmb": (winapi.MOUSEEVENTF_RIGHTDOWN, winapi.MOUSEEVENTF_RIGHTUP),
    "пкм": (winapi.MOUSEEVENTF_RIGHTDOWN, winapi.MOUSEEVENTF_RIGHTUP),
    "middle": (winapi.MOUSEEVENTF_MIDDLEDOWN, winapi.MOUSEEVENTF_MIDDLEUP),
    "mmb": (winapi.MOUSEEVENTF_MIDDLEDOWN, winapi.MOUSEEVENTF_MIDDLEUP),
    "средняя": (winapi.MOUSEEVENTF_MIDDLEDOWN, winapi.MOUSEEVENTF_MIDDLEUP),
}


def _button_flags(button) -> tuple[int, int]:
    key = str(button if button is not None else "left").strip().lower()
    flags = _BUTTON_FLAGS.get(key)
    if flags is None:
        raise DesktopError(
            f"неизвестная кнопка мыши: {button!r} (поддерживаются left, right, middle)"
        )
    return flags


# --------------------------------------------------------------------------- #
# Экран и курсор
# --------------------------------------------------------------------------- #
def screen_size() -> tuple[int, int]:
    """Ширина и высота основного монитора в физических пикселях."""
    _require()
    width = int(winapi.get_system_metrics(winapi.SM_CXSCREEN))
    height = int(winapi.get_system_metrics(winapi.SM_CYSCREEN))
    if width <= 0 or height <= 0:
        raise DesktopError("не удалось определить размер основного экрана")
    return width, height


def virtual_screen_rect() -> tuple[int, int, int, int]:
    """``(left, top, width, height)`` объединения всех мониторов.

    Левый/верхний край может быть отрицательным (монитор левее/выше основного).
    """
    _require()
    return _virtual_screen()


def cursor_position() -> tuple[int, int]:
    """Текущая позиция курсора в координатах виртуального экрана."""
    _require()
    return winapi.get_cursor_pos()


# --------------------------------------------------------------------------- #
# Мышь
# --------------------------------------------------------------------------- #
def _absolute_xy(x: int, y: int, screen: tuple[int, int, int, int]) -> tuple[int, int]:
    left, top, width, height = screen
    dx = 0 if width <= 1 else int(round((x - left) * 65535 / (width - 1)))
    dy = 0 if height <= 1 else int(round((y - top) * 65535 / (height - 1)))
    return max(0, min(65535, dx)), max(0, min(65535, dy))


def _move_abs(x: int, y: int, screen: tuple[int, int, int, int]) -> None:
    dx, dy = _absolute_xy(x, y, screen)
    flags = (
        winapi.MOUSEEVENTF_MOVE
        | winapi.MOUSEEVENTF_ABSOLUTE
        | winapi.MOUSEEVENTF_VIRTUALDESK
    )
    winapi.send_inputs([_input.mouse_input(flags, dx, dy)])


def _animate(
    start: tuple[int, int],
    end: tuple[int, int],
    duration: float,
    screen: tuple[int, int, int, int],
) -> None:
    """Плавно (или мгновенно при duration<=0) переместить курсор из start в end."""
    x0, y0 = start
    x1, y1 = end
    if (x0, y0) == (x1, y1):
        return
    if duration <= 0:
        _move_abs(x1, y1, screen)
        return
    steps = max(1, min(600, int(round(duration / 0.012))))
    pause = duration / steps
    for index in range(1, steps + 1):
        ratio = index / steps
        x = int(round(x0 + (x1 - x0) * ratio))
        y = int(round(y0 + (y1 - y0) * ratio))
        _move_abs(x, y, screen)
        if index < steps and pause > 0:
            _sleep(pause)


def move_mouse(x: int, y: int, duration: float = 0.15) -> None:
    """Переместить курсор в (x, y); координаты — в пикселях виртуального экрана."""
    _require()
    seconds = _as_seconds(duration, "duration")
    screen = _virtual_screen()
    target = _check_point(x, y, screen)
    with _ACTION_LOCK:
        start = winapi.get_cursor_pos()
        _animate((int(start[0]), int(start[1])), target, seconds, screen)


def click(
    x=None,
    y=None,
    button: str = "left",
    clicks: int = 1,
    interval: float = 0.12,
    hold: float = 0.0,
) -> None:
    """Кликнуть мышью. Без координат — в текущей позиции курсора."""
    _require()
    down_flag, up_flag = _button_flags(button)
    count = _to_int(clicks, "clicks")
    if count < 1:
        raise DesktopError("clicks: нужно не меньше одного клика")
    gap = _as_seconds(interval, "interval")
    hold_seconds = _as_seconds(hold, "hold")
    if (x is None) != (y is None):
        raise DesktopError("нужно указать обе координаты клика (x и y) или ни одной")
    screen = _virtual_screen()
    target = _check_point(x, y, screen) if x is not None else None
    with _ACTION_LOCK:
        if target is not None:
            _move_abs(target[0], target[1], screen)
            _sleep(0.02)
        for index in range(count):
            winapi.send_inputs([_input.mouse_input(down_flag)])
            try:
                if hold_seconds > 0:
                    _sleep(hold_seconds)
            finally:
                winapi.send_inputs([_input.mouse_input(up_flag)])
            if index + 1 < count and gap > 0:
                _sleep(gap)


def drag(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    duration: float = 0.5,
    button: str = "left",
) -> None:
    """Зажать кнопку в (x1, y1), перетащить в (x2, y2) и отпустить."""
    _require()
    down_flag, up_flag = _button_flags(button)
    seconds = _as_seconds(duration, "duration")
    screen = _virtual_screen()
    start = _check_point(x1, y1, screen)
    end = _check_point(x2, y2, screen)
    with _ACTION_LOCK:
        _move_abs(start[0], start[1], screen)
        _sleep(0.03)
        winapi.send_inputs([_input.mouse_input(down_flag)])
        try:
            _sleep(0.05)
            _animate(start, end, seconds, screen)
            _sleep(0.05)
        finally:
            # Кнопка обязана быть отпущена, даже если перемещение сорвалось.
            winapi.send_inputs([_input.mouse_input(up_flag)])


def scroll(amount: int, x=None, y=None) -> None:
    """Прокрутить колесо: ``amount > 0`` — вверх, ``amount < 0`` — вниз."""
    _require()
    ticks = _to_int(amount, "amount")
    if (x is None) != (y is None):
        raise DesktopError("нужно указать обе координаты прокрутки (x и y) или ни одной")
    screen = _virtual_screen()
    target = _check_point(x, y, screen) if x is not None else None
    with _ACTION_LOCK:
        if target is not None:
            _move_abs(target[0], target[1], screen)
            _sleep(0.02)
        if ticks == 0:
            return
        data = (ticks * winapi.WHEEL_DELTA) & 0xFFFFFFFF
        winapi.send_inputs([_input.mouse_input(winapi.MOUSEEVENTF_WHEEL, data=data)])


# --------------------------------------------------------------------------- #
# Клавиатура
# --------------------------------------------------------------------------- #
_SHIFT = _input.KeySpec(winapi.VK_SHIFT, False, False)


def _send_key(spec: _input.KeySpec, up: bool = False) -> None:
    winapi.send_inputs([_input.key_event(spec, up=up)])


def press_key(key: str, presses: int = 1, interval: float = 0.06) -> None:
    """Нажать и отпустить клавишу ``presses`` раз (имена см. в input.KEYS)."""
    _require()
    spec = _input.resolve_key(key)
    count = _to_int(presses, "presses")
    if count < 1:
        raise DesktopError("presses: нужно не меньше одного нажатия")
    gap = _as_seconds(interval, "interval")
    with _ACTION_LOCK:
        for index in range(count):
            shift_held = False
            pressed = False
            try:
                if spec.shift:
                    _send_key(_SHIFT, up=False)
                    shift_held = True
                    if gap > 0:
                        _sleep(gap)
                _send_key(spec, up=False)
                pressed = True
                if gap > 0:
                    _sleep(gap)
            finally:
                try:
                    if pressed:
                        _send_key(spec, up=True)
                finally:
                    if shift_held:
                        _send_key(_SHIFT, up=True)
            if index + 1 < count and gap > 0:
                _sleep(gap)


def hotkey(keys: str | list[str], interval: float = 0.03) -> None:
    """Нажать комбинацию: ``"ctrl+shift+s"`` или ``["ctrl", "shift", "s"]``.

    Модификаторы удерживаются на время основной клавиши и всегда отпускаются
    в ``finally`` (даже если SendInput подняла ошибку).
    """
    _require()
    modifiers, mains = _input.parse_hotkey(keys)
    gap = _as_seconds(interval, "interval")
    with _ACTION_LOCK:
        held: list[_input.KeySpec] = []
        pending: BaseException | None = None
        try:
            for modifier in modifiers:
                _send_key(modifier, up=False)
                held.append(modifier)
                if gap > 0:
                    _sleep(gap)
            for main in mains:
                extra_shift = False
                try:
                    if main.shift and not any(m.vk == _SHIFT.vk for m in held):
                        _send_key(_SHIFT, up=False)
                        extra_shift = True
                        if gap > 0:
                            _sleep(gap)
                    _send_key(main, up=False)
                    if gap > 0:
                        _sleep(gap)
                finally:
                    try:
                        _send_key(main, up=True)
                    finally:
                        if extra_shift:
                            _send_key(_SHIFT, up=True)
                if gap > 0:
                    _sleep(gap)
        except BaseException as exc:
            pending = exc
            raise
        finally:
            for modifier in reversed(held):
                try:
                    _send_key(modifier, up=True)
                except Exception:
                    log.warning("не удалось отпустить модификатор 0x%02X", modifier.vk)
                    if pending is None:
                        raise


def _type_unicode(text: str) -> None:
    """Напечатать текст Unicode-событиями KEYEVENTF_UNICODE (без буфера обмена)."""
    events = _input.unicode_inputs(text)
    chunk = 128  # событий за один SendInput (64 символа)
    for offset in range(0, len(events), chunk):
        winapi.send_inputs(events[offset : offset + chunk])
        if offset + chunk < len(events):
            _sleep(0.004)


def type_text(text: str, method: str = "auto") -> None:
    """Ввести текст в активное окно.

    ``method``: ``auto`` (короткий обычный текст — Unicode, длинный >80 символов,
    многострочный или с эмодзи — через буфер), ``unicode`` — всегда Unicode,
    ``paste`` — всегда буфер обмена + Ctrl+V. Сам текст не логируется.
    """
    _require()
    if text is None:
        text = ""
    if not isinstance(text, str):
        text = str(text)
    choice = str(method if method is not None else "auto").strip().lower()
    if choice not in ("auto", "unicode", "paste"):
        raise DesktopError(
            f"неизвестный способ ввода: {method!r} (поддерживаются auto, unicode, paste)"
        )
    if not text:
        return
    if choice == "auto":
        choice = "paste" if _input.needs_paste(text) else "unicode"
    with _ACTION_LOCK:
        if choice == "paste":
            clipboard_set(text)
            hotkey("ctrl+v")
            # Дать приложению время обработать вставку до следующего действия.
            _sleep(0.08)
        else:
            _type_unicode(text)
    log.info("type_text: введено %d символов (способ: %s)", len(text), choice)


# --------------------------------------------------------------------------- #
# Буфер обмена и ожидание
# --------------------------------------------------------------------------- #
def clipboard_get() -> str:
    """Прочитать текст из буфера обмена (CF_UNICODETEXT); нет текста — ``""``."""
    _require()
    value = winapi.clipboard_read()
    return value if isinstance(value, str) else str(value)


def clipboard_set(text: str) -> None:
    """Положить текст в буфер обмена, заменив его содержимое."""
    _require()
    if text is None:
        text = ""
    if not isinstance(text, str):
        text = str(text)
    winapi.clipboard_write(text)
    log.debug("clipboard_set: %d символов", len(text))


def wait(seconds: float) -> None:
    """Подождать ``seconds`` секунд, не блокируя GUI-потоки (просто time.sleep)."""
    _require()
    delay = _as_seconds(seconds, "seconds")
    if delay > 0:
        _sleep(delay)


# --------------------------------------------------------------------------- #
# Окна
# --------------------------------------------------------------------------- #
def _make_info(
    hwnd: int,
    title: str,
    class_name: str,
    process_id: int,
    process_name: str,
    rect,
    minimized: bool,
    foreground_hwnd: int,
) -> WindowInfo:
    box = tuple(int(value) for value in tuple(rect or (0, 0, 0, 0))[:4])
    if len(box) != 4:
        box = (0, 0, 0, 0)
    return WindowInfo(
        hwnd=int(hwnd),
        title=title,
        class_name=class_name,
        process_id=int(process_id),
        process_name=process_name,
        rect=box,  # type: ignore[arg-type]
        minimized=bool(minimized),
        foreground=int(hwnd) == int(foreground_hwnd or 0),
    )


def _window_info(
    hwnd: int,
    foreground_hwnd: int | None = None,
    cache: dict[int, str] | None = None,
) -> WindowInfo:
    """Собрать WindowInfo для конкретного hwnd (без фильтрации видимости)."""
    handle = int(hwnd)
    title = str(winapi.get_window_title(handle) or "").strip()
    class_name = str(winapi.get_class_name(handle) or "")
    pid = int(winapi.get_window_pid(handle) or 0)
    rect = winapi.get_window_rect(handle) or (0, 0, 0, 0)
    if cache is not None and pid in cache:
        process = cache[pid]
    else:
        process = str(winapi.process_name(pid) or "")
        if cache is not None:
            cache[pid] = process
    if foreground_hwnd is None:
        foreground_hwnd = int(winapi.get_foreground_hwnd() or 0)
    return _make_info(
        handle,
        title,
        class_name,
        pid,
        process,
        rect,
        bool(winapi.is_iconic(handle)),
        int(foreground_hwnd or 0),
    )


def list_windows(query: str = "") -> list[WindowInfo]:
    """Видимые окна с непустым заголовком в z-порядке (сверху вниз).

    ``query`` — подстрока без учёта регистра в заголовке, имени процесса
    (с расширением или без) либо классе окна. Пустой запрос — все окна.
    """
    _require()
    needle = str(query if query is not None else "").strip().casefold()
    handles = winapi.enum_windows()
    foreground = int(winapi.get_foreground_hwnd() or 0)
    process_cache: dict[int, str] = {}
    found: list[WindowInfo] = []
    for raw_hwnd in handles:
        handle = int(raw_hwnd or 0)
        if not handle:
            continue
        if not winapi.is_window_visible(handle):
            continue
        title = str(winapi.get_window_title(handle) or "").strip()
        if not title:
            continue
        class_name = str(winapi.get_class_name(handle) or "")
        pid = int(winapi.get_window_pid(handle) or 0)
        process = process_cache.get(pid)
        if process is None:
            process = str(winapi.process_name(pid) or "")
            process_cache[pid] = process
        if needle:
            stem = os.path.splitext(process)[0]
            candidates = (
                title.casefold(),
                process.casefold(),
                class_name.casefold(),
                stem.casefold(),
            )
            if not any(needle in candidate for candidate in candidates):
                continue
        rect = winapi.get_window_rect(handle) or (0, 0, 0, 0)
        found.append(
            _make_info(
                handle,
                title,
                class_name,
                pid,
                process,
                rect,
                bool(winapi.is_iconic(handle)),
                foreground,
            )
        )
    return found


def foreground_window() -> WindowInfo | None:
    """Описание активного (foreground) окна или ``None``, если его нет."""
    _require()
    handle = int(winapi.get_foreground_hwnd() or 0)
    if not handle:
        return None
    if not winapi.is_window(handle):
        return None
    return _window_info(handle, handle, {})


def _force_foreground(hwnd: int) -> None:
    """Best-effort поднять окно и забрать фокус (обход foreground lock).

    Использует AttachThreadInput к потокам текущего foreground-окна и цели,
    синтетическое нажатие ALT (снимает блокировку SetForegroundWindow),
    BringWindowToTop/SetWindowPos/SetForegroundWindow и SwitchToThisWindow.
    Все связи AttachThreadInput разрываются в finally.
    """
    current = 0
    attached: list[int] = []
    try:
        current = int(winapi.get_current_thread_id())
        active = int(winapi.get_foreground_hwnd() or 0)
        threads: list[int] = []
        for other in (active, hwnd):
            if not other:
                continue
            try:
                tid = int(winapi.get_window_thread_id(other) or 0)
            except DesktopError:
                tid = 0
            if tid and tid != current and tid not in threads:
                threads.append(tid)
        for tid in threads:
            try:
                if winapi.attach_thread_input(current, tid, True):
                    attached.append(tid)
            except DesktopError:
                log.debug("AttachThreadInput(%s, %s) не удался", current, tid)
        # Классический обход foreground lock: синтетическое ALT down/up.
        try:
            winapi.keybd_event(winapi.VK_MENU, 0, 0, 0)
            winapi.keybd_event(winapi.VK_MENU, 0, winapi.KEYEVENTF_KEYUP, 0)
        except Exception:
            log.debug("не удалось сымитировать ALT", exc_info=True)
        try:
            winapi.lock_set_foreground_window(False)
        except DesktopError:
            pass
        try:
            winapi.allow_set_foreground_window(winapi.ASFW_ANY)
        except DesktopError:
            pass
        try:
            winapi.set_window_pos(
                hwnd,
                winapi.HWND_TOP,
                0,
                0,
                0,
                0,
                winapi.SWP_NOMOVE | winapi.SWP_NOSIZE | winapi.SWP_SHOWWINDOW,
            )
        except DesktopError:
            log.debug("SetWindowPos не удался", exc_info=True)
        try:
            winapi.bring_window_to_top(hwnd)
        except DesktopError:
            log.debug("BringWindowToTop не удался", exc_info=True)
        try:
            winapi.set_foreground_window(hwnd)
        except DesktopError:
            log.debug("SetForegroundWindow не удался", exc_info=True)
        try:
            winapi.switch_to_this_window(hwnd, False)
        except DesktopError:
            log.debug("SwitchToThisWindow не удался", exc_info=True)
    except Exception:
        log.debug("не удалось принудительно поднять окно %s", hwnd, exc_info=True)
    finally:
        for tid in reversed(attached):
            try:
                winapi.attach_thread_input(current, tid, False)
            except Exception:
                log.debug("не удалось отцепить AttachThreadInput", exc_info=True)


def focus_window(hwnd: int | None = None, query: str = "", timeout: float = 2.0) -> WindowInfo:
    """Восстановить, поднять и сфокусировать окно; вернуть его описание.

    Окно выбирается по ``hwnd`` либо по ``query`` (первое подходящее в
    z-порядке). Свёрнутое окно восстанавливается. Ждём, пока
    ``GetForegroundWindow()`` станет целевым, не дольше ``timeout`` секунд;
    иначе — :class:`DesktopError`.
    """
    _require()
    limit = _as_seconds(timeout, "timeout")
    cache: dict[int, str] = {}
    label = ""
    if hwnd is None:
        needle = str(query if query is not None else "").strip()
        if not needle:
            raise DesktopError("не указано окно: нужен hwnd или непустой query")
        matches = list_windows(needle)
        if not matches:
            raise DesktopError(f"окно не найдено по запросу «{needle}»")
        target = int(matches[0].hwnd)
        label = needle
    else:
        target = _to_int(hwnd, "hwnd")
        label = str(query or "").strip()
        if target <= 0 or not winapi.is_window(target):
            raise DesktopError(f"окно с hwnd={hwnd!r} не найдено")

    # Свёрнутое окно сначала восстанавливаем, скрытое — показываем.
    if winapi.is_iconic(target):
        winapi.show_window(target, winapi.SW_RESTORE)
    elif not winapi.is_window_visible(target):
        winapi.show_window(target, winapi.SW_SHOW)

    deadline = _monotonic() + limit
    while True:
        if int(winapi.get_foreground_hwnd() or 0) == target:
            return _window_info(target, target, cache)
        if not winapi.is_window(target):
            raise DesktopError(f"окно с hwnd={target} закрылось до получения фокуса")
        _force_foreground(target)
        if int(winapi.get_foreground_hwnd() or 0) == target:
            return _window_info(target, target, cache)
        remaining = deadline - _monotonic()
        if remaining <= 0:
            break
        _sleep(min(0.03, remaining))

    try:
        title = str(winapi.get_window_title(target) or "")
    except DesktopError:
        title = ""
    name = title or label or f"hwnd={target}"
    raise DesktopError(
        f"не удалось перевести окно «{name}» в фокус за {limit:g} с "
        "(возможно, его удерживает другое приложение или активна защищённая система)"
    )
