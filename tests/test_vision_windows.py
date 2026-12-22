"""Мия 3.3: осознанное зрение окон — выбор окна, инвентарь и контекст.

Только фейковые WindowInfo, фейковый захват (grab/grab_rect) и фейковый
``requests.post``; реальный экран и сеть не трогаются.
"""
from __future__ import annotations

import inspect
import os
from types import SimpleNamespace
from typing import Any

import pytest

from app import config as cfgmod
from app.desktop.models import WindowInfo
from app.vision import look
from app.vision.capture import Shot
from app.vision.look import (
    SYSTEM_PROMPT,
    VisionError,
    build_payload,
    format_window_context,
    pick_target_window,
)

SELF_PID = os.getpid()


def win(
    hwnd: int,
    title: str,
    process: str = "app.exe",
    pid: int = 111,
    rect: tuple[int, int, int, int] = (100, 100, 900, 700),
    *,
    minimized: bool = False,
    foreground: bool = False,
) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        title=title,
        class_name="AppWindow",
        process_id=pid,
        process_name=process,
        rect=rect,
        minimized=minimized,
        foreground=foreground,
    )


def fake_shot(scope: str = "window", title: str = "Окно") -> Shot:
    return Shot(
        jpeg=b"\xff\xd8\xff\xe0fake",
        width=400,
        height=200,
        scope=scope,
        title=title,
        source_width=800,
        source_height=400,
    )


class FakeResponse:
    status_code = 200
    text = ""

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": "Ответ модели."}}]}


class PostRecorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, json: Any = None, headers: Any = None, timeout: Any = None) -> FakeResponse:
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return FakeResponse()

    @property
    def payload(self) -> dict[str, Any]:
        return self.calls[-1]["json"]

    @property
    def user_text(self) -> str:
        return self.payload["messages"][1]["content"][0]["text"]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    cfg = cfgmod.Config(vision_enabled=True)
    post = PostRecorder()
    saved: list[Shot] = []
    monkeypatch.setattr(look, "api_key", lambda cfg=None: "test-key")
    monkeypatch.setattr(look, "save_debug", lambda shot: saved.append(shot) or None)
    monkeypatch.setattr(look.requests, "post", post)
    return SimpleNamespace(cfg=cfg, post=post, saved=saved)


# --------------------------------------------------------------------------- #
# pick_target_window
# --------------------------------------------------------------------------- #


def test_pick_by_title_substring_casefold_topmost_first() -> None:
    first = win(1, "Блокнот — черновик", "notepad.exe")
    second = win(2, "Блокнот — второй", "notepad.exe")
    telegram = win(3, "Telegram — чат", "telegram.exe")
    windows = [telegram, first, second]
    assert pick_target_window(windows, query="блокнот") is first
    assert pick_target_window(windows, query="TELEGRAM") is telegram
    assert pick_target_window(windows, query="  чат ") is telegram


def test_pick_by_process_name_and_stem() -> None:
    chrome = win(1, "Новая вкладка", "chrome.exe")
    notepad = win(2, "Заметки", "notepad.exe")
    windows = [chrome, notepad]
    assert pick_target_window(windows, query="chrome") is chrome
    assert pick_target_window(windows, query="NOTEPAD.EXE") is notepad
    assert pick_target_window(windows, query="notepad") is notepad
    assert pick_target_window(windows, query="photoshop") is None


def test_pick_excludes_own_pid_even_when_title_matches() -> None:
    own = win(1, "Мия — облачко", "python.exe", pid=SELF_PID, foreground=True)
    notepad = win(2, "Блокнот", "notepad.exe", pid=111)
    windows = [own, notepad]
    assert pick_target_window(windows, query="мия") is None
    assert pick_target_window(windows, query="блокнот") is notepad
    assert pick_target_window(windows, query="") is notepad
    assert pick_target_window(windows, query="", foreground_hwnd=1) is notepad


@pytest.mark.parametrize(
    ("title", "process"),
    [
        ("Program Manager", "explorer.exe"),
        ("Пуск", "StartMenuExperienceHost.exe"),
        ("Search", "SearchHost.exe"),
        ("Поиск", "SearchApp.exe"),
        ("Windows Input Experience", "TextInputHost.exe"),
        ("Windows Search", "SearchIndexer.exe"),
        ("", "notepad.exe"),
    ],
)
def test_pick_excludes_service_shells_and_empty_titles(title: str, process: str) -> None:
    service = win(1, title, process)
    notepad = win(2, "Блокнот", "notepad.exe")
    assert pick_target_window([service], query="") is None
    assert pick_target_window([service], query=title or "x") is None
    assert pick_target_window([service, notepad], query="") is notepad


