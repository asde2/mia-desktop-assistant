"""Офлайн-тесты app.chat: никаких реальных нажатий и запусков приложений.

Все функции app.desktop, ``os.startfile`` и ``webbrowser.open`` подменяются
fake-бэкендом, который записывает вызовы и эмулирует состояние окон/фокуса.
"""
from __future__ import annotations

import dataclasses
import logging
import os
from pathlib import Path

import pytest

from app.chat import (
    ChatError,
    SUPPORTED_SERVICES,
    get_profile,
    send_message,
)
from app.chat import sender
from app.chat.profiles import DEFAULT_DELAYS, PROFILES


# --------------------------------------------------------------------------- #
# Fake-бэкенд
# --------------------------------------------------------------------------- #
@dataclasses.dataclass
class Win:
    """Минимальная замена app.desktop.WindowInfo (duck typing)."""

    hwnd: int
    title: str
    process_name: str = ""
    process_id: int = 4000
    rect: tuple[int, int, int, int] = (100, 50, 1100, 850)
    class_name: str = "TestWindow"
    minimized: bool = False
    foreground: bool = False


def _freeze(value):
    if isinstance(value, (list, tuple)):
        return tuple(value)
    return value


class FakeDesktop:
    """Записывает все действия и эмулирует список окон и активное окно."""

    def __init__(self) -> None:
        self.windows: list[Win] = []
        self.foreground: Win | None = None
        self.calls: list[tuple] = []
        self.waits: list[float] = []
        self.hotkeys: list = []
        self.keys: list[str] = []
        self.typed: list[tuple[str, str]] = []
        self.clicks: list[tuple[int, int]] = []
        self.launched: list[tuple[str, str]] = []
        self.focus_calls: list[int] = []
        self.polls = 0
        # Виртуальный экран по умолчанию: все тестовые окна помещаются в него.
        self.virtual_screen: tuple[int, int, int, int] = (0, 0, 1920, 1080)
        # Поведение/ошибки, настраиваемые тестом:
        self.virtual_screen_error: BaseException | None = None
        self.empty_polls = 0            # первые N вызовов list_windows вернут []
        self.launch_windows: list[Win] = []  # окна, появляющиеся после запуска
        self.startfile_error: BaseException | None = None
        self.web_result: object = True
        self.focus_error: BaseException | None = None
        self.list_error: BaseException | None = None
        self.foreground_error: BaseException | None = None
        self.hotkey_error: BaseException | None = None
        self.press_error: BaseException | None = None
        self.type_error: BaseException | None = None
        self.click_error: BaseException | None = None
        self.steal_on_first_type = False
        self.steal_on_text: list[str] = []
        self.steal_to: Win | None = None
        self.steal_after_click: Win | None = None
        self._type_count = 0

    # --- desktop API ----------------------------------------------------- #
    def list_windows(self, query: str = ""):
        self.calls.append(("list_windows", query))
        self.polls += 1
        if self.list_error is not None:
            raise self.list_error
        if self.polls <= self.empty_polls:
            return []
        return list(self.windows)

    def foreground_window(self):
        self.calls.append(("foreground_window",))
        if self.foreground_error is not None:
            raise self.foreground_error
        return self.foreground

    def virtual_screen_rect(self):
        self.calls.append(("virtual_screen_rect",))
        if self.virtual_screen_error is not None:
            raise self.virtual_screen_error
        return self.virtual_screen

    def focus_window(self, hwnd=None, query: str = "", timeout: float = 2.0):
        self.calls.append(("focus_window", hwnd))
        self.focus_calls.append(hwnd)
        if self.focus_error is not None:
            raise self.focus_error
        for window in self.windows:
            if window.hwnd == hwnd:
                self.foreground = window
                return window
        raise RuntimeError("окно не найдено")

    def hotkey(self, keys, interval: float = 0.03):
        self.calls.append(("hotkey", _freeze(keys)))
        self.hotkeys.append(list(keys) if isinstance(keys, (list, tuple)) else keys)
        if self.hotkey_error is not None:
            raise self.hotkey_error

    def press_key(self, key: str, presses: int = 1, interval: float = 0.06):
        self.calls.append(("press_key", key))
        self.keys.append(key)
        if self.press_error is not None:
            raise self.press_error

    def type_text(self, text: str, method: str = "auto"):
        self.calls.append(("type_text", text, method))
        self.typed.append((text, method))
        self._type_count += 1
        if self.type_error is not None:
            raise self.type_error
        if self.steal_on_first_type and self._type_count == 1:
            self.foreground = self.steal_to
        if text in self.steal_on_text:
            self.foreground = self.steal_to

    def click(self, x=None, y=None, button: str = "left", clicks: int = 1,
              interval: float = 0.12, hold: float = 0.0):
        self.calls.append(("click", x, y))
        self.clicks.append((x, y))
        if self.click_error is not None:
            raise self.click_error
        if self.steal_after_click is not None:
            self.foreground = self.steal_after_click
            self.steal_after_click = None

    def wait(self, seconds: float):
        self.calls.append(("wait", seconds))
        self.waits.append(seconds)

    # --- запуск приложений ------------------------------------------------ #
    def _appeared_after_launch(self) -> None:
        if self.launch_windows:
            self.windows.extend(self.launch_windows)
            self.launch_windows = []

    def startfile(self, target: str):
        self.calls.append(("startfile", target))
        self.launched.append(("startfile", target))
        if self.startfile_error is not None:
            raise self.startfile_error
        self._appeared_after_launch()

    def web_open(self, url: str, *args, **kwargs):
        self.calls.append(("webbrowser.open", url))
        self.launched.append(("webbrowser", url))
        if self.web_result is False:
            return False
        self._appeared_after_launch()
        return True


_DESKTOP_FUNCTIONS = (
    "list_windows", "focus_window", "foreground_window", "hotkey",
    "press_key", "type_text", "click", "wait", "virtual_screen_rect",
)


