"""Юнит-тесты app.desktop: без реального ввода, кликов, буфера обмена и фокуса.

Все низкоуровневые вызовы (SendInput, буфер обмена, WinAPI окон) подменяются
фейками; автоподстановка запрещает реальные send_inputs/clipboard_* на случай,
если тест забыл подменить их сам.
"""
from __future__ import annotations

import ctypes
import dataclasses
import importlib
import io
import logging
import tokenize
from pathlib import Path

import pytest

import app.desktop as desktop
from app.desktop import DesktopError, WindowInfo, winapi

keyinput = importlib.import_module("app.desktop.input")
ROOT = Path(__file__).resolve().parent.parent

PUBLIC_NAMES = (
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
)

# Оригинальные обёртки winapi нужны тестам, которые проверяют сам ctypes-слой:
# автоподстановка ниже заменяет их на «запрещающие» заглушки.
_ORIGINAL = {
    name: getattr(winapi, name)
    for name in (
        "send_inputs",
        "get_window_title",
        "get_class_name",
        "get_window_pid",
        "get_window_thread_id",
        "get_window_rect",
        "enum_windows",
        "process_name",
    )
}


# --------------------------------------------------------------------------- #
# Фикстуры и вспомогательные классы
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def _forbid_real_side_effects(monkeypatch):
    """Тест, забывший подменить ввод/буфер/фокус, упадёт, а не подействует на ПК."""

    def forbidden(*args, **kwargs):
        raise AssertionError("тест попытался выполнить реальный ввод или изменить буфер обмена")

    monkeypatch.setattr(winapi, "send_inputs", forbidden)
    monkeypatch.setattr(winapi, "clipboard_write", forbidden)
    monkeypatch.setattr(winapi, "clipboard_read", forbidden)
    monkeypatch.setattr(desktop, "_sleep", lambda seconds: None)
    # Детерминированные, не зависящие от реальной раскладки скан-коды и VkKeyScanW.
    monkeypatch.setattr(winapi, "map_virtual_key", lambda vk, map_type=0: int(vk) & 0xFF)
    monkeypatch.setattr(winapi, "vk_key_scan", lambda ch: (0, False))
    yield


class InputRecorder:
    """Фейковый winapi.send_inputs: записывает события и умеет падать по сценарию."""

    def __init__(self):
        self.inputs = []
        self.calls = []
        self.fail_on = None

    def __call__(self, inputs):
        items = list(inputs)
        self.calls.append(items)
        self.inputs.extend(items)
        if self.fail_on is not None:
            exc = self.fail_on(len(self.calls), items)
            if exc is not None:
                raise exc


def decode(inp):
    """INPUT → словарь для удобных проверок."""
    if inp.type == winapi.INPUT_MOUSE:
        mi = inp.u.mi
        return {
            "kind": "mouse",
            "flags": int(mi.dwFlags),
            "dx": int(mi.dx),
            "dy": int(mi.dy),
            "data": int(mi.mouseData),
        }
    assert inp.type == winapi.INPUT_KEYBOARD
    ki = inp.u.ki
    return {
        "kind": "key",
        "vk": int(ki.wVk),
        "scan": int(ki.wScan),
        "flags": int(ki.dwFlags),
        "extra": int(ki.dwExtraInfo),
        "time": int(ki.time),
    }


def decoded(recorder):
    return [decode(inp) for inp in recorder.inputs]


def key_strokes(recorder):
    """Список (vk, отпущена ли клавиша) для клавиатурных событий."""
    return [
        (item["vk"], bool(item["flags"] & winapi.KEYEVENTF_KEYUP))
        for item in decoded(recorder)
        if item["kind"] == "key"
    ]


@pytest.fixture
def sent(monkeypatch):
    recorder = InputRecorder()
    monkeypatch.setattr(winapi, "send_inputs", recorder)
    return recorder


@pytest.fixture
def screen(monkeypatch):
    """Виртуальный экран 3840×1280 с левым верхним углом (-1920, -200)."""
    values = {0: 1920, 1: 1080, 76: -1920, 77: -200, 78: 3840, 79: 1280}
    monkeypatch.setattr(winapi, "get_system_metrics", lambda index: values.get(int(index), 0))
    return values


@pytest.fixture
def clipboard_calls(monkeypatch):
    calls = {"set": [], "hotkey": []}

    def fake_set(text):
        calls["set"].append(text)

    def fake_hotkey(keys, interval=0.03):
        calls["hotkey"].append(keys)

    monkeypatch.setattr(desktop, "clipboard_set", fake_set)
    monkeypatch.setattr(desktop, "hotkey", fake_hotkey)
    return calls


class FakeWindows:
    """Фейковый набор WinAPI-функций окон: z-порядок, свойства, фокус."""

    def __init__(self):
        self.order: list[int] = []
        self.windows: dict[int, dict] = {}
        self.processes: dict[int, str] = {}
        self.threads: dict[int, int] = {}
        self.foreground = 0
        self.focus_setter = None
        self.process_name_calls: list[int] = []
        self.show_calls: list[tuple[int, int]] = []
        self.attach_calls: list[tuple[int, int, bool]] = []
        self.key_events: list[tuple[int, int]] = []
        self.lock_calls: list[bool] = []
        self.allow_calls: list[int] = []
        self.pos_calls: list[tuple[int, int, int]] = []
        self.bring_calls: list[int] = []
        self.switch_calls: list[tuple[int, bool]] = []
        self.set_fg_calls: list[int] = []

    # --- наполнение -------------------------------------------------------
    def add(
        self,
        hwnd,
        title,
        class_name="TestClass",
        pid=1,
        process="",
        rect=(0, 0, 100, 100),
        minimized=False,
        visible=True,
    ):
        self.order.append(int(hwnd))
        self.windows[int(hwnd)] = {
            "title": title,
            "class_name": class_name,
            "pid": int(pid),
            "rect": rect,
            "minimized": bool(minimized),
            "visible": bool(visible),
        }
        self.processes[int(pid)] = process
        self.threads[int(hwnd)] = 100 + int(hwnd)
        return int(hwnd)

    # --- обёртки, подменяющие app.desktop.winapi.* -------------------------
    def enum_windows(self):
        return list(self.order)

    def is_window_visible(self, hwnd):
        return bool(self.windows.get(int(hwnd), {}).get("visible", False))

    def get_window_title(self, hwnd):
        return self.windows.get(int(hwnd), {}).get("title", "")

    def get_class_name(self, hwnd):
        return self.windows.get(int(hwnd), {}).get("class_name", "")

    def get_window_pid(self, hwnd):
        return int(self.windows.get(int(hwnd), {}).get("pid", 0))

    def get_window_rect(self, hwnd):
        return self.windows.get(int(hwnd), {}).get("rect")

    def is_iconic(self, hwnd):
        return bool(self.windows.get(int(hwnd), {}).get("minimized", False))

    def is_window(self, hwnd):
        return int(hwnd) in self.windows

    def process_name(self, pid):
        self.process_name_calls.append(int(pid))
        return self.processes.get(int(pid), "")

    def get_foreground_hwnd(self):
        return self.foreground

    def show_window(self, hwnd, cmd):
        hwnd, cmd = int(hwnd), int(cmd)
        self.show_calls.append((hwnd, cmd))
        info = self.windows.get(hwnd)
        if info is not None:
            if cmd == winapi.SW_RESTORE:
                info["minimized"] = False
            if cmd in (winapi.SW_SHOW, winapi.SW_RESTORE, winapi.SW_SHOWNORMAL):
                info["visible"] = True
        return True

    def get_current_thread_id(self):
        return 1

    def get_window_thread_id(self, hwnd):
        return self.threads.get(int(hwnd), 0)

    def attach_thread_input(self, attach, attach_to, enable):
        self.attach_calls.append((int(attach), int(attach_to), bool(enable)))
        return True

    def keybd_event(self, vk, scan=0, flags=0, extra=0):
        self.key_events.append((int(vk), int(flags)))

    def lock_set_foreground_window(self, lock):
        self.lock_calls.append(bool(lock))
        return True

    def allow_set_foreground_window(self, pid):
        self.allow_calls.append(int(pid))
        return True

    def set_window_pos(self, hwnd, insert_after, x, y, cx, cy, flags):
        self.pos_calls.append((int(hwnd), int(insert_after), int(flags)))
        return True

    def bring_window_to_top(self, hwnd):
        self.bring_calls.append(int(hwnd))
        return True

    def switch_to_this_window(self, hwnd, alt_tab=False):
        self.switch_calls.append((int(hwnd), bool(alt_tab)))

    def set_foreground_window(self, hwnd):
        hwnd = int(hwnd)
        self.set_fg_calls.append(hwnd)
        if self.focus_setter is not None:
            return bool(self.focus_setter(hwnd))
        self.foreground = hwnd
        return True