def test_pick_skips_minimized_windows() -> None:
    minimized = win(1, "Блокнот — свёрнут", "notepad.exe", minimized=True)
    normal = win(2, "Блокнот — открыт", "notepad.exe")
    assert pick_target_window([minimized], query="блокнот") is None
    assert pick_target_window([minimized, normal], query="блокнот") is normal
    assert pick_target_window([minimized, normal], query="") is normal


def test_pick_empty_query_prefers_foreground_non_own() -> None:
    first = win(1, "Первое", "a.exe")
    foreground = win(2, "Активное — рабочее", "b.exe", foreground=True)
    third = win(3, "Третье", "c.exe")
    assert pick_target_window([first, foreground, third], foreground_hwnd=2) is foreground


def test_pick_empty_query_without_foreground_returns_topmost_candidate() -> None:
    first = win(1, "Первое", "a.exe")
    second = win(2, "Второе", "b.exe")
    assert pick_target_window([first, second]) is first
    assert pick_target_window([first, second], foreground_hwnd=999) is first


def test_pick_empty_query_when_foreground_is_own_takes_topmost_foreign() -> None:
    own = win(10, "Мия — окно", "python.exe", pid=SELF_PID, foreground=True)
    service = win(20, "Program Manager", "explorer.exe")
    chrome = win(30, "Chrome — новости", "chrome.exe")
    notepad = win(40, "Блокнот", "notepad.exe")
    picked = pick_target_window(
        [own, service, chrome, notepad], foreground_hwnd=10, exclude_pid=SELF_PID
    )
    assert picked is chrome


def test_pick_empty_list_or_none_returns_none() -> None:
    assert pick_target_window([]) is None
    assert pick_target_window(None) is None
    assert pick_target_window([], query="Блокнот") is None


def test_pick_supports_dict_windows() -> None:
    data = [
        {"hwnd": 1, "title": "Мия", "process_name": "python.exe", "process_id": SELF_PID,
         "rect": (0, 0, 10, 10), "minimized": False, "foreground": True},
        {"hwnd": 2, "title": "Блокнот", "process_name": "notepad.exe", "process_id": 5,
         "rect": (10, 10, 300, 300), "minimized": False, "foreground": False},
    ]
    assert pick_target_window(data, exclude_pid=SELF_PID)["hwnd"] == 2
    assert pick_target_window(data, query="блокнот", exclude_pid=SELF_PID)["title"] == "Блокнот"


def test_pick_russian_alias_matches_latin_process_name_and_strips_quotes() -> None:
    telegram = win(1, "Telegram — чат", "Telegram.exe", pid=222)
    chrome = win(2, "Новая вкладка", "chrome.exe", pid=333)
    assert pick_target_window([chrome, telegram], query="Телеграм") is telegram
    assert pick_target_window([chrome, telegram], query="«хром»") is chrome
    assert pick_target_window([chrome, telegram], query="  ТЕЛЕГРАММ  ") is telegram
    # буквальное совпадение всегда важнее алиаса
    titled = win(3, "Телеграм — мой заметки", "notepad.exe", pid=444)
    assert pick_target_window([titled, telegram], query="Телеграм") is titled


def test_pick_and_format_use_foreground_flag_when_hwnd_not_passed() -> None:
    first = win(1, "Первое", "a.exe")
    active = win(2, "Активное — рабочее", "b.exe", foreground=True)
    assert pick_target_window([first, active]) is active
    context = format_window_context([first, active], exclude_pid=SELF_PID)
    assert "1. «Первое»" in context
    active_line = next(line for line in context.splitlines() if "«Активное — рабочее»" in line)
    assert "b.exe, hwnd 2" in active_line and "[в фокусе]" in active_line
    assert "[в фокусе]" not in next(line for line in context.splitlines() if "«Первое»" in line)


# --------------------------------------------------------------------------- #
# format_window_context
# --------------------------------------------------------------------------- #


def test_format_inventory_order_fields_focus_mark_and_exclusions() -> None:
    own = win(1, "Мия — облачко", "python.exe", pid=SELF_PID, foreground=True)
    chrome = win(2, "Chrome — новости", "chrome.exe", rect=(0, 0, 1200, 800), foreground=True)
    service = win(3, "Program Manager", "explorer.exe")
    notepad = win(4, "Блокнот — текст", "notepad.exe", rect=(50, 60, 650, 460))
    context = format_window_context(
        [own, chrome, service, notepad],
        exclude_pid=SELF_PID,
        foreground_hwnd=2,
    )
    assert "Видимые окна (сверху вниз):" in context
    assert "1. «Chrome — новости» — chrome.exe, hwnd 2, (0, 0, 1200, 800) [в фокусе]" in context
    assert "2. «Блокнот — текст» — notepad.exe, hwnd 4, (50, 60, 650, 460)" in context
    assert "3." not in context
    assert "Мия — облачко" not in context and "Program Manager" not in context
    assert context.count("[в фокусе]") == 1
    # target=None → предупреждение для снимка всего экрана
    assert "не смешивай их содержимое" in context
    assert "Снимок сделан для окна" not in context


