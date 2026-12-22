"""Мия 3.4: быстрый индекс окон по процессу, PID и HWND.

Один проход по ``app.desktop.list_windows()`` (z-порядок: сверху вниз) строит
карты ``process_id -> окна``, ``нормализованное имя процесса -> окна`` и
``hwnd -> WindowInfo``.  Повторные запросы в пределах TTL (по умолчанию 1.5 с)
не вызывают перечисление окон заново; после TTL, ``invalidate()`` или
``snapshot(force=True)`` индекс перестраивается.

Публичный API:
    WindowIndex, WindowIndexError
    normalize_process_name, PROCESS_ALIASES
    get_window_index, reset_window_index_for_tests

Честное ограничение: в Win32 нет API, который одним вызовом отдаёт список
top-level окон процесса; поэтому первый запрос после TTL делает одно
перечисление окон (EnumWindows через desktop.list_windows), а дальше поиск
идёт напрямую по картам O(1) без сканирования заголовков.  Заголовки для
поиска по процессу не используются.
"""
from __future__ import annotations

import posixpath
import threading
import time
from typing import Any, Callable, Iterable

__all__ = [
    "WindowIndex",
    "WindowIndexError",
    "PROCESS_ALIASES",
    "normalize_process_name",
    "get_window_index",
    "reset_window_index_for_tests",
]


class WindowIndexError(RuntimeError):
    """Не удалось получить или разобрать список окон."""


# Разумные разговорные/русские алиасы процессов.  Ключи и значения — уже в
# нормализованном виде (нижний регистр, ё→е, без пути и .exe).
PROCESS_ALIASES: dict[str, str] = {
    # Telegram
    "telegram": "telegram", "телеграм": "telegram", "телеграмм": "telegram",
    "телега": "telegram", "тг": "telegram", "telegram desktop": "telegram",
    "telegramdesktop": "telegram",
    # Chrome
    "chrome": "chrome", "хром": "chrome", "гугл хром": "chrome",
    "google chrome": "chrome",
    # Notepad
    "notepad": "notepad", "блокнот": "notepad",
    # Word
    "winword": "winword", "word": "winword", "ворд": "winword",
    "microsoft word": "winword", "ms word": "winword",
    # Excel
    "excel": "excel", "эксель": "excel", "microsoft excel": "excel",
    "ms excel": "excel",
    # Калькулятор (calc.exe в старых версиях, CalculatorApp в новых)
    "calculator": "calculator", "calculatorapp": "calculator", "calc": "calculator",
    "калькулятор": "calculator", "кальк": "calculator",
    # Проводник, терминалы, браузеры
    "explorer": "explorer", "проводник": "explorer",
    "cmd": "cmd", "командная строка": "cmd", "command prompt": "cmd",
    "terminal": "terminal", "windowsterminal": "terminal",
    "windows terminal": "terminal", "терминал": "terminal", "wt": "terminal",
    "firefox": "firefox", "фаерфокс": "firefox", "мозила": "firefox",
    "mozilla firefox": "firefox",
    "msedge": "msedge", "edge": "msedge", "эдж": "msedge",
    "microsoft edge": "msedge",
    "opera": "opera", "опера": "opera",
    # Мессенджеры и прочие частые программы
    "discord": "discord", "дискорд": "discord",
    "whatsapp": "whatsapp", "ватсап": "whatsapp", "вотсап": "whatsapp",
    "ватсапп": "whatsapp",
    "spotify": "spotify", "спотифай": "spotify",
    "steam": "steam", "стим": "steam",
    "mspaint": "mspaint", "paint": "mspaint", "паинт": "mspaint", "пейнт": "mspaint",
    "code": "code", "vscode": "code", "vs code": "code", "вскод": "code",
    "вс код": "code",
    "pycharm": "pycharm", "пайчарм": "pycharm",
    "zoom": "zoom", "зум": "zoom",
    "wordpad": "wordpad", "вордпад": "wordpad",
}

_QUOTES = " \t\r\n\"'«»`“”„"


def _strip_quotes(value: str) -> str:
    result = value.strip()
    while len(result) >= 2 and result[0] in _QUOTES and result[-1] in _QUOTES:
        result = result[1:-1].strip()
    return result.strip(_QUOTES)


