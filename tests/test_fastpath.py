"""Тесты быстрого локального пути ``app.brain.fastpath``.

Все действия инструментов подменяются: тесты не открывают программы, не
меняют громкость, не ставят таймеры и не запускают PowerShell. Проверяется,
что простые команды обрабатываются локально и правильно переводятся в вызовы
``tools``, а сложные/неизвестные — возвращают ``None`` (уходят агенту).
"""
from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.brain import fastpath, tools
from co import intents, persona

NOW = datetime(2026, 12, 13, 16, 5, 0)  # воскресенье
NOON = datetime(2026, 12, 13, 16, 0, 0)

MARKDOWN = ("**", "__", "##", "```", "`", "[")


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
class Recorder:
    """Заглушка tools.call: записывает вызовы и отдаёт заготовленные ответы."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.responses: dict[str, str | None] = {
            "open_app": "открыла notepad.exe",
            "open_url": "открыла https://youtube.com",
            "system_info": "Память: свободно 8 ГБ из 16 ГБ.",
            "volume": "громче",
            "timer": "напомню 16:15 — позвонить маме",
        }
        self.raise_for: set[str] = set()

    def call(self, name: str, args: dict | None = None) -> str | None:
        self.calls.append((name, dict(args or {})))
        if name in self.raise_for:
            raise RuntimeError(f"{name}: simulated failure")
        return self.responses.get(name)

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture(autouse=True)
def rec(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    """Ни один тест не должен дойти до реального tools.call."""
    recorder = Recorder()
    monkeypatch.setattr(tools, "call", recorder.call)
    return recorder


CFG = SimpleNamespace(wake_words=["мия", "миа"])


def assert_tts(reply: str | None, limit: int = 160) -> str:
    """Короткий русский ответ без markdown и переводов строк."""
    assert isinstance(reply, str) and reply.strip(), reply
    assert len(reply) <= limit, reply
    assert "\n" not in reply, reply
    for mark in MARKDOWN:
        assert mark not in reply, (mark, reply)
    return reply


# --------------------------------------------------------------------------- #
# time / date
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "text",
    [
        "который час",
        "сколько времени",
        "сколько сейчас времени",
        "какое сейчас время",
        "Который час?",
    ],
)
def test_time_uses_now(text: str, rec: Recorder) -> None:
    reply = fastpath.handle(text, now=NOW)
    assert reply == "Сейчас 16 часов 5 минут."
    assert_tts(reply)
    assert rec.calls == []


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 12, 13, 1, 1), "Сейчас 1 час 1 минута."),
        (datetime(2026, 12, 13, 12, 0), "Сейчас ровно 12 часов."),
        (datetime(2026, 12, 13, 16, 30), "Сейчас 16 часов 30 минут."),
        (datetime(2026, 12, 13, 16, 2), "Сейчас 16 часов 2 минуты."),
        (datetime(2026, 12, 13, 21, 21), "Сейчас 21 час 21 минута."),
        (datetime(2026, 12, 13, 11, 12), "Сейчас 11 часов 12 минут."),
    ],
)
def test_time_plural_forms(moment: datetime, expected: str) -> None:
    assert fastpath.handle("который час", now=moment) == expected


@pytest.mark.parametrize(
    "text",
    [
        "какое сегодня число",
        "какое число",
        "какой сегодня день",
        "какое сегодня",
        "Какое сегодня число?",
    ],
)
def test_date_uses_now(text: str, rec: Recorder) -> None:
    reply = fastpath.handle(text, now=NOW)
    assert reply == "Сегодня 13 декабря, воскресенье."
    assert_tts(reply)
    assert rec.calls == []


def test_date_other_month_and_weekday() -> None:
    assert (
        fastpath.handle("какое сегодня число", now=datetime(2026, 1, 5, 10, 0))
        == "Сегодня 5 января, понедельник."
    )
    assert (
        fastpath.handle("какой сегодня день", now=datetime(2026, 12, 31, 23, 59))
        == "Сегодня 31 декабря, четверг."
    )


def test_time_does_not_call_tools_even_for_reminder_like_phrase(rec: Recorder) -> None:
    assert fastpath.handle("сколько времени", now=NOW) is not None
    assert rec.calls == []


# --------------------------------------------------------------------------- #
# open_app: перевод ключей co.intents в понятные tools.open_app имена
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "target", "spoken"),
    [
        ("открой блокнот", "notepad.exe", "блокнот"),
        ("Открой Блокнот, пожалуйста", "notepad.exe", "блокнот"),
        ("запусти калькулятор", "calc.exe", "калькулятор"),
        ("включи проводник", "explorer.exe", "проводник"),
        ("открой паинт", "mspaint.exe", "паинт"),
        ("открой ворд", "winword.exe", "ворд"),
        ("открой эксель", "excel.exe", "эксель"),
        ("открой телеграм", "телеграм", "телеграм"),
        ("открой телеграмм", "телеграм", "телеграмм"),
        ("открой дискорд", "дискорд", "дискорд"),
        ("открой стим", "steam", "стим"),
        ("открой настройки", "настройки", "настройки"),
        ("открой диспетчер задач", "диспетчер задач", "диспетчер задач"),
        ("запусти терминал", "терминал", "терминал"),
        ("запусти консоль", "cmd.exe", "консоль"),
        ("открой vs code", "vscode", "vs code"),
    ],
)
def test_open_app_translates_key(text: str, target: str, spoken: str, rec: Recorder) -> None:
    reply = fastpath.handle(text)
    assert rec.calls == [("open_app", {"name": target})]
    assert isinstance(reply, str) and spoken in reply.lower()
    assert_tts(reply, limit=80)


def test_every_parser_app_key_has_a_translation() -> None:
    for alias, key in intents.APP_ALIASES.items():
        parsed = intents.parse(f"открой {alias}")
        if parsed.name == "open_app" and parsed.args.get("app"):
            assert parsed.args["app"] in fastpath.APP_TARGETS, (alias, key)
    assert set(intents.APP_ALIASES.values()) <= set(fastpath.APP_TARGETS)


def test_open_discord_is_corrected_despite_parser_disk_collision(rec: Recorder) -> None:
    # «дискорд» содержит «диск»: co.intents.parse относит фразу к system_info
    assert intents.parse("открой дискорд").name == "system_info"
    reply = fastpath.handle("открой дискорд")
    assert rec.calls == [("open_app", {"name": "дискорд"})]
    assert reply is not None and "дискорд" in reply.lower()


@pytest.mark.parametrize(
    "text",
    [
        "открой фотошоп",
        "запусти неизвестную программу",
        "открой",
        "открой сайт example.com",
    ],
)
def test_unknown_or_unresolved_app_goes_to_agent(text: str, rec: Recorder) -> None:
    assert fastpath.handle(text) is None
    assert rec.calls == []


def test_open_app_failure_is_reported_honestly(rec: Recorder) -> None:
    rec.responses["open_app"] = "не нашла программу «notepad.exe»"
    reply = fastpath.handle("открой блокнот")
    assert reply is not None
    assert "не получилось" in reply.lower()
    assert "блокнот" in reply.lower()
    assert "открываю" not in reply.lower()


# --------------------------------------------------------------------------- #
# open_url
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "url", "spoken"),
    [
        ("открой ютуб", "https://youtube.com", "ютуб"),
        ("открой гитхаб", "https://github.com", "гитхаб"),
        ("запусти вконтакте", "https://vk.com", "вконтакте"),
        ("открой яндекс", "https://ya.ru", "яндекс"),
    ],
)
def test_open_url(text: str, url: str, spoken: str, rec: Recorder) -> None:
    reply = fastpath.handle(text)
    assert rec.calls == [("open_url", {"url": url})]
    assert isinstance(reply, str) and spoken in reply.lower()
    # TTS не должен читать вслух адрес сайта
    assert "http" not in reply.lower()
    assert_tts(reply, limit=80)


def test_open_url_failure_is_reported_honestly(rec: Recorder) -> None:
    rec.responses["open_url"] = "не удалось открыть сайт"
    reply = fastpath.handle("открой ютуб")
    assert reply is not None
    assert "не получилось" in reply.lower()
    assert "ютуб" in reply.lower()
    assert "открываю" not in reply.lower()


# --------------------------------------------------------------------------- #
# system_info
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
        ("какая видеокарта", "gpu"),
    ],
)
def test_system_info_passes_kind_and_returns_tool_text(
    text: str, what: str, rec: Recorder
) -> None:
    rec.responses["system_info"] = "Память: свободно 8 ГБ из 16 ГБ."
    reply = fastpath.handle(text)
    assert rec.calls == [("system_info", {"what": what})]
    assert reply == "Память: свободно 8 ГБ из 16 ГБ."


def test_system_info_empty_tool_answer_gives_honest_fallback(rec: Recorder) -> None:
    rec.responses["system_info"] = ""
    reply = fastpath.handle("сколько оперативки")
    assert reply is not None
    assert "не удалось" in reply.lower()
    assert rec.names == ["system_info"]


# --------------------------------------------------------------------------- #
# volume
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "direction"),
    [
        ("громче", "up"),
        ("сделай громче", "up"),
        ("прибавь звук", "up"),
        ("тише", "down"),
        ("сделай тише", "down"),
        ("убавь звук", "down"),
        ("выключи звук", "mute"),
        ("без звука", "mute"),
    ],
)
def test_volume_calls_tool_action(text: str, direction: str, rec: Recorder) -> None:
    reply = fastpath.handle(text)
    assert rec.calls == [("volume", {"action": direction})]
    assert isinstance(reply, str)
    assert_tts(reply, limit=80)
    low = reply.lower()
    if direction == "up":
        assert "громче" in low
    elif direction == "down":
        assert "тише" in low
    else:
        assert "звук" in low


@pytest.mark.parametrize("text", ["включи звук", "верни звук", "сними мьют"])
def test_unmute_is_left_to_the_agent(text: str, rec: Recorder) -> None:
    # tools.volume может не знать unmute — не вызываем и не врём об успехе
    assert fastpath.handle(text) is None
    assert rec.calls == []


def test_volume_failure_is_reported_honestly(rec: Recorder) -> None:
    rec.responses["volume"] = "не поняла, что сделать со звуком"
    reply = fastpath.handle("громче")
    assert reply is not None
    assert "не получилось" in reply.lower()
    assert "громче" not in reply.lower()


# --------------------------------------------------------------------------- #
# reminder
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "minutes", "label_part"),
    [
        ("напомни через 10 минут позвонить маме", 10.0, "позвонить маме"),
        ("напомни через полчаса полить цветы", 30.0, "полить цветы"),
        ("напомни через два часа проверить чай", 120.0, "проверить чай"),
        ("напомни через 45 секунд достать печенье", 0.75, "достать печенье"),
        ("напомни через час отдохнуть", 60.0, "отдохнуть"),
    ],
)
def test_reminder_with_delay_schedules_timer(
    text: str, minutes: float, label_part: str, rec: Recorder
) -> None:
    rec.responses["timer"] = "напомню 16:15 — " + label_part
    reply = fastpath.handle(text, now=NOON)
    assert len(rec.calls) == 1
    name, args = rec.calls[0]
    assert name == "timer"
    assert args["minutes"] == pytest.approx(minutes)
    assert label_part in args["label"]
    assert reply == rec.responses["timer"]


def test_reminder_absolute_time_is_computed_from_now(rec: Recorder) -> None:
    reply = fastpath.handle("напомни в 18:30 позвонить", now=NOON)
    assert rec.calls == [("timer", {"minutes": 150.0, "label": "позвонить"})]
    assert reply is not None


def test_reminder_without_label_passes_empty_label(rec: Recorder) -> None:
    rec.responses["timer"] = "напомню 16:10 — напоминание"
    reply = fastpath.handle("напомни через 10 минут", now=NOON)
    assert rec.calls == [("timer", {"minutes": 10.0, "label": ""})]
    assert reply == "напомню 16:10 — напоминание"


@pytest.mark.parametrize(
    "text",
    [
        "напомни купить хлеб",
        "напомни мне завтра позвонить",
        "напоминание",
    ],
)
def test_reminder_without_known_delay_goes_to_agent(text: str, rec: Recorder) -> None:
    assert fastpath.handle(text, now=NOON) is None
    assert rec.calls == []


def test_reminder_empty_tool_answer_gives_honest_fallback(rec: Recorder) -> None:
    rec.responses["timer"] = ""
    reply = fastpath.handle("напомни через 5 минут чай", now=NOON)
    assert reply is not None
    assert "не получилось" in reply.lower()
    assert rec.names == ["timer"]


# --------------------------------------------------------------------------- #
# smalltalk
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("привет", "greet"),
        ("доброе утро", "greet"),
        ("спасибо", "thanks"),
        ("благодарю", "thanks"),
        ("как дела", "how_are_you"),
        ("как настроение", "how_are_you"),
        ("пока", "bye"),
    ],
)
def test_smalltalk_is_answered_locally(text: str, kind: str, rec: Recorder) -> None:
    reply = fastpath.handle(text)
    assert_tts(reply, limit=120)
    assert rec.calls == []
    assert intents.parse(text).name == "smalltalk"
    assert intents.parse(text).args["kind"] == kind


def test_persona_lines_are_used_for_greeting_and_farewell() -> None:
    assert fastpath.handle("привет") in persona.LINES["greetings"]
    assert fastpath.handle("пока") in persona.LINES["farewells"]


@pytest.mark.parametrize(
    "text",
    ["до свидания", "до связи", "доброй ночи", "спокойной ночи"],
)
def test_common_farewells_missed_by_parser_are_still_local(text: str, rec: Recorder) -> None:
    # co.intents.parse отдаёт эти двухсловные прощания в chat, но локальный
    # ответ «до встречи» здесь уместнее и быстрее
    assert intents.parse(text).name == "chat"
    reply = fastpath.handle(text)
    assert reply in persona.LINES["farewells"]
    assert rec.calls == []


@pytest.mark.parametrize("text", ["да", "нет", "ага"])
def test_contextual_confirmations_go_to_agent(text: str, rec: Recorder) -> None:
    # «да»/«нет» имеют смысл только в контексте прошлого вопроса — не берём на себя
    assert fastpath.handle(text) is None
    assert rec.calls == []


# --------------------------------------------------------------------------- #
# delegation to the agent
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "text",
    [
        "расскажи историю про китов",
        "найди в интернете погоду в москве",
        "что такое нейросеть",
        "курс доллара",
        # «сделай скриншот» с 3.3 обрабатывается локальными «руками» (hands)
        "замолчи",
        "стоп",
        "отмена",
        "",
        "   ",
        "...",
    ],
)
def test_complex_or_unsupported_commands_return_none(text: str, rec: Recorder) -> None:
    assert fastpath.handle(text) is None
    assert rec.calls == []


@pytest.mark.parametrize(
    "text",
    [
        "напиши в чат привет",
        "напиши в чат переписки привет и скажи кто ты и что ты такое",
        "можешь написать в чат привет и кто ты",
        "можешь написать привет в переписке телеграмма?",
        "напиши привет",
        "скажи привет",
        "отправь привет",
        "напиши в чат который час",
        "ответь ей в телеграме",
    ],
)
def test_chat_message_requests_go_to_agent_not_smalltalk(text: str, rec: Recorder) -> None:
    assert fastpath.handle(text) is None, (
        "просьба написать/отправить сообщение не должна локально озвучиваться как smalltalk"
    )
    assert rec.calls == []


# --------------------------------------------------------------------------- #
# cfg / wake words
# --------------------------------------------------------------------------- #
def test_cfg_wake_word_is_stripped_before_parsing(rec: Recorder) -> None:
    reply = fastpath.handle("Мия, открой блокнот", cfg=CFG)
    assert rec.calls == [("open_app", {"name": "notepad.exe"})]
    assert reply is not None and "блокнот" in reply.lower()


def test_cfg_can_be_a_dict_and_wake_word_only_returns_none(rec: Recorder) -> None:
    assert (
        fastpath.handle("Мия, который час", cfg={"wake_words": ["мия"]}, now=NOW)
        == "Сейчас 16 часов 5 минут."
    )
    assert fastpath.handle("Мия", cfg={"wake_words": ["мия"]}) is None
    assert rec.calls == []


def test_cfg_without_wake_word_still_handles_plain_command(rec: Recorder) -> None:
    reply = fastpath.handle("открой блокнот", cfg=CFG)
    assert rec.calls == [("open_app", {"name": "notepad.exe"})]
    assert reply is not None and "блокнот" in reply.lower()


def test_now_accepts_plain_date() -> None:
    from datetime import date

    assert (
        fastpath.handle("какое сегодня число", now=date(2026, 12, 13))
        == "Сегодня 13 декабря, воскресенье."
    )


# --------------------------------------------------------------------------- #
# tool failures must not crash the fast path
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("tool_name", "text"),
    [
        ("open_app", "открой блокнот"),
        ("open_url", "открой ютуб"),
        ("system_info", "сколько оперативки"),
        ("volume", "громче"),
        ("timer", "напомни через 5 минут чай"),
    ],
)
def test_tool_exception_never_escapes(tool_name: str, text: str, rec: Recorder) -> None:
    rec.raise_for.add(tool_name)
    reply = fastpath.handle(text, now=NOON)
    assert isinstance(reply, str) and reply.strip()
    low = reply.lower()
    assert ("не получилось" in low) or ("не удалось" in low), reply
    assert rec.names == [tool_name]


def test_non_string_tool_result_is_safe(rec: Recorder) -> None:
    rec.responses["open_app"] = None  # type: ignore[assignment]
    reply = fastpath.handle("открой блокнот")
    assert reply is not None and "блокнот" in reply.lower()
    rec.responses["system_info"] = None  # type: ignore[assignment]
    reply = fastpath.handle("сколько оперативки")
    assert reply is not None and "не удалось" in reply.lower()


# --------------------------------------------------------------------------- #
# contract: actions go through tools and can be monkeypatched
# --------------------------------------------------------------------------- #
def test_actions_use_tools_call_by_default(rec: Recorder) -> None:
    fastpath.handle("открой блокнот")
    fastpath.handle("открой ютуб")
    fastpath.handle("сколько оперативки")
    fastpath.handle("громче")
    fastpath.handle("напомни через 5 минут чай", now=NOON)
    assert rec.calls == [
        ("open_app", {"name": "notepad.exe"}),
        ("open_url", {"url": "https://youtube.com"}),
        ("system_info", {"what": "ram"}),
        ("volume", {"action": "up"}),
        ("timer", {"minutes": 5.0, "label": "чай"}),
    ]


def test_direct_function_monkeypatch_is_respected(
    monkeypatch: pytest.MonkeyPatch, rec: Recorder
) -> None:
    seen: list[str] = []

    def fake_open_app(name: str, **_) -> str:
        seen.append(name)
        return "открыла блокнот"

    monkeypatch.setattr(tools, "open_app", fake_open_app)
    reply = fastpath.handle("открой блокнот")
    assert seen == ["notepad.exe"]
    assert rec.calls == []  # пошло напрямую в подменённую функцию, не в tools.call
    assert reply is not None and "блокнот" in reply.lower()


def test_no_forbidden_imports_or_calls_in_module() -> None:
    source = Path(fastpath.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    roots: set[str] = set()
    from_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            module = node.module or ""
            roots.add(module.split(".")[0])
            from_modules.add(module)
    # только стандартный logging/datetime и собственные co.*/app.brain.*
    assert roots <= {"__future__", "logging", "datetime", "co", "app"}
    assert not any("llm" in module.lower() for module in from_modules)
    assert not any("subprocess" in module.lower() for module in from_modules)

    called_attrs = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not ({"run", "Popen", "system", "popen", "check_output"} & called_attrs)


def test_tools_module_is_the_only_action_backend() -> None:
    assert fastpath.tools is tools
    # модуль не тянет собственные копии действий: все имена есть в tools
    for name in fastpath._ACTION_NAMES:
        assert callable(getattr(tools, name))
