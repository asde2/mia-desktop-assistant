"""Построение событий Win32 INPUT и разбор имён клавиш.

Здесь нет побочных эффектов: только чистые преобразования «имя клавиши → VK»
и «текст → массив INPUT», поэтому модуль удобно тестировать без реального ввода.
"""
from __future__ import annotations

from typing import NamedTuple

from . import winapi
from .models import DesktopError


class KeySpec(NamedTuple):
    """Клавиша: виртуальный код, extended-флаг и нужен ли Shift для символа."""

    vk: int
    extended: bool = False
    shift: bool = False


# Модификаторы, которые в hotkey() отпускаются в finally.
MODIFIER_VKS = frozenset(
    {
        0x10,  # VK_SHIFT
        0x11,  # VK_CONTROL
        0x12,  # VK_MENU (Alt)
        0x5B,  # VK_LWIN
        0x5C,  # VK_RWIN
        0xA0,  # VK_LSHIFT
        0xA1,  # VK_RSHIFT
        0xA2,  # VK_LCONTROL
        0xA3,  # VK_RCONTROL
        0xA4,  # VK_LMENU
        0xA5,  # VK_RMENU (AltGr)
    }
)

# Имена приводятся к нижнему регистру, пробелы/'-'/'_' убираются при поиске.
# Значение: (виртуальный код, extended-клавиша?).
KEYS: dict[str, tuple[int, bool]] = {
    # --- редактирование / управление ---
    "backspace": (0x08, False),
    "back": (0x08, False),
    "bs": (0x08, False),
    "tab": (0x09, False),
    "enter": (0x0D, False),
    "return": (0x0D, False),
    "shift": (0x10, False),
    "ctrl": (0x11, False),
    "control": (0x11, False),
    "alt": (0x12, False),
    "pause": (0x13, False),
    "capslock": (0x14, False),
    "esc": (0x1B, False),
    "escape": (0x1B, False),
    "space": (0x20, False),
    "пробел": (0x20, False),
    # --- навигация ---
    "pageup": (0x21, True),
    "pgup": (0x21, True),
    "pagedown": (0x22, True),
    "pgdn": (0x22, True),
    "pgdown": (0x22, True),
    "end": (0x23, True),
    "home": (0x24, True),
    "left": (0x25, True),
    "arrowleft": (0x25, True),
    "up": (0x26, True),
    "arrowup": (0x26, True),
    "right": (0x27, True),
    "arrowright": (0x27, True),
    "down": (0x28, True),
    "arrowdown": (0x28, True),
    "select": (0x29, False),
    "print": (0x2A, False),
    "execute": (0x2B, False),
    "printscreen": (0x2C, True),
    "prtsc": (0x2C, True),
    "prtscr": (0x2C, True),
    "snapshot": (0x2C, True),
    "insert": (0x2D, True),
    "ins": (0x2D, True),
    "delete": (0x2E, True),
    "del": (0x2E, True),
    "help": (0x2F, False),
    # --- Windows-клавиши ---
    "win": (0x5B, True),
    "windows": (0x5B, True),
    "super": (0x5B, True),
    "meta": (0x5B, True),
    "cmd": (0x5B, True),
    "command": (0x5B, True),
    "lwin": (0x5B, True),
    "rwin": (0x5C, True),
    "apps": (0x5D, True),
    "menu": (0x5D, True),
    "contextmenu": (0x5D, True),
    "sleep": (0x5F, False),
    # --- numpad ---
    "multiply": (0x6A, False),
    "add": (0x6B, False),
    "separator": (0x6C, False),
    "subtract": (0x6D, False),
    "decimal": (0x6E, False),
    "divide": (0x6F, True),
    "numlock": (0x90, True),
    "scrolllock": (0x91, False),
    "scroll": (0x91, False),
    # --- раздельные модификаторы ---
    "lshift": (0xA0, False),
    "rshift": (0xA1, False),
    "lctrl": (0xA2, False),
    "rctrl": (0xA3, True),
    "lalt": (0xA4, False),
    "ralt": (0xA5, True),
    "altgr": (0xA5, True),
    # --- мультимедиа / браузерные ---
    "browserback": (0xA6, False),
    "browserforward": (0xA7, False),
    "browserrefresh": (0xA8, False),
    "browserstop": (0xA9, False),
    "browsersearch": (0xAA, False),
    "browserfavorites": (0xAB, False),
    "browserhome": (0xAC, False),
    "volumemute": (0xAD, False),
    "mute": (0xAD, False),
    "volumedown": (0xAE, False),
    "volumeup": (0xAF, False),
    "medianext": (0xB0, False),
    "nexttrack": (0xB0, False),
    "mediaprev": (0xB1, False),
    "prevtrack": (0xB1, False),
    "mediastop": (0xB2, False),
    "mediaplaypause": (0xB3, False),
    "playpause": (0xB3, False),
    "play": (0xB3, False),
    "launchmail": (0xB4, False),
    "launchmedia": (0xB5, False),
    "launchapp1": (0xB6, False),
    "launchapp2": (0xB7, False),
}
for _i in range(1, 25):
    KEYS[f"f{_i}"] = (0x6F + _i, False)  # F1 = 0x70 ... F24 = 0x87
