"""Тесты быстрого индекса окон по процессу и интеграции с tools.windows.

Только фейковые загрузчики, фейковые часы и monkeypatch — никаких реальных
окон, фокуса или WinAPI-вызовов.
"""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace

import pytest

from app.brain import tools
from app.desktop import window_index as wi
from app.desktop.window_index import (
    PROCESS_ALIASES,
    WindowIndex,
    WindowIndexError,
    get_window_index,
    normalize_process_name,
    reset_window_index_for_tests,
)


def win(hwnd, title, *, pid=1000, proc="app.exe", minimized=False, fg=False):
    return SimpleNamespace(
        hwnd=hwnd, title=title, class_name="TestWindow", process_id=pid,
        process_name=proc, rect=(0, 0, 800, 600), minimized=minimized, foreground=fg,
    )


class Clock:
    def __init__(self, value=0.0):
        self.value = float(value)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


# ---------------------------------------------------------------------------
# Нормализация имён процессов
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("telegram", "telegram"),
        ("Telegram.EXE", "telegram"),
        ("  Telegram.exe  ", "telegram"),
        ('"C:\\Program Files\\Telegram Desktop\\Telegram.exe"', "telegram"),
        ("C:/Users/me/AppData/Roaming/Telegram Desktop/Telegram.exe", "telegram"),
        ("Телеграм", "telegram"),
        ("ТЕЛЕГРАМ", "telegram"),
        ("телега", "telegram"),
        ("chrome", "chrome"),
        ("Chrome.exe", "chrome"),
        ("Хром", "chrome"),
        ("Google Chrome", "chrome"),
        ("notepad.exe", "notepad"),
        ("Блокнот", "notepad"),
        ("WINWORD.EXE", "winword"),
        ("Ворд", "winword"),
        ("Word", "winword"),
        ("EXCEL.EXE", "excel"),
        ("Эксель", "excel"),
        ("CalculatorApp.exe", "calculator"),
        ("calc.exe", "calculator"),
        ("Калькулятор", "calculator"),
        ("explorer.exe", "explorer"),
        ("Проводник", "explorer"),
        ("unknown.exe", "unknown"),
        ("/usr/bin/firefox", "firefox"),
        ("OPERa.EXE", "opera"),
        ("   ", ""),
        ("", ""),
        ("???", "???"),
        (None, ""),
        (123, ""),
    ],
)
def test_normalize_process_name(raw, expected):
    assert normalize_process_name(raw) == expected


def test_process_aliases_constant_reasonable():
    assert PROCESS_ALIASES["телеграм"] == "telegram"
    assert PROCESS_ALIASES["хром"] == "chrome"
    assert PROCESS_ALIASES["блокнот"] == "notepad"
    assert PROCESS_ALIASES["ворд"] == "winword"
    assert PROCESS_ALIASES["эксель"] == "excel"
    assert PROCESS_ALIASES["калькулятор"] == "calculator"


# ---------------------------------------------------------------------------
# Прямой поиск по картам
# ---------------------------------------------------------------------------

def make_loader():
    tg_top = win(101, "Telegram — чат", pid=10, proc="Telegram.exe", fg=True)
    chrome = win(102, "Хром — статьи", pid=20, proc="chrome.exe")
    tg_min = win(103, "Telegram — канал", pid=10, proc="Telegram.exe", minimized=True)
    tg_other = win(104, "Telegram Desktop", pid=11, proc="Telegram.exe")
    calc = win(105, "Калькулятор", pid=30, proc="CalculatorApp.exe")
    own = win(106, "Мия", pid=os.getpid(), proc="python.exe")
    return [tg_top, chrome, tg_min, tg_other, calc, own], {
        "tg_top": tg_top, "chrome": chrome, "tg_min": tg_min,
        "tg_other": tg_other, "calc": calc, "own": own,
    }