_WINDOW_FUNCTIONS = (
    "enum_windows",
    "is_window_visible",
    "get_window_title",
    "get_class_name",
    "get_window_pid",
    "get_window_rect",
    "is_iconic",
    "is_window",
    "process_name",
    "get_foreground_hwnd",
    "show_window",
    "get_current_thread_id",
    "get_window_thread_id",
    "attach_thread_input",
    "keybd_event",
    "lock_set_foreground_window",
    "allow_set_foreground_window",
    "set_window_pos",
    "bring_window_to_top",
    "switch_to_this_window",
    "set_foreground_window",
)


@pytest.fixture
def fake_windows(monkeypatch):
    fake = FakeWindows()
    for name in _WINDOW_FUNCTIONS:
        monkeypatch.setattr(winapi, name, getattr(fake, name))
    return fake


def _populate(fake: FakeWindows) -> FakeWindows:
    fake.add(101, "Блокнот — документ", "Notepad", pid=11, process="notepad.exe", rect=(10, 20, 400, 300))
    fake.add(
        104,
        "Telegram (123)",
        "Qt6121QWindowIcon",
        pid=14,
        process="Telegram.exe",
        rect=(5760, 0, 7680, 2080),
        minimized=True,
    )
    fake.add(105, "Doc - Google Chrome", "Chrome_WidgetWin_1", pid=15, process="chrome.exe", rect=(0, 0, 800, 600))
    fake.foreground = 104
    return fake


# --------------------------------------------------------------------------- #
# Публичный контракт
# --------------------------------------------------------------------------- #
def test_public_api_exports_every_contract_name():
    for name in PUBLIC_NAMES:
        assert hasattr(desktop, name), name
    assert set(PUBLIC_NAMES) <= set(desktop.__all__)
    for name in PUBLIC_NAMES[2:]:
        assert callable(getattr(desktop, name)), name
    assert issubclass(DesktopError, RuntimeError)


def test_window_info_is_frozen_dataclass_with_contract_fields():
    fields = [field.name for field in dataclasses.fields(WindowInfo)]
    assert fields == [
        "hwnd",
        "title",
        "class_name",
        "process_id",
        "process_name",
        "rect",
        "minimized",
        "foreground",
    ]
    info = WindowInfo(
        hwnd=10,
        title="T",
        class_name="C",
        process_id=5,
        process_name="app.exe",
        rect=(1, 2, 3, 4),
    )
    assert info.minimized is False
    assert info.foreground is False
    assert info.rect == (1, 2, 3, 4)
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.title = "другое"  # type: ignore[misc]


def test_input_struct_layout_matches_win32():
    if not winapi.IS_WINDOWS:
        pytest.skip("раскладка INPUT актуальна только для Windows")
    pointer = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(winapi.INPUT) == (40 if pointer == 8 else 28)
    assert ctypes.sizeof(winapi.MOUSEINPUT) == (32 if pointer == 8 else 24)
    assert ctypes.sizeof(winapi.KEYBDINPUT) == (24 if pointer == 8 else 16)


def test_available_reflects_windows_ready(monkeypatch):
    monkeypatch.setattr(winapi, "WINDOWS_READY", True)
    assert desktop.available() is True
    monkeypatch.setattr(winapi, "WINDOWS_READY", False)
    assert desktop.available() is False


def test_available_is_true_on_real_windows():
    if not winapi.IS_WINDOWS:
        pytest.skip("не Windows")
    assert desktop.available() is True


def test_non_windows_degrades_gracefully(monkeypatch):
    monkeypatch.setattr(winapi, "WINDOWS_READY", False)
    monkeypatch.setattr(winapi, "LOAD_ERROR", "тест: мы не в Windows")
    assert desktop.available() is False
    calls = [
        lambda: desktop.screen_size(),
        lambda: desktop.virtual_screen_rect(),
        lambda: desktop.cursor_position(),
        lambda: desktop.move_mouse(0, 0),
        lambda: desktop.click(),
        lambda: desktop.click(0, 0),
        lambda: desktop.drag(0, 0, 1, 1),
        lambda: desktop.scroll(1),
        lambda: desktop.type_text("привет"),
        lambda: desktop.press_key("enter"),
        lambda: desktop.hotkey("ctrl+c"),
        lambda: desktop.clipboard_get(),
        lambda: desktop.clipboard_set("x"),
        lambda: desktop.wait(0),
        lambda: desktop.list_windows(),
        lambda: desktop.foreground_window(),
        lambda: desktop.focus_window(hwnd=1),
    ]
    for call in calls:
        with pytest.raises(DesktopError, match="Windows"):
            call()


# --------------------------------------------------------------------------- #
# Экран и курсор
# --------------------------------------------------------------------------- #
def test_screen_size_and_virtual_screen(screen):
    assert desktop.screen_size() == (1920, 1080)
    assert desktop.virtual_screen_rect() == (-1920, -200, 3840, 1280)


def test_screen_metrics_reject_degenerate_values(monkeypatch):
    monkeypatch.setattr(winapi, "get_system_metrics", lambda index: 0)
    with pytest.raises(DesktopError):
        desktop.screen_size()
    with pytest.raises(DesktopError):
        desktop.virtual_screen_rect()


def test_cursor_position_delegates(monkeypatch):
    monkeypatch.setattr(winapi, "get_cursor_pos", lambda: (123, -45))
    assert desktop.cursor_position() == (123, -45)


# --------------------------------------------------------------------------- #
# Мышь: move_mouse
# --------------------------------------------------------------------------- #
def test_move_mouse_zero_duration_sends_single_absolute_virtual_desk_move(sent, screen, monkeypatch):
    monkeypatch.setattr(winapi, "get_cursor_pos", lambda: (0, 0))
    desktop.move_mouse(-1920, -200, duration=0)
    items = decoded(sent)
    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "mouse"
    assert item["flags"] == (
        winapi.MOUSEEVENTF_MOVE | winapi.MOUSEEVENTF_ABSOLUTE | winapi.MOUSEEVENTF_VIRTUALDESK
    )
    assert (item["dx"], item["dy"]) == (0, 0)


def test_move_mouse_maps_negative_monitor_coordinates_to_virtual_desk(sent, screen, monkeypatch):
    monkeypatch.setattr(winapi, "get_cursor_pos", lambda: (-1920, -200))
    desktop.move_mouse(0, 0, duration=0)
    (item,) = decoded(sent)
    assert 0 <= item["dx"] <= 65535 and 0 <= item["dy"] <= 65535
    assert abs(item["dx"] / 65535 - 1920 / 3839) < 1e-3
    assert abs(item["dy"] / 65535 - 200 / 1279) < 1e-3