for _i in range(10):
    KEYS[f"num{_i}"] = (0x60 + _i, False)
    KEYS[f"numpad{_i}"] = (0x60 + _i, False)
del _i

# Диапазоны, символы из которых надёжнее вставлять через буфер обмена:
# эмодзи, пиктограммы, стрелки, звёздочки и т.п. (включая BMP-эмодзи).
_EMOJI_RANGES = (
    (0x2190, 0x2BFF),  # стрелки, математика, рамки, геометрия, dingbats, ⭐ и пр.
    (0x2300, 0x23FF),  # ⌚⏰⏳
    (0x1F000, 0x1FAFF),  # основные эмодзи, флаги, пиктограммы
    (0xE0020, 0xE007F),  # теги флагов
)
_EMOJI_JOINERS = frozenset({0x200D, 0xFE0E, 0xFE0F, 0x20E3})


def _normalize_name(name: str) -> tuple[str, str]:
    low = name.strip().lower()
    compact = low.replace(" ", "").replace("-", "").replace("_", "")
    return low, compact


def resolve_key(name: str) -> KeySpec:
    """Превратить имя клавиши ("enter", "f5", "a", "!") в :class:`KeySpec`."""
    if not isinstance(name, str):
        raise DesktopError("имя клавиши должно быть строкой")
    raw = name.strip()
    if not raw:
        raise DesktopError("пустое имя клавиши")
    if len(raw) == 1:
        ch = raw
        if ch.isascii() and ch.isalpha():
            return KeySpec(ord(ch.upper()), False, False)
        if ch.isascii() and ch.isdigit():
            return KeySpec(ord(ch), False, False)
        if ch.isprintable():
            shift = False
            try:
                vk, shift = winapi.vk_key_scan(ch)
            except DesktopError:
                raise
            if vk:
                return KeySpec(int(vk), False, bool(shift))
        raise DesktopError(f"неизвестная клавиша: {raw!r}")
    low, compact = _normalize_name(raw)
    entry = KEYS.get(low) or KEYS.get(compact)
    if entry is None:
        raise DesktopError(f"неизвестная клавиша: {raw!r}")
    return KeySpec(int(entry[0]), bool(entry[1]), False)


def split_hotkey(keys: str | list[str] | tuple[str, ...]) -> list[str]:
    """Разобрать "ctrl+shift+s" или ["ctrl", "shift", "s"] на имена клавиш."""
    if isinstance(keys, str):
        raw = keys.strip()
        if not raw:
            raise DesktopError("пустая комбинация клавиш")
        if raw == "+":
            return ["+"]
        if raw.endswith("++"):
            parts = [p.strip() for p in raw[:-2].split("+")] + ["+"]
        else:
            parts = [p.strip() for p in raw.split("+")]
        if not parts or any(p == "" for p in parts):
            raise DesktopError(f"не удалось разобрать комбинацию клавиш: {keys!r}")
        return parts
    if isinstance(keys, (list, tuple)):
        parts = []
        for item in keys:
            if not isinstance(item, str) or not item.strip():
                raise DesktopError("комбинация клавиш должна состоять из непустых строк")
            parts.append(item.strip())
        if not parts:
            raise DesktopError("пустая комбинация клавиш")
        return parts
    raise DesktopError("комбинация клавиш должна быть строкой или списком строк")