@pytest.fixture(autouse=True)
def _forbid_real_actions(monkeypatch):
    """Страховка: по умолчанию ни один тест не дотронется до реального desktop."""

    def forbidden(*args, **kwargs):
        raise AssertionError("Тест попытался вызвать настоящее действие desktop/запуск")

    for name in _DESKTOP_FUNCTIONS:
        monkeypatch.setattr(sender, name, forbidden)
    monkeypatch.setattr(sender.os, "startfile", forbidden, raising=False)
    monkeypatch.setattr(sender.webbrowser, "open", forbidden)


@pytest.fixture
def fake(monkeypatch):
    desktop = FakeDesktop()
    for name in _DESKTOP_FUNCTIONS:
        monkeypatch.setattr(sender, name, getattr(desktop, name))
    monkeypatch.setattr(sender.os, "startfile", desktop.startfile, raising=False)
    monkeypatch.setattr(sender.webbrowser, "open", desktop.web_open)
    return desktop


def telegram_window(hwnd: int = 101, title: str = "Telegram",
                    process_name: str = "Telegram.exe", pid: int = 4001,
                    rect: tuple[int, int, int, int] = (100, 50, 1100, 850)) -> Win:
    return Win(hwnd=hwnd, title=title, process_name=process_name,
               process_id=pid, rect=rect)


# --------------------------------------------------------------------------- #
# Публичный API и профили
# --------------------------------------------------------------------------- #
def test_public_api():
    assert SUPPORTED_SERVICES == ("telegram", "whatsapp", "discord", "vk", "active")
    assert issubclass(ChatError, RuntimeError)
    assert callable(send_message) and callable(get_profile)
    import app.chat as chat

    for name in ("ChatError", "SUPPORTED_SERVICES", "send_message", "get_profile"):
        assert hasattr(chat, name)


@pytest.mark.parametrize("alias, key", [
    ("telegram", "telegram"),
    ("Telegram", "telegram"),
    ("ТЕЛЕГРАМ", "telegram"),
    ("телеграмм", "telegram"),
    ("тг", "telegram"),
    ("whatsapp", "whatsapp"),
    ("Ватсап", "whatsapp"),
    ("вотсап", "whatsapp"),
    ("Discord", "discord"),
    ("ДИСКОРД", "discord"),
    ("vk", "vk"),
    ("ВКонтакте", "vk"),
    ("вк", "vk"),
    ("active", "active"),
    ("активный чат", "active"),
    ("  Активный   чат ", "active"),
    ("текущее окно", "active"),
])
def test_aliases_resolve(alias, key):
    assert get_profile(alias).key == key


@pytest.mark.parametrize("service", ["", "   ", None, "icq", "signal", 42, ["telegram"]])
def test_unknown_service_rejected(service):
    with pytest.raises(ChatError):
        get_profile(service)


def test_named_profiles_are_complete():
    for key in ("telegram", "whatsapp", "discord", "vk"):
        profile = PROFILES[key]
        assert profile.key == key
        assert profile.title
        assert profile.aliases
        assert profile.launch and profile.web_url
        assert profile.process_names and profile.title_hints
        assert profile.search_hotkey or profile.search_ratio is not None
        assert profile.select_keys
        assert profile.input_hotkey or profile.input_ratio is not None
        assert set(profile.delays) == set(DEFAULT_DELAYS)
        assert profile.delays["poll"] > 0
        assert all(value >= 0 for value in profile.delays.values())

    active = PROFILES["active"]
    assert active.key == "active"
    assert active.launch == "" and active.web_url == ""
    assert active.process_names == () and active.title_hints == ()
    assert active.search_hotkey is None and active.search_ratio is None
    assert active.select_keys == ()


@pytest.mark.parametrize("key", list(SUPPORTED_SERVICES))
def test_ratios_are_fractions(key):
    profile = PROFILES[key]
    for ratio in (profile.input_ratio, profile.search_ratio):
        if ratio is not None:
            assert len(ratio) == 2
            assert all(0.0 <= float(value) <= 1.0 for value in ratio)


def test_get_profile_with_overrides_does_not_mutate_base():
    profile = get_profile(
        "telegram",
        {"input_ratio": [0.2, 0.8], "select_keys": ["down", "enter"],
         "search_hotkey": ["ctrl", "f"], "title_hints": []},
    )
    assert profile.input_ratio == (0.2, 0.8)
    assert profile.select_keys == ("down", "enter")
    assert profile.search_hotkey == ("ctrl", "f")
    assert profile.title_hints == ()

    base = get_profile("telegram")
    assert base.input_ratio == (0.5, 0.92)
    assert base.search_hotkey == "ctrl+k"
    assert base.select_keys == ("enter",)

    with pytest.raises(ChatError):
        get_profile("telegram", {"input_ratio": [0.2, 2.0]})


# --------------------------------------------------------------------------- #
# Основной сценарий Telegram
# --------------------------------------------------------------------------- #
def test_telegram_full_sequence(fake):
    window = telegram_window()
    fake.windows = [window]

    result = send_message("telegram", "Привет, как дела?", "Анна")

    assert "отправлено" in result.lower()
    assert len(result) < 100
    assert "Привет, как дела?" not in result
    assert "Анна" not in result

    assert fake.focus_calls == [window.hwnd]
    assert fake.foreground is window
    assert fake.hotkeys == ["ctrl+k"]
    assert fake.typed == [("Анна", "auto"), ("Привет, как дела?", "paste")]
    assert fake.keys == ["enter", "enter"]
    # input_ratio Telegram (0.5, 0.92) от rect (100, 50, 1100, 850)
    assert fake.clicks == [(600, 786)]
    assert fake.launched == []
    assert fake.waits and all(seconds > 0 for seconds in fake.waits)

    order = [
        call[0] for call in fake.calls
        if call[0] not in ("wait", "list_windows", "foreground_window",
                           "virtual_screen_rect")
    ]
    assert order == [
        "focus_window", "hotkey", "type_text", "press_key",
        "click", "type_text", "press_key",
    ]