def test_move_mouse_animates_and_ends_at_bottom_right_corner(sent, screen, monkeypatch):
    sleeps = []
    monkeypatch.setattr(desktop, "_sleep", sleeps.append)
    monkeypatch.setattr(winapi, "get_cursor_pos", lambda: (-1920, -200))
    desktop.move_mouse(1919, 1079, duration=0.12)
    items = decoded(sent)
    assert len(items) >= 2
    assert all(item["kind"] == "mouse" for item in items)
    assert all(item["flags"] & winapi.MOUSEEVENTF_MOVE for item in items)
    assert 0 < items[0]["dx"] < 65535
    assert 0 < items[0]["dy"] < 65535
    assert (items[-1]["dx"], items[-1]["dy"]) == (65535, 65535)
    xs = [item["dx"] for item in items]
    ys = [item["dy"] for item in items]
    assert xs == sorted(xs) and ys == sorted(ys)
    assert xs[-1] - xs[0] > 50000
    assert len(sleeps) == len(items) - 1
    assert sum(sleeps) == pytest.approx(0.12 * (len(items) - 1) / len(items))


@pytest.mark.parametrize(
    "x, y",
    [(-1921, 0), (1920, 0), (0, -201), (0, 1080), (99999, 99999)],
)
def test_move_mouse_rejects_out_of_screen_coordinates(sent, screen, monkeypatch, x, y):
    monkeypatch.setattr(winapi, "get_cursor_pos", lambda: (0, 0))
    with pytest.raises(DesktopError, match="вне виртуального экрана"):
        desktop.move_mouse(x, y, duration=0)
    assert sent.calls == []


def test_move_mouse_rejects_bad_types_and_negative_duration(sent, screen, monkeypatch):
    monkeypatch.setattr(winapi, "get_cursor_pos", lambda: (0, 0))
    with pytest.raises(DesktopError):
        desktop.move_mouse("abc", 0)
    with pytest.raises(DesktopError):
        desktop.move_mouse(0, 0, duration=-0.1)
    with pytest.raises(DesktopError):
        desktop.move_mouse(0, 0, duration=float("nan"))
    with pytest.raises(DesktopError):
        desktop.move_mouse(0, 0, duration=float("inf"))
    assert sent.calls == []


# --------------------------------------------------------------------------- #
# Мышь: click
# --------------------------------------------------------------------------- #
LD, LU = winapi.MOUSEEVENTF_LEFTDOWN, winapi.MOUSEEVENTF_LEFTUP
RD, RU = winapi.MOUSEEVENTF_RIGHTDOWN, winapi.MOUSEEVENTF_RIGHTUP
MD, MU = winapi.MOUSEEVENTF_MIDDLEDOWN, winapi.MOUSEEVENTF_MIDDLEUP


def test_click_without_coordinates_clicks_at_current_cursor(sent, screen):
    desktop.click()
    items = decoded(sent)
    assert [item["kind"] for item in items] == ["mouse", "mouse"]
    assert [item["flags"] for item in items] == [LD, LU]
    assert [(item["dx"], item["dy"]) for item in items] == [(0, 0), (0, 0)]


def test_click_with_coordinates_moves_first(sent, screen):
    desktop.click(100, 200, button="left")
    items = decoded(sent)
    assert len(items) == 3
    move = items[0]
    assert move["flags"] == (
        winapi.MOUSEEVENTF_MOVE | winapi.MOUSEEVENTF_ABSOLUTE | winapi.MOUSEEVENTF_VIRTUALDESK
    )
    assert abs(move["dx"] / 65535 - (100 + 1920) / 3839) < 1e-3
    assert abs(move["dy"] / 65535 - (200 + 200) / 1279) < 1e-3
    assert [item["flags"] for item in items[1:]] == [LD, LU]


def test_click_accepts_negative_monitor_coordinates(sent, screen):
    desktop.click(-1920, -200)
    items = decoded(sent)
    assert items[0]["flags"] & winapi.MOUSEEVENTF_MOVE
    assert (items[0]["dx"], items[0]["dy"]) == (0, 0)
    assert [item["flags"] for item in items[1:]] == [LD, LU]


@pytest.mark.parametrize(
    "button, down, up",
    [
        ("left", LD, LU),
        ("right", RD, RU),
        ("middle", MD, MU),
        ("ЛКМ", LD, LU),
        ("RMB", RD, RU),
        ("Middle", MD, MU),
    ],
)
def test_click_supports_buttons_and_aliases(sent, screen, button, down, up):
    desktop.click(button=button)
    assert [item["flags"] for item in decoded(sent)] == [down, up]


def test_click_multiple_with_interval_and_hold(sent, screen, monkeypatch):
    sleeps = []
    monkeypatch.setattr(desktop, "_sleep", sleeps.append)
    desktop.click(x=10, y=20, clicks=3, interval=0.12, hold=0.05)
    flags = [item["flags"] for item in decoded(sent)]
    assert flags[0] & winapi.MOUSEEVENTF_MOVE
    assert flags[1:] == [LD, LU, LD, LU, LD, LU]
    assert [round(value, 3) for value in sleeps] == [0.02, 0.05, 0.12, 0.05, 0.12, 0.05]


def test_click_validation_sends_nothing(sent, screen):
    bad_calls = [
        {"button": "side"},
        {"clicks": 0},
        {"clicks": -1},
        {"clicks": "много"},
        {"clicks": 1.5},
        {"interval": -1},
        {"hold": -0.1},
        {"x": 5},
        {"y": 5},
        {"x": 99999, "y": 0},
        {"x": 0, "y": 1080},
    ]
    for kwargs in bad_calls:
        with pytest.raises(DesktopError):
            desktop.click(**kwargs)
    assert sent.calls == []


# --------------------------------------------------------------------------- #
# Мышь: drag
# --------------------------------------------------------------------------- #
def test_drag_presses_moves_and_releases(sent, screen, monkeypatch):
    sleeps = []
    monkeypatch.setattr(desktop, "_sleep", sleeps.append)
    desktop.drag(-1920, -200, 1919, 1079, duration=0.1, button="right")
    items = decoded(sent)
    assert all(item["kind"] == "mouse" for item in items)
    flags = [item["flags"] for item in items]
    # 1) перемещение к старту, 2) нажатие, 3) движение с зажатой кнопкой, 4) отпускание
    assert flags[0] & winapi.MOUSEEVENTF_MOVE
    assert flags[1] == RD
    assert len(flags) >= 4
    assert all(flag & winapi.MOUSEEVENTF_MOVE for flag in flags[2:-1])
    assert flags[-1] == RU
    assert (items[0]["dx"], items[0]["dy"]) == (0, 0)
    assert (items[-2]["dx"], items[-2]["dy"]) == (65535, 65535)
    # отпускание — последним действием, после него ничего не отправлено
    assert items[-1]["flags"] == RU
    assert len(sent.calls) == len(items)  # каждое событие отправлено своим вызовом
    assert any(value == 0.03 for value in sleeps)


def test_drag_releases_button_when_a_move_fails(sent, screen):
    def fail(index, items):
        if index == 4:
            return DesktopError("SendInput упала посреди перетаскивания")
        return None

    sent.fail_on = fail
    with pytest.raises(DesktopError, match="SendInput упала"):
        desktop.drag(0, 0, 500, 500, duration=0.2)
    flags = [item["flags"] for item in decoded(sent) if item["kind"] == "mouse"]
    assert LD in flags and LU in flags
    assert flags[-1] == LU


def test_drag_releases_button_when_sleep_fails(sent, screen, monkeypatch):
    calls = {"n": 0}

    def boom(seconds):
        calls["n"] += 1
        if calls["n"] == 2:  # падение уже после нажатия кнопки
            raise RuntimeError("прервано")

    monkeypatch.setattr(desktop, "_sleep", boom)
    with pytest.raises(RuntimeError, match="прервано"):
        desktop.drag(0, 0, 500, 500, duration=0.2)
    flags = [item["flags"] for item in decoded(sent)]
    assert LD in flags
    assert flags[-1] == LU