def test_windows_for_process_direct_lookup_and_order():
    windows, w = make_loader()
    idx = WindowIndex(loader=lambda: windows, clock=Clock())
    found = idx.windows_for_process("telegram")
    assert found == [w["tg_top"], w["tg_other"]]  # z-порядок сохранён, свёрнутые скрыты
    assert idx.windows_for_process("Telegram.exe") == found
    assert idx.windows_for_process("ТЕЛЕГРАМ") == found
    assert idx.windows_for_process('"C:\\Apps\\Telegram Desktop\\Telegram.exe"') == found
    assert idx.windows_for_process("telegram", include_minimized=True) == [
        w["tg_top"], w["tg_min"], w["tg_other"]
    ]
    assert idx.windows_for_process("Хром") == [w["chrome"]]
    assert idx.windows_for_process("CHROME.EXE") == [w["chrome"]]
    assert idx.windows_for_process("калькулятор") == [w["calc"]]
    assert idx.windows_for_process("calc") == [w["calc"]]
    assert idx.windows_for_process("CalculatorApp") == [w["calc"]]
    # Возвращается новый список: мутация результата не ломает индекс.
    found.append("мусор")
    assert len(idx.windows_for_process("telegram")) == 2


def test_windows_for_process_minimized_and_exclude_pid():
    windows, w = make_loader()
    idx = WindowIndex(loader=lambda: windows, clock=Clock())
    assert idx.windows_for_process("telegram") == [w["tg_top"], w["tg_other"]]
    assert idx.windows_for_process("telegram", include_minimized=True) == [
        w["tg_top"], w["tg_min"], w["tg_other"]
    ]
    assert idx.windows_for_process("telegram", exclude_pid=10) == [w["tg_other"]]
    assert idx.windows_for_process("telegram", exclude_pid=11, include_minimized=True) == [
        w["tg_top"], w["tg_min"]
    ]
    assert idx.windows_for_process(10) == [w["tg_top"]]
    assert idx.windows_for_process("10") == [w["tg_top"]]
    assert idx.windows_for_process(10, include_minimized=True) == [
        w["tg_top"], w["tg_min"]
    ]
    assert idx.windows_for_process(10, exclude_pid=10, include_minimized=True) == []
    own_pid = os.getpid()
    assert idx.windows_for_process("python", exclude_pid=own_pid) == []
    assert idx.windows_for_process(own_pid, exclude_pid=own_pid) == []


def test_top_for_process():
    windows, w = make_loader()
    idx = WindowIndex(loader=lambda: windows, clock=Clock())
    assert idx.top_for_process("telegram") is w["tg_top"]
    assert idx.top_for_process("хром") is w["chrome"]
    assert idx.top_for_process("telegram", include_minimized=True) is w["tg_top"]
    assert idx.top_for_process("нет такого") is None
    assert idx.top_for_process("python", exclude_pid=os.getpid()) is None
    # Если верхнее окно свёрнуто, без include_minimized берём следующее видимое.
    only_min = win(201, "Свёрнутое", pid=50, proc="notes.exe", minimized=True)
    visible = win(202, "Видимое", pid=50, proc="notes.exe")
    idx2 = WindowIndex(loader=lambda: [only_min, visible], clock=Clock())
    assert idx2.top_for_process("notes") is visible
    assert idx2.top_for_process("notes", include_minimized=True) is only_min
    idx3 = WindowIndex(loader=lambda: [only_min], clock=Clock())
    assert idx3.top_for_process("notes") is None


@pytest.mark.parametrize("query", ["", "   ", None, "неизвестный", "unknown.exe", 0, -5, True, [], {}])
def test_unknown_or_empty_process_returns_empty(query):
    windows, _ = make_loader()
    idx = WindowIndex(loader=lambda: windows, clock=Clock())
    assert idx.windows_for_process(query) == []
    assert idx.top_for_process(query) is None


def test_by_hwnd():
    windows, w = make_loader()
    idx = WindowIndex(loader=lambda: windows, clock=Clock())
    assert idx.by_hwnd(101) is w["tg_top"]
    assert idx.by_hwnd("105") is w["calc"]
    assert idx.by_hwnd(999) is None
    assert idx.by_hwnd(0) is None
    assert idx.by_hwnd(-1) is None
    assert idx.by_hwnd("abc") is None
    assert idx.by_hwnd(None) is None
    assert idx.by_hwnd(True) is None