def test_telegram_without_contact_skips_search(fake):
    window = telegram_window()
    fake.windows = [window]

    result = send_message("telegram", "Тест без контакта")

    assert "отправлено" in result.lower()
    assert fake.hotkeys == []
    assert fake.typed == [("Тест без контакта", "paste")]
    assert fake.keys == ["enter"]
    assert fake.clicks == [(600, 786)]


def test_blank_contact_is_treated_as_missing(fake):
    window = telegram_window()
    fake.windows = [window]

    send_message("telegram", "Тест", "   ")

    assert fake.hotkeys == []
    assert fake.typed == [("Тест", "paste")]
    assert fake.keys == ["enter"]


def test_contact_is_stripped(fake):
    window = telegram_window()
    fake.windows = [window]

    send_message("telegram", "Тест", "  Анна  ")

    assert fake.typed[0] == ("Анна", "auto")


def test_send_via_russian_alias(fake):
    window = Win(hwnd=61, title="WhatsApp", process_name="WhatsApp.exe",
                 process_id=6301, rect=(100, 50, 1100, 850))
    fake.windows = [window]

    result = send_message("Ватсап", "Привет")

    assert "отправлено" in result.lower()
    assert fake.focus_calls == [window.hwnd]
    assert fake.keys == ["enter"]


# --------------------------------------------------------------------------- #
# Поиск/запуск окна
# --------------------------------------------------------------------------- #
def test_launch_when_no_window(fake):
    window = telegram_window(hwnd=202, pid=5002)
    fake.windows = []
    fake.launch_windows = [window]

    result = send_message("telegram", "Привет", timeout=3.0)

    assert "отправлено" in result.lower()
    assert fake.launched == [("startfile", "tg://")]
    assert fake.focus_calls == [window.hwnd]
    assert fake.foreground is window
    assert fake.keys == ["enter"]


def test_window_is_polled_until_timeout(fake):
    window = telegram_window()
    fake.windows = [window]
    fake.empty_polls = 3  # первые три опроса — пусто, на четвёртом окно «появляется»

    result = send_message("telegram", "Привет", timeout=2.0)

    assert "отправлено" in result.lower()
    assert fake.polls == 4
    assert fake.focus_calls == [window.hwnd]
    # До появления окна: launch (1.5) + два poll по 0.25; в сумме ровно timeout.
    assert fake.waits[:3] == [pytest.approx(1.5), pytest.approx(0.25), pytest.approx(0.25)]
    assert sum(fake.waits[:3]) == pytest.approx(2.0)
    assert fake.launched == [("startfile", "tg://")]


def test_web_fallback_when_startfile_fails(fake):
    chrome = Win(hwnd=303, title="Telegram Web — Google Chrome",
                 process_name="chrome.exe", process_id=6003,
                 rect=(0, 0, 1200, 900))
    fake.windows = []
    fake.launch_windows = [chrome]
    fake.startfile_error = OSError("нет ассоциации для протокола")

    result = send_message("telegram", "Веб", timeout=2.0)

    assert "отправлено" in result.lower()
    assert fake.launched == [
        ("startfile", "tg://"),
        ("webbrowser", "https://web.telegram.org/"),
    ]
    assert fake.focus_calls == [chrome.hwnd]
    # input_ratio Telegram от rect (0,0,1200,900)
    assert fake.clicks == [(600, 828)]


def test_launch_override_to_web_only(fake):
    chrome = Win(hwnd=304, title="Telegram Web - Google Chrome",
                 process_name="chrome.exe", process_id=6004,
                 rect=(0, 0, 1200, 900))
    fake.windows = []
    fake.launch_windows = [chrome]

    result = send_message("telegram", "Веб", overrides={"launch": ""}, timeout=2.0)

    assert "отправлено" in result.lower()
    assert fake.launched == [("webbrowser", "https://web.telegram.org/")]
    assert ("startfile", "tg://") not in fake.launched


def test_launch_failure_raises_chat_error(fake):
    fake.windows = []
    fake.startfile_error = OSError("нет протокола")
    fake.web_result = False

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет", timeout=1.0)

    assert "запустить" in str(err.value).lower()
    assert fake.typed == [] and fake.keys == [] and fake.focus_calls == []
    assert fake.waits == []


def test_launch_not_configured_raises_chat_error(fake):
    fake.windows = []

    with pytest.raises(ChatError) as err:
        send_message("vk", "Привет",
                     overrides={"launch": "", "web_url": ""}, timeout=1.0)

    assert "запустить" in str(err.value).lower()
    assert fake.typed == [] and fake.keys == []
    assert fake.waits == []


def test_window_not_found_after_timeout(fake):
    fake.windows = []
    fake.launch_windows = []

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет", timeout=0.6)

    message = str(err.value).lower()
    assert "не найдено" in message or "не найден" in message
    assert "12" not in message  # в ошибке именно фактический timeout
    assert fake.typed == [] and fake.keys == [] and fake.focus_calls == []
    # Ожидание ограничено timeout и не превращается в бесконечный цикл.
    assert sum(fake.waits) <= 0.6 + 1e-9
    assert 2 <= fake.polls <= 10


def test_zero_timeout_with_existing_window_works(fake):
    window = telegram_window()
    fake.windows = [window]

    result = send_message("telegram", "Привет", timeout=0)

    assert "отправлено" in result.lower()
    assert fake.keys == ["enter"]


def test_zero_timeout_without_window_fails_fast(fake):
    fake.windows = []

    with pytest.raises(ChatError):
        send_message("telegram", "Привет", timeout=0)

    assert fake.waits == []
    assert 1 <= fake.polls <= 3
    assert fake.keys == []


def test_list_windows_failure_is_chat_error(fake):
    fake.list_error = OSError("отказ Win32")

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет")

    assert "список окон" in str(err.value).lower()
    assert "отказ Win32" in str(err.value)
    assert fake.keys == [] and fake.typed == []