def test_format_inventory_is_limited_to_12_windows() -> None:
    windows = [win(i, f"Окно {i}", f"app{i}.exe") for i in range(1, 16)]
    context = format_window_context(windows, exclude_pid=SELF_PID, foreground_hwnd=1)
    assert "12. «Окно 12»" in context
    assert "13." not in context
    assert "Окно 13" not in context and "Окно 15" not in context
    assert context.count("hwnd ") == 12
    assert "1. «Окно 1»" in context and "[в фокусе]" in context


def test_format_own_foreground_warning_exact() -> None:
    own = win(10, "Мия — облачко", "python.exe", pid=SELF_PID, foreground=True)
    notepad = win(20, "Блокнот", "notepad.exe")
    context = format_window_context(
        [own, notepad], exclude_pid=SELF_PID, foreground_hwnd=10, target=notepad
    )
    assert (
        "В фокусе сейчас служебное окно Мии; не путай его с рабочей программой."
        in context
    )
    assert "Мия — облачко" not in context
    assert "Блокнот" in context


def test_format_no_own_warning_when_own_window_is_not_foreground() -> None:
    own = win(10, "Мия — облачко", "python.exe", pid=SELF_PID)
    chrome = win(20, "Chrome", "chrome.exe", foreground=True)
    context = format_window_context(
        [own, chrome], exclude_pid=SELF_PID, foreground_hwnd=20, target=chrome
    )
    assert "служебное окно Мии" not in context
    assert "Chrome" in context and "Мия — облачко" not in context


def test_format_target_note_instead_of_full_screen_caution() -> None:
    target = win(20, "Блокнот — документ", "notepad.exe")
    other = win(21, "Chrome", "chrome.exe")
    context = format_window_context(
        [target, other], exclude_pid=SELF_PID, foreground_hwnd=21, target=target
    )
    assert (
        "Снимок сделан для окна „Блокнот — документ“ (процесс notepad.exe), "
        "это не обязательно активное окно." in context
    )
    assert "не смешивай их содержимое" not in context
    assert "Видимые окна (сверху вниз):" in context
    assert "[в фокусе]" in context  # Chrome в фокусе


def test_format_target_accepts_dict_and_string() -> None:
    window = win(20, "Блокнот", "notepad.exe")
    by_dict = format_window_context(
        [window], exclude_pid=SELF_PID, foreground_hwnd=20,
        target={"title": "Блокнот", "process_name": "notepad.exe"},
    )
    assert "Снимок сделан для окна „Блокнот“ (процесс notepad.exe)" in by_dict
    by_string = format_window_context(
        [window], exclude_pid=SELF_PID, foreground_hwnd=20, target="Блокнот"
    )
    assert "Снимок сделан для окна „Блокнот“ (процесс неизвестен)" in by_string


def test_format_empty_windows_does_not_crash_and_has_no_inventory() -> None:
    full = format_window_context([], exclude_pid=SELF_PID, foreground_hwnd=0)
    assert "Видимые окна" not in full
    assert "не смешивай их содержимое" in full
    with_target = format_window_context(
        [], exclude_pid=SELF_PID, target={"title": "Блокнот", "process_name": "notepad.exe"}
    )
    assert "Снимок сделан для окна „Блокнот“" in with_target
    assert "Видимые окна" not in with_target
    assert "служебное окно Мии" not in with_target


def test_format_skips_windows_with_invalid_rect_in_inventory() -> None:
    bad = win(1, "Сломанное окно", "a.exe", rect=(0, 0, 0, 0))
    good = win(2, "Нормальное окно", "b.exe", rect=(10, 10, 400, 300))
    context = format_window_context([bad, good], exclude_pid=SELF_PID, foreground_hwnd=2)
    assert "Сломанное окно" not in context
    assert "Нормальное окно" in context and "[в фокусе]" in context


# --------------------------------------------------------------------------- #
# build_payload: обратная совместимость и контекст окон
# --------------------------------------------------------------------------- #