def test_snapshot_returns_all_including_minimized_in_z_order():
    windows, _ = make_loader()
    idx = WindowIndex(loader=lambda: windows, clock=Clock())
    snap = idx.snapshot()
    assert [w.hwnd for w in snap] == [101, 102, 103, 104, 105, 106]
    snap.clear()
    assert len(idx.snapshot()) == 6


# ---------------------------------------------------------------------------
# TTL, force, invalidate
# ---------------------------------------------------------------------------

def test_ttl_caching_does_not_call_loader_again():
    clock = Clock(0.0)
    calls = []
    first = [win(1, "A", pid=10, proc="telegram.exe")]
    second = [win(2, "B", pid=20, proc="chrome.exe")]

    def loader():
        calls.append(clock.value)
        return first if len(calls) == 1 else second

    idx = WindowIndex(loader=loader, clock=clock, ttl=1.5)
    assert idx.windows_for_process("telegram") == first
    assert len(calls) == 1 and idx.refresh_count == 1
    clock.advance(0.5)
    assert idx.top_for_process("telegram") is first[0]
    clock.advance(0.99)  # 1.49 < 1.5 — ещё свежо
    assert idx.top_for_process("telegram") is first[0]
    assert idx.by_hwnd(1) is first[0]
    assert len(calls) == 1
    clock.advance(0.01)  # ровно 1.5 — TTL истёк
    assert idx.windows_for_process("chrome") == second
    assert len(calls) == 2 and idx.refresh_count == 2
    assert idx.windows_for_process("telegram") == []
    # В пределах нового TTL снова без вызова loader.
    clock.advance(1.0)
    assert idx.windows_for_process("chrome") == second
    assert len(calls) == 2


def test_force_and_invalidate_rebuild_even_within_ttl():
    clock = Clock(10.0)
    calls = []

    def loader():
        calls.append(1)
        return [win(len(calls), f"Окно {len(calls)}", pid=10, proc="telegram.exe")]

    idx = WindowIndex(loader=loader, clock=clock, ttl=60.0)
    first = idx.snapshot()
    assert len(calls) == 1
    forced = idx.snapshot(force=True)
    assert len(calls) == 2 and forced[0].hwnd != first[0].hwnd
    idx.invalidate()
    after = idx.snapshot()
    assert len(calls) == 3 and after[0].hwnd != forced[0].hwnd
    assert idx.refresh_count == 3
    # После invalidate старые карты недоступны до перестройки.
    idx.invalidate()
    assert idx.by_hwnd(999) is None
    assert len(calls) == 4


def test_ttl_zero_always_refreshes():
    clock = Clock(0.0)
    calls = []

    def loader():
        calls.append(1)
        return []

    idx = WindowIndex(loader=loader, clock=clock, ttl=0)
    idx.snapshot()
    idx.snapshot()
    assert len(calls) == 2
    idx.snapshot(force=False)
    assert len(calls) == 3


# ---------------------------------------------------------------------------
# Ошибки загрузчика и потокобезопасность
# ---------------------------------------------------------------------------

def test_loader_error_is_soft_and_cached_until_ttl_then_recovers():
    clock = Clock(0.0)
    state = {"fail": True, "calls": 0}

    def loader():
        state["calls"] += 1
        if state["fail"]:
            raise OSError("EnumWindows сломался")
        return [win(1, "Telegram", pid=10, proc="telegram.exe")]

    idx = WindowIndex(loader=loader, clock=clock, ttl=2.0)
    assert idx.snapshot() == []
    assert idx.windows_for_process("telegram") == []
    assert idx.top_for_process("telegram") is None
    assert idx.by_hwnd(1) is None
    assert idx.refresh_count == 0
    assert idx.last_error and "OSError" in idx.last_error
    assert state["calls"] == 1
    # В пределах TTL неудачу не долбим повторно.
    clock.advance(1.0)
    assert idx.snapshot() == []
    assert state["calls"] == 1
    # После TTL пробуем снова; loader ожил.
    state["fail"] = False
    clock.advance(1.1)
    assert idx.top_for_process("telegram").hwnd == 1
    assert idx.refresh_count == 1
    assert idx.last_error is None
    assert state["calls"] == 2


