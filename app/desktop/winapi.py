"""Тонкие ctypes-обёртки над Win32 API для :mod:`app.desktop`.

Модуль импортируется на любой платформе: на не-Windows DLL не загружаются,
``WINDOWS_READY`` равно ``False``, а вызовы обёрток поднимают :class:`DesktopError`.
Никаких subprocess/PowerShell/cmd здесь нет — только user32 и kernel32.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from ctypes import (
    POINTER,
    Structure,
    Union,
    byref,
    c_int,
    c_long,
    c_short,
    c_size_t,
    c_ssize_t,
    c_uint,
    c_ulong,
    c_ushort,
    c_void_p,
    c_wchar,
    c_wchar_p,
)

from .models import DesktopError

log = logging.getLogger("desktop.winapi")

IS_WINDOWS = sys.platform == "win32"

# --------------------------------------------------------------------------- #
# Базовые типы Win32. Определены вручную, чтобы импорт не зависел от
# ctypes.wintypes (на не-Windows он может отсутствовать).
# --------------------------------------------------------------------------- #
LONG = c_long
DWORD = c_ulong
WORD = c_ushort
BYTE = ctypes.c_ubyte
SHORT = c_short
BOOL = c_int
UINT = c_uint
ULONG_PTR = c_size_t
SIZE_T = c_size_t
HANDLE = c_void_p
HGLOBAL = c_void_p
HWND = c_void_p
LPVOID = c_void_p
LPCWSTR = c_wchar_p
LPWSTR = c_wchar_p
WPARAM = c_size_t
LPARAM = c_ssize_t
LRESULT = c_ssize_t
WCHAR = c_wchar
# WINFUNCTYPE есть только в Windows-сборке ctypes; на других платформах
# используем CFUNCTYPE, чтобы модуль импортировался везде.
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
WNDENUMPROC = _FUNCTYPE(BOOL, HWND, LPARAM)


class POINT(Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class RECT(Structure):
    _fields_ = [
        ("left", LONG),
        ("top", LONG),
        ("right", LONG),
        ("bottom", LONG),
    ]


# --------------------------------------------------------------------------- #
# SendInput structures (раскладка должна совпадать с Win32 INPUT).
# --------------------------------------------------------------------------- #
class MOUSEINPUT(Structure):
    _fields_ = [
        ("dx", LONG),
        ("dy", LONG),
        ("mouseData", DWORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(Structure):
    _fields_ = [
        ("wVk", WORD),
        ("wScan", WORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(Structure):
    _fields_ = [
        ("uMsg", DWORD),
        ("wParamL", WORD),
        ("wParamH", WORD),
    ]


class _INPUTUNION(Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(Structure):
    _fields_ = [("type", DWORD), ("u", _INPUTUNION)]


# --------------------------------------------------------------------------- #
# Константы Win32
# --------------------------------------------------------------------------- #
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B

SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWNOACTIVATE = 4
SW_SHOW = 5
SW_RESTORE = 9

HWND_TOP = 0
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ASFW_ANY = 0xFFFFFFFF
LSFW_UNLOCK = 2

# --------------------------------------------------------------------------- #
# Загрузка DLL. На не-Windows user32/kernel32 остаются None.
# --------------------------------------------------------------------------- #
user32 = None
kernel32 = None
_load_error = ""
if IS_WINDOWS:
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception as exc:  # pragma: no cover - только на сломанной Windows
        _load_error = f"не удалось загрузить библиотеки Windows API: {exc}"
        user32 = None
        kernel32 = None
else:
    _load_error = "прямое управление рабочим столом доступно только в Windows"

# LOAD_ERROR и WINDOWS_READY читаются обёртками и публичным API.
LOAD_ERROR = _load_error
WINDOWS_READY = bool(
    IS_WINDOWS and user32 is not None and kernel32 is not None and not _load_error
)


def _proto(dll, name, restype, argtypes) -> None:
    """Настроить прототип функции; отсутствие функции в старой Windows не фатально."""
    if dll is None:
        return
    try:
        fn = getattr(dll, name)
        fn.restype = restype
        fn.argtypes = list(argtypes)
    except (AttributeError, TypeError, OSError):  # pragma: no cover - экзотика
        log.debug("не удалось настроить прототип %s", name)


if user32 is not None and kernel32 is not None:
    # ---- user32: ввод -----------------------------------------------------
    _proto(user32, "SendInput", UINT, (UINT, POINTER(INPUT), c_int))
    _proto(user32, "GetCursorPos", BOOL, (POINTER(POINT),))
    _proto(user32, "GetSystemMetrics", c_int, (c_int,))
    _proto(user32, "MapVirtualKeyW", UINT, (UINT, UINT))
    _proto(user32, "VkKeyScanW", SHORT, (WORD,))
    _proto(user32, "keybd_event", None, (BYTE, BYTE, DWORD, ULONG_PTR))
    # ---- user32: окна -----------------------------------------------------
    _proto(user32, "GetForegroundWindow", HWND, ())
    _proto(user32, "EnumWindows", BOOL, (WNDENUMPROC, LPARAM))
    _proto(user32, "IsWindowVisible", BOOL, (HWND,))
    _proto(user32, "IsWindow", BOOL, (HWND,))
    _proto(user32, "IsIconic", BOOL, (HWND,))
    _proto(user32, "GetWindowTextLengthW", c_int, (HWND,))
    _proto(user32, "GetWindowTextW", c_int, (HWND, LPVOID, c_int))
    _proto(user32, "GetClassNameW", c_int, (HWND, LPVOID, c_int))
    _proto(user32, "GetWindowThreadProcessId", DWORD, (HWND, POINTER(DWORD)))
    _proto(user32, "GetWindowRect", BOOL, (HWND, POINTER(RECT)))
    _proto(user32, "ShowWindow", BOOL, (HWND, c_int))
    _proto(user32, "AttachThreadInput", BOOL, (DWORD, DWORD, BOOL))
    _proto(user32, "BringWindowToTop", BOOL, (HWND,))
    _proto(user32, "SetForegroundWindow", BOOL, (HWND,))
    _proto(user32, "SetWindowPos", BOOL, (HWND, HWND, c_int, c_int, c_int, c_int, UINT))
    _proto(user32, "AllowSetForegroundWindow", BOOL, (DWORD,))
    _proto(user32, "LockSetForegroundWindow", BOOL, (UINT,))
    _proto(user32, "SwitchToThisWindow", None, (HWND, BOOL))
    # ---- user32: буфер обмена ---------------------------------------------
    _proto(user32, "OpenClipboard", BOOL, (HWND,))
    _proto(user32, "CloseClipboard", BOOL, ())
    _proto(user32, "EmptyClipboard", BOOL, ())
    _proto(user32, "IsClipboardFormatAvailable", BOOL, (UINT,))
    _proto(user32, "GetClipboardData", HANDLE, (UINT,))
    _proto(user32, "SetClipboardData", HANDLE, (UINT, HANDLE))
    # ---- user32: DPI -------------------------------------------------------
    _proto(user32, "SetProcessDpiAwarenessContext", BOOL, (c_void_p,))
    _proto(user32, "SetProcessDPIAware", BOOL, ())
    # ---- kernel32 ----------------------------------------------------------
    _proto(kernel32, "OpenProcess", HANDLE, (DWORD, BOOL, DWORD))
    _proto(kernel32, "QueryFullProcessImageNameW", BOOL, (HANDLE, DWORD, LPVOID, POINTER(DWORD)))
    _proto(kernel32, "CloseHandle", BOOL, (HANDLE,))
    _proto(kernel32, "GetCurrentThreadId", DWORD, ())
    _proto(kernel32, "GetCurrentProcessId", DWORD, ())
    _proto(kernel32, "GlobalAlloc", HGLOBAL, (UINT, SIZE_T))
    _proto(kernel32, "GlobalLock", LPVOID, (HGLOBAL,))
    _proto(kernel32, "GlobalUnlock", BOOL, (HGLOBAL,))
    _proto(kernel32, "GlobalFree", HGLOBAL, (HGLOBAL,))


# --------------------------------------------------------------------------- #
# DPI awareness
# --------------------------------------------------------------------------- #
_dpi_lock = threading.Lock()
_dpi_done = False


def enable_dpi_awareness() -> None:
    """Включить per-monitor DPI awareness (идемпотентно, best effort).

    Без этого координаты курсора и размеры окон на мониторах с масштабом
    ≠100% не совпадают с физическими пикселями, в которые попадает SendInput.
    """
    global _dpi_done
    if not WINDOWS_READY or _dpi_done:
        return
    with _dpi_lock:
        if _dpi_done:
            return
        # Windows 10 1703+: PROCESS_PER_MONITOR_DPI_AWARE_V2 (-4)
        try:
            fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
            if fn is not None and fn(c_void_p(-4)):
                _dpi_done = True
                return
        except Exception:
            pass
        # Windows 8.1+: PROCESS_PER_MONITOR_DPI_AWARE = 2 (HRESULT)
        try:
            shcore = ctypes.WinDLL("shcore")
            fn = shcore.SetProcessDpiAwareness
            fn.restype = c_long
            fn.argtypes = [c_int]
            if int(fn(2)) == 0:
                _dpi_done = True
                return
        except Exception:
            pass
        # Vista/7 fallback: system DPI aware.
        try:
            fn = getattr(user32, "SetProcessDPIAware", None)
            if fn is not None:
                fn()
        except Exception:
            pass
        # Даже если вызовы не удались (awareness уже задан манифестом/Qt),
        # повторять их бессмысленно.
        _dpi_done = True


def _dll_call(dll, name, *args):
    """Вызвать функцию WinAPI, превратив технические сбои в DesktopError."""
    if not WINDOWS_READY:
        raise DesktopError(LOAD_ERROR or "прямое управление Windows недоступно")
    if dll is None:
        raise DesktopError(LOAD_ERROR or "библиотеки Windows API не загружены")
    fn = getattr(dll, name, None)
    if fn is None:
        raise DesktopError(f"функция Windows API {name} недоступна в этой версии Windows")
    try:
        return fn(*args)
    except DesktopError:
        raise
    except (ctypes.ArgumentError, OSError, ValueError) as exc:
        raise DesktopError(f"ошибка вызова Windows API {name}: {exc}") from exc


# --------------------------------------------------------------------------- #
# Ввод (user32.SendInput / курсор / метрики экрана)
# --------------------------------------------------------------------------- #
def send_inputs(inputs: list[INPUT]) -> None:
    """Отправить массив INPUT одной пачкой. При отказе Windows — DesktopError."""
    if not inputs:
        return
    arr = (INPUT * len(inputs))(*inputs)
    sent = _dll_call(user32, "SendInput", len(inputs), arr, ctypes.sizeof(INPUT))
    sent = int(sent or 0)
    if sent != len(inputs):
        code = ctypes.get_last_error()
        raise DesktopError(
            "Windows отклонила ввод (SendInput приняла "
            f"{sent} из {len(inputs)} событий, код {code}); возможно, активно "
            "окно с правами администратора, экран заблокирован или ввод запрещён политикой"
        )


def get_cursor_pos() -> tuple[int, int]:
    point = POINT()
    if not _dll_call(user32, "GetCursorPos", byref(point)):
        raise DesktopError("не удалось получить позицию курсора")
    return int(point.x), int(point.y)


def get_system_metrics(index: int) -> int:
    return int(_dll_call(user32, "GetSystemMetrics", int(index)) or 0)


def map_virtual_key(vk: int, map_type: int = 0) -> int:
    return int(_dll_call(user32, "MapVirtualKeyW", int(vk), int(map_type)) or 0)


def vk_key_scan(ch: str) -> tuple[int, bool]:
    """Виртуальный код символа в текущей раскладке и признак нужного Shift."""
    code = int(_dll_call(user32, "VkKeyScanW", WORD(ord(ch))))
    if code == -1 or (code & 0xFF) in (0, 0xFF):
        return 0, False
    return code & 0xFF, bool(code & 0x100)


def keybd_event(vk: int, scan: int = 0, flags: int = 0, extra: int = 0) -> None:
    _dll_call(user32, "keybd_event", int(vk), int(scan), int(flags), int(extra))


# --------------------------------------------------------------------------- #
# Окна
# --------------------------------------------------------------------------- #
def get_foreground_hwnd() -> int:
    try:
        return int(_dll_call(user32, "GetForegroundWindow") or 0)
    except DesktopError:
        raise


def enum_windows() -> list[int]:
    handles: list[int] = []

    def _cb(hwnd, _lparam):
        try:
            value = int(hwnd or 0)
            if value:
                handles.append(value)
        except Exception:  # pragma: no cover - callback не должен ронять ctypes
            log.debug("EnumWindows callback failed", exc_info=True)
        return True

    callback = WNDENUMPROC(_cb)
    ok = _dll_call(user32, "EnumWindows", callback, 0)
    if not ok:
        raise DesktopError(
            f"не удалось перечислить окна (код {ctypes.get_last_error()})"
        )
    return handles


def get_window_title(hwnd: int) -> str:
    h = int(hwnd)
    length = int(_dll_call(user32, "GetWindowTextLengthW", h) or 0)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 2)
    copied = int(_dll_call(user32, "GetWindowTextW", h, buf, length + 1) or 0)
    title = buf.value
    return title[:copied] if copied > 0 else title


def get_class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    copied = int(_dll_call(user32, "GetClassNameW", int(hwnd), buf, 256) or 0)
    name = buf.value
    return name[:copied] if copied > 0 else name


def get_window_pid(hwnd: int) -> int:
    pid = DWORD(0)
    _dll_call(user32, "GetWindowThreadProcessId", int(hwnd), byref(pid))
    return int(pid.value)


def get_window_thread_id(hwnd: int) -> int:
    return int(_dll_call(user32, "GetWindowThreadProcessId", int(hwnd), None) or 0)


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = RECT()
    if not _dll_call(user32, "GetWindowRect", int(hwnd), byref(rect)):
        return None
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def is_window_visible(hwnd: int) -> bool:
    return bool(_dll_call(user32, "IsWindowVisible", int(hwnd)))


def is_iconic(hwnd: int) -> bool:
    return bool(_dll_call(user32, "IsIconic", int(hwnd)))


def is_window(hwnd: int) -> bool:
    return bool(_dll_call(user32, "IsWindow", int(hwnd)))


def process_name(pid: int) -> str:
    """Имя исполняемого файла процесса (только basename), "" если недоступно."""
    try:
        pid_value = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid_value <= 0:
        return ""
    try:
        handle = _dll_call(kernel32, "OpenProcess", PROCESS_QUERY_LIMITED_INFORMATION, 0, pid_value)
    except DesktopError:
        return ""
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = DWORD(len(buf))
        ok = _dll_call(kernel32, "QueryFullProcessImageNameW", handle, 0, buf, byref(size))
        if not ok:
            return ""
        return os.path.basename(buf.value)
    except DesktopError:
        return ""
    finally:
        try:
            _dll_call(kernel32, "CloseHandle", handle)
        except DesktopError:
            pass


def show_window(hwnd: int, cmd: int) -> bool:
    return bool(_dll_call(user32, "ShowWindow", int(hwnd), int(cmd)))


def get_current_thread_id() -> int:
    return int(_dll_call(kernel32, "GetCurrentThreadId") or 0)


def attach_thread_input(attach: int, attach_to: int, enable: bool) -> bool:
    return bool(
        _dll_call(user32, "AttachThreadInput", int(attach), int(attach_to), 1 if enable else 0)
    )


def allow_set_foreground_window(pid: int) -> bool:
    return bool(_dll_call(user32, "AllowSetForegroundWindow", DWORD(int(pid) & 0xFFFFFFFF)))


def lock_set_foreground_window(lock: bool) -> bool:
    return bool(_dll_call(user32, "LockSetForegroundWindow", DWORD(1 if lock else LSFW_UNLOCK)))


def set_window_pos(
    hwnd: int,
    insert_after: int,
    x: int,
    y: int,
    cx: int,
    cy: int,
    flags: int,
) -> bool:
    return bool(
        _dll_call(
            user32,
            "SetWindowPos",
            int(hwnd),
            int(insert_after),
            int(x),
            int(y),
            int(cx),
            int(cy),
            int(flags),
        )
    )


def bring_window_to_top(hwnd: int) -> bool:
    return bool(_dll_call(user32, "BringWindowToTop", int(hwnd)))


def set_foreground_window(hwnd: int) -> bool:
    return bool(_dll_call(user32, "SetForegroundWindow", int(hwnd)))


def switch_to_this_window(hwnd: int, alt_tab: bool = False) -> None:
    """Незадокументированный, но стабильный обход foreground lock (как Alt+Tab)."""
    _dll_call(user32, "SwitchToThisWindow", int(hwnd), 1 if alt_tab else 0)


# --------------------------------------------------------------------------- #
# Буфер обмена (CF_UNICODETEXT)
# --------------------------------------------------------------------------- #
def _open_clipboard(retries: int = 10, delay: float = 0.02) -> None:
    for attempt in range(retries):
        if _dll_call(user32, "OpenClipboard", None):
            return
        if attempt + 1 < retries:
            time.sleep(delay)
    raise DesktopError("буфер обмена занят другим приложением — попробуйте ещё раз")


def clipboard_read() -> str:
    """Прочитать текст из буфера обмена (CF_UNICODETEXT)."""
    _open_clipboard()
    try:
        if not _dll_call(user32, "IsClipboardFormatAvailable", CF_UNICODETEXT):
            return ""
        handle = _dll_call(user32, "GetClipboardData", CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = _dll_call(kernel32, "GlobalLock", handle)
        if not ptr:
            raise DesktopError("не удалось получить доступ к буферу обмена")
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _dll_call(kernel32, "GlobalUnlock", handle)
    finally:
        _dll_call(user32, "CloseClipboard")


def clipboard_write(text: str) -> None:
    """Положить текст в буфер обмена (CF_UNICODETEXT), заменив содержимое."""
    data = str(text).encode("utf-16-le", "surrogatepass") + b"\x00\x00"
    _open_clipboard()
    try:
        if not _dll_call(user32, "EmptyClipboard"):
            raise DesktopError("не удалось очистить буфер обмена")
        handle = _dll_call(kernel32, "GlobalAlloc", GMEM_MOVEABLE, len(data))
        if not handle:
            raise DesktopError("не удалось выделить память для буфера обмена")
        ptr = _dll_call(kernel32, "GlobalLock", handle)
        if not ptr:
            _dll_call(kernel32, "GlobalFree", handle)
            raise DesktopError("не удалось заблокировать память буфера обмена")
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            _dll_call(kernel32, "GlobalUnlock", handle)
        if not _dll_call(user32, "SetClipboardData", CF_UNICODETEXT, handle):
            _dll_call(kernel32, "GlobalFree", handle)
            raise DesktopError("Windows не приняла данные в буфер обмена")
        # Память после успешного SetClipboardData принадлежит буферу обмена,
        # поэтому GlobalFree здесь вызывать нельзя.
    finally:
        _dll_call(user32, "CloseClipboard")