@pytest.mark.parametrize("service, title, process_name", [
    ("telegram", "Telegram Web - Google Chrome", "chrome.exe"),
    ("whatsapp", "WhatsApp Web - Google Chrome", "chrome.exe"),
    ("discord", "Discord | #general - Google Chrome", "chrome.exe"),
    ("vk", "Мессенджер | ВКонтакте - Google Chrome", "chrome.exe"),
])
def test_web_windows_in_browser_are_found(fake, service, title, process_name):
    window = Win(hwnd=71, title=title, process_name=process_name,
                 process_id=6401, rect=(0, 0, 1280, 800))
    fake.windows = [window]

    result = send_message(service, "Привет")

    assert "отправлено" in result.lower()
    assert fake.focus_calls == [window.hwnd]
    assert fake.launched == []


@pytest.mark.parametrize("service, process_name, title", [
    ("telegram", "Telegram.exe", "Telegram"),
    ("telegram", r"C:\Program Files\Telegram Desktop\Telegram.EXE", "Telegram"),
    ("whatsapp", "WhatsApp.exe", "WhatsApp"),
    ("discord", "Discord.exe", "Discord"),
    ("vk", "vk.exe", "VK Мессенджер"),
])
def test_native_windows_are_found(fake, service, process_name, title):
    window = Win(hwnd=81, title=title, process_name=process_name,
                 process_id=6501, rect=(100, 50, 1100, 850))
    fake.windows = [window]

    send_message(service, "Привет")

    assert fake.focus_calls == [window.hwnd]
    assert fake.typed == [("Привет", "paste")]
    assert fake.keys == ["enter"]


def test_process_match_preferred_over_title_only(fake):
    web = Win(hwnd=41, title="Telegram Web - Google Chrome",
              process_name="chrome.exe", process_id=6101,
              rect=(0, 0, 1200, 800))
    native = telegram_window(hwnd=42, pid=6102)
    # Веб-окно выше в z-порядке, но совпадение по процессу приоритетнее.
    fake.windows = [web, native]

    send_message("telegram", "Привет")

    assert fake.focus_calls == [native.hwnd]


def test_topmost_window_chosen_within_same_class(fake):
    first = telegram_window(hwnd=51, pid=6201, title="Telegram")
    second = telegram_window(hwnd=52, pid=6202, title="Telegram")
    fake.windows = [first, second]

    send_message("telegram", "Привет")

    assert fake.focus_calls == [first.hwnd]


def test_short_vk_hint_does_not_match_inside_word(fake):
    # «Ставка» содержит «вк» внутри слова — это не окно VK.
    notepad = Win(hwnd=32, title="Ставка на спорт — Блокнот",
                  process_name="notepad.exe", process_id=6002,
                  rect=(0, 0, 800, 600))
    fake.windows = [notepad]

    with pytest.raises(ChatError) as err:
        send_message("vk", "Привет", timeout=0.2)

    assert "не найдено" in str(err.value).lower()
    assert fake.focus_calls == []
    assert fake.typed == [] and fake.keys == []


def test_unrelated_windows_are_ignored(fake):
    notepad = Win(hwnd=33, title="Блокнот — заметки",
                  process_name="notepad.exe", process_id=6005,
                  rect=(0, 0, 800, 600))
    fake.windows = [notepad]

    with pytest.raises(ChatError):
        send_message("discord", "Привет", timeout=0.2)

    assert fake.focus_calls == []
    assert fake.typed == [] and fake.keys == []


# --------------------------------------------------------------------------- #
# Собственное окно и фокус
# --------------------------------------------------------------------------- #
def test_own_window_is_never_target_for_named_service(fake):
    own = Win(hwnd=1, title="Telegram — чат Мии", process_name="python.exe",
              process_id=os.getpid(), rect=(10, 10, 500, 500))
    fake.windows = [own]

    with pytest.raises(ChatError):
        send_message("telegram", "Привет", timeout=0.3)

    assert fake.focus_calls == []
    assert fake.typed == [] and fake.keys == [] and fake.clicks == []


def test_active_mode_sends_to_current_foreground(fake):
    other = Win(hwnd=11, title="Чат с Аней", process_name="Telegram.exe",
                process_id=7001, rect=(100, 100, 900, 700))
    fake.windows = [other]
    fake.foreground = other

    result = send_message("active", "Привет из активного окна",
                          contact="Игнорируемый контакт")

    assert "отправлено" in result.lower()
    assert fake.focus_calls == []
    assert fake.hotkeys == []
    assert fake.launched == []
    assert fake.typed == [("Привет из активного окна", "paste")]
    assert fake.keys == ["enter"]
    # input_ratio активного профиля (0.5, 0.92) от rect (100, 100, 900, 700)
    assert fake.clicks == [(500, 652)]


def test_active_mode_ignores_contact_entirely(fake):
    other = Win(hwnd=12, title="Чат", process_name="Telegram.exe",
                process_id=7002, rect=(100, 100, 900, 700))
    fake.foreground = other

    result = send_message("active", "Привет", contact="к" * 500)

    assert "отправлено" in result.lower()
    assert fake.hotkeys == []
    assert fake.typed == [("Привет", "paste")]
    assert fake.keys == ["enter"]


def test_active_mode_without_foreground_window(fake):
    fake.foreground = None

    with pytest.raises(ChatError) as err:
        send_message("active", "Привет")

    assert "активн" in str(err.value).lower()
    assert fake.typed == [] and fake.keys == [] and fake.clicks == []


def test_active_mode_refuses_own_window(fake):
    own = Win(hwnd=5, title="Мия — чат", process_name="python.exe",
              process_id=os.getpid(), rect=(100, 100, 900, 700))
    fake.foreground = own

    with pytest.raises(ChatError) as err:
        send_message("active", "Привет")

    message = str(err.value).lower()
    assert "самой мие" in message or "собственное окно" in message
    assert fake.typed == [] and fake.keys == [] and fake.clicks == []
    assert fake.hotkeys == []