def normalize_process_name(value: Any) -> str:
    """Нормализовать имя процесса: путь → basename, регистр, ``.exe``, алиасы.

    Примеры: ``"C:\\\\Program Files\\\\Telegram Desktop\\\\Telegram.EXE"`` →
    ``"telegram"``; ``"Хром"`` → ``"chrome"``; ``"Блокнот"`` → ``"notepad"``;
    ``"  \"notepad.exe\"  "`` → ``"notepad"``.  Пустое/неизвестное → ``""``.
    """
    if not isinstance(value, str):
        return ""
    text = _strip_quotes(value).replace("\\", "/").strip()
    if not text:
        return ""
    name = posixpath.basename(text.rstrip("/"))
    name = _strip_quotes(name).strip().lower().replace("ё", "е")
    if not name:
        return ""
    if name.endswith(".exe"):
        name = name[:-4]
    name = " ".join(name.split())
    if not name:
        return ""
    return PROCESS_ALIASES.get(name, name)


def _default_loader() -> list[Any]:
    from app import desktop

    return desktop.list_windows()


def _query_pid(process: Any) -> int | None:
    """Если запрос — PID (int или строка цифр), вернуть его; иначе None."""
    if isinstance(process, bool) or process is None:
        return None
    if isinstance(process, int):
        return process if process > 0 else None
    if isinstance(process, str):
        raw = _strip_quotes(process)
        if raw.isdigit():
            pid = int(raw)
            return pid if pid > 0 else None
    return None


