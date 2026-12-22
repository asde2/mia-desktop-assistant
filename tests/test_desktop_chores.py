"""Тесты локальных «рук»: app/desktop/chores.py — только фейки и tmp_path."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.desktop import chores
from app.desktop.models import WindowInfo

JPEG = b"\xff\xd8\xff\xe0" + b"fake-jpeg-data" + b"\xff\xd9"


def win(hwnd, title, *, pid=2000, cls="", proc="app.exe", minimized=False, fg=False):
    return WindowInfo(
        hwnd=hwnd, title=title, class_name=cls, process_id=pid,
        process_name=proc, rect=(0, 0, 800, 600), minimized=minimized, foreground=fg,
    )


class FakeDesktop:
    def __init__(self, windows=(), foreground=None, *, list_error=None, fg_error=None):
        self.windows = list(windows)
        self.foreground = foreground
        self.list_error = list_error
        self.fg_error = fg_error
        self.list_calls = 0
        self.fg_calls = 0

    def list_windows(self, query=""):
        self.list_calls += 1
        if self.list_error:
            raise self.list_error
        return list(self.windows)

    def foreground_window(self):
        self.fg_calls += 1
        if self.fg_error:
            raise self.fg_error
        return self.foreground


class FakeWinapi:
    def __init__(self, *, result=True, results=None, dead=(), invisible=(), error=None):
        self.result = result
        self.results = dict(results or {})
        self.dead = set(dead)
        self.invisible = set(invisible)
        self.error = error
        self.calls: list[tuple[int, int]] = []

    def show_window(self, hwnd, cmd):
        self.calls.append((int(hwnd), int(cmd)))
        if self.error:
            raise self.error
        if isinstance(self.result, dict):
            return self.result.get(hwnd, True)
        return self.results.get(hwnd, self.result)

    def is_window(self, hwnd):
        return int(hwnd) not in self.dead

    def is_window_visible(self, hwnd):
        return int(hwnd) not in self.invisible


@pytest.fixture(autouse=True)
def clean_state():
    chores.reset_state()
    yield
    chores.reset_state()


def install(monkeypatch, desktop=None, winapi=None):
    fake_desktop = desktop if desktop is not None else FakeDesktop()
    fake_winapi = winapi if winapi is not None else FakeWinapi()
    monkeypatch.setattr(chores, "desktop", fake_desktop)
    monkeypatch.setattr(chores, "winapi", fake_winapi)
    return fake_desktop, fake_winapi


# ---------------------------------------------------------------------------
# Выбор окон
# ---------------------------------------------------------------------------

def test_constants_and_shell_list():
    assert chores.SW_MINIMIZE == 6
    assert chores.SW_MAXIMIZE == 3
    assert chores.SW_RESTORE == 9
    titles = {t.casefold() for t in chores.SHELL_TITLES}
    assert "program manager" in titles
    assert "пуск" in titles
    assert "windows input experience" in titles
    assert "параметры ввода" in titles
    assert "textinputhost.exe" in chores.SHELL_PROCESSES


def test_active_foreign_window_prefers_foreign_foreground(monkeypatch):
    fg = win(10, "Блокнот — текст.txt", pid=3000, fg=True)
    other = win(11, "Калькулятор", pid=4000)
    desktop, _ = install(monkeypatch, FakeDesktop([other], fg))
    assert chores.active_foreign_window() is fg


def test_active_foreign_window_skips_own_foreground_and_uses_topmost(monkeypatch):
    fg = win(1, "Мия", pid=4242)
    shell1 = win(2, "Program Manager", pid=500, cls="Progman", proc="explorer.exe")
    shell2 = win(3, "Пуск", pid=501, proc="StartMenuExperienceHost.exe")
    own = win(4, "Мои настройки", pid=4242)
    top = win(5, "Браузер", pid=6000)
    second = win(6, "Проводник", pid=6001)
    install(monkeypatch, FakeDesktop([shell1, shell2, own, top, second], fg))
    assert chores.active_foreign_window(exclude_pid=4242) is top


@pytest.mark.parametrize(
    "shell",
    [
        win(20, "Program Manager", pid=1, cls="Progman"),
        win(21, "Search", pid=1, proc="SearchHost.exe"),
        win(22, "Windows Input Experience", pid=1),
        win(23, "Параметры ввода", pid=1, proc="TextInputHost.exe"),
        win(24, "Рабочий стол", pid=1),
        win(25, "Какое-то окно", pid=1, cls="Shell_TrayWnd"),
        win(26, "Какое-то окно", pid=1, cls="WorkerW"),
        win(27, "Пуск", pid=1),
    ],
)
def test_active_foreign_window_skips_shells(monkeypatch, shell):
    good = win(30, "Нужное окно", pid=7000)
    install(monkeypatch, FakeDesktop([shell, good]))
    assert chores.active_foreign_window() is good


def test_active_foreign_window_ignores_minimized_and_own(monkeypatch):
    fg = win(1, "Мия", pid=4242)
    minimized = win(2, "Свёрнутое", pid=7000, minimized=True)
    own = win(3, "Своё", pid=4242)
    install(monkeypatch, FakeDesktop([minimized, own], fg))
    assert chores.active_foreign_window(exclude_pid=4242) is None


def test_active_foreign_window_fallback_when_no_foreground_and_errors(monkeypatch):
    good = win(5, "Терминал", pid=8000)
    install(monkeypatch, FakeDesktop([good], None))
    assert chores.active_foreign_window() is good
    install(monkeypatch, FakeDesktop([good], None, fg_error=RuntimeError("нет фокуса")))
    assert chores.active_foreign_window() is good
    install(monkeypatch, FakeDesktop([], None, list_error=RuntimeError("недоступно")))
    assert chores.active_foreign_window() is None


def test_active_foreign_window_default_exclude_pid_is_current(monkeypatch):
    import os
    own = win(1, "Своё окно", pid=os.getpid(), fg=True)
    foreign = win(2, "Чужое окно", pid=os.getpid() + 1)
    install(monkeypatch, FakeDesktop([foreign], own))
    assert chores.active_foreign_window() is foreign


def test_find_window_topmost_casefold_and_filters(monkeypatch):
    own = win(1, "Блокнот (Мия)", pid=4242)
    shell = win(2, "Поиск", pid=1)
    lower = win(3, "блокнот — второй", pid=5000)
    top = win(4, "БЛОКНОТ — первый", pid=5001)
    install(monkeypatch, FakeDesktop([own, shell, top, lower]))
    assert chores.find_window("блокнот", exclude_pid=4242) is top
    assert chores.find_window("второй", exclude_pid=4242) is lower
    assert chores.find_window("нет такого", exclude_pid=4242) is None
    # Пустая подстрока — просто самое верхнее пользовательское окно.
    assert chores.find_window("", exclude_pid=4242) is top


# ---------------------------------------------------------------------------
# Свернуть / развернуть / восстановить
# ---------------------------------------------------------------------------

def test_minimize_window_uses_sw_minimize_and_remembers(monkeypatch):
    _, fake_winapi = install(monkeypatch)
    info = win(101, "Блокнот", pid=3000)
    assert chores.minimize_window(info) is info
    assert fake_winapi.calls == [(101, 6)]
    assert chores._last_minimized == [101]


def test_minimize_window_accepts_hwnd(monkeypatch):
    fg = win(102, "Калькулятор", pid=3000, fg=True)
    desktop, fake_winapi = install(monkeypatch, FakeDesktop([], fg))
    result = chores.minimize_window(102)
    assert result is fg
    assert fake_winapi.calls == [(102, 6)]


def test_minimize_window_unknown_hwnd_and_failures(monkeypatch):
    install(monkeypatch, FakeDesktop([], None))
    with pytest.raises(chores.ChoreError, match="не найдено"):
        chores.minimize_window(999)
    # show_window вернул False
    install(monkeypatch, None, FakeWinapi(result=False))
    with pytest.raises(chores.ChoreError, match="Не удалось свернуть"):
        chores.minimize_window(win(1, "Окно"))
    assert chores._last_minimized == []
    # winapi бросил исключение
    install(monkeypatch, None, FakeWinapi(error=RuntimeError("нет доступа")))
    with pytest.raises(chores.ChoreError, match="управление окнами недоступно"):
        chores.minimize_window(win(1, "Окно"))
    with pytest.raises(chores.ChoreError):
        chores.minimize_window(None)
    with pytest.raises(chores.ChoreError):
        chores.minimize_window("окно")


def test_maximize_and_restore_use_right_commands(monkeypatch):
    _, fake_winapi = install(monkeypatch)
    info = win(103, "Таблица", pid=3000)
    chores.minimize_window(info)
    assert chores.maximize_window(info) is info
    assert fake_winapi.calls[-1] == (103, 3)
    assert 103 not in chores._last_minimized
    assert chores.restore_window(info) is info
    assert fake_winapi.calls[-1] == (103, 9)


def test_minimize_active_and_maximize_active(monkeypatch):
    fg = win(201, "Браузер", pid=3000, fg=True)
    desktop, fake_winapi = install(monkeypatch, FakeDesktop([], fg))
    assert chores.minimize_active() is fg
    assert fake_winapi.calls == [(201, 6)]
    assert chores.maximize_active() is fg
    assert fake_winapi.calls[-1] == (201, 3)
    assert chores._last_minimized == []


def test_minimize_active_and_maximize_active_errors(monkeypatch):
    import os
    install(monkeypatch, FakeDesktop([], win(1, "Мия", pid=os.getpid())))
    with pytest.raises(chores.ChoreError, match="свернуть"):
        chores.minimize_active()
    with pytest.raises(chores.ChoreError, match="развернуть"):
        chores.maximize_active()
    fg = win(2, "Окно", pid=os.getpid() + 1, fg=True)
    install(monkeypatch, FakeDesktop([], fg), FakeWinapi(result=False))
    with pytest.raises(chores.ChoreError, match="Не удалось свернуть"):
        chores.minimize_active()


def test_restore_active_prefers_active_window_then_last_minimized(monkeypatch):
    import os
    active = win(301, "Активное", pid=os.getpid() + 1)
    first = win(302, "Первое", pid=3000, minimized=True)
    last = win(303, "Последнее", pid=3002, minimized=True)
    # Активное есть — восстанавливаем его.
    install(monkeypatch, FakeDesktop([first, last], active))
    assert chores.restore_active() is active
    # Активного чужого нет — берём последнее свёрнутое нами (last).
    install(monkeypatch, FakeDesktop([first, last], win(1, "Мия", pid=os.getpid())))
    chores.reset_state()
    chores._last_minimized.extend([302, 303])
    result = chores.restore_active()
    assert result is last
    assert chores._last_minimized == [302]


def test_restore_active_skips_dead_windows_and_raises_when_nothing(monkeypatch):
    import os
    minimized = win(311, "Закрытое", pid=3000, minimized=True)
    alive = win(312, "Живое", pid=3001, minimized=True)
    desktop = FakeDesktop([minimized, alive], win(1, "Мия", pid=os.getpid()))
    _, fake_winapi = install(monkeypatch, desktop, FakeWinapi(dead={311}, invisible={311}))
    chores._last_minimized.extend([311, 312])
    assert chores.restore_active() is alive
    assert fake_winapi.calls == [(312, 9)]
    assert chores._last_minimized == []
    install(monkeypatch, desktop)
    with pytest.raises(chores.ChoreError, match="Не нашла окно"):
        chores.restore_active()
    # Все свёрнутые нами закрыты.
    chores._last_minimized.extend([311])
    install(monkeypatch, desktop, FakeWinapi(dead={311}))
    with pytest.raises(chores.ChoreError, match="Не нашла окно"):
        chores.restore_active()
    assert chores._last_minimized == []


def test_restore_active_falls_back_when_show_window_fails(monkeypatch):
    import os
    older = win(321, "Старшее", pid=3000, minimized=True)
    broken = win(322, "Сбойное", pid=3001, minimized=True)
    desktop = FakeDesktop([older, broken], win(1, "Мия", pid=os.getpid()))
    install(monkeypatch, desktop, FakeWinapi(results={322: False}))
    chores._last_minimized.extend([321, 322])
    assert chores.restore_active() is older
    assert chores._last_minimized == []
    assert chores._known_windows.get(321) is older


def test_minimize_all_windows_filters_and_records(monkeypatch):
    import os
    own = win(401, "Мия", pid=os.getpid())
    shell = win(402, "Program Manager", pid=1)
    minimized_already = win(403, "Уже свёрнуто", pid=3000, minimized=True)
    top = win(404, "Первое", pid=3001)
    second = win(405, "Второе", pid=3002)
    failing = win(406, "Не поддалось", pid=3003)
    desktop = FakeDesktop([own, shell, minimized_already, top, second, failing], None)
    _, fake_winapi = install(monkeypatch, desktop, FakeWinapi(results={406: False}))
    result = chores.minimize_all_windows()
    assert result == [top, second]
    assert fake_winapi.calls == [(404, 6), (405, 6), (406, 6)]
    assert chores._last_minimized == [404, 405]
    # Повторный вызов без новых некогда свёрнутых окон даёт пустой список.
    desktop.windows = [own, shell, minimized_already, win(407, "Новое", pid=3004, minimized=True)]
    assert chores.minimize_all_windows() == []


def test_minimize_all_and_restore_all_round_trip(monkeypatch):
    import os
    w1 = win(501, "Первый", pid=3000)
    w2 = win(502, "Второй", pid=3001)
    w3 = win(503, "Третий", pid=3002)
    desktop = FakeDesktop([w1, w2, w3], win(1, "Мия", pid=os.getpid()))
    _, fake_winapi = install(monkeypatch, desktop)
    assert chores.minimize_all_windows() == [w1, w2, w3]
    assert chores._last_minimized == [501, 502, 503]
    # После сворачивания окна помечены minimized, активного чужого нет.
    minimized_windows = [
        win(501, "Первый", pid=3000, minimized=True),
        win(502, "Второй", pid=3001, minimized=True),
        win(503, "Третий", pid=3002, minimized=True),
    ]
    desktop.windows = minimized_windows
    desktop.foreground = win(1, "Мия", pid=os.getpid())
    restored = chores.restore_all_windows()
    assert [w.hwnd for w in restored] == [503, 502, 501]
    assert fake_winapi.calls[-3:] == [(503, 9), (502, 9), (501, 9)]
    assert chores._last_minimized == []
    with pytest.raises(chores.ChoreError):
        chores.restore_all_windows()


def test_restore_all_skips_dead_and_failing_windows(monkeypatch):
    w1 = win(511, "Первый", pid=3000, minimized=True)
    w2 = win(512, "Второй", pid=3001, minimized=True)
    w3 = win(513, "Третий", pid=3002, minimized=True)
    desktop = FakeDesktop([w1, w2, w3], None)
    _, fake_winapi = install(monkeypatch, desktop, FakeWinapi(dead={512}, results={513: False}))
    chores._last_minimized.extend([511, 512, 513])
    restored = chores.restore_all_windows()
    assert restored == [w1]
    assert chores._last_minimized == []
    assert fake_winapi.calls == [(513, 9), (511, 9)]
    with pytest.raises(chores.ChoreError):
        chores.restore_all_windows()


def test_minimize_all_raises_on_desktop_failure(monkeypatch):
    install(monkeypatch, FakeDesktop([], list_error=RuntimeError("нет списка")))
    with pytest.raises(chores.ChoreError, match="список окон"):
        chores.minimize_all_windows()


def test_matching_helpers(monkeypatch):
    import os
    top = win(601, "Блокнот — заметки", pid=os.getpid() + 1)
    install(monkeypatch, FakeDesktop([top], None))
    assert chores.minimize_matching("блокнот") is top
    assert chores.maximize_matching("БЛОКНОТ") is top
    assert chores.restore_matching("заметки") is top
    with pytest.raises(chores.ChoreError, match="Не нашла окно"):
        chores.minimize_matching("калькулятор")


def test_reset_state_clears_history(monkeypatch):
    install(monkeypatch)
    chores.minimize_window(win(701, "Окно"))
    assert chores._last_minimized == [701]
    chores.reset_state()
    assert chores._last_minimized == []
    assert chores._known_windows == {}


# ---------------------------------------------------------------------------
# Скриншот в файл
# ---------------------------------------------------------------------------

def test_save_screenshot_from_shot_like_object(monkeypatch, tmp_path):
    fake_shot = SimpleNamespace(jpeg=JPEG, width=1920, height=1080)
    called = {}

    def fake_capture():
        called["yes"] = True
        return fake_shot

    monkeypatch.setattr(chores, "capture_screen", fake_capture)
    monkeypatch.setattr(chores, "SCREENSHOT_DIR", tmp_path)
    now = datetime(2026, 12, 21, 15, 30, 45)
    path = chores.save_screenshot(now=now)
    assert called.get("yes") is True
    assert path == tmp_path / "screenshot-20261221-153045.jpg"
    assert path.parent == tmp_path
    assert path.read_bytes() == JPEG


def test_save_screenshot_accepts_raw_bytes_and_unique_names(monkeypatch, tmp_path):
    monkeypatch.setattr(chores, "capture_screen", lambda: JPEG)
    monkeypatch.setattr(chores, "SCREENSHOT_DIR", tmp_path)
    now = datetime(2026, 1, 2, 3, 4, 5)
    first = chores.save_screenshot(now=now)
    second = chores.save_screenshot(now=now)
    third = chores.save_screenshot(now=now)
    assert first.name == "screenshot-20260102-030405.jpg"
    assert second.name == "screenshot-20260102-030405-2.jpg"
    assert third.name == "screenshot-20260102-030405-3.jpg"
    assert [p.read_bytes() for p in (first, second, third)] == [JPEG, JPEG, JPEG]


def test_save_screenshot_never_overwrites_existing(monkeypatch, tmp_path):
    monkeypatch.setattr(chores, "capture_screen", lambda: SimpleNamespace(jpeg=JPEG))
    monkeypatch.setattr(chores, "SCREENSHOT_DIR", tmp_path)
    now = datetime(2026, 5, 6, 7, 8, 9)
    old = tmp_path / "screenshot-20260506-070809.jpg"
    old.write_bytes(b"old-content")
    path = chores.save_screenshot(now=now)
    assert path == tmp_path / "screenshot-20260506-070809-2.jpg"
    assert old.read_bytes() == b"old-content"
    assert path.read_bytes() == JPEG


def test_save_screenshot_explicit_directory_nested(monkeypatch, tmp_path):
    monkeypatch.setattr(chores, "capture_screen", lambda: JPEG)
    target = tmp_path / "a" / "b" / "shots"
    path = chores.save_screenshot(target, now=datetime(2026, 12, 21, 10, 0, 0))
    assert path == target / "screenshot-20261221-100000.jpg"
    assert path.read_bytes() == JPEG


@pytest.mark.parametrize(
    "frame",
    [None, b"", bytearray(), b"not a jpeg", b"\xff", SimpleNamespace(jpeg=b""),
     SimpleNamespace(jpeg=b"plain text"), SimpleNamespace(jpeg=123),
     SimpleNamespace(jpeg=JPEG, width=0, height=10),
     SimpleNamespace(jpeg=JPEG, width=10, height=0), object()],
)
def test_save_screenshot_rejects_empty_or_broken(monkeypatch, tmp_path, frame):
    monkeypatch.setattr(chores, "capture_screen", lambda: frame)
    monkeypatch.setattr(chores, "SCREENSHOT_DIR", tmp_path)
    with pytest.raises(chores.ChoreError):
        chores.save_screenshot(now=datetime(2026, 12, 21, 10, 0, 0))
    assert list(tmp_path.glob("*.jpg")) == []


def test_save_screenshot_wraps_capture_errors(monkeypatch, tmp_path):
    def boom():
        raise RuntimeError("экран недоступен")

    monkeypatch.setattr(chores, "capture_screen", boom)
    monkeypatch.setattr(chores, "SCREENSHOT_DIR", tmp_path)
    with pytest.raises(chores.ChoreError, match="Не удалось сделать снимок"):
        chores.save_screenshot()


def test_save_screenshot_bad_directory_and_bad_now(monkeypatch, tmp_path):
    monkeypatch.setattr(chores, "capture_screen", lambda: JPEG)
    blocker = tmp_path / "blocker"
    blocker.write_text("это файл, а не папка", encoding="utf-8")
    monkeypatch.setattr(chores, "SCREENSHOT_DIR", blocker)
    with pytest.raises(chores.ChoreError, match="папк"):
        chores.save_screenshot()
    monkeypatch.setattr(chores, "SCREENSHOT_DIR", tmp_path)
    with pytest.raises(chores.ChoreError, match="время"):
        chores.save_screenshot(now="2026-12-21")  # type: ignore[arg-type]


def test_save_screenshot_write_error_cleans_partial(monkeypatch, tmp_path):
    monkeypatch.setattr(chores, "capture_screen", lambda: JPEG)
    monkeypatch.setattr(chores, "SCREENSHOT_DIR", tmp_path)

    class BadHandle:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def write(self, data):
            raise OSError("диск переполнен")

    monkeypatch.setattr("builtins.open", lambda *a, **k: BadHandle())
    with pytest.raises(chores.ChoreError, match="сохранить"):
        chores.save_screenshot(now=datetime(2026, 12, 21, 10, 0, 0))
    assert list(tmp_path.iterdir()) == []


def test_default_screenshot_dir_is_under_project_root():
    assert chores.ROOT == Path(chores.__file__).resolve().parent.parent.parent
    assert chores.SCREENSHOT_DIR == chores.ROOT / "exports" / "screenshots"
    assert str(chores.SCREENSHOT_DIR).endswith("exports\\screenshots") or str(
        chores.SCREENSHOT_DIR
    ).endswith("exports/screenshots")