def test_focus_failure_is_wrapped(fake):
    window = telegram_window()
    fake.windows = [window]
    fake.focus_error = RuntimeError("foreground-lock")

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет")

    message = str(err.value)
    assert "сфокусировать" in message.lower()
    assert "foreground-lock" in message
    assert fake.typed == [] and fake.keys == [] and fake.clicks == []


def test_focus_stolen_after_contact_aborts_before_selecting(fake):
    window = telegram_window()
    other = Win(hwnd=999, title="Блокнот", process_name="notepad.exe",
                process_id=8888)
    fake.windows = [window, other]
    fake.steal_on_first_type = True
    fake.steal_to = other

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Секретное сообщение", "Анна")

    assert "фокус" in str(err.value).lower()
    assert fake.typed == [("Анна", "auto")]  # сообщение не набиралось
    assert fake.keys == []                   # ни выбора чата, ни Enter
    assert fake.clicks == []
    assert fake.foreground is other


def test_focus_stolen_after_typing_blocks_enter(fake):
    window = telegram_window()
    other = Win(hwnd=999, title="Блокнот", process_name="notepad.exe",
                process_id=8888)
    fake.windows = [window, other]
    fake.steal_on_text = ["Секретное сообщение"]
    fake.steal_to = other

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Секретное сообщение")

    message = str(err.value).lower()
    assert "фокус" in message and "не отправлено" in message
    assert fake.typed == [("Секретное сообщение", "paste")]
    assert fake.keys == []  # Enter не нажат
    assert fake.foreground is other


def test_own_window_stealing_focus_blocks_enter(fake):
    window = telegram_window()
    own = Win(hwnd=42, title="Мия — чат", process_name="python.exe",
              process_id=os.getpid(), rect=(100, 100, 900, 700))
    fake.windows = [window, own]
    fake.steal_on_text = ["Привет"]
    fake.steal_to = own

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет")

    message = str(err.value).lower()
    assert "самой мие" in message or "собственное окно" in message
    assert fake.keys == []


def test_foreground_disappears_before_enter_blocks_sending(fake):
    window = telegram_window()
    fake.windows = [window]
    fake.steal_on_text = ["Привет"]
    fake.steal_to = None

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет")

    assert "активное окно" in str(err.value).lower()
    assert fake.keys == []


def test_click_activating_other_window_stops_before_typing(fake):
    target = Win(hwnd=11, title="Чат", process_name="Telegram.exe",
                 process_id=7003, rect=(100, 100, 900, 700))
    overlay = Win(hwnd=22, title="Другое окно", process_name="other.exe",
                  process_id=7004, rect=(100, 100, 900, 700))
    fake.foreground = target
    fake.steal_after_click = overlay

    with pytest.raises(ChatError) as err:
        send_message("active", "Секрет")

    assert "фокус" in str(err.value).lower() or "окно" in str(err.value).lower()
    assert fake.typed == [] and fake.keys == []
    assert fake.foreground is overlay


# --------------------------------------------------------------------------- #
# Клик в окне, выходящем за пределы видимого экрана (находка живой проверки QA)
# --------------------------------------------------------------------------- #
def test_active_click_is_clamped_to_visible_screen(fake):
    # Как в живой проверке QA: окно Блокнота выходит за нижний край экрана.
    fake.virtual_screen = (0, 0, 7680, 2160)
    window = Win(hwnd=14, title="Безымянный — Блокнот", process_name="Notepad.exe",
                 process_id=7100, rect=(5236, 1106, 7278, 2328))
    fake.foreground = window

    result = send_message("active", "Привет")

    assert "отправлено" in result.lower()
    # (0.5, 0.92) от rect: x=6257, y=2230 -> y прижат к нижнему краю 2159.
    assert fake.clicks == [(6257, 2159)]
    x, y = fake.clicks[0]
    left, top, width, height = fake.virtual_screen
    assert left <= x <= left + width - 1
    assert top <= y <= top + height - 1
    assert fake.typed == [("Привет", "paste")]
    assert fake.keys == ["enter"]
    # Экран запрашивается через patchable sender.virtual_screen_rect.
    assert fake.calls.count(("virtual_screen_rect",)) == 1


def test_click_ratio_clamps_to_negative_virtual_screen(fake):
    # Монитор левее/выше основного: виртуальный экран с отрицательными координатами.
    fake.virtual_screen = (-3840, -200, 3840, 1280)
    window = Win(hwnd=15, title="Чат", process_name="Telegram.exe",
                 process_id=7200, rect=(-4000, -400, -1000, 600))
    fake.foreground = window

    # input_ratio [0, 0] даёт (-4000, -400) — обе координаты вне экрана.
    result = send_message("active", "Привет", overrides={"input_ratio": [0.0, 0.0]})

    assert "отправлено" in result.lower()
    assert fake.clicks == [(-3840, -200)]  # левый/верхний край видимой области
    assert fake.typed == [("Привет", "paste")]
    assert fake.keys == ["enter"]


def test_search_ratio_click_is_clamped_to_visible_screen(fake):
    fake.virtual_screen = (0, 0, 1920, 1080)
    # Верх окна WhatsApp ушёл выше экрана: search_ratio (0.15, 0.08) даёт y=-136.
    window = Win(hwnd=23, title="WhatsApp", process_name="WhatsApp.exe",
                 process_id=7300, rect=(100, -200, 1100, 600))
    fake.windows = [window]

    send_message("whatsapp", "Привет", "Мама")

    # поиск: (250, -136) -> (250, 0); поле ввода (0.6, 0.92): (700, 536) — как есть.
    assert fake.clicks == [(250, 0), (700, 536)]
    assert fake.typed == [("Мама", "auto"), ("Привет", "paste")]
    assert fake.keys == ["down", "enter", "enter"]