def test_loader_error_after_success_keeps_stale_snapshot():
    clock = Clock(0.0)
    state = {"fail": False}
    good = win(1, "Telegram", pid=10, proc="telegram.exe")

    def loader():
        if state["fail"]:
            raise RuntimeError("сбой")
        return [good]

    idx = WindowIndex(loader=loader, clock=clock, ttl=5.0)
    assert idx.top_for_process("telegram") is good
    state["fail"] = True
    assert idx.snapshot(force=True) == [good]  # старый снимок не теряем
    assert idx.last_error is not None
    assert idx.top_for_process("telegram") is good
    assert idx.refresh_count == 1


def test_loader_returning_none_is_treated_as_empty():
    idx = WindowIndex(loader=lambda: None, clock=Clock())
    assert idx.snapshot() == []
    assert idx.refresh_count == 1
    assert idx.last_error is None


def test_thread_safety_single_loader_call_under_concurrency():
    calls = []
    lock = threading.Lock()

    def slow_loader():
        time.sleep(0.03)
        with lock:
            calls.append(1)
            number = len(calls)
        return [win(number, f"Telegram {number}", pid=10, proc="telegram.exe")]

    idx = WindowIndex(loader=slow_loader, clock=time.monotonic, ttl=10.0)
    barrier = threading.Barrier(12)
    results = []
    errors = []
    results_lock = threading.Lock()

    def worker():
        try:
            barrier.wait(timeout=3)
            found = idx.windows_for_process("telegram")
            with results_lock:
                results.append(found[0].hwnd if found else None)
        except Exception as exc:  # pragma: no cover
            with results_lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()
    assert not errors
    assert len(calls) == 1
    assert idx.refresh_count == 1
    assert results == [1] * 12