def test_build_payload_without_windows_context_is_unchanged() -> None:
    shot = fake_shot(scope="window", title="Чат")
    payload = build_payload(shot, "Что в чате?", model="deepseek-flash", max_tokens=321)
    assert payload["messages"][0]["content"] == SYSTEM_PROMPT
    text = payload["messages"][1]["content"][0]["text"]
    assert text == "Что в чате?\n\nСнимок экрана 400×200. Активное окно: «Чат»."
    assert payload["max_tokens"] == 321 and payload["temperature"] == 0.2
    same = build_payload(shot, "Что в чате?", model="deepseek-flash", max_tokens=321, windows_context="")
    assert same == payload
    assert "windows_context" not in payload


def test_default_system_prompt_has_window_rules_and_custom_prompt_untouched() -> None:
    low = SYSTEM_PROMPT.lower()
    assert "не смешивай" in low and "окне" in low
    assert "перекрыто" in low and "не видно" in low
    shot = fake_shot()
    payload = build_payload(shot, "x", system_prompt="QA-СИСТЕМНЫЙ-ПРОМПТ", windows_context="КОНТЕКСТ")
    assert payload["messages"][0]["content"] == "QA-СИСТЕМНЫЙ-ПРОМПТ"
    assert payload["messages"][1]["content"][0]["text"].endswith("\n\nКОНТЕКСТ")


def test_build_payload_appends_windows_context_and_relabels_background_window() -> None:
    background = fake_shot(scope="window", title="Блокнот")
    payload = build_payload(
        background, "Что там?", windows_context="Снимок сделан для окна „Блокнот“.",
    )
    text = payload["messages"][1]["content"][0]["text"]
    assert text.startswith("Что там?\n\nСнимок экрана 400×200.")
    assert "Окно на снимке: «Блокнот»." in text
    assert "Активное окно: «Блокнот»." not in text
    assert text.endswith("\n\nСнимок сделан для окна „Блокнот“.")

    full = fake_shot(scope="full", title="Chrome")
    payload = build_payload(full, "Что там?", windows_context="Видимые окна (сверху вниз):")
    text = payload["messages"][1]["content"][0]["text"]
    assert "Активное окно: «Chrome»." in text
    assert text.endswith("\n\nВидимые окна (сверху вниз):")


# --------------------------------------------------------------------------- #
# look_at_screen: сигнатура, shot=..., выбор окна, ошибки без сети
# --------------------------------------------------------------------------- #


def test_signature_keeps_old_order_and_adds_keyword_only_window_params() -> None:
    params = list(inspect.signature(look.look_at_screen).parameters.values())
    names = [p.name for p in params]
    assert names[:7] == [
        "question", "scope", "cfg", "system_prompt", "shot", "max_tokens", "disable_thinking",
    ]
    assert names[7:] == ["window", "include_windows"]
    assert params[0].default == "" and params[1].default == "full" and params[2].default is None
    assert params[3].default is None and params[4].default is None
    assert params[5].default == look.MAX_TOKENS and params[6].default is True
    assert params[7].default == "" and params[8].default is True
    assert params[7].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[8].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[0].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD


def test_look_at_screen_with_shot_never_touches_desktop_or_grab(env: SimpleNamespace, monkeypatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("готовый shot не должен трогать desktop/grab")

    monkeypatch.setattr(look, "_list_windows", forbidden)
    monkeypatch.setattr(look, "_foreground_hwnd", forbidden)
    monkeypatch.setattr(look, "grab", forbidden)
    monkeypatch.setattr(look, "grab_rect", forbidden)
    shot = fake_shot(scope="window", title="Чат")
    result = look.look_at_screen(
        "что в чате?", scope="window", cfg=env.cfg,
        system_prompt="QA-СИСТЕМНЫЙ-ПРОМПТ", shot=shot,
    )
    assert result == "Ответ модели."
    assert env.saved == [shot]
    payload = env.post.payload
    assert payload["messages"][0]["content"] == "QA-СИСТЕМНЫЙ-ПРОМПТ"
    text = payload["messages"][1]["content"][0]["text"]
    assert "Видимые окна" not in text and "не смешивай" not in text
    assert "Активное окно: «Чат»." in text
    assert len(env.post.calls) == 1


def test_look_at_screen_window_by_title_uses_grab_rect(env: SimpleNamespace, monkeypatch) -> None:
    own = win(1, "Мия — облачко", "python.exe", pid=SELF_PID, foreground=True)
    telegram = win(2, "Telegram — чат", "telegram.exe", pid=222, rect=(10, 20, 810, 620))
    notepad = win(3, "Блокнот — текст", "notepad.exe", pid=333, rect=(100, 100, 900, 700))
    monkeypatch.setattr(look, "_list_windows", lambda: [own, telegram, notepad])
    calls: list[dict[str, Any]] = []

    def fake_grab_rect(rect: Any, **kwargs: Any) -> Shot:
        calls.append({"rect": rect, **kwargs})
        return fake_shot(scope="window", title=kwargs.get("title", ""))

    monkeypatch.setattr(look, "grab_rect", fake_grab_rect)
    monkeypatch.setattr(look, "grab", lambda *a, **k: (_ for _ in ()).throw(AssertionError("grab не нужен")))
    result = look.look_at_screen("что в телеге?", cfg=env.cfg, window="telegram")
    assert result == "Ответ модели."
    assert len(calls) == 1
    assert calls[0]["rect"] == (10, 20, 810, 620)
    assert calls[0]["title"] == "Telegram — чат"
    assert calls[0]["max_width"] == 1600 and calls[0]["quality"] == 82
    text = env.post.user_text
    assert "Снимок сделан для окна „Telegram — чат“ (процесс telegram.exe), это не обязательно активное окно." in text
    assert "В фокусе сейчас служебное окно Мии; не путай его с рабочей программой." in text
    assert "Видимые окна (сверху вниз):" in text and "Блокнот — текст" in text
    assert "Мия — облачко" not in text
    assert "Окно на снимке: «Telegram — чат»." in text


def test_look_at_screen_window_by_process_name(env: SimpleNamespace, monkeypatch) -> None:
    notepad = win(2, "Безымянный — Блокнот", "notepad.exe", pid=222, rect=(5, 6, 805, 606))
    chrome = win(3, "Chrome", "chrome.exe", pid=333, rect=(100, 100, 900, 700))
    monkeypatch.setattr(look, "_list_windows", lambda: [chrome, notepad])
    seen: dict[str, Any] = {}

    def fake_grab_rect(rect: Any, **kwargs: Any) -> Shot:
        seen["rect"] = rect
        seen["title"] = kwargs.get("title")
        return fake_shot(scope="window", title=str(kwargs.get("title", "")))

    monkeypatch.setattr(look, "grab_rect", fake_grab_rect)
    assert look.look_at_screen("текст?", cfg=env.cfg, window="NOTEPAD.EXE") == "Ответ модели."
    assert seen == {"rect": (5, 6, 805, 606), "title": "Безымянный — Блокнот"}


def test_look_at_screen_window_not_found_no_network_no_grab(env: SimpleNamespace, monkeypatch) -> None:
    windows = [
        win(1, "Telegram — чат", "telegram.exe"),
        win(2, "Блокнот", "notepad.exe"),
        win(3, "Chrome", "chrome.exe"),
        win(4, "Word", "winword.exe"),
        win(5, "Paint", "mspaint.exe"),
        win(6, "Калькулятор", "calc.exe"),
    ]
    monkeypatch.setattr(look, "_list_windows", lambda: windows)
    monkeypatch.setattr(look, "grab_rect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("не должно быть захвата")))
    monkeypatch.setattr(look, "grab", lambda *a, **k: (_ for _ in ()).throw(AssertionError("не должно быть захвата")))
    monkeypatch.setattr(look.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("сеть не нужна")))
    with pytest.raises(VisionError) as excinfo:
        look.look_at_screen("есть ли Photoshop?", cfg=env.cfg, window="Photoshop")
    message = str(excinfo.value)
    assert "Не нашла окно «Photoshop»" in message
    for title in ("Telegram — чат", "Блокнот", "Chrome", "Word", "Paint"):
        assert title in message
    assert "Калькулятор" not in message  # показываем не больше 5 подсказок
    assert env.post.calls == [] and env.saved == []


def test_look_at_screen_window_not_found_when_desktop_unavailable(env: SimpleNamespace, monkeypatch) -> None:
    monkeypatch.setattr(look, "_list_windows", lambda: [])
    monkeypatch.setattr(look.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("сеть не нужна")))
    with pytest.raises(VisionError) as excinfo:
        look.look_at_screen("что там?", cfg=env.cfg, window="Telegram")
    message = str(excinfo.value)
    assert "Не нашла окно «Telegram»" in message and "нет подходящих видимых окон" in message
    assert env.post.calls == []