def test_click_ratio_clamps_right_edge_to_visible_screen(fake):
    fake.virtual_screen = (0, 0, 1920, 1080)
    window = Win(hwnd=16, title="Чат", process_name="Telegram.exe",
                 process_id=7400, rect=(1800, 100, 2400, 900))
    fake.foreground = window

    result = send_message("active", "Привет", overrides={"input_ratio": [1.0, 0.5]})

    assert "отправлено" in result.lower()
    # Желаемая точка (2400, 500) -> прижата к x=1919 (последний пиксель экрана).
    assert fake.clicks == [(1919, 500)]
    assert fake.typed == [("Привет", "paste")]
    assert fake.keys == ["enter"]


def test_window_fully_offscreen_raises_chat_error(fake):
    fake.virtual_screen = (0, 0, 1920, 1080)
    window = Win(hwnd=17, title="Чат", process_name="Telegram.exe",
                 process_id=7500, rect=(9000, 9000, 10000, 10000))
    fake.foreground = window

    with pytest.raises(ChatError) as err:
        send_message("active", "Привет")

    message = str(err.value).lower()
    assert "вне видимой области экрана" in message
    assert "привет" not in message
    assert fake.clicks == []
    assert fake.typed == [] and fake.keys == []


def test_named_window_fully_offscreen_raises_before_typing(fake):
    fake.virtual_screen = (0, 0, 1920, 1080)
    window = telegram_window(hwnd=18, pid=7600, rect=(3000, 3000, 4000, 4000))
    fake.windows = [window]

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Секрет")

    assert "экран" in str(err.value).lower()
    assert fake.clicks == []
    assert fake.typed == [] and fake.keys == []


def test_virtual_screen_failure_is_chat_error(fake):
    window = telegram_window()
    fake.windows = [window]
    fake.virtual_screen_error = OSError("экран недоступен")

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет")

    message = str(err.value)
    assert "область экрана" in message.lower()
    assert "экран недоступен" in message
    assert fake.clicks == []
    assert fake.typed == [] and fake.keys == []


def test_virtual_screen_invalid_value_is_chat_error(fake):
    fake.virtual_screen = (0, 0, 0, 0)
    window = telegram_window()
    fake.windows = [window]

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет")

    assert "экран" in str(err.value).lower()
    assert fake.clicks == []
    assert fake.typed == [] and fake.keys == []


def test_foreground_check_failure_is_chat_error(fake):
    window = telegram_window()
    fake.windows = [window]
    fake.foreground_error = OSError("нет доступа")

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет")

    assert "активное окно" in str(err.value).lower()
    assert "нет доступа" in str(err.value)
    assert fake.typed == [] and fake.keys == []


def test_type_text_failure_is_wrapped_and_enter_not_pressed(fake):
    window = telegram_window()
    fake.windows = [window]
    fake.type_error = RuntimeError("буфер обмена занят")

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Секретное сообщение")

    message = str(err.value)
    assert "вставить" in message.lower() or "ввести" in message.lower()
    assert "Секретное сообщение" not in message
    assert fake.keys == []


def test_press_enter_failure_is_wrapped(fake):
    window = telegram_window()
    fake.windows = [window]
    fake.press_error = RuntimeError("SendInput не сработал")

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет")

    message = str(err.value)
    assert "enter" in message.lower()
    assert "SendInput" in message


def test_hotkey_failure_is_wrapped(fake):
    window = telegram_window()
    fake.windows = [window]
    fake.hotkey_error = RuntimeError("занято другой программой")

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет", "Анна")

    assert "горячие клавиши" in str(err.value).lower()
    assert fake.typed == [] and fake.keys == []


# --------------------------------------------------------------------------- #
# Валидация сообщения, контакта, timeout
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("message", ["", "   ", "\n\t", None, 123, b"bytes", ["Привет"]])
def test_bad_message_rejected_without_desktop_calls(fake, message):
    with pytest.raises(ChatError):
        send_message("telegram", message)

    assert fake.calls == []


def test_message_length_limit(fake):
    window = telegram_window()
    fake.windows = [window]
    too_long = "я" * (sender.MAX_MESSAGE_LENGTH + 1)

    with pytest.raises(ChatError) as err:
        send_message("telegram", too_long)

    message = str(err.value)
    assert "4096" in message and str(len(too_long)) in message
    assert too_long not in message
    assert fake.calls == []

    # Ровно максимум — допустимо.
    maximum = "я" * sender.MAX_MESSAGE_LENGTH
    send_message("telegram", maximum)
    assert fake.typed[-1] == (maximum, "paste")
    assert fake.keys == ["enter"]


def test_contact_length_limit(fake):
    window = telegram_window()
    fake.windows = [window]
    too_long = "к" * (sender.MAX_CONTACT_LENGTH + 1)

    with pytest.raises(ChatError) as err:
        send_message("telegram", "Привет", too_long)

    message = str(err.value)
    assert "120" in message and str(len(too_long)) in message
    assert too_long not in message
    assert fake.calls == []

    allowed = "к" * sender.MAX_CONTACT_LENGTH
    send_message("telegram", "Привет", allowed)
    assert fake.typed[0] == (allowed, "auto")


@pytest.mark.parametrize("contact", [123, ["Анна"], {"name": "Анна"}, b"Anna"])
def test_non_string_contact_rejected(fake, contact):
    with pytest.raises(ChatError):
        send_message("whatsapp", "Привет", contact)

    assert fake.calls == []


@pytest.mark.parametrize("timeout", [-1, -0.01, "12", None, True, float("nan"), float("inf")])
def test_bad_timeout_rejected(fake, timeout):
    with pytest.raises(ChatError):
        send_message("telegram", "Привет", timeout=timeout)

    assert fake.calls == []


