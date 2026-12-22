"""Мия 3.3: локальные «руки» — окна, рабочий стол, скриншот в файл.

Низкоуровневые операции поверх существующего :mod:`app.desktop` (и
:mod:`app.vision.capture` для снимка экрана).  Никаких новых зависимостей,
сети, закрытия/удаления окон и действий над окном самой Мии.

Публичный API:
    ChoreError, SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE
    SHELL_TITLES, SHELL_CLASSES, SHELL_PROCESSES
    active_foreign_window, find_window
    minimize_window, maximize_window, restore_window
    minimize_active, maximize_active, restore_active
    minimize_all_windows, restore_all_windows
    minimize_matching, maximize_matching, restore_matching
    save_screenshot, capture_screen, reset_state, SCREENSHOT_DIR

Функции, меняющие состояние (``minimize_window`` и т.п.), возвращают
:class:`app.desktop.WindowInfo`.  Для тестов достаточно подменить
``chores.desktop`` / ``chores.winapi`` / ``chores.capture_screen`` и
``chores.SCREENSHOT_DIR``.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any

from app import desktop
from app.desktop import winapi

__all__ = [
    "ChoreError",
    "ROOT",
    "SCREENSHOT_DIR",
    "SW_MINIMIZE",
    "SW_MAXIMIZE",
    "SW_RESTORE",
    "SHELL_TITLES",
    "SHELL_CLASSES",
    "SHELL_PROCESSES",
    "active_foreign_window",
    "find_window",
    "minimize_window",
    "maximize_window",
    "restore_window",
    "minimize_active",
    "maximize_active",
    "restore_active",
    "minimize_all_windows",
    "restore_all_windows",
    "minimize_matching",
    "maximize_matching",
    "restore_matching",
    "capture_screen",
    "save_screenshot",
    "reset_state",
]


class ChoreError(ValueError):
    """Понятная пользователю ошибка локального действия («руки»)."""


ROOT = Path(__file__).resolve().parent.parent.parent
SCREENSHOT_DIR = ROOT / "exports" / "screenshots"

# В app.desktop.winapi есть только SW_RESTORE/SW_SHOW/SW_HIDE; MINIMIZE и
# MAXIMIZE задаём локально, не меняя существующий модуль.
SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = int(getattr(winapi, "SW_RESTORE", 9))

# Служебные оболочки Windows: их не сворачиваем/не разворачиваем и не считаем
# «активным чужим окном».
SHELL_TITLES: frozenset[str] = frozenset({
    "program manager", "программный менеджер", "пуск", "start", "search", "поиск",
    "windows input experience", "параметры ввода", "рабочий стол", "desktop",
    "task switching", "переключение задач", "new notification", "новое уведомление",
    "центр уведомлений", "action center", "экран блокировки", "lock screen",
    "search host", "поиск Windows".lower(),
})
SHELL_CLASSES: frozenset[str] = frozenset({
    "progman", "workerw", "shell_traywnd", "shell_secondarytraywnd",
    "multitaskingviewframewindow", "nativehwndhost", "foregroundstaging",
    "windows.ui.core.corewindow",
})
SHELL_PROCESSES: frozenset[str] = frozenset({
    "textinputhost.exe", "startmenuexperiencehost.exe", "searchhost.exe",
    "searchapp.exe", "shellexperiencehost.exe", "lockapp.exe",
})

# hwnd, свёрнутых нами (последний — самый свежий); известные сведения об окнах.
_last_minimized: list[int] = []
_known_windows: dict[int, Any] = {}


def reset_state() -> None:
    """Забыть, какие окна мы сворачивали (для тестов/нового диалога)."""
    _last_minimized.clear()
    _known_windows.clear()


# ---------------------------------------------------------------------------
# Выбор окон
# ---------------------------------------------------------------------------

def _field(info: Any, name: str, default: Any = None) -> Any:
    if isinstance(info, dict):
        return info.get(name, default)
    return getattr(info, name, default)


def _title(info: Any) -> str:
    return str(_field(info, "title", "") or "").strip()


def _is_shell_window(info: Any) -> bool:
    """Служебное окно оболочки/ввода (Пуск, поиск, рабочий стол и т.п.)."""
    title = _title(info).casefold().replace("ё", "е")
    if title in {item.casefold().replace("ё", "е") for item in SHELL_TITLES}:
        return True
    class_name = str(_field(info, "class_name", "") or "").strip().casefold()
    if class_name in SHELL_CLASSES:
        return True
    process = str(_field(info, "process_name", "") or "").strip().replace("\\", "/")
    process = os.path.basename(process).casefold()
    if process in SHELL_PROCESSES:
        return True
    return False


def _eligible(info: Any, exclude_pid: int, *, allow_minimized: bool) -> bool:
    if info is None:
        return False
    if int(_field(info, "process_id", 0) or 0) == int(exclude_pid):
        return False
    if not _title(info):
        return False
    if _is_shell_window(info):
        return False
    if not allow_minimized and bool(_field(info, "minimized", False)):
        return False
    return True


def active_foreign_window(exclude_pid: int | None = None) -> Any | None:
    """Активное чужое окно или самое верхнее видимое пользовательское окно.

    Свои окна (``process_id == exclude_pid``, по умолчанию pid этого процесса),
    служебные оболочки и свёрнутые окна пропускаются.  Если подходящего окна
    нет — ``None``.
    """
    own_pid = os.getpid() if exclude_pid is None else int(exclude_pid)
    foreground = None
    try:
        foreground = desktop.foreground_window()
    except Exception:  # noqa: BLE001 — нет фокуса/окна недоступны
        foreground = None
    if _eligible(foreground, own_pid, allow_minimized=False):
        return foreground
    try:
        windows = desktop.list_windows()
    except Exception:  # noqa: BLE001
        return None
    for info in windows or []:
        if _eligible(info, own_pid, allow_minimized=False):
            return info
    return None


def find_window(title: str, exclude_pid: int | None = None) -> Any | None:
    """Самое верхнее пользовательское окно, в заголовке которого есть ``title``."""
    own_pid = os.getpid() if exclude_pid is None else int(exclude_pid)
    needle = str(title or "").strip().casefold().replace("ё", "е")
    try:
        windows = desktop.list_windows()
    except Exception:  # noqa: BLE001
        return None
    for info in windows or []:
        if not _eligible(info, own_pid, allow_minimized=True):
            continue
        haystack = _title(info).casefold().replace("ё", "е")
        if needle in haystack:
            return info
    return None


def _find_info(hwnd: int) -> Any | None:
    """Найти актуальные сведения об окне по hwnd (живые списки, затем кэш)."""
    handle = int(hwnd)
    try:
        foreground = desktop.foreground_window()
    except Exception:  # noqa: BLE001
        foreground = None
    if foreground is not None and int(_field(foreground, "hwnd", 0) or 0) == handle:
        return foreground
    try:
        for info in desktop.list_windows() or []:
            if int(_field(info, "hwnd", 0) or 0) == handle:
                return info
    except Exception:  # noqa: BLE001
        pass
    return _known_windows.get(handle)


def _window_alive(hwnd: int) -> bool:
    handle = int(hwnd)
    checker = getattr(winapi, "is_window", None)
    if callable(checker):
        try:
            if not checker(handle):
                return False
        except Exception:  # noqa: BLE001
            return False
    visibility = getattr(winapi, "is_window_visible", None)
    if callable(visibility):
        try:
            if not visibility(handle):
                return False
        except Exception:  # noqa: BLE001
            return True  # видимость проверить не удалось — решает show_window
    return True


def _resolve_window(target: Any) -> Any:
    """Принять WindowInfo/похожий объект или hwnd и вернуть сведения об окне."""
    if target is None or isinstance(target, (str, bytes, bool)):
        raise ChoreError("Не указано окно.")
    if isinstance(target, int):
        info = _find_info(target)
        if info is not None:
            return info
        raise ChoreError("Окно не найдено — возможно, оно уже закрыто.")
    if _field(target, "hwnd", None) is None:
        raise ChoreError("Не удалось определить окно.")
    return target


def _show_window(info: Any, cmd: int, action: str) -> Any:
    hwnd = int(_field(info, "hwnd", 0) or 0)
    if not hwnd:
        raise ChoreError("Не удалось определить окно.")
    try:
        ok = winapi.show_window(hwnd, int(cmd))
    except ChoreError:
        raise
    except Exception:  # noqa: BLE001
        raise ChoreError(f"Не удалось {action}: управление окнами недоступно.") from None
    if not ok:
        title = _title(info)
        suffix = f" «{title}»" if title else ""
        raise ChoreError(f"Не удалось {action}{suffix}.")
    return info


def _remember_minimized(info: Any) -> None:
    hwnd = int(_field(info, "hwnd", 0) or 0)
    if not hwnd:
        return
    _known_windows[hwnd] = info
    if hwnd in _last_minimized:
        _last_minimized.remove(hwnd)
    _last_minimized.append(hwnd)
    if len(_last_minimized) > 64:
        del _last_minimized[:-64]


def _forget_minimized(hwnd: int) -> None:
    handle = int(hwnd)
    while handle in _last_minimized:
        _last_minimized.remove(handle)


# ---------------------------------------------------------------------------
# Действия с окнами
# ---------------------------------------------------------------------------

def minimize_window(target: Any) -> Any:
    """Свернуть окно (WindowInfo или hwnd); вернуть WindowInfo."""
    info = _resolve_window(target)
    _show_window(info, SW_MINIMIZE, "свернуть окно")
    _remember_minimized(info)
    return info


def maximize_window(target: Any) -> Any:
    """Развернуть окно на весь экран; вернуть WindowInfo."""
    info = _resolve_window(target)
    _show_window(info, SW_MAXIMIZE, "развернуть окно")
    hwnd = int(_field(info, "hwnd", 0) or 0)
    _forget_minimized(hwnd)
    _known_windows[hwnd] = info
    return info


def restore_window(target: Any) -> Any:
    """Восстановить окно из свёрнутого/развёрнутого состояния; вернуть WindowInfo."""
    info = _resolve_window(target)
    _show_window(info, SW_RESTORE, "восстановить окно")
    hwnd = int(_field(info, "hwnd", 0) or 0)
    _forget_minimized(hwnd)
    _known_windows[hwnd] = info
    return info


def minimize_active(exclude_pid: int | None = None) -> Any:
    """Свернуть активное чужое окно (или самое верхнее пользовательское)."""
    info = active_foreign_window(exclude_pid)
    if info is None:
        raise ChoreError("Не нашла активного окна, которое можно свернуть.")
    return minimize_window(info)


def maximize_active(exclude_pid: int | None = None) -> Any:
    """Развернуть активное чужое окно на весь экран."""
    info = active_foreign_window(exclude_pid)
    if info is None:
        raise ChoreError("Не нашла активного окна, которое можно развернуть.")
    return maximize_window(info)


def restore_active(exclude_pid: int | None = None) -> Any:
    """Восстановить активное чужое окно или последнее свёрнутое нами."""
    info = active_foreign_window(exclude_pid)
    if info is not None:
        return restore_window(info)
    # Убираем из стопки окна, которые уже закрыты, чтобы не копить мусор.
    _last_minimized[:] = [hwnd for hwnd in _last_minimized if _window_alive(hwnd)]
    while _last_minimized:
        hwnd = _last_minimized[-1]
        if not _window_alive(hwnd):
            _last_minimized.pop()
            continue
        known = _find_info(hwnd)
        if known is None:
            _last_minimized.pop()
            continue
        try:
            return restore_window(known)
        except ChoreError:
            _forget_minimized(hwnd)
            continue
    raise ChoreError("Не нашла окно, которое можно восстановить.")


def minimize_all_windows(exclude_pid: int | None = None) -> list[Any]:
    """Свернуть все видимые пользовательские окна (кроме своих и оболочек)."""
    own_pid = os.getpid() if exclude_pid is None else int(exclude_pid)
    try:
        windows = desktop.list_windows()
    except Exception:  # noqa: BLE001
        raise ChoreError("Не удалось получить список окон.") from None
    minimized: list[Any] = []
    for info in windows or []:
        if not _eligible(info, own_pid, allow_minimized=False):
            continue
        try:
            minimized.append(minimize_window(info))
        except ChoreError:
            continue
    return minimized


def restore_all_windows() -> list[Any]:
    """Восстановить окна, которые мы сворачивали (последние — первыми)."""
    if not _last_minimized:
        raise ChoreError("Нечего восстанавливать: я ещё не сворачивала окна.")
    hwnds = list(reversed(_last_minimized))
    _last_minimized.clear()
    restored: list[Any] = []
    for hwnd in hwnds:
        if not _window_alive(hwnd):
            continue
        info = _find_info(hwnd)
        if info is None:
            continue
        try:
            restored.append(restore_window(info))
        except ChoreError:
            continue
    return restored


def _matching(title: str, exclude_pid: int | None) -> Any:
    info = find_window(title, exclude_pid)
    if info is None:
        raise ChoreError(f"Не нашла окно по запросу «{title}».")
    return info


def minimize_matching(title: str, exclude_pid: int | None = None) -> Any:
    """Свернуть верхнее пользовательское окно, в заголовке которого есть title."""
    return minimize_window(_matching(title, exclude_pid))


def maximize_matching(title: str, exclude_pid: int | None = None) -> Any:
    """Развернуть верхнее пользовательское окно, в заголовке которого есть title."""
    return maximize_window(_matching(title, exclude_pid))


def restore_matching(title: str, exclude_pid: int | None = None) -> Any:
    """Восстановить верхнее пользовательское окно по подстроке заголовка."""
    return restore_window(_matching(title, exclude_pid))


# ---------------------------------------------------------------------------
# Скриншот в файл
# ---------------------------------------------------------------------------

def capture_screen() -> Any:
    """Снять весь виртуальный рабочий стол (обёртка для подмены в тестах)."""
    from app.vision import capture

    return capture.grab(scope="full", max_width=0, quality=92)


def _extract_jpeg(frame: Any) -> bytes:
    if frame is None:
        raise ChoreError("Не удалось сделать снимок экрана: пустой кадр.")
    if isinstance(frame, (bytes, bytearray, memoryview)):
        data = bytes(frame)
    else:
        raw = getattr(frame, "jpeg", None)
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise ChoreError("Не удалось получить JPEG-снимок экрана.")
        for attr in ("width", "height"):
            size = getattr(frame, attr, None)
            if isinstance(size, int) and not isinstance(size, bool) and size <= 0:
                raise ChoreError("Снимок экрана пустой (нулевой размер).")
        data = bytes(raw)
    if not data:
        raise ChoreError("Не удалось сделать снимок экрана: пустой кадр.")
    # JPEG начинается с маркера SOI 0xFF 0xD8.
    if len(data) < 4 or not data.startswith(b"\xff\xd8"):
        raise ChoreError("Снимок экрана повреждён: это не JPEG.")
    return data


def save_screenshot(directory: str | Path | None = None, *, now: datetime | None = None) -> Path:
    """Снять экран и сохранить JPEG в ``SCREENSHOT_DIR`` (или ``directory``).

    Имя: ``screenshot-YYYYMMDD-HHMMSS.jpg``; при совпадении — ``-2``, ``-3``…
    Существующие файлы не перезаписываются.  Возвращает путь к сохранённому
    файлу; при пустом/битом кадре или ошибке записи — :class:`ChoreError`.
    """
    try:
        frame = capture_screen()
    except ChoreError:
        raise
    except Exception:  # noqa: BLE001
        raise ChoreError("Не удалось сделать снимок экрана.") from None
    data = _extract_jpeg(frame)
    if now is None:
        moment = datetime.now()
    elif isinstance(now, datetime):
        moment = now
    else:
        raise ChoreError("Некорректное время для имени скриншота.")
    try:
        stamp = moment.strftime("%Y%m%d-%H%M%S")
    except Exception:  # noqa: BLE001
        raise ChoreError("Некорректное время для имени скриншота.") from None
    try:
        target_dir = Path(SCREENSHOT_DIR) if directory is None else Path(directory)
        target_dir.mkdir(parents=True, exist_ok=True)
    except (OSError, TypeError, ValueError):
        raise ChoreError("Не удалось подготовить папку для скриншота — проверьте доступ.") from None

    number = 1
    while True:
        name = f"screenshot-{stamp}.jpg" if number == 1 else f"screenshot-{stamp}-{number}.jpg"
        path = target_dir / name
        try:
            handle = open(path, "xb")
        except FileExistsError:
            number += 1
            if number > 9999:
                raise ChoreError("Слишком много скриншотов за одну секунду.") from None
            continue
        except OSError:
            raise ChoreError("Не удалось сохранить скриншот — проверьте доступ к папке.") from None
        try:
            with handle:
                handle.write(data)
        except OSError:
            try:
                path.unlink()
            except OSError:
                pass
            raise ChoreError("Не удалось сохранить скриншот — проверьте доступ к папке.") from None
        return path