def test_look_at_screen_scope_window_own_foreground_picks_topmost_foreign(
    env: SimpleNamespace, monkeypatch
) -> None:
    own = win(10, "Мия — облачко", "python.exe", pid=SELF_PID, foreground=True)
    service = win(20, "Program Manager", "explorer.exe")
    notepad = win(30, "Блокнот — документ", "notepad.exe", pid=444, rect=(11, 22, 611, 422))
    chrome = win(40, "Chrome", "chrome.exe", pid=555, rect=(300, 300, 900, 700))
    monkeypatch.setattr(look, "_list_windows", lambda: [own, service, notepad, chrome])
    seen: dict[str, Any] = {}

    def fake_grab_rect(rect: Any, **kwargs: Any) -> Shot:
        seen["rect"] = rect
        seen["title"] = kwargs.get("title")
        return fake_shot(scope="window", title=str(kwargs.get("title", "")))

    monkeypatch.setattr(look, "grab_rect", fake_grab_rect)
    monkeypatch.setattr(look, "grab", lambda *a, **k: (_ for _ in ()).throw(AssertionError("grab не нужен")))
    result = look.look_at_screen("что на экране?", scope="window", cfg=env.cfg)
    assert result == "Ответ модели."
    assert seen == {"rect": (11, 22, 611, 422), "title": "Блокнот — документ"}
    text = env.post.user_text
    assert "В фокусе сейчас служебное окно Мии; не путай его с рабочей программой." in text
    assert "Снимок сделан для окна „Блокнот — документ“ (процесс notepad.exe)" in text
    assert "Видимые окна (сверху вниз):" in text
    assert "«Chrome»" in text and "«Мия — облачко»" not in text and "Program Manager" not in text
    assert "[в фокусе]" not in text  # фокус у нашего окна, его в инвентаре нет


def test_look_at_screen_scope_window_foreground_other_is_picked_and_marked(
    env: SimpleNamespace, monkeypatch
) -> None:
    chrome = win(2, "Chrome — новости", "chrome.exe", pid=222, foreground=True, rect=(0, 0, 1000, 700))
    notepad = win(3, "Блокнот", "notepad.exe", pid=333, rect=(100, 100, 700, 500))
    own = win(9, "Мия", "python.exe", pid=SELF_PID, rect=(10, 10, 300, 300))
    windows = [chrome, notepad, own]
    monkeypatch.setattr(look, "_list_windows", lambda: windows)
    seen: dict[str, Any] = {}

    def fake_grab_rect(rect: Any, **kwargs: Any) -> Shot:
        seen["rect"] = rect
        seen["title"] = kwargs.get("title")
        return fake_shot(scope="window", title=str(kwargs.get("title", "")))

    monkeypatch.setattr(look, "grab_rect", fake_grab_rect)
    assert look.look_at_screen("что там?", scope="window", cfg=env.cfg) == "Ответ модели."
    assert seen["title"] == "Chrome — новости" and seen["rect"] == (0, 0, 1000, 700)
    text = env.post.user_text
    assert "[в фокусе]" in text
    assert "1. «Chrome — новости» — chrome.exe, hwnd 2, (0, 0, 1000, 700) [в фокусе]" in text
    assert "служебное окно Мии" not in text
    assert "Снимок сделан для окна „Chrome — новости“" in text