# --------------------------------------------------------------------------- #
# Overrides
# --------------------------------------------------------------------------- #
def test_overrides_change_search_keys_and_geometry(fake):
    window = Win(hwnd=7, title="Telegram Beta", process_name="TelegramBeta.exe",
                 process_id=7007, rect=(200, 100, 1200, 900))
    fake.windows = [window]
    overrides = {
        "process_names": ["TelegramBeta.exe"],
        "title_hints": [],
        "search_hotkey": "ctrl+f",
        "select_keys": ["down", "down", "enter"],
        "input_ratio": [0.25, 0.75],
        "input_hotkey": None,
        "delays": {"search": 0.01, "select": 0.02, "input": 0.03},
    }

    result = send_message("telegram", "Привет", "Анна", overrides=overrides)

    assert "отправлено" in result.lower()
    assert fake.focus_calls == [window.hwnd]
    assert fake.hotkeys == ["ctrl+f"]
    assert fake.typed == [("Анна", "auto"), ("Привет", "paste")]
    assert fake.keys == ["down", "down", "enter", "enter"]
    # (200, 100)-(1200, 900): x = 200 + 1000*0.25 = 450, y = 100 + 800*0.75 = 700
    assert fake.clicks == [(450, 700)]
    assert 0.01 in fake.waits and 0.02 in fake.waits and 0.03 in fake.waits

    # Базовый профиль не изменился.
    base = get_profile("telegram")
    assert base.search_hotkey == "ctrl+k"
    assert base.input_ratio == (0.5, 0.92)
    assert base.delays["search"] == DEFAULT_DELAYS["search"]


def test_flat_delay_override_and_zero_delay(fake):
    window = telegram_window()
    fake.windows = [window]

    send_message(
        "telegram", "Привет", "Анна",
        overrides={"search_delay": 0.123, "enter_delay": 0.0, "poll_delay": 0.05},
    )

    assert 0.123 in fake.waits
    assert 0.0 not in fake.waits  # нулевая задержка не вызывает wait()


def test_search_hotkey_as_list_and_select_keys_as_string(fake):
    window = telegram_window()
    fake.windows = [window]

    send_message(
        "telegram", "Привет", "Анна",
        overrides={"search_hotkey": ["ctrl", "f"], "select_keys": "enter"},
    )

    assert fake.hotkeys == [["ctrl", "f"]]
    assert fake.keys == ["enter", "enter"]
    assert fake.typed[0] == ("Анна", "auto")


def test_input_hotkey_override_replaces_click(fake):
    window = Win(hwnd=21, title="Discord", process_name="Discord.exe",
                 process_id=7101, rect=(100, 50, 1100, 850))
    fake.windows = [window]

    send_message("discord", "Привет", overrides={"input_hotkey": ["ctrl", "shift", "m"]})

    assert fake.clicks == []
    assert fake.hotkeys == [["ctrl", "shift", "m"]]
    assert fake.typed == [("Привет", "paste")]
    assert fake.keys == ["enter"]


def test_input_ratio_none_skips_click(fake):
    window = telegram_window()
    fake.windows = [window]

    send_message("telegram", "Привет", overrides={"input_ratio": None})

    assert fake.clicks == []
    assert fake.typed == [("Привет", "paste")]
    assert fake.keys == ["enter"]


def test_contact_without_search_method_raises_chat_error(fake):
    window = telegram_window()
    fake.windows = [window]

    with pytest.raises(ChatError) as err:
        send_message(
            "telegram", "Привет", "Анна",
            overrides={"search_hotkey": None, "search_ratio": None},
        )

    assert "поиск" in str(err.value).lower()
    assert fake.typed == [] and fake.keys == [] and fake.hotkeys == []


def test_overrides_accept_per_service_chat_profiles_map(fake):
    window = telegram_window()
    fake.windows = [window]
    overrides = {
        "telegram": {
            "search_hotkey": "ctrl+f",
            "select_keys": ["enter"],
            "input_ratio": [0.3, 0.7],
        },
        "whatsapp": {"search_hotkey": "ctrl+g", "input_ratio": [0.1, 0.1]},
    }

    send_message("telegram", "Привет", "Анна", overrides=overrides)

    assert fake.hotkeys == ["ctrl+f"]
    assert fake.keys == ["enter", "enter"]
    # (100, 50)-(1100, 850): x = 100 + 1000*0.3 = 400, y = 50 + 800*0.7 = 610
    assert fake.clicks == [(400, 610)]


def test_overrides_service_map_without_current_section_is_noop(fake):
    window = telegram_window()
    fake.windows = [window]
    overrides = {"whatsapp": {"search_hotkey": "ctrl+g", "input_ratio": [0.1, 0.1]}}

    send_message("telegram", "Привет", overrides=overrides)

    assert fake.clicks == [(600, 786)]  # дефолтный input_ratio Telegram
    assert get_profile("telegram", overrides).search_hotkey == "ctrl+k"


def test_overrides_service_map_accepts_alias_keys(fake):
    other = Win(hwnd=11, title="Чат", process_name="Telegram.exe",
                process_id=7001, rect=(100, 100, 900, 700))
    fake.foreground = other

    result = send_message(
        "active", "Привет",
        overrides={"Активный чат": {"input_ratio": [0.25, 0.5]}},
    )

    assert "отправлено" in result.lower()
    # (100, 100)-(900, 700): x = 100 + 800*0.25 = 300, y = 100 + 600*0.5 = 400
    assert fake.clicks == [(300, 400)]


def test_overrides_service_map_invalid_nested_field(fake):
    with pytest.raises(ChatError):
        send_message("telegram", "Привет", overrides={"telegram": {"bogus": 1}})

    assert fake.calls == []


def test_overrides_mixing_sections_and_fields_rejected(fake):
    with pytest.raises(ChatError):
        send_message(
            "telegram", "Привет",
            overrides={"telegram": {"input_ratio": [0.5, 0.9]},
                       "input_ratio": [0.4, 0.9]},
        )

    assert fake.calls == []


def test_overrides_non_mapping_service_section_rejected(fake):
    with pytest.raises(ChatError):
        send_message("telegram", "Привет", overrides={"telegram": "быстро"})

    assert fake.calls == []