def test_drag_validates_arguments_before_sending(sent, screen):
    with pytest.raises(DesktopError):
        desktop.drag(99999, 0, 0, 0)
    with pytest.raises(DesktopError):
        desktop.drag(0, 0, 99999, 0)
    with pytest.raises(DesktopError):
        desktop.drag(0, 0, 1, 1, button="side")
    with pytest.raises(DesktopError):
        desktop.drag(0, 0, 1, 1, duration=-1)
    with pytest.raises(DesktopError):
        desktop.drag("a", 0, 1, 1)
    assert sent.calls == []


# --------------------------------------------------------------------------- #
# Мышь: scroll
# --------------------------------------------------------------------------- #
def test_scroll_positive_is_up_and_negative_is_down(sent, screen):
    desktop.scroll(3)
    (item,) = decoded(sent)
    assert item["kind"] == "mouse"
    assert item["flags"] == winapi.MOUSEEVENTF_WHEEL
    assert item["data"] == 3 * winapi.WHEEL_DELTA

    sent.inputs.clear()
    sent.calls.clear()
    desktop.scroll(-2, x=100, y=200)
    items = decoded(sent)
    assert len(items) == 2
    assert items[0]["flags"] & winapi.MOUSEEVENTF_MOVE
    assert items[1]["flags"] == winapi.MOUSEEVENTF_WHEEL
    assert items[1]["data"] == (-2 * winapi.WHEEL_DELTA) & 0xFFFFFFFF


def test_scroll_zero_is_noop_and_validation_sends_nothing(sent, screen):
    desktop.scroll(0)
    assert sent.calls == []
    for args, kwargs in [
        (("много",), {}),
        ((1,), {"x": 0}),
        ((1,), {"y": 0}),
        ((1,), {"x": 99999, "y": 0}),
        ((1.5,), {}),
    ]:
        with pytest.raises(DesktopError):
            desktop.scroll(*args, **kwargs)
    assert sent.calls == []


# --------------------------------------------------------------------------- #
# Клавиатура: press_key
# --------------------------------------------------------------------------- #
def test_press_key_sends_key_down_and_up_with_scan_code(sent):
    desktop.press_key("a", interval=0)
    items = decoded(sent)
    assert len(items) == 2
    assert items[0] == {
        "kind": "key",
        "vk": 0x41,
        "scan": 0x41,
        "flags": 0,
        "extra": 0,
        "time": 0,
    }
    assert items[1]["vk"] == 0x41
    assert items[1]["scan"] == 0x41
    assert items[1]["flags"] == winapi.KEYEVENTF_KEYUP


@pytest.mark.parametrize(
    "name, vk, extended",
    [
        ("enter", 0x0D, False),
        ("ENTER", 0x0D, False),
        ("return", 0x0D, False),
        ("esc", 0x1B, False),
        ("tab", 0x09, False),
        ("space", 0x20, False),
        ("backspace", 0x08, False),
        ("delete", 0x2E, True),
        ("del", 0x2E, True),
        ("up", 0x26, True),
        ("down", 0x28, True),
        ("left", 0x25, True),
        ("right", 0x27, True),
        ("home", 0x24, True),
        ("end", 0x23, True),
        ("pageup", 0x21, True),
        ("pgdn", 0x22, True),
        ("f5", 0x74, False),
        ("F12", 0x7B, False),
        ("printscreen", 0x2C, True),
        ("pause", 0x13, False),
        ("capslock", 0x14, False),
        ("numlock", 0x90, True),
        ("scrolllock", 0x91, False),
        ("insert", 0x2D, True),
    ],
)
def test_press_key_named_keys(sent, name, vk, extended):
    desktop.press_key(name, interval=0)
    down, up = decoded(sent)
    assert (down["vk"], up["vk"]) == (vk, vk)
    assert bool(down["flags"] & winapi.KEYEVENTF_EXTENDEDKEY) is extended
    assert down["flags"] & winapi.KEYEVENTF_KEYUP == 0
    assert up["flags"] & winapi.KEYEVENTF_KEYUP
    assert bool(up["flags"] & winapi.KEYEVENTF_EXTENDEDKEY) is extended


@pytest.mark.parametrize(
    "name, vk",
    [
        ("volumeup", 0xAF),
        ("volumedown", 0xAE),
        ("volumemute", 0xAD),
        ("playpause", 0xB3),
        ("nexttrack", 0xB0),
        ("prevtrack", 0xB1),
        ("volume_up", 0xAF),
        ("Volume Down", 0xAE),
        ("media_play_pause", 0xB3),
        ("mute", 0xAD),
    ],
)
def test_press_key_media_keys(sent, name, vk):
    desktop.press_key(name, interval=0)
    down, up = decoded(sent)
    assert (down["vk"], up["vk"]) == (vk, vk)
    assert down["flags"] == 0
    assert up["flags"] == winapi.KEYEVENTF_KEYUP


@pytest.mark.parametrize(
    "name, vk",
    [
        ("volumeup", 0xAF),
        ("volumedown", 0xAE),
        ("volumemute", 0xAD),
        ("playpause", 0xB3),
        ("nexttrack", 0xB0),
        ("prevtrack", 0xB1),
    ],
)
def test_hotkey_accepts_lone_media_key(sent, name, vk):
    desktop.hotkey(name, interval=0)
    down, up = decoded(sent)
    assert (down["vk"], up["vk"]) == (vk, vk)
    assert up["flags"] == winapi.KEYEVENTF_KEYUP


def test_press_key_multiple_presses_with_interval(sent, monkeypatch):
    sleeps = []
    monkeypatch.setattr(desktop, "_sleep", sleeps.append)
    desktop.press_key("tab", presses=3, interval=0.06)
    assert key_strokes(sent) == [(0x09, False), (0x09, True)] * 3
    assert sleeps == [0.06] * 5


def test_press_key_validation_sends_nothing(sent):
    for bad in ("", "   ", "несуществующая_клавиша", "ctrl+shift", 5, None):
        with pytest.raises(DesktopError):
            desktop.press_key(bad)
    with pytest.raises(DesktopError):
        desktop.press_key("a", presses=0)
    with pytest.raises(DesktopError):
        desktop.press_key("a", presses=-1)
    with pytest.raises(DesktopError):
        desktop.press_key("a", presses=1.5)
    with pytest.raises(DesktopError):
        desktop.press_key("a", interval=-0.1)
    assert sent.calls == []


def test_press_key_with_shift_symbol(sent, monkeypatch):
    monkeypatch.setattr(winapi, "vk_key_scan", lambda ch: (0x31, True))
    desktop.press_key("!", interval=0)
    strokes = key_strokes(sent)
    assert strokes == [(0x10, False), (0x31, False), (0x31, True), (0x10, True)]


def test_press_key_releases_key_when_sleep_fails(sent, monkeypatch):
    def boom(seconds):
        raise RuntimeError("прервано")

    monkeypatch.setattr(desktop, "_sleep", boom)
    with pytest.raises(RuntimeError, match="прервано"):
        desktop.press_key("a", interval=0.05)
    assert key_strokes(sent) == [(0x41, False), (0x41, True)]


# --------------------------------------------------------------------------- #
# Клавиатура: hotkey
# --------------------------------------------------------------------------- #
def test_hotkey_string_holds_and_releases_modifiers_in_order(sent):
    desktop.hotkey("ctrl+shift+s", interval=0)
    assert key_strokes(sent) == [
        (0x11, False),
        (0x10, False),
        (0x53, False),
        (0x53, True),
        (0x10, True),
        (0x11, True),
    ]
    assert all(item["flags"] & winapi.KEYEVENTF_EXTENDEDKEY == 0 for item in decoded(sent))