def test_look_at_screen_scope_window_falls_back_to_old_grab_when_desktop_unavailable(
    env: SimpleNamespace, monkeypatch
) -> None:
    monkeypatch.setattr(look, "_list_windows", lambda: [])
    grabbed: list[dict[str, Any]] = []

    def fake_grab(scope: str = "full", max_width: int = 0, quality: int = 0) -> Shot:
        grabbed.append({"scope": scope, "max_width": max_width, "quality": quality})
        return fake_shot(scope="window", title="Активное окно")

    monkeypatch.setattr(look, "grab", fake_grab)
    monkeypatch.setattr(look, "grab_rect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("grab_rect не нужен")))
    assert look.look_at_screen("что там?", scope="window", cfg=env.cfg) == "Ответ модели."
    assert grabbed == [{"scope": "window", "max_width": 1600, "quality": 82}]
    text = env.post.user_text
    assert "Видимые окна" not in text and "не смешивай" not in text
    assert "Активное окно: «Активное окно»." in text


def test_look_at_screen_scope_window_only_own_windows_raises_without_capture(
    env: SimpleNamespace, monkeypatch
) -> None:
    own = win(10, "Мия", "python.exe", pid=SELF_PID, foreground=True)
    service = win(20, "Пуск", "StartMenuExperienceHost.exe")
    monkeypatch.setattr(look, "_list_windows", lambda: [own, service])
    monkeypatch.setattr(look, "grab_rect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("не должно быть захвата")))
    monkeypatch.setattr(look, "grab", lambda *a, **k: (_ for _ in ()).throw(AssertionError("не должно быть захвата")))
    monkeypatch.setattr(look.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("сеть не нужна")))
    with pytest.raises(VisionError) as excinfo:
        look.look_at_screen("что на экране?", scope="window", cfg=env.cfg)
    assert "Не нашла подходящего окна" in str(excinfo.value)
    assert env.post.calls == []


def test_look_at_screen_full_uses_grab_and_adds_full_screen_context(
    env: SimpleNamespace, monkeypatch
) -> None:
    chrome = win(2, "Chrome — новости", "chrome.exe", pid=222, foreground=True, rect=(0, 0, 1000, 700))
    notepad = win(3, "Блокнот", "notepad.exe", pid=333, rect=(100, 100, 700, 500))
    own = win(9, "Мия — облачко", "python.exe", pid=SELF_PID, rect=(10, 10, 300, 300))
    monkeypatch.setattr(look, "_list_windows", lambda: [own, chrome, notepad])
    grabbed: list[dict[str, Any]] = []

    def fake_grab(scope: str = "full", max_width: int = 0, quality: int = 0) -> Shot:
        grabbed.append({"scope": scope, "max_width": max_width, "quality": quality})
        return fake_shot(scope="full", title="Chrome — новости")

    monkeypatch.setattr(look, "grab", fake_grab)
    monkeypatch.setattr(look, "grab_rect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("grab_rect не нужен")))
    assert look.look_at_screen("что на экране?", cfg=env.cfg) == "Ответ модели."
    assert grabbed == [{"scope": "full", "max_width": 1600, "quality": 82}]
    text = env.post.user_text
    assert "На снимке может быть несколько окон; не смешивай их содержимое." in text
    assert "называй окно, к которому относится ответ" in text
    assert "Активное окно: «Chrome — новости»." in text
    assert "Видимые окна (сверху вниз):" in text
    assert "1. «Chrome — новости» — chrome.exe, hwnd 2, (0, 0, 1000, 700) [в фокусе]" in text
    assert "служебное окно Мии" not in text
    assert "Снимок сделан для окна" not in text


def test_look_at_screen_full_with_own_foreground_warns_and_excludes_own(
    env: SimpleNamespace, monkeypatch
) -> None:
    own = win(10, "Мия — облачко", "python.exe", pid=SELF_PID, foreground=True)
    notepad = win(20, "Блокнот", "notepad.exe", pid=444, rect=(10, 10, 410, 310))
    monkeypatch.setattr(look, "_list_windows", lambda: [own, notepad])
    monkeypatch.setattr(
        look, "grab", lambda scope="full", max_width=0, quality=0: fake_shot(scope="full", title="")
    )
    assert look.look_at_screen("что на экране?", cfg=env.cfg) == "Ответ модели."
    text = env.post.user_text
    assert "В фокусе сейчас служебное окно Мии; не путай его с рабочей программой." in text
    assert "Видимые окна (сверху вниз):" in text and "Блокнот" in text
    assert "«Мия — облачко»" not in text


def test_look_at_screen_include_windows_false_skips_desktop_on_full(
    env: SimpleNamespace, monkeypatch
) -> None:
    monkeypatch.setattr(look, "_list_windows", lambda: (_ for _ in ()).throw(AssertionError("desktop не нужен")))
    monkeypatch.setattr(
        look, "grab", lambda scope="full", max_width=0, quality=0: fake_shot(scope="full", title="Chrome")
    )
    assert look.look_at_screen("что на экране?", cfg=env.cfg, include_windows=False) == "Ответ модели."
    text = env.post.user_text
    assert "Видимые окна" not in text and "не смешивай" not in text
    assert "Активное окно: «Chrome»." in text


def test_look_at_screen_include_windows_false_still_picks_non_own_window(
    env: SimpleNamespace, monkeypatch
) -> None:
    own = win(10, "Мия — облачко", "python.exe", pid=SELF_PID, foreground=True)
    notepad = win(20, "Блокнот", "notepad.exe", pid=444, rect=(10, 10, 410, 310))
    monkeypatch.setattr(look, "_list_windows", lambda: [own, notepad])
    seen: dict[str, Any] = {}

    def fake_grab_rect(rect: Any, **kwargs: Any) -> Shot:
        seen["rect"] = rect
        seen["title"] = kwargs.get("title")
        return fake_shot(scope="window", title=str(kwargs.get("title", "")))

    monkeypatch.setattr(look, "grab_rect", fake_grab_rect)
    assert look.look_at_screen(
        "что там?", scope="window", cfg=env.cfg, include_windows=False
    ) == "Ответ модели."
    assert seen == {"rect": (10, 10, 410, 310), "title": "Блокнот"}
    text = env.post.user_text
    assert "Видимые окна" not in text
    assert "Снимок сделан для окна" not in text
    assert "служебное окно Мии" not in text
    assert "Активное окно: «Блокнот»." in text


def test_look_at_screen_invalid_rect_is_soft_error_without_network(
    env: SimpleNamespace, monkeypatch
) -> None:
    broken = win(2, "Telegram — чат", "telegram.exe", rect=(0, 0, 0, 0))
    monkeypatch.setattr(look, "_list_windows", lambda: [broken])
    monkeypatch.setattr(look, "grab_rect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("захват не нужен")))
    monkeypatch.setattr(look.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("сеть не нужна")))
    with pytest.raises(VisionError) as excinfo:
        look.look_at_screen("что там?", cfg=env.cfg, window="Telegram")
    message = str(excinfo.value)
    assert "Не получилось снять окно «Telegram — чат»" in message
    assert "границы" in message
    assert env.post.calls == []


def test_look_at_screen_grab_rect_value_error_is_soft(env: SimpleNamespace, monkeypatch) -> None:
    telegram = win(2, "Telegram — чат", "telegram.exe", rect=(10, 10, 20, 20))
    monkeypatch.setattr(look, "_list_windows", lambda: [telegram])

    def bad_grab_rect(*args: Any, **kwargs: Any) -> Shot:
        raise ValueError("окно находится вне видимого экрана или слишком маленькое")

    monkeypatch.setattr(look, "grab_rect", bad_grab_rect)
    monkeypatch.setattr(look.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("сеть не нужна")))
    with pytest.raises(VisionError) as excinfo:
        look.look_at_screen("что там?", cfg=env.cfg, window="Telegram")
    message = str(excinfo.value)
    assert "Не получилось снять окно «Telegram — чат»" in message
    assert "вне видимого экрана" in message
    assert env.post.calls == []


def test_look_at_screen_grab_rect_unexpected_error_is_soft(
    env: SimpleNamespace, monkeypatch
) -> None:
    telegram = win(2, "Telegram — чат", "telegram.exe", rect=(10, 10, 500, 500))
    monkeypatch.setattr(look, "_list_windows", lambda: [telegram])

    def bad_grab_rect(*args: Any, **kwargs: Any) -> Shot:
        raise RuntimeError("секретная-ошибка")

    monkeypatch.setattr(look, "grab_rect", bad_grab_rect)
    with pytest.raises(VisionError) as excinfo:
        look.look_at_screen("что там?", cfg=env.cfg, window="Telegram")
    message = str(excinfo.value)
    assert "Не получилось снять окно «Telegram — чат»" in message
    assert "секретная-ошибка" not in message
    assert env.post.calls == []


def test_look_at_screen_window_query_never_matches_own_window(
    env: SimpleNamespace, monkeypatch
) -> None:
    own = win(1, "Мия — чат", "python.exe", pid=SELF_PID, foreground=True)
    notepad = win(2, "Блокнот", "notepad.exe", pid=555, rect=(10, 10, 500, 500))
    monkeypatch.setattr(look, "_list_windows", lambda: [own, notepad])
    monkeypatch.setattr(look.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("сеть не нужна")))
    with pytest.raises(VisionError) as excinfo:
        look.look_at_screen("что в чате?", cfg=env.cfg, window="Мия")
    message = str(excinfo.value)
    assert "Не нашла окно «Мия»" in message
    assert "Блокнот" in message and "«Мия — чат»" not in message
    assert env.post.calls == []