def test_get_profile_accepts_service_section():
    profile = get_profile(
        "telegram",
        {"telegram": {"input_ratio": [0.1, 0.2]}, "whatsapp": {"search_hotkey": None}},
    )
    assert profile.input_ratio == (0.1, 0.2)
    assert profile.search_hotkey == "ctrl+k"


def test_empty_and_none_overrides_are_noops(fake):
    window = telegram_window()
    fake.windows = [window]

    send_message("telegram", "Привет", overrides={})
    assert fake.keys == ["enter"]

    fake.keys.clear()
    send_message("telegram", "Привет", overrides=None)
    assert fake.keys == ["enter"]


def test_none_clears_list_fields():
    profile = get_profile(
        "telegram", {"title_hints": None, "process_names": None, "aliases": None},
    )
    assert profile.title_hints == ()
    assert profile.process_names == ()
    assert profile.aliases == ()
    # Базовый профиль при этом не изменился.
    assert get_profile("telegram").title_hints
    assert get_profile("telegram").process_names


@pytest.mark.parametrize("overrides", [
    {"unknown_field": 1},
    {"key": "whatsapp"},
    {"input_ratio": [1.5, 0.5]},
    {"input_ratio": [0.5]},
    {"input_ratio": "0.5,0.5"},
    {"input_ratio": [0.5, float("nan")]},
    {"input_ratio": [True, 0.5]},
    {"search_ratio": [-0.1, 0.5]},
    {"search_hotkey": 123},
    {"search_hotkey": [""]},
    {"input_hotkey": {"keys": "ctrl+m"}},
    {"select_keys": [1, 2]},
    {"process_names": 5},
    {"title": ""},
    {"launch": 7},
    {"delays": {"bogus": 1.0}},
    {"delays": {"poll": 0}},
    {"delays": {"search": -1}},
    {"delays": {"focus": "0.1"}},
    {"delays": {"focus": True}},
    {"delays": "fast"},
    {"delays": {"launch": float("inf")}},
    "не словарь",
    42,
])
def test_invalid_overrides_rejected(fake, overrides):
    with pytest.raises(ChatError):
        send_message("telegram", "Привет", overrides=overrides)

    assert fake.calls == []


# --------------------------------------------------------------------------- #
# Профильные особенности WhatsApp / Discord
# --------------------------------------------------------------------------- #
def test_whatsapp_search_uses_click_not_hotkey(fake):
    window = Win(hwnd=21, title="WhatsApp", process_name="WhatsApp.exe",
                 process_id=5001, rect=(100, 50, 1100, 850))
    fake.windows = [window]
    profile = get_profile("whatsapp")
    assert profile.search_hotkey is None and profile.search_ratio is not None

    send_message("WhatsApp", "Привет", "Мама")

    assert fake.hotkeys == []
    assert fake.typed == [("Мама", "auto"), ("Привет", "paste")]
    assert fake.keys == list(profile.select_keys) + ["enter"]
    search_x = int(round(100 + 1000 * profile.search_ratio[0]))
    search_y = int(round(50 + 800 * profile.search_ratio[1]))
    input_x = int(round(100 + 1000 * profile.input_ratio[0]))
    input_y = int(round(50 + 800 * profile.input_ratio[1]))
    assert fake.clicks == [(search_x, search_y), (input_x, input_y)]


def test_discord_uses_quick_switcher_and_enter(fake):
    window = Win(hwnd=22, title="Discord", process_name="Discord.exe",
                 process_id=5002, rect=(100, 50, 1100, 850))
    fake.windows = [window]
    profile = get_profile("discord")

    send_message("дискорд", "Привет", "Друг")

    assert profile.search_hotkey == "ctrl+k"
    assert fake.hotkeys == [profile.search_hotkey]
    assert fake.typed == [("Друг", "auto"), ("Привет", "paste")]
    assert fake.keys == list(profile.select_keys) + ["enter"]


# --------------------------------------------------------------------------- #
# Логи и гигиена кода
# --------------------------------------------------------------------------- #
def test_message_and_contact_are_not_logged(fake, caplog):
    window = telegram_window()
    fake.windows = [window]
    message = "СЕКРЕТНОЕ_СООБЩЕНИЕ_42"
    contact = "СЕКРЕТНЫЙ_КОНТАКТ_77"

    with caplog.at_level(logging.DEBUG):
        result = send_message("telegram", message, contact)

    assert message not in caplog.text
    assert contact not in caplog.text
    assert message not in result and contact not in result
    assert "символ" in caplog.text          # длины всё же логируются
    assert "сообщение=" in caplog.text
    assert "контакт=" in caplog.text


def test_message_is_not_logged_on_focus_failure(fake, caplog):
    window = telegram_window()
    fake.windows = [window]
    message = "ЕЩЁ_ОДНО_СЕКРЕТНОЕ_СООБЩЕНИЕ"
    fake.steal_on_text = [message]
    fake.steal_to = Win(hwnd=999, title="Блокнот", process_name="notepad.exe",
                        process_id=8888)

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(ChatError) as err:
            send_message("telegram", message)

    assert message not in caplog.text
    assert message not in str(err.value)


def test_chat_package_uses_no_shells_or_external_processes():
    chat_dir = Path(sender.__file__).resolve().parent
    sources = sorted(chat_dir.glob("*.py"))
    assert {path.name for path in sources} >= {
        "__init__.py", "errors.py", "profiles.py", "sender.py",
    }
    # Слова собираем по частям, чтобы сам тест не содержал запрещённых маркеров.
    banned = [
        "sub" + "process",
        "power" + "shell",
        "os." + "system",
        "os." + "popen",
        "shell" + "=true",
        "cmd." + "exe",
        "start-" + "process",
        "create" + "process",
    ]
    for path in sources:
        source = path.read_text(encoding="utf-8").lower()
        for token in banned:
            assert token not in source, f"{path.name}: найден запрещённый маркер {token!r}"