def test_hotkey_accepts_list_case_and_spaces(sent):
    desktop.hotkey(["Ctrl", "Shift", "S"], interval=0)
    assert key_strokes(sent) == [
        (0x11, False),
        (0x10, False),
        (0x53, False),
        (0x53, True),
        (0x10, True),
        (0x11, True),
    ]
    sent.inputs.clear()
    sent.calls.clear()
    desktop.hotkey("Ctrl + Alt + Delete", interval=0)
    assert key_strokes(sent) == [
        (0x11, False),
        (0x12, False),
        (0x2E, False),
        (0x2E, True),
        (0x12, True),
        (0x11, True),
    ]
    items = decoded(sent)
    assert items[2]["flags"] == winapi.KEYEVENTF_EXTENDEDKEY
    assert items[3]["flags"] == winapi.KEYEVENTF_EXTENDEDKEY | winapi.KEYEVENTF_KEYUP


def test_hotkey_ctrl_v_paste_combo(sent):
    desktop.hotkey(["ctrl", "v"], interval=0)
    assert key_strokes(sent) == [(0x11, False), (0x56, False), (0x56, True), (0x11, True)]


def test_hotkey_win_key_is_extended(sent):
    desktop.hotkey("win+r", interval=0)
    items = decoded(sent)
    assert items[0]["vk"] == 0x5B
    assert items[0]["flags"] == winapi.KEYEVENTF_EXTENDEDKEY
    assert items[-1]["vk"] == 0x5B
    assert items[-1]["flags"] == winapi.KEYEVENTF_EXTENDEDKEY | winapi.KEYEVENTF_KEYUP
    assert [item["vk"] for item in items[1:-1]] == [0x52, 0x52]


def test_hotkey_deduplicates_modifiers(sent):
    desktop.hotkey("ctrl+ctrl+c", interval=0)
    assert key_strokes(sent) == [(0x11, False), (0x43, False), (0x43, True), (0x11, True)]


def test_hotkey_releases_modifiers_when_main_key_fails(monkeypatch):
    recorder = InputRecorder()

    def fail(index, items):
        if len(items) == 1:
            ki = items[0].u.ki
            if int(ki.wVk) == 0x53 and not (int(ki.dwFlags) & winapi.KEYEVENTF_KEYUP):
                return DesktopError("SendInput отказала на основной клавише")
        return None

    recorder.fail_on = fail
    monkeypatch.setattr(winapi, "send_inputs", recorder)
    with pytest.raises(DesktopError, match="SendInput отказала"):
        desktop.hotkey("ctrl+shift+s", interval=0)
    strokes = key_strokes(recorder)
    assert (0x11, True) in strokes and (0x10, True) in strokes
    assert strokes[-2:] == [(0x10, True), (0x11, True)]
    held_down = [vk for vk, up in strokes if not up and vk in (0x10, 0x11)]
    held_up = [vk for vk, up in strokes if up and vk in (0x10, 0x11)]
    assert sorted(held_down) == sorted(held_up)


def test_hotkey_releases_modifiers_when_sleep_fails(sent, monkeypatch):
    calls = {"n": 0}

    def boom(seconds):
        calls["n"] += 1
        if calls["n"] == 3:  # после нажатия ctrl, shift и основной клавиши
            raise RuntimeError("прервано")

    monkeypatch.setattr(desktop, "_sleep", boom)
    with pytest.raises(RuntimeError, match="прервано"):
        desktop.hotkey("ctrl+shift+s", interval=0.03)
    strokes = key_strokes(sent)
    assert strokes[-2:] == [(0x10, True), (0x11, True)]
    assert any(vk == 0x53 and up for vk, up in strokes)


def test_hotkey_shifted_symbol(monkeypatch, sent):
    monkeypatch.setattr(winapi, "vk_key_scan", lambda ch: (0xBB, True))
    desktop.hotkey("ctrl++", interval=0)
    assert key_strokes(sent) == [
        (0x11, False),
        (0x10, False),
        (0xBB, False),
        (0xBB, True),
        (0x10, True),
        (0x11, True),
    ]


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "ctrl+", "+a", "ctrl+shift", "ctrl+nosuchkey", 123, None, [], ["ctrl", ""], ["ctrl", 5]],
)
def test_hotkey_validation_sends_nothing(sent, bad):
    with pytest.raises(DesktopError):
        desktop.hotkey(bad)
    assert sent.calls == []


# --------------------------------------------------------------------------- #
# type_text
# --------------------------------------------------------------------------- #
def _typed_units(recorder):
    return [
        item["scan"]
        for item in decoded(recorder)
        if item["kind"] == "key" and not (item["flags"] & winapi.KEYEVENTF_KEYUP)
    ]


def test_type_text_auto_short_text_uses_unicode(sent, clipboard_calls):
    text = "Привет, мир! 123"
    desktop.type_text(text)
    items = decoded(sent)
    assert clipboard_calls == {"set": [], "hotkey": []}
    assert len(items) == len(text) * 2
    units = [item["scan"] for item in items[::2]]
    assert b"".join(unit.to_bytes(2, "little") for unit in units).decode("utf-16-le") == text
    for index, item in enumerate(items):
        assert item["kind"] == "key"
        assert item["vk"] == 0
        expected = winapi.KEYEVENTF_UNICODE
        if index % 2:
            expected |= winapi.KEYEVENTF_KEYUP
        assert item["flags"] == expected


def test_type_text_auto_threshold_80_chars(sent, clipboard_calls):
    desktop.type_text("a" * 80)
    assert clipboard_calls["set"] == []
    assert len(decoded(sent)) == 160

    sent.inputs.clear()
    sent.calls.clear()
    long_text = "a" * 81
    desktop.type_text(long_text)
    assert clipboard_calls["set"] == [long_text]
    assert clipboard_calls["hotkey"] == ["ctrl+v"]
    assert sent.calls == []


@pytest.mark.parametrize(
    "text",
    [
        "первая строка\nвторая",
        "строка1\r\nстрока2",
        "Привет 😊",
        "⭐ Звезда",
        "флаг 🇷🇺",
        "длинный " + "ж" * 80,
        "a\u200db",
        "стрелка →",
    ],
)
def test_type_text_auto_uses_paste_for_multiline_emoji_or_long(sent, clipboard_calls, text):
    desktop.type_text(text)
    assert clipboard_calls["set"] == [text]
    assert clipboard_calls["hotkey"] == ["ctrl+v"]
    assert sent.calls == []


def test_type_text_explicit_methods(sent, clipboard_calls):
    desktop.type_text("ok", method="paste")
    assert clipboard_calls["set"] == ["ok"]
    assert clipboard_calls["hotkey"] == ["ctrl+v"]
    assert sent.calls == []

    sent.calls.clear()
    sent.inputs.clear()
    clipboard_calls["set"].clear()
    clipboard_calls["hotkey"].clear()
    desktop.type_text("x" * 100, method="unicode")
    assert len(decoded(sent)) == 200
    assert clipboard_calls["set"] == [] and clipboard_calls["hotkey"] == []

    sent.calls.clear()
    sent.inputs.clear()
    desktop.type_text("ok", method="AUTO")
    assert len(decoded(sent)) == 4
    assert clipboard_calls["set"] == []


def test_type_text_unicode_encodes_emoji_as_surrogate_pair(sent):
    desktop.type_text("😀", method="unicode")
    items = decoded(sent)
    assert len(items) == 4
    assert [item["scan"] for item in items] == [0xD83D, 0xD83D, 0xDE00, 0xDE00]
    assert [item["flags"] for item in items] == [
        winapi.KEYEVENTF_UNICODE,
        winapi.KEYEVENTF_UNICODE | winapi.KEYEVENTF_KEYUP,
        winapi.KEYEVENTF_UNICODE,
        winapi.KEYEVENTF_UNICODE | winapi.KEYEVENTF_KEYUP,
    ]


def test_type_text_unicode_converts_newlines_to_cr(sent):
    desktop.type_text("a\nb\r\nc", method="unicode")
    assert _typed_units(sent) == [ord("a"), 0x0D, ord("b"), 0x0D, ord("c")]