def test_concurrent_invalidate_and_queries_are_safe():
    counter = {"n": 0}
    lock = threading.Lock()

    def loader():
        with lock:
            counter["n"] += 1
            n = counter["n"]
        return [win(n, f"Окно {n}", pid=10, proc="telegram.exe")]

    idx = WindowIndex(loader=loader, clock=time.monotonic, ttl=0.0)
    errors = []

    def reader():
        try:
            for _ in range(30):
                found = idx.windows_for_process("telegram")
                assert len(found) <= 1
                idx.top_for_process("telegram")
                idx.by_hwnd(1)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def invalidator():
        try:
            for _ in range(15):
                idx.invalidate()
                idx.snapshot(force=True)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(4)]
    threads += [threading.Thread(target=invalidator) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert not errors


def test_constructor_validation_and_default_loader_is_lazy(monkeypatch):
    with pytest.raises(TypeError):
        WindowIndex(loader=123)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        WindowIndex(clock=123)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        WindowIndex(ttl="быстро")  # type: ignore[arg-type]
    idx = WindowIndex(ttl=1.5)
    assert idx.ttl == 1.5 and idx.refresh_count == 0 and idx.last_error is None
    assert not idx.loaded
    # Загрузчик по умолчанию ленивый: без вызова snapshot/list_windows ничего не трогаем.
    fake_window = win(1, "Telegram", pid=10, proc="telegram.exe")
    monkeypatch.setattr("app.desktop.list_windows", lambda *a, **k: [fake_window])
    assert idx.snapshot() == [fake_window]
    assert idx.loaded and idx.refresh_count == 1


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

def test_singleton_and_reset():
    reset_window_index_for_tests()
    first = get_window_index()
    assert isinstance(first, WindowIndex)
    assert get_window_index() is first
    reset_window_index_for_tests()
    second = get_window_index()
    assert second is not first
    reset_window_index_for_tests()
    assert get_window_index() is not second


# ---------------------------------------------------------------------------
# tools: схема windows
# ---------------------------------------------------------------------------

@pytest.fixture()
def enabled_tools(monkeypatch):
    monkeypatch.setattr(tools, "_load_cfg", lambda: SimpleNamespace(desktop_enabled=True))
    return tools


def _windows_schema():
    for spec in tools.TOOL_SPECS:
        if spec.get("function", {}).get("name") == "windows":
            return spec["function"]
    raise AssertionError("в TOOL_SPECS нет windows")


def test_windows_schema_has_process_and_keeps_old_actions():
    function = _windows_schema()
    params = function["parameters"]
    props = params["properties"]
    action = props["action"]
    assert action["type"] == "string"
    assert {"list", "active", "focus", "process"} <= set(action["enum"])
    assert "process" in action["enum"]
    assert "minimize" not in action["enum"]
    assert params["required"] == ["action"]
    assert props["process"]["type"] == "string"
    desc = props["process"]["description"].lower()
    assert "telegram" in desc and "notepad" in desc and "chrome" in desc
    assert "процесс" in function["description"].lower()
    assert {"title", "hwnd"} <= set(props)


# ---------------------------------------------------------------------------
# tools: action=process
# ---------------------------------------------------------------------------

class FakeIndex:
    def __init__(self, found=None, *, top=None, last_error=None, top_sequence=None, error=None):
        self.found = list(found or [])
        self.top = top
        self.top_sequence = list(top_sequence) if top_sequence is not None else None
        self.last_error = last_error
        self.error = error
        self.process_calls: list[tuple] = []
        self.top_calls: list[tuple] = []
        self.invalidate_calls = 0

    def windows_for_process(self, process, *, exclude_pid=None, include_minimized=False):
        self.process_calls.append((process, exclude_pid, include_minimized))
        if self.error:
            raise self.error
        return list(self.found)

    def top_for_process(self, process, *, exclude_pid=None, include_minimized=False):
        self.top_calls.append((process, exclude_pid, include_minimized))
        if self.error:
            raise self.error
        if self.top_sequence is not None:
            return self.top_sequence.pop(0) if self.top_sequence else None
        return self.top

    def invalidate(self):
        self.invalidate_calls += 1


def _use_index(monkeypatch, fake):
    monkeypatch.setattr(wi, "get_window_index", lambda: fake)


def _forbid_desktop_lists(monkeypatch, desk=None):
    from app import desktop

    def boom(*args, **kwargs):
        raise AssertionError("старый перебор окон не должен вызываться для process-режима")

    monkeypatch.setattr(desktop, "list_windows", boom)
    monkeypatch.setattr(desktop, "foreground_window", boom)
    return desktop


def test_tools_process_success_uses_index_and_formats_lines(enabled_tools, monkeypatch):
    from app import desktop

    own_pid = os.getpid()
    fake_windows = [
        win(101, "Telegram — чат", pid=55, proc="Telegram.exe", fg=True),
        win(102, "Telegram — канал", pid=56, proc="Telegram.exe", minimized=True),
    ]
    fake_index = FakeIndex(fake_windows)
    _use_index(monkeypatch, fake_index)
    _forbid_desktop_lists(monkeypatch, desktop)
    result = tools.call("windows", {"action": "process", "process": "telegram"})
    assert result.startswith("Окна процесса «telegram» (2):")
    assert "[101] Telegram — чат — Telegram.exe (pid=55, активное), rect=(0, 0, 800, 600)" in result
    assert "[102] Telegram — канал — Telegram.exe (pid=56, свёрнуто), rect=(0, 0, 800, 600)" in result
    assert fake_index.process_calls == [("telegram", own_pid, False)]
    assert fake_index.top_calls == [] and fake_index.invalidate_calls == 0


def test_tools_process_accepts_alias_path_and_pid_through_index(enabled_tools, monkeypatch):
    from app import desktop

    fake_index = FakeIndex([win(1, "Окно", pid=77, proc="telegram.exe")])
    _use_index(monkeypatch, fake_index)
    _forbid_desktop_lists(monkeypatch, desktop)
    for query in ("Телеграм", "C:\\Apps\\Telegram.exe", "77"):
        result = tools.call("windows", {"action": "process", "process": query})
        assert result.startswith(f"Окна процесса «{query}» (1):")
    assert [call[0] for call in fake_index.process_calls] == ["Телеграм", "C:\\Apps\\Telegram.exe", "77"]
    assert all(call[1] == os.getpid() for call in fake_index.process_calls)


def test_tools_process_caps_at_15_and_reports_total(enabled_tools, monkeypatch):
    from app import desktop

    many = [win(100 + i, f"Окно {i}", pid=50, proc="telegram.exe") for i in range(17)]
    _use_index(monkeypatch, FakeIndex(many))
    _forbid_desktop_lists(monkeypatch, desktop)
    result = tools.call("windows", {"action": "process", "process": "telegram"})
    assert result.startswith("Окна процесса «telegram» (15 из 17):")
    assert "[100] Окно 0" in result and "[114] Окно 14" in result
    assert "[115]" not in result


def test_tools_process_not_found_and_empty_query(enabled_tools, monkeypatch):
    from app import desktop

    fake_index = FakeIndex([])
    _use_index(monkeypatch, fake_index)
    _forbid_desktop_lists(monkeypatch, desktop)
    result = tools.call("windows", {"action": "process", "process": "неизвестный"})
    assert "окон процесса «неизвестный» не найдено" in result
    empty = tools.call("windows", {"action": "process"})
    assert "укажи процесс" in empty
    assert fake_index.process_calls == [("неизвестный", os.getpid(), False)]


def test_tools_process_index_error_and_loader_error_are_soft(enabled_tools, monkeypatch):
    from app import desktop

    _forbid_desktop_lists(monkeypatch, desktop)
    _use_index(monkeypatch, FakeIndex([], last_error="не удалось получить список окон (OSError)"))
    reply = tools.call("windows", {"action": "process", "process": "telegram"})
    assert "не смогла получить список окон по процессу" in reply
    _use_index(monkeypatch, FakeIndex(error=RuntimeError("сбой индекса")))
    reply = tools.call("windows", {"action": "process", "process": "telegram"})
    assert isinstance(reply, str) and "не смогла получить список окон по процессу" in reply

    def no_index():
        raise RuntimeError("индекс недоступен")

    monkeypatch.setattr(wi, "get_window_index", no_index)
    reply = tools.call("windows", {"action": "process", "process": "telegram"})
    assert isinstance(reply, str) and "не смогла получить список окон по процессу" in reply


def test_tools_process_disabled_by_config(monkeypatch):
    monkeypatch.setattr(tools, "_load_cfg", lambda: SimpleNamespace(desktop_enabled=False))
    _use_index(monkeypatch, FakeIndex(error=AssertionError("не должен вызываться")))
    assert "отключено" in tools.call("windows", {"action": "process", "process": "telegram"})


# ---------------------------------------------------------------------------
# tools: action=focus по процессу, старые пути и ошибки
# ---------------------------------------------------------------------------

def test_tools_focus_by_process_success_and_invalidate(enabled_tools, monkeypatch):
    from app import desktop

    own_pid = os.getpid()
    target = win(301, "Telegram — чат", pid=55, proc="telegram.exe")
    fake_index = FakeIndex(top=target)
    _use_index(monkeypatch, fake_index)
    _forbid_desktop_lists(monkeypatch, desktop)
    focused = []
    focused_info = win(301, "Telegram — чат", pid=55, proc="telegram.exe", fg=True)

    def fake_focus(hwnd=None):
        focused.append(hwnd)
        return focused_info

    monkeypatch.setattr(desktop, "focus_window", fake_focus)
    result = tools.call("windows", {"action": "focus", "process": "telegram"})
    assert result == "окно в фокусе: Telegram — чат (telegram.exe)"
    assert focused == [301]
    assert fake_index.top_calls == [("telegram", own_pid, False)]
    assert fake_index.invalidate_calls == 1
    assert fake_index.process_calls == []


def test_tools_focus_by_process_not_found_own_and_error(enabled_tools, monkeypatch):
    from app import desktop

    own_pid = os.getpid()
    focused = []
    monkeypatch.setattr(desktop, "focus_window", lambda **kw: focused.append(kw))

    # Не найдено.
    _use_index(monkeypatch, FakeIndex(top=None))
    reply = tools.call("windows", {"action": "focus", "process": "telegram"})
    assert "окно процесса «telegram» не найдено" in reply
    assert focused == []

    # Ошибка загрузчика индекса.
    _use_index(monkeypatch, FakeIndex(top=None, last_error="не удалось получить список окон"))
    reply = tools.call("windows", {"action": "focus", "process": "telegram"})
    assert "не смогла получить список окон по процессу" in reply
    assert focused == []

    # Своё окно не фокусируем, даже если индекс по какой-то причине его вернул.
    own = win(401, "Мия", pid=own_pid, proc="python.exe")
    _use_index(monkeypatch, FakeIndex(top=own))
    reply = tools.call("windows", {"action": "focus", "process": "python"})
    assert "не стала фокусировать собственное окно" in reply
    assert focused == []

    # Исключение индекса — мягкий текст, не исключение.
    _use_index(monkeypatch, FakeIndex(error=RuntimeError("сбой")))
    reply = tools.call("windows", {"action": "focus", "process": "telegram"})
    assert isinstance(reply, str) and "не смогла получить список окон по процессу" in reply


def test_tools_focus_by_process_retries_once_after_failure(enabled_tools, monkeypatch):
    from app import desktop

    first = win(501, "Telegram — старый", pid=55, proc="telegram.exe")
    second = win(502, "Telegram — новый", pid=56, proc="telegram.exe")
    fake_index = FakeIndex(top_sequence=[first, second])
    _use_index(monkeypatch, fake_index)
    _forbid_desktop_lists(monkeypatch, desktop)
    calls = []

    def fake_focus(hwnd=None):
        calls.append(hwnd)
        if hwnd == 501:
            raise desktop.DesktopError("окно закрылось")
        return win(502, "Telegram — новый", pid=56, proc="telegram.exe", fg=True)

    monkeypatch.setattr(desktop, "focus_window", fake_focus)
    result = tools.call("windows", {"action": "focus", "process": "telegram"})
    assert result == "окно в фокусе: Telegram — новый (telegram.exe)"
    assert calls == [501, 502]
    assert len(fake_index.top_calls) == 2
    assert fake_index.invalidate_calls == 2  # после сбоя и после успеха


def test_tools_focus_by_process_retry_not_found_or_second_failure(enabled_tools, monkeypatch):
    from app import desktop

    first = win(511, "Telegram", pid=55, proc="telegram.exe")
    calls = []

    def failing_focus(hwnd=None):
        calls.append(hwnd)
        raise desktop.DesktopError("не вышло")

    monkeypatch.setattr(desktop, "focus_window", failing_focus)
    # Повтор не нашёл окно.
    fake_index = FakeIndex(top_sequence=[first, None])
    _use_index(monkeypatch, fake_index)
    reply = tools.call("windows", {"action": "focus", "process": "telegram"})
    assert "окно процесса «telegram» не найдено" in reply
    assert calls == [511]
    assert fake_index.invalidate_calls == 1

    # Повтор нашёл, но фокус снова не удался — мягкая ошибка, не исключение.
    calls.clear()
    fake_index = FakeIndex(top_sequence=[first, first])
    _use_index(monkeypatch, fake_index)
    reply = tools.call("windows", {"action": "focus", "process": "telegram"})
    assert isinstance(reply, str) and "не смогла выполнить действие с окнами" in reply
    assert calls == [511, 511]
    assert fake_index.invalidate_calls == 2


def test_tools_focus_old_paths_still_work(enabled_tools, monkeypatch):
    from app import desktop

    other_pid = os.getpid() + 12345
    notepad = win(601, "Блокнот — заметки", pid=other_pid, proc="notepad.exe")
    focused = []

    def fake_focus(hwnd=None):
        focused.append(hwnd)
        return win(hwnd, "Блокнот — заметки", pid=other_pid, proc="notepad.exe", fg=True)

    monkeypatch.setattr(desktop, "focus_window", fake_focus)
    # Старый путь по title не должен обращаться к индексу процессов.
    def index_forbidden():
        raise AssertionError("focus по title не должен трогать window_index")

    monkeypatch.setattr(wi, "get_window_index", index_forbidden)
    monkeypatch.setattr(
        desktop, "list_windows",
        lambda query="": [notepad] if query.strip() in ("", "Блокнот", "блокнот") else [],
    )
    reply = tools.call("windows", {"action": "focus", "title": "Блокнот"})
    assert reply == "окно в фокусе: Блокнот — заметки (notepad.exe)"
    assert focused == [601]
    # Старый путь по hwnd.
    focused.clear()
    reply = tools.call("windows", {"action": "focus", "hwnd": 601})
    assert reply == "окно в фокусе: Блокнот — заметки (notepad.exe)"
    assert focused == [601]
    # Без аргументов — подсказка со старым «укажи title».
    reply = tools.call("windows", {"action": "focus"})
    assert "укажи title" in reply
    assert tools.call("windows", {"action": "focus", "title": "  "}) == reply
    assert focused == [601]


def test_tools_focus_hwnd_own_window_and_invalid_hwnd(enabled_tools, monkeypatch):
    from app import desktop

    own = win(701, "Мия", pid=os.getpid(), proc="python.exe")
    monkeypatch.setattr(desktop, "list_windows", lambda query="": [own])
    monkeypatch.setattr(desktop, "focus_window", lambda **kw: (_ for _ in ()).throw(AssertionError("не должно")))
    assert "не стала фокусировать собственное окно" in tools.call("windows", {"action": "focus", "hwnd": 701})
    assert "hwnd должен быть числом" in tools.call("windows", {"action": "focus", "hwnd": "abc"})
    assert "не найдено" in tools.call("windows", {"action": "focus", "hwnd": 999})


def test_tools_old_list_active_and_unknown_action(enabled_tools, monkeypatch):
    from app import desktop

    other_pid = os.getpid() + 555
    notepad = win(801, "Блокнот", pid=other_pid, proc="notepad.exe")
    own = win(802, "Мия", pid=os.getpid(), proc="python.exe")
    monkeypatch.setattr(desktop, "list_windows", lambda query="": [notepad, own])
    monkeypatch.setattr(desktop, "foreground_window", lambda: notepad)
    listing = tools.call("windows", {"action": "list"})
    assert listing.startswith("Окна (1 из 1):")
    assert "[801] Блокнот" in listing and "[802]" not in listing
    active = tools.call("windows", {"action": "active"})
    assert active.startswith("Активное окно: [801] Блокнот")
    monkeypatch.setattr(desktop, "foreground_window", lambda: own)
    assert "сейчас в фокусе моё окно: Мия" in tools.call("windows", {"action": "active"})
    # «minimize» по-прежнему не действие.
    forbidden = tools.call("windows", {"action": "minimize"})
    assert "не поняла действие с окнами" in forbidden
    assert "process" in forbidden


def test_tools_windows_signature_accepts_process_keyword():
    import inspect

    sig = inspect.signature(tools.windows)
    assert "process" in sig.parameters
    assert sig.parameters["process"].default == ""
    # Старые вызовы без process остаются валидными.
    assert sig.parameters["action"].default == "list"
    assert sig.parameters["title"].default == ""
    assert sig.parameters["hwnd"].default is None