def parse_hotkey(
    keys: str | list[str] | tuple[str, ...],
) -> tuple[list[KeySpec], list[KeySpec]]:
    """Вернуть ``(модификаторы, основные клавиши)`` для hotkey()."""
    parts = split_hotkey(keys)
    modifiers: list[KeySpec] = []
    main: list[KeySpec] = []
    seen: set[int] = set()
    for part in parts:
        spec = resolve_key(part)
        if spec.vk in MODIFIER_VKS:
            if spec.vk not in seen:
                modifiers.append(spec)
                seen.add(spec.vk)
        else:
            main.append(spec)
    if not main:
        raise DesktopError(
            "в комбинации нет основной клавиши — нужна хотя бы одна обычная клавиша"
        )
    return modifiers, main


# --------------------------------------------------------------------------- #
# Построение INPUT
# --------------------------------------------------------------------------- #
def mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> winapi.INPUT:
    """Собрать событие мыши SendInput."""
    inp = winapi.INPUT()
    inp.type = winapi.INPUT_MOUSE
    inp.u.mi = winapi.MOUSEINPUT(
        dx=int(dx),
        dy=int(dy),
        mouseData=int(data) & 0xFFFFFFFF,
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=0,
    )
    return inp


def key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> winapi.INPUT:
    """Собрать клавиатурное событие SendInput (VK или Unicode-код в wScan)."""
    inp = winapi.INPUT()
    inp.type = winapi.INPUT_KEYBOARD
    inp.u.ki = winapi.KEYBDINPUT(
        wVk=int(vk) & 0xFFFF,
        wScan=int(scan) & 0xFFFF,
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=0,
    )
    return inp


def key_event(spec: KeySpec, up: bool = False) -> winapi.INPUT:
    """Событие нажатия/отпускания клавиши с корректными scan code и extended-флагом."""
    flags = winapi.KEYEVENTF_EXTENDEDKEY if spec.extended else 0
    if up:
        flags |= winapi.KEYEVENTF_KEYUP
    scan = 0
    try:
        scan = int(winapi.map_virtual_key(spec.vk, 0) or 0)
    except DesktopError:
        scan = 0
    return key_input(spec.vk, scan, flags)


def normalize_typed_text(text: str) -> str:
    """Переводы строк → CR (так их понимают Edit-контролы при WM_CHAR)."""
    return text.replace("\r\n", "\r").replace("\n", "\r")


def unicode_inputs(text: str) -> list[winapi.INPUT]:
    """Пары KEYEVENTF_UNICODE down/up на каждый UTF-16 code unit текста."""
    normalized = normalize_typed_text(text)
    try:
        data = normalized.encode("utf-16-le")
    except UnicodeEncodeError:
        data = normalized.encode("utf-16-le", "surrogatepass")
    events: list[winapi.INPUT] = []
    for offset in range(0, len(data), 2):
        unit = data[offset] | (data[offset + 1] << 8)
        events.append(key_input(0, unit, winapi.KEYEVENTF_UNICODE))
        events.append(key_input(0, unit, winapi.KEYEVENTF_UNICODE | winapi.KEYEVENTF_KEYUP))
    return events


def is_emoji_char(ch: str) -> bool:
    cp = ord(ch)
    if cp in _EMOJI_JOINERS:
        return True
    return any(low <= cp <= high for low, high in _EMOJI_RANGES)


def has_emoji(text: str) -> bool:
    return any(is_emoji_char(ch) for ch in text)


def needs_paste(text: str) -> bool:
    """Выбор способа для type_text(method="auto"): длинный, многострочный или эмодзи."""
    return len(text) > 80 or "\n" in text or "\r" in text or has_emoji(text)