def test_type_text_empty_text_is_noop(sent, clipboard_calls):
    for method in ("auto", "unicode", "paste"):
        desktop.type_text("", method=method)
    assert sent.calls == []
    assert clipboard_calls == {"set": [], "hotkey": []}


def test_type_text_method_validation(sent, clipboard_calls):
    with pytest.raises(DesktopError):
        desktop.type_text("abc", method="magic")
    with pytest.raises(DesktopError):
        desktop.type_text("abc", method=object())
    assert sent.calls == []
    assert clipboard_calls == {"set": [], "hotkey": []}


def test_type_text_paste_does_not_press_enter_if_clipboard_fails(sent, monkeypatch):
    def fail(text):
        raise DesktopError("буфер обмена занят")

    monkeypatch.setattr(desktop, "clipboard_set", fail)
    pressed = []
    monkeypatch.setattr(desktop, "hotkey", lambda keys, interval=0.03: pressed.append(keys))
    with pytest.raises(DesktopError, match="буфер обмена занят"):
        desktop.type_text("x" * 100)
    assert pressed == []


def test_type_text_never_logs_the_typed_text(sent, clipboard_calls, caplog):
    secret = "секретный-пароль-12345"
    with caplog.at_level(logging.DEBUG, logger="desktop"):
        desktop.type_text(secret, method="paste")
        desktop.type_text("тайнопись", method="unicode")
    assert secret not in caplog.text
    assert "тайнопись" not in caplog.text
    assert str(len(secret)) in caplog.text
    assert str(len("тайнопись")) in caplog.text


# --------------------------------------------------------------------------- #
# Буфер обмена и ожидание
# --------------------------------------------------------------------------- #
def test_clipboard_functions_delegate_to_winapi(monkeypatch):
    store = {"value": ""}

    def write(text):
        store["value"] = text

    monkeypatch.setattr(winapi, "clipboard_write", write)
    monkeypatch.setattr(winapi, "clipboard_read", lambda: store["value"])
    desktop.clipboard_set("Привет, буфер")
    assert store["value"] == "Привет, буфер"
    assert desktop.clipboard_get() == "Привет, буфер"


def test_clipboard_set_none_writes_empty_string(monkeypatch):
    written = []
    monkeypatch.setattr(winapi, "clipboard_write", written.append)
    desktop.clipboard_set(None)
    assert written == [""]


def test_wait_delegates_to_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(desktop, "_sleep", sleeps.append)
    desktop.wait(0.25)
    desktop.wait(0)
    assert sleeps == [0.25]
    with pytest.raises(DesktopError):
        desktop.wait(-1)
    with pytest.raises(DesktopError):
        desktop.wait("скоро")
    assert sleeps == [0.25]


# --------------------------------------------------------------------------- #
# Окна: list_windows / foreground_window
# --------------------------------------------------------------------------- #
def test_list_windows_filters_and_preserves_z_order(fake_windows):
    fw = _populate(fake_windows)
    fw.add(102, "Скрытое окно", pid=12, process="hidden.exe", visible=False)
    fw.add(103, "   ", pid=13, process="empty.exe")
    windows = desktop.list_windows()
    assert [window.hwnd for window in windows] == [101, 104, 105]
    assert [window.title for window in windows] == [
        "Блокнот — документ",
        "Telegram (123)",
        "Doc - Google Chrome",
    ]
    first = windows[0]
    assert isinstance(first, WindowInfo)
    assert first.class_name == "Notepad"
    assert first.process_id == 11
    assert first.process_name == "notepad.exe"
    assert first.rect == (10, 20, 400, 300)
    assert first.minimized is False
    assert first.foreground is False
    assert windows[1].minimized is True
    assert windows[1].foreground is True
    assert windows[2].foreground is False
    assert all(isinstance(window.hwnd, int) for window in windows)


@pytest.mark.parametrize(
    "query, expected",
    [
        ("telegram", [104]),
        ("TELEGRAM.EXE", [104]),
        ("telegram.exe", [104]),
        ("qt6121", [104]),
        ("QT6121QWINDOWICON", [104]),
        ("123", [104]),
        ("  telegram  ", [104]),
        ("блокнот", [101]),
        ("БЛОКНОТ — ДОКУМЕНТ", [101]),
        ("notepad.exe", [101]),
        ("notepad", [101]),
        ("chrome_widget", [105]),
        ("DOC - GOOGLE", [105]),
        ("нет-такого-окна", []),
    ],
)
def test_list_windows_query_matches_title_process_or_class_case_insensitive(
    fake_windows, query, expected
):
    _populate(fake_windows)
    assert [window.hwnd for window in desktop.list_windows(query)] == expected


def test_list_windows_empty_or_blank_query_returns_all_visible(fake_windows):
    _populate(fake_windows)
    assert [w.hwnd for w in desktop.list_windows("")] == [101, 104, 105]
    assert [w.hwnd for w in desktop.list_windows("   ")] == [101, 104, 105]
    assert [w.hwnd for w in desktop.list_windows(None)] == [101, 104, 105]  # type: ignore[arg-type]


def test_list_windows_caches_process_name_per_pid(fake_windows):
    fw = fake_windows
    fw.add(201, "A", pid=50, process="same.exe")
    fw.add(202, "B", pid=50, process="same.exe")
    fw.add(203, "C", pid=51, process="other.exe")
    windows = desktop.list_windows()
    assert [window.process_name for window in windows] == ["same.exe", "same.exe", "other.exe"]
    assert sorted(fw.process_name_calls) == [50, 51]


def test_list_windows_tolerates_unknown_process_name(fake_windows):
    fw = fake_windows
    fw.add(301, "Защищённое окно", "ApplicationFrameWindow", pid=4, process="", rect=(0, 0, 10, 10))
    (window,) = desktop.list_windows()
    assert window.process_name == ""
    assert window.process_id == 4


def test_list_windows_handles_empty_enumeration(fake_windows):
    assert desktop.list_windows() == []
    assert desktop.list_windows("telegram") == []


def test_foreground_window_returns_info_or_none(fake_windows):
    fw = _populate(fake_windows)
    info = desktop.foreground_window()
    assert isinstance(info, WindowInfo)
    assert (info.hwnd, info.title, info.process_name, info.foreground, info.minimized) == (
        104,
        "Telegram (123)",
        "Telegram.exe",
        True,
        True,
    )
    fw.foreground = 0
    assert desktop.foreground_window() is None
    fw.foreground = 999  # такого окна нет
    assert desktop.foreground_window() is None


# --------------------------------------------------------------------------- #
# Окна: focus_window
# --------------------------------------------------------------------------- #
def test_focus_window_hwnd_restores_raises_and_confirms(fake_windows):
    fw = _populate(fake_windows)
    fw.foreground = 105
    info = desktop.focus_window(hwnd=104)
    assert isinstance(info, WindowInfo)
    assert info.hwnd == 104
    assert info.foreground is True
    assert info.minimized is False
    assert (104, winapi.SW_RESTORE) in fw.show_calls
    assert fw.bring_calls and fw.bring_calls[-1] == 104
    assert fw.set_fg_calls[-1] == 104
    assert fw.foreground == 104
    # AttachThreadInput к потокам старого foreground и цели; все связи разорваны.
    tid_fg, tid_target = fw.threads[105], fw.threads[104]
    assert fw.attach_calls == [
        (1, tid_fg, True),
        (1, tid_target, True),
        (1, tid_target, False),
        (1, tid_fg, False),
    ]
    # ALT down/up для обхода foreground lock.
    assert (winapi.VK_MENU, 0) in fw.key_events
    assert (winapi.VK_MENU, winapi.KEYEVENTF_KEYUP) in fw.key_events
    assert fw.allow_calls and fw.allow_calls[-1] == winapi.ASFW_ANY
    assert fw.pos_calls and fw.pos_calls[-1][0] == 104
    assert fw.switch_calls and fw.switch_calls[-1] == (104, False)