class WindowIndex:
    """Потокобезопасный TTL-индекс окон: PID / процесс / hwnd → WindowInfo."""

    def __init__(
        self,
        loader: Callable[[], Iterable[Any]] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = 1.5,
    ) -> None:
        if loader is not None and not callable(loader):
            raise TypeError("loader должен быть вызываемой функцией без аргументов")
        if not callable(clock):
            raise TypeError("clock должен быть вызываемой функцией без аргументов")
        try:
            ttl_value = float(ttl)
        except (TypeError, ValueError):
            raise TypeError("ttl должен быть числом секунд") from None
        self._loader = loader if loader is not None else _default_loader
        self._clock = clock
        self._ttl = max(0.0, ttl_value)
        self._lock = threading.RLock()
        self._snapshot: list[Any] = []
        self._by_pid: dict[int, list[Any]] = {}
        self._by_process: dict[str, list[Any]] = {}
        self._by_hwnd: dict[int, Any] = {}
        self._last_refresh: float | None = None
        self._refresh_count = 0
        self._last_error: str | None = None
        self._invalidated = True

    # --- служебное -----------------------------------------------------
    @property
    def ttl(self) -> float:
        return self._ttl

    @property
    def refresh_count(self) -> int:
        """Сколько раз индекс успешно перестраивался (для тестов/статистики)."""
        with self._lock:
            return self._refresh_count

    @property
    def last_error(self) -> str | None:
        """Текст последней ошибки загрузчика (None, если последний раз всё ок)."""
        with self._lock:
            return self._last_error

    @property
    def loaded(self) -> bool:
        with self._lock:
            return self._last_refresh is not None and self._last_error is None

    def invalidate(self) -> None:
        """Пометить кэш устаревшим: следующий запрос перестроит индекс."""
        with self._lock:
            self._invalidated = True
            self._last_refresh = None
            self._last_error = None
            self._snapshot = []
            self._by_pid = {}
            self._by_process = {}
            self._by_hwnd = {}

    def _is_fresh(self, now: float, force: bool) -> bool:
        if force or self._invalidated or self._last_refresh is None:
            return False
        # Неудачная попытка тоже кэшируется на TTL, чтобы не дёргать больной loader.
        return (now - self._last_refresh) < self._ttl

    def _rebuild(self, windows: Iterable[Any]) -> None:
        snapshot: list[Any] = []
        by_pid: dict[int, list[Any]] = {}
        by_process: dict[str, list[Any]] = {}
        by_hwnd: dict[int, Any] = {}
        for info in windows or []:
            if info is None:
                continue
            snapshot.append(info)
            try:
                hwnd = int(getattr(info, "hwnd", 0) or 0)
            except (TypeError, ValueError):
                hwnd = 0
            if hwnd:
                by_hwnd[hwnd] = info
            try:
                pid = int(getattr(info, "process_id", 0) or 0)
            except (TypeError, ValueError):
                pid = 0
            by_pid.setdefault(pid, []).append(info)
            raw_name = getattr(info, "process_name", "") or ""
            key = normalize_process_name(raw_name)
            if key:
                by_process.setdefault(key, []).append(info)
        self._snapshot = snapshot
        self._by_pid = by_pid
        self._by_process = by_process
        self._by_hwnd = by_hwnd

    def snapshot(self, force: bool = False) -> list[Any]:
        """Вернуть текущий список окон (z-порядок), при необходимости обновив его.

        Загрузчик вызывается не чаще раза в TTL (или после invalidate/force).
        Ошибки загрузчика не выбрасываются наружу: они попадают в
        ``last_error``, а индекс возвращает последний удачный снимок (или []).
        """
        with self._lock:
            now = float(self._clock())
            if self._is_fresh(now, bool(force)):
                return list(self._snapshot)
            try:
                loaded = self._loader()
                windows = list(loaded) if loaded is not None else []
            except Exception as exc:  # noqa: BLE001 — мягкая деградация
                self._last_error = f"не удалось получить список окон ({type(exc).__name__})"
                self._last_refresh = now
                self._invalidated = False
                return list(self._snapshot)
            self._rebuild(windows)
            self._last_refresh = now
            self._refresh_count += 1
            self._last_error = None
            self._invalidated = False
            return list(self._snapshot)

    # --- запросы -------------------------------------------------------
    def windows_for_process(
        self,
        process: Any,
        *,
        exclude_pid: int | None = None,
        include_minimized: bool = False,
    ) -> list[Any]:
        """Окна процесса (topmost-first) или окна PID; без сканирования заголовков."""
        pid = _query_pid(process)
        key = None if pid is not None else normalize_process_name(process)
        if pid is None and not key:
            return []
        with self._lock:
            self.snapshot()
            if pid is not None:
                found = list(self._by_pid.get(pid, []))
            else:
                found = list(self._by_process.get(key or "", []))
            exclude = int(exclude_pid) if exclude_pid is not None else None
            result: list[Any] = []
            for info in found:
                try:
                    info_pid = int(getattr(info, "process_id", 0) or 0)
                except (TypeError, ValueError):
                    info_pid = 0
                if exclude is not None and info_pid == exclude:
                    continue
                if not include_minimized and bool(getattr(info, "minimized", False)):
                    continue
                result.append(info)
            return result

    def top_for_process(
        self,
        process: Any,
        *,
        exclude_pid: int | None = None,
        include_minimized: bool = False,
    ) -> Any | None:
        """Самое верхнее окно процесса (или None)."""
        windows = self.windows_for_process(
            process, exclude_pid=exclude_pid, include_minimized=include_minimized
        )
        return windows[0] if windows else None

    def by_hwnd(self, hwnd: Any) -> Any | None:
        """Найти окно по HWND (int или строка цифр)."""
        if isinstance(hwnd, bool) or hwnd is None:
            return None
        try:
            handle = int(hwnd)
        except (TypeError, ValueError):
            return None
        if handle <= 0:
            return None
        with self._lock:
            self.snapshot()
            return self._by_hwnd.get(handle)


# ---------------------------------------------------------------------------
# Singleton для инструмента windows
# ---------------------------------------------------------------------------

_default_index: WindowIndex | None = None
_singleton_lock = threading.Lock()


def get_window_index() -> WindowIndex:
    """Глобальный индекс окон (создаётся лениво при первом обращении)."""
    global _default_index
    if _default_index is None:
        with _singleton_lock:
            if _default_index is None:
                _default_index = WindowIndex()
    return _default_index


def reset_window_index_for_tests() -> None:
    """Сбросить глобальный индекс (для тестов; следующий вызов создаст новый)."""
    global _default_index
    with _singleton_lock:
        _default_index = None