def test_list_windows_helper_returns_empty_when_desktop_is_unavailable(monkeypatch) -> None:
    import app.desktop as desktop_pkg

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("desktop недоступен")

    monkeypatch.setattr(desktop_pkg, "list_windows", boom)
    assert look._list_windows() == []
    # отсутствие desktop не ломает зрение: полный снимок идёт старым путём
    monkeypatch.setattr(look, "api_key", lambda cfg=None: "test-key")
    monkeypatch.setattr(look, "save_debug", lambda shot: None)
    post = PostRecorder()
    monkeypatch.setattr(look.requests, "post", post)
    monkeypatch.setattr(
        look, "grab", lambda scope="full", max_width=0, quality=0: fake_shot(scope="full", title="Chrome")
    )
    result = look.look_at_screen("что на экране?", cfg=cfgmod.Config(vision_enabled=True))
    assert result == "Ответ модели."
    assert "Видимые окна" not in post.user_text
    assert "не смешивай их содержимое" in post.user_text


def test_public_exports_include_window_helpers() -> None:
    import app.vision as vision

    assert callable(vision.pick_target_window)
    assert callable(vision.format_window_context)
    assert "pick_target_window" in vision.__all__
    assert "format_window_context" in vision.__all__
    assert vision.look_at_screen is look.look_at_screen