def test_focus_window_by_query_picks_topmost_match(fake_windows):
    fw = fake_windows
    fw.add(401, "Chat — Telegram", pid=21, process="Telegram.exe")
    fw.add(402, "Telegram (second)", pid=22, process="Telegram.exe")
    fw.add(403, "Блокнот", pid=23, process="notepad.exe")
    fw.foreground = 402
    info = desktop.focus_window(query="telegram", timeout=0)
    assert info.hwnd == 401
    assert info.foreground is True
    assert fw.set_fg_calls == [401]
    assert fw.foreground == 401


def test_focus_window_by_hwnd_takes_precedence_over_query(fake_windows):
    fw = fake_windows
    fw.add(401, "Chat — Telegram", pid=21, process="Telegram.exe")
    fw.add(402, "Telegram (second)", pid=22, process="Telegram.exe")
    fw.foreground = 401
    info = desktop.focus_window(hwnd=402, query="telegram", timeout=0)
    assert info.hwnd == 402
    assert fw.set_fg_calls == [402]


def test_focus_window_already_foreground_does_nothing(fake_windows):
    fw = _populate(fake_windows)
    fw.foreground = 104
    info = desktop.focus_window(hwnd=104)
    assert info.hwnd == 104
    assert info.foreground is True
    assert fw.set_fg_calls == []
    assert fw.bring_calls == []
    assert fw.key_events == []
    assert fw.attach_calls == []


def test_focus_window_shows_invisible_window(fake_windows):
    fw = fake_windows
    fw.add(501, "Скрытое", pid=31, process="app.exe", visible=False)
    fw.foreground = 0
    info = desktop.focus_window(hwnd=501, timeout=0)
    assert info.foreground is True
    assert (501, winapi.SW_SHOW) in fw.show_calls


def test_focus_window_does_not_restore_non_minimized_window(fake_windows):
    fw = _populate(fake_windows)
    fw.foreground = 105
    desktop.focus_window(hwnd=101, timeout=0)
    assert fw.show_calls == []
    assert fw.foreground == 101


def test_focus_window_timeout_raises_and_detaches(fake_windows):
    fw = _populate(fake_windows)
    fw.foreground = 105
    fw.focus_setter = lambda hwnd: False  # окно никогда не получает фокус
    with pytest.raises(DesktopError, match="не удалось перевести окно"):
        desktop.focus_window(hwnd=104, timeout=0)
    assert fw.set_fg_calls == [104]  # хотя бы одна попытка была
    enabled = [tid for _, tid, flag in fw.attach_calls if flag]
    disabled = [tid for _, tid, flag in fw.attach_calls if not flag]
    assert enabled
    assert sorted(enabled) == sorted(disabled)


def test_focus_window_retries_until_success(fake_windows, monkeypatch):
    fw = _populate(fake_windows)
    fw.foreground = 105
    calls = {"n": 0}

    def setter(hwnd):
        calls["n"] += 1
        if calls["n"] >= 3:
            fw.foreground = hwnd
        return True

    fw.focus_setter = setter
    sleeps = []
    monkeypatch.setattr(desktop, "_sleep", sleeps.append)
    info = desktop.focus_window(hwnd=104, timeout=1.0)
    assert info.hwnd == 104 and info.foreground is True
    assert calls["n"] == 3
    assert len(sleeps) == 2


def test_focus_window_detaches_even_when_set_foreground_raises(fake_windows):
    fw = _populate(fake_windows)
    fw.foreground = 105

    def raiser(hwnd):
        raise RuntimeError("SetForegroundWindow взорвалась")

    fw.focus_setter = raiser
    with pytest.raises(DesktopError, match="не удалось перевести окно"):
        desktop.focus_window(hwnd=104, timeout=0)
    assert fw.bring_calls  # успели поднять окно до сбоя
    enabled = [tid for _, tid, flag in fw.attach_calls if flag]
    disabled = [tid for _, tid, flag in fw.attach_calls if not flag]
    assert enabled and sorted(enabled) == sorted(disabled)


def test_focus_window_validation_sends_nothing(fake_windows):
    fw = _populate(fake_windows)
    with pytest.raises(DesktopError):
        desktop.focus_window()  # нет ни hwnd, ни query
    with pytest.raises(DesktopError):
        desktop.focus_window(query="   ")
    with pytest.raises(DesktopError):
        desktop.focus_window(query="нет-такого-окна")
    with pytest.raises(DesktopError):
        desktop.focus_window(hwnd=99999)
    with pytest.raises(DesktopError):
        desktop.focus_window(hwnd=0)
    with pytest.raises(DesktopError):
        desktop.focus_window(hwnd="abc")
    with pytest.raises(DesktopError):
        desktop.focus_window(hwnd=101, timeout=-1)
    assert fw.set_fg_calls == []
    assert fw.show_calls == []
    assert fw.foreground == 104


# --------------------------------------------------------------------------- #
# Чистые помощники app.desktop.input
# --------------------------------------------------------------------------- #
def test_needs_paste_thresholds_and_emoji_detection():
    assert keyinput.needs_paste("a" * 80) is False
    assert keyinput.needs_paste("a" * 81) is True
    assert keyinput.needs_paste("обычный короткий текст") is False
    assert keyinput.needs_paste("строка\nвторая") is True
    assert keyinput.needs_paste("строка\rвторая") is True
    assert keyinput.needs_paste("😊") is True
    assert keyinput.needs_paste("⭐") is True
    assert keyinput.needs_paste("→") is True
    assert keyinput.needs_paste("Привет, мир! 123") is False


def test_resolve_key_named_letters_and_digits():
    assert keyinput.resolve_key("a") == keyinput.KeySpec(0x41, False, False)
    assert keyinput.resolve_key("A") == keyinput.KeySpec(0x41, False, False)
    assert keyinput.resolve_key("7") == keyinput.KeySpec(0x37, False, False)
    assert keyinput.resolve_key("F24") == keyinput.KeySpec(0x87, False, False)
    assert keyinput.resolve_key("page-up") == keyinput.KeySpec(0x21, True, False)
    assert keyinput.resolve_key("Volume Up") == keyinput.KeySpec(0xAF, False, False)
    assert keyinput.resolve_key("media_play_pause") == keyinput.KeySpec(0xB3, False, False)
    with pytest.raises(DesktopError):
        keyinput.resolve_key("nosuchkey")
    with pytest.raises(DesktopError):
        keyinput.resolve_key("")
    with pytest.raises(DesktopError):
        keyinput.resolve_key(None)  # type: ignore[arg-type]


def test_parse_hotkey_returns_modifiers_and_main_keys():
    modifiers, mains = keyinput.parse_hotkey("ctrl+shift+S")
    assert [spec.vk for spec in modifiers] == [0x11, 0x10]
    assert [spec.vk for spec in mains] == [0x53]
    modifiers, mains = keyinput.parse_hotkey(["alt", "f4"])
    assert [spec.vk for spec in modifiers] == [0x12]
    assert [spec.vk for spec in mains] == [0x73]
    assert keyinput.parse_hotkey(["ctrl", "ctrl", "c"])[0] == [keyinput.KeySpec(0x11, False, False)]
    with pytest.raises(DesktopError):
        keyinput.parse_hotkey("ctrl+shift")
    with pytest.raises(DesktopError):
        keyinput.parse_hotkey("")
    with pytest.raises(DesktopError):
        keyinput.parse_hotkey("ctrl+")


def test_split_hotkey_handles_plus_key():
    assert keyinput.split_hotkey("ctrl+shift+s") == ["ctrl", "shift", "s"]
    assert keyinput.split_hotkey(" ctrl + alt + del ") == ["ctrl", "alt", "del"]
    assert keyinput.split_hotkey("ctrl++") == ["ctrl", "+"]
    assert keyinput.split_hotkey("+") == ["+"]
    assert keyinput.split_hotkey(["ctrl", "v"]) == ["ctrl", "v"]


