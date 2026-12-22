"""Wake-word and intent-recognition tests: the Russian command surface.

These tests describe the *behaviour the core should rely on*, so the voice
pipeline and the brain can be wired against `co.intents` instead of guessing.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from co import intents

WAKE = ["дипсик", "дип сик", "deepseek", "дипси", "дипсике"]


# --------------------------------------------------------------------------- #
# wake word
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected_rest"),
    [
        ("Дипсик, открой блокнот", "открой блокнот"),
        ("дипсик открой блокнот", "открой блокнот"),
        ("DeepSeek, который час", "который час"),
        ("ДИП СИК, какая погода", "какая погода"),
        ("Дипсик!", ""),
        ("дипсик", ""),
    ],
)
def test_strip_wake_positive(text: str, expected_rest: str) -> None:
    rest, woke = intents.strip_wake(text, WAKE)
    assert woke is True
    assert rest == expected_rest


@pytest.mark.parametrize(
    "text",
    [
        "открой блокнот",
        "диплом защищён",
        "дипсикобразный монстр",
        "привет",
        "",
    ],
)
def test_strip_wake_negative(text: str) -> None:
    rest, woke = intents.strip_wake(text, WAKE)
    assert woke is False
    assert rest == intents.normalize(text)


def test_strip_wake_prefers_longest_wake_word() -> None:
    rest, woke = intents.strip_wake("дип сик, скажи привет", WAKE)
    assert woke is True
    assert rest == "скажи привет"


# --------------------------------------------------------------------------- #
# open app / url
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "app"),
    [
        ("открой блокнот", "notepad"),
        ("Открой Блокнот, пожалуйста", "notepad"),
        ("запусти калькулятор", "calc"),
        ("включи проводник", "explorer"),
        ("открой настройки", "ms-settings:"),
    ],
)
def test_open_app(text: str, app: str) -> None:
    intent = intents.parse(text)
    assert intent.name == "open_app"
    assert intent.args["app"] == app


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("открой ютуб", "https://youtube.com"),
        ("открой гитхаб", "https://github.com"),
        ("запусти вконтакте", "https://vk.com"),
    ],
)
def test_open_url(text: str, url: str) -> None:
    intent = intents.parse(text)
    assert intent.name == "open_url"
    assert intent.args["url"] == url


def test_open_unresolved_app_keeps_spoken_form() -> None:
    intent = intents.parse("открой телеграм")
    assert intent.name == "open_app"
    assert intent.args["app"] == "telegram"


# --------------------------------------------------------------------------- #
# system info
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "what"),
    [
        ("сколько оперативки", "ram"),
        ("сколько у меня озу", "ram"),
        ("какая загрузка процессора", "cpu"),
        ("сколько свободного места на диске", "disk"),
        ("какие процессы запущены", "processes"),
        ("какой заряд батареи", "battery"),
    ],
)
def test_system_info(text: str, what: str) -> None:
    intent = intents.parse(text)
    assert intent.name == "system_info"
    assert intent.args["what"] == what


# --------------------------------------------------------------------------- #
# web search
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "text",
    [
        "найди в интернете погоду в москве",
        "какая сегодня погода",
        "поищи новости",
        "что такое нейросеть",
        "кто такой китовый акула",
        "курс доллара",
    ],
)
def test_web_search(text: str) -> None:
    intent = intents.parse(text)
    assert intent.name == "web_search"
    assert intent.args["query"]


def test_web_search_strips_command_words() -> None:
    intent = intents.parse("найди в интернете погоду в москве")
    query = intent.args["query"]
    assert "найди" not in query
    assert "интернете" not in query
    assert "погод" in query


# --------------------------------------------------------------------------- #
# reminders
# --------------------------------------------------------------------------- #
NOW = datetime(2026, 12, 13, 16, 0, 0)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("напомни через 10 минут позвонить маме", 600),
        ("напомни через полчаса полить цветы", 1800),
        ("напомни через два часа проверить чай", 7200),
        ("напомни через 45 секунд достать печенье", 45),
        ("напомни через час отдохнуть", 3600),
        ("напомни в 18:30 позвонить", 150 * 60),
    ],
)
def test_reminder_delay(text: str, seconds: int) -> None:
    intent = intents.parse(text, now=NOW)
    assert intent.name == "reminder"
    assert intent.args["delay_seconds"] == seconds


def test_reminder_text_is_cleaned() -> None:
    intent = intents.parse("напомни через 10 минут позвонить маме", now=NOW)
    text = intent.args["text"]
    assert "позвонить" in text and "маме" in text
    assert "напомни" not in text and "минут" not in text


def test_reminder_without_time_keeps_text() -> None:
    intent = intents.parse("напомни купить хлеб")
    assert intent.name == "reminder"
    assert intent.args["delay_seconds"] is None
    assert intent.args["text"] == "купить хлеб"


def test_reminder_tomorrow_morning() -> None:
    intent = intents.parse("напомни завтра в 9 встать", now=NOW)
    assert intent.name == "reminder"
    delay = intent.args["delay_seconds"]
    assert delay == pytest.approx(17 * 3600, abs=1)
    assert "встать" in intent.args["text"]


# --------------------------------------------------------------------------- #
# misc commands
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "name", "key", "value"),
    [
        ("замолчи", "stop", None, None),
        ("стоп", "stop", None, None),
        ("отмена", "cancel", None, None),
        ("который час", "time", None, None),
        ("какое сегодня число", "time", None, None),
        ("сделай скриншот", "screenshot", None, None),
        ("сделай тише", "volume", "direction", "down"),
        ("громче", "volume", "direction", "up"),
        ("выключи звук", "volume", "direction", "mute"),
        ("включи звук", "volume", "direction", "unmute"),
    ],
)
def test_misc_commands(text: str, name: str, key: str | None, value: str | None) -> None:
    intent = intents.parse(text)
    assert intent.name == name
    if key is not None:
        assert intent.args[key] == value


# --------------------------------------------------------------------------- #
# smalltalk / fallback
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("привет", "greet"),
        ("доброе утро", "greet"),
        ("спасибо", "thanks"),
        ("как дела", "how_are_you"),
        ("пока", "bye"),
        ("да", "yes"),
        ("нет", "no"),
    ],
)
def test_smalltalk(text: str, kind: str) -> None:
    intent = intents.parse(text)
    assert intent.name == "smalltalk"
    assert intent.args["kind"] == kind


def test_fallback_goes_to_chat() -> None:
    intent = intents.parse("расскажи историю про китов")
    assert intent.name == "chat"
    assert intent.args["text"] == "расскажи историю про китов"
    assert intent.confidence < 1.0


def test_empty_text() -> None:
    assert intents.parse("   ").name == "empty"