def test_key_event_flags_and_scan_code():
    down = keyinput.key_event(keyinput.KeySpec(0x2E, True, False), up=False)
    up = keyinput.key_event(keyinput.KeySpec(0x2E, True, False), up=True)
    assert decode(down) == {
        "kind": "key",
        "vk": 0x2E,
        "scan": 0x2E,
        "flags": winapi.KEYEVENTF_EXTENDEDKEY,
        "extra": 0,
        "time": 0,
    }
    assert decode(up)["flags"] == winapi.KEYEVENTF_EXTENDEDKEY | winapi.KEYEVENTF_KEYUP


def test_unicode_inputs_pairs_and_surrogates():
    events = keyinput.unicode_inputs("A😀")
    items = [decode(event) for event in events]
    assert [item["scan"] for item in items] == [0x41, 0x41, 0xD83D, 0xD83D, 0xDE00, 0xDE00]
    assert all(item["vk"] == 0 for item in items)
    assert [item["flags"] for item in items[::2]] == [winapi.KEYEVENTF_UNICODE] * 3
    assert [item["flags"] for item in items[1::2]] == [
        winapi.KEYEVENTF_UNICODE | winapi.KEYEVENTF_KEYUP
    ] * 3


# --------------------------------------------------------------------------- #
# ctypes-слой winapi (с подменой user32/kernel32)
# --------------------------------------------------------------------------- #
class FakeSendInputUser32:
    def __init__(self, ret=1):
        self.ret = ret
        self.calls = []

    def SendInput(self, count, inputs, size):
        self.calls.append((int(count), int(size)))
        return self.ret


def test_winapi_send_inputs_success_and_short_count(monkeypatch):
    fake = FakeSendInputUser32(ret=2)
    monkeypatch.setattr(winapi, "user32", fake)
    events = [
        keyinput.mouse_input(winapi.MOUSEEVENTF_LEFTDOWN),
        keyinput.key_input(0x41, 0x1E, 0),
    ]
    _ORIGINAL["send_inputs"](events)
    assert fake.calls == [(2, ctypes.sizeof(winapi.INPUT))]

    fake.ret = 1
    with pytest.raises(DesktopError, match="1 из 2"):
        _ORIGINAL["send_inputs"](events)

    fake.ret = 0
    with pytest.raises(DesktopError, match="SendInput"):
        _ORIGINAL["send_inputs"](events)

    calls_before = list(fake.calls)
    _ORIGINAL["send_inputs"]([])  # пустой список не вызывает API
    assert fake.calls == calls_before

    monkeypatch.setattr(winapi, "user32", object())  # нет SendInput
    with pytest.raises(DesktopError, match="недоступна"):
        _ORIGINAL["send_inputs"](events)


class FakeUser32Windows:
    def __init__(self, title="Заголовок окна", cls="Notepad", pid=42, tid=7, rect=(1, 2, 300, 400)):
        self.title = title
        self.cls = cls
        self.pid = pid
        self.tid = tid
        self.rect = rect

    def GetWindowTextLengthW(self, hwnd):
        return len(self.title)

    def GetWindowTextW(self, hwnd, buf, size):
        buf.value = self.title
        return len(self.title)

    def GetClassNameW(self, hwnd, buf, size):
        buf.value = self.cls
        return len(self.cls)

    def GetWindowThreadProcessId(self, hwnd, pid_ptr):
        if pid_ptr is not None:
            pid_ptr._obj.value = self.pid
        return self.tid

    def GetWindowRect(self, hwnd, rect_ptr):
        rect_ptr._obj.left, rect_ptr._obj.top, rect_ptr._obj.right, rect_ptr._obj.bottom = self.rect
        return 1


def test_winapi_window_text_class_pid_rect(monkeypatch):
    fake = FakeUser32Windows(title="Блокнот — документ", cls="Notepad", pid=1420, tid=77)
    monkeypatch.setattr(winapi, "user32", fake)
    assert _ORIGINAL["get_window_title"](123) == "Блокнот — документ"
    assert _ORIGINAL["get_class_name"](123) == "Notepad"
    assert _ORIGINAL["get_window_pid"](123) == 1420
    assert _ORIGINAL["get_window_thread_id"](123) == 77
    assert _ORIGINAL["get_window_rect"](123) == (1, 2, 300, 400)


def test_winapi_empty_title_skips_getwindowtext(monkeypatch):
    fake = FakeUser32Windows(title="")
    monkeypatch.setattr(winapi, "user32", fake)
    assert _ORIGINAL["get_window_title"](123) == ""


class FakeEnumUser32:
    def __init__(self, handles, result=1):
        self.handles = handles
        self.result = result

    def EnumWindows(self, callback, lparam):
        for handle in self.handles:
            if not callback(handle, 0):
                return 0
        return self.result


def test_winapi_enum_windows_collects_in_callback_order(monkeypatch):
    fake = FakeEnumUser32([11, 22, 33])
    monkeypatch.setattr(winapi, "user32", fake)
    assert _ORIGINAL["enum_windows"]() == [11, 22, 33]

    monkeypatch.setattr(winapi, "user32", FakeEnumUser32([11], result=0))
    with pytest.raises(DesktopError, match="перечислить окна"):
        _ORIGINAL["enum_windows"]()


class FakeKernel32:
    def __init__(self, path=r"C:\Program Files\Telegram\Telegram.exe", open_result=777, query_result=1):
        self.path = path
        self.open_result = open_result
        self.query_result = query_result
        self.opened = []
        self.queried = []
        self.closed = []

    def OpenProcess(self, access, inherit, pid):
        self.opened.append((int(access), int(inherit), int(pid)))
        return self.open_result

    def QueryFullProcessImageNameW(self, handle, flags, buf, size_ptr):
        self.queried.append((handle, int(flags)))
        if not self.query_result:
            return 0
        buf.value = self.path
        size_ptr._obj.value = len(self.path)
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return 1


def test_winapi_process_name_returns_basename_and_closes_handle(monkeypatch):
    fake = FakeKernel32()
    monkeypatch.setattr(winapi, "kernel32", fake)
    assert _ORIGINAL["process_name"](42) == "Telegram.exe"
    assert fake.opened == [(0x1000, 0, 42)]
    assert fake.closed == [777]
    assert _ORIGINAL["process_name"](0) == ""
    assert fake.opened == [(0x1000, 0, 42)]  # pid 0 даже не открываем


def test_winapi_process_name_tolerates_failures(monkeypatch):
    fake = FakeKernel32(open_result=0)
    monkeypatch.setattr(winapi, "kernel32", fake)
    assert _ORIGINAL["process_name"](42) == ""
    assert fake.queried == []
    assert fake.closed == []

    fake = FakeKernel32(query_result=0)
    monkeypatch.setattr(winapi, "kernel32", fake)
    assert _ORIGINAL["process_name"](42) == ""
    assert fake.closed == [777]  # хендл закрыт даже при ошибке запроса


# --------------------------------------------------------------------------- #
# Гигиена исходников пакета
# --------------------------------------------------------------------------- #
def test_desktop_package_has_no_shell_spawn_identifiers():
    forbidden = {
        "subprocess",
        "Popen",
        "startfile",
        "ShellExecuteA",
        "ShellExecuteW",
        "CreateProcessA",
        "CreateProcessW",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "popen",
        "system",
    }
    package_dir = ROOT / "app" / "desktop"
    files = sorted(package_dir.glob("*.py"))
    assert {path.name for path in files} >= {"__init__.py", "input.py", "models.py", "winapi.py"}
    for path in files:
        source = path.read_text(encoding="utf-8")
        names = {
            token.string
            for token in tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type == tokenize.NAME
        }
        assert not (names & forbidden), f"{path.name}: найдено {sorted(names & forbidden)}"
