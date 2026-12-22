"""Тесты «рук» Мии: app/brain/hands.py — только monkeypatch и tmp_path."""
from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.brain import hands


def _patch(monkeypatch, **funcs):
    """Подменить функции в модуле chores (только фейки, без реальных действий)."""
    for name, func in funcs.items():
        monkeypatch.setattr(hands.chores, name, func)


def _patch_tools(monkeypatch, fake):
    monkeypatch.setattr(hands.tools, "call", fake)


class Recorder:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls: list[tuple] = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.error is not None:
            raise self.error
        return self.result


class FakeClipboard:
    def __init__(self, result="положила в буфер обмена (13 символов)", error=None):
        self.result = result
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, name, payload=None):
        self.calls.append((name, payload))
        if self.error is not None:
            raise self.error
        return self.result


# ---------------------------------------------------------------------------
# Оконные команды: сворачивание/разворачивание/восстановление
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "phrase",
    ["сверни активное окно", "сверни это окно", "сверни окно", "минимизируй окно",
     "Сверни окно!", "сверни текущее окно", "сверни, пожалуйста, окно",
     "Мия, сверни окно", "сверни окно, пожалуйста", "МИНИМИЗИРУЙ ОКНО."],
)
def test_minimize_active_phrases(monkeypatch, phrase):
    fake = Recorder(SimpleNamespace(title="Блокнот"))
    _patch(monkeypatch, minimize_active=fake)
    assert hands.handle(phrase) == "Свернула окно «Блокнот»."
    assert len(fake.calls) == 1 and fake.calls[0] == ((), {})


@pytest.mark.parametrize(
    "phrase",
    ["разверни активное окно", "разверни это окно", "разверни окно",
     "разверни окно на весь экран", "разверни активное окно на весь экран",
     "раскрой окно", "максимизируй окно", "Разверни окно на весь экран!",
     "Мия, разверни, пожалуйста, окно"],
)
def test_maximize_active_phrases(monkeypatch, phrase):
    fake = Recorder(SimpleNamespace(title="Браузер"))
    _patch(monkeypatch, maximize_active=fake)
    assert hands.handle(phrase) == "Развернула окно «Браузер» на весь экран."
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    "phrase",
    ["восстанови активное окно", "восстанови окно", "верни окно",
     "восстанови это окно", "восстанови текущее окно", "верни, пожалуйста, окно",
     "Восстанови окно!", "разверни свёрнутое окно", "восстанови свёрнутое окно"],
)
def test_restore_active_phrases(monkeypatch, phrase):
    fake = Recorder(SimpleNamespace(title="Проводник"))
    _patch(monkeypatch, restore_active=fake)
    assert hands.handle(phrase) == "Восстановила окно «Проводник»."
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    ("phrase", "func_name"),
    [("сверни все окна", "minimize_all_windows"),
     ("Сверни все окна!", "minimize_all_windows"),
     ("скрой все окна", "minimize_all_windows"),
     ("покажи рабочий стол", "minimize_all_windows"),
     ("Покажи, пожалуйста, рабочий стол", "minimize_all_windows"),
     ("сверни, пожалуйста, все окна", "minimize_all_windows")],
)
def test_minimize_all_phrases(monkeypatch, phrase, func_name):
    fake = Recorder([SimpleNamespace(title="A"), SimpleNamespace(title="B"), SimpleNamespace(title="C")])
    _patch(monkeypatch, **{func_name: fake})
    reply = hands.handle(phrase)
    assert reply == "Свернула все окна (3). Вернуть — скажи «восстанови все окна»."
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    "phrase",
    ["восстанови все окна", "верни все окна", "Верни все окна!",
     "восстанови, пожалуйста, все окна", "восстанови окна"],
)
def test_restore_all_phrases(monkeypatch, phrase):
    fake = Recorder([SimpleNamespace(title="A"), SimpleNamespace(title="B")])
    _patch(monkeypatch, restore_all_windows=fake)
    assert hands.handle(phrase) == "Восстановила окна (2)."
    assert len(fake.calls) == 1


def test_window_action_empty_results(monkeypatch):
    _patch(monkeypatch, minimize_all_windows=lambda: [], restore_all_windows=lambda: [])
    assert "Не нашла окон" in hands.handle("сверни все окна")
    reply = hands.handle("восстанови все окна")
    assert "Не получилось восстановить" in reply


@pytest.mark.parametrize("action", ["minimize_active", "maximize_active", "restore_active"])
def test_window_action_returns_none_fallback(monkeypatch, action):
    _patch(monkeypatch, **{action: lambda: None})
    phrase = {"minimize_active": "сверни окно", "maximize_active": "разверни окно",
              "restore_active": "восстанови окно"}[action]
    reply = hands.handle(phrase)
    assert isinstance(reply, str) and "Не получилось" in reply


@pytest.mark.parametrize("action", ["minimize_active", "maximize_active", "restore_active"])
def test_window_action_generic_exception_is_friendly(monkeypatch, action):
    def boom():
        raise RuntimeError("секретный текст пользователя")

    _patch(monkeypatch, **{action: boom})
    phrase = {"minimize_active": "сверни окно", "maximize_active": "разверни окно",
              "restore_active": "восстанови окно"}[action]
    reply = hands.handle(phrase)
    assert isinstance(reply, str) and "Не получилось" in reply
    assert "секретный" not in reply


def test_window_action_chore_error_is_shown(monkeypatch):
    def no_window():
        raise hands.chores.ChoreError("Не нашла активного окна, которое можно свернуть.")

    _patch(monkeypatch, minimize_active=no_window)
    assert hands.handle("сверни окно") == "Не нашла активного окна, которое можно свернуть."

    def no_restore():
        raise hands.chores.ChoreError("Не нашла окно, которое можно восстановить.")

    _patch(monkeypatch, restore_active=no_restore)
    assert hands.handle("восстанови окно") == "Не нашла окно, которое можно восстановить."

    def no_all():
        raise hands.chores.ChoreError("Нечего восстанавливать: я ещё не сворачивала окна.")

    _patch(monkeypatch, restore_all_windows=no_all)
    assert hands.handle("восстанови все окна") == "Нечего восстанавливать: я ещё не сворачивала окна."


def test_window_action_generic_exception_on_minimize_all(monkeypatch):
    def boom():
        raise OSError("сбой списка окон")

    _patch(monkeypatch, minimize_all_windows=boom)
    reply = hands.handle("сверни все окна")
    assert isinstance(reply, str) and "Не получилось" in reply


def test_window_title_formatting(monkeypatch):
    _patch(monkeypatch, minimize_active=lambda: SimpleNamespace(title=""))
    assert hands.handle("сверни окно") == "Свернула окно «без названия»."
    _patch(monkeypatch, maximize_active=lambda: SimpleNamespace(title="Строка\nс переводом"))
    assert hands.handle("разверни окно") == "Развернула окно «Строка с переводом» на весь экран."
    long_title = "Очень длинный заголовок " * 10
    _patch(monkeypatch, restore_active=lambda: SimpleNamespace(title=long_title))
    reply = hands.handle("восстанови окно")
    assert reply.startswith("Восстановила окно «") and reply.endswith("».")
    shown = reply[len("Восстановила окно «"):-2]
    assert len(shown) <= 80 and shown.endswith("…")


# ---------------------------------------------------------------------------
# Скриншот
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "phrase",
    ["сделай скриншот", "Сделай скриншот!", "сделай снимок экрана",
     "сохрани скриншот", "скриншот экрана", "скриншот", "Сохрани снимок экрана.",
     "сделай скриншот, пожалуйста", "Мия, сделай скриншот", "сделай скриншот экрана"],
)
def test_screenshot_phrases(monkeypatch, phrase):
    path = Path("exports") / "screenshots" / "screenshot-20261221-150000.jpg"
    rec = Recorder(path)
    _patch(monkeypatch, save_screenshot=rec)
    assert hands.handle(phrase) == f"Скриншот сохранён: {path}."
    assert len(rec.calls) == 1
    assert rec.calls[0][1].get("now") is None


def test_screenshot_passes_now_and_uses_returned_path(monkeypatch, tmp_path):
    target = tmp_path / "shot.jpg"
    rec = Recorder(target)
    _patch(monkeypatch, save_screenshot=rec)
    now = datetime(2026, 12, 21, 15, 0, 0)
    assert hands.handle("сделай скриншот", now=now) == f"Скриншот сохранён: {target}."
    assert rec.calls == [((), {"now": now})]


def test_screenshot_failures_are_friendly(monkeypatch):
    def boom(**kwargs):
        raise hands.chores.ChoreError("диск недоступен")

    _patch(monkeypatch, save_screenshot=boom)
    assert hands.handle("сделай скриншот") == hands.SCREENSHOT_FAIL_MESSAGE
    _patch(monkeypatch, save_screenshot=lambda **kwargs: None)
    assert hands.handle("сделай скриншот") == hands.SCREENSHOT_FAIL_MESSAGE
    _patch(monkeypatch, save_screenshot=lambda **kwargs: "")
    assert hands.handle("скриншот") == hands.SCREENSHOT_FAIL_MESSAGE


# ---------------------------------------------------------------------------
# Буфер обмена
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("phrase", "payload"),
    [
        ("скопируй в буфер: Привет, Мир!", "Привет, Мир!"),
        ("Скопируй в буфер: Привет, Мир!", "Привет, Мир!"),
        ("скопируй текст: раз два три", "раз два три"),
        ("скопируй в буфер обмена Привет мир", "Привет мир"),
        ("скопируй в буфер обмена: Тест 123", "Тест 123"),
        ("скопируй в буфер  Привет  с  пробелами", "Привет  с  пробелами"),
        ("скопируй, пожалуйста, в буфер: Важно!", "Важно!"),
        ("Мия, скопируй в буфер: Привет", "Привет"),
        ("скопируй в буфер: строка 1\nстрока 2", "строка 1\nстрока 2"),
        ("скопируй в буфер: :)=)", ":)=)"),
        ("скопируй текст: ?", "?"),
    ],
)
def test_clipboard_phrases_preserve_payload(monkeypatch, phrase, payload):
    fake = FakeClipboard()
    _patch_tools(monkeypatch, fake)
    reply = hands.handle(phrase)
    assert fake.calls and fake.calls[0][0] == "clipboard"
    assert fake.calls[0][1] == {"action": "set", "text": payload}
    assert reply.startswith("Скопировала в буфер обмена: «") and reply.endswith("».")
    preview = reply[len("Скопировала в буфер обмена: «"):-2]
    assert len(preview) <= 60


def test_clipboard_preview_truncates_and_compacts(monkeypatch):
    fake = FakeClipboard(result="ok")
    _patch_tools(monkeypatch, fake)
    payload = ("Очень длинный текст " * 10).strip()
    reply = hands.handle(f"скопируй в буфер: {payload}")
    assert fake.calls[0][1]["text"] == payload
    preview = reply[len("Скопировала в буфер обмена: «"):-2]
    assert len(preview) <= 60
    assert preview.endswith("…")
    assert preview.startswith("Очень длинный текст")
    newline_payload = "Первая строка\nвторая строка"
    reply2 = hands.handle(f"скопируй в буфер: {newline_payload}")
    assert fake.calls[1][1]["text"] == newline_payload
    assert "«Первая строка вторая строка»" in reply2


@pytest.mark.parametrize(
    "phrase",
    ["скопируй в буфер:", "скопируй в буфер", "скопируй текст", "скопируй текст:",
     "скопируй в буфер обмена", "скопируй в буфер обмена:", "скопируй в буфер?",
     "Скопируй, пожалуйста, в буфер:   "],
)
def test_clipboard_empty_payload(monkeypatch, phrase):
    fake = FakeClipboard()
    _patch_tools(monkeypatch, fake)
    assert hands.handle(phrase) == "Что скопировать в буфер?"
    assert fake.calls == []


@pytest.mark.parametrize(
    "fake_result",
    ["не смогла обратиться к буферу обмена: нет доступа",
     "прямое управление отключено в настройках (desktop_enabled = false)",
     "слишком большой текст для буфера обмена",
     "не поняла действие с буфером обмена",
     "ошибка", "", False, None],
)
def test_clipboard_failure_results_are_soft(monkeypatch, fake_result):
    _patch_tools(monkeypatch, FakeClipboard(result=fake_result))
    reply = hands.handle("скопируй в буфер: текст")
    assert reply == hands.CLIPBOARD_FAIL_MESSAGE


def test_clipboard_success_variants_and_exception(monkeypatch):
    for result in ("положила в буфер обмена (6 символов)", "ok", "готово", True):
        _patch_tools(monkeypatch, FakeClipboard(result=result))
        assert hands.handle("скопируй в буфер: Привет") == "Скопировала в буфер обмена: «Привет»."
    _patch_tools(monkeypatch, FakeClipboard(error=RuntimeError("буфер занят")))
    reply = hands.handle("скопируй в буфер: Привет")
    assert reply == hands.CLIPBOARD_FAIL_MESSAGE
    assert "буфер занят" not in reply


# ---------------------------------------------------------------------------
# desktop_enabled=False
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "cfg",
    [SimpleNamespace(desktop_enabled=False), {"desktop_enabled": False},
     {"desktop": {"enabled": False}}],
)
@pytest.mark.parametrize(
    "phrase",
    ["сверни окно", "разверни активное окно", "восстанови окно",
     "сверни все окна", "покажи рабочий стол", "восстанови все окна",
     "сделай скриншот", "сохрани снимок экрана",
     "скопируй в буфер: Привет", "скопируй в буфер:", "скопируй в буфер обмена Привет"],
)
def test_desktop_disabled_blocks_all_hands(monkeypatch, cfg, phrase):
    def forbidden(*args, **kwargs):
        raise AssertionError("действие не должно вызываться при desktop_enabled=False")

    _patch(monkeypatch, minimize_active=forbidden, maximize_active=forbidden,
           restore_active=forbidden, minimize_all_windows=forbidden,
           restore_all_windows=forbidden, save_screenshot=forbidden)
    _patch_tools(monkeypatch, forbidden)
    assert hands.handle(phrase, cfg=cfg) == hands.DISABLED_MESSAGE
    assert hands.DISABLED_MESSAGE == "Прямое управление компьютером выключено в настройках."


def test_desktop_enabled_true_and_missing_attr_allow_actions(monkeypatch, tmp_path):
    rec = Recorder(tmp_path / "shot.jpg")
    _patch(monkeypatch, save_screenshot=rec)
    assert hands.handle("сделай скриншот", cfg=SimpleNamespace(desktop_enabled=True)) == (
        f"Скриншот сохранён: {tmp_path / 'shot.jpg'}."
    )
    assert hands.handle("сделай скриншот", cfg=SimpleNamespace(other=1)).startswith("Скриншот сохранён:")
    assert hands.handle("сделай скриншот", cfg={"desktop_enabled": True}).startswith("Скриншот сохранён:")
    assert len(rec.calls) == 3


def test_disabled_cfg_does_not_swallow_foreign_phrases(monkeypatch):
    cfg = SimpleNamespace(desktop_enabled=False)
    for phrase in ["привет", "сколько времени?", "закрой окно", "погода"]:
        assert hands.handle(phrase, cfg=cfg) is None


# ---------------------------------------------------------------------------
# Чужие / опасные / продолженные фразы → None, ничего не вызываем
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "phrase",
    ["", "   ", "привет", "сколько времени?", "какая погода?", "2 + 2",
     "расскажи анекдот", "закрой окно", "закрой активное окно", "выключи компьютер",
     "перезагрузи компьютер", "сверни задачу", "сверни таблицу", "сверни окно браузера",
     "сверни все окна и открой браузер", "разверни тему", "восстанови здоровье",
     "сделай скриншот и отправь в телеграм", "сделай скриншот и отправь",
     "сохрани скриншот в папку", "скопируй файл", "скопируй в файл: текст",
     "скопируй текст письма", "открой окно", "покажи рабочий стол и открой браузер",
     "покажи файлы на рабочем столе", "счёт викторины", "ещё", "window minimize",
     None, 42, ["сверни окно"]],
)
def test_foreign_and_unsafe_phrases_return_none(monkeypatch, phrase):
    def forbidden(*args, **kwargs):
        raise AssertionError(f"не должна вызываться для {phrase!r}")

    _patch(monkeypatch, minimize_active=forbidden, maximize_active=forbidden,
           restore_active=forbidden, minimize_all_windows=forbidden,
           restore_all_windows=forbidden, save_screenshot=forbidden)
    _patch_tools(monkeypatch, forbidden)
    assert hands.handle(phrase) is None  # type: ignore[arg-type]


def test_weird_phrases_never_raise(monkeypatch, tmp_path):
    _patch(monkeypatch, minimize_active=lambda: SimpleNamespace(title="X"),
           save_screenshot=lambda **kw: (_ for _ in ()).throw(ValueError("сбой")),
           restore_all_windows=lambda: (_ for _ in ()).throw(ValueError("сбой")))
    _patch_tools(monkeypatch, FakeClipboard(error=ValueError("сбой")))
    for phrase in ["сверни " + "окно " * 500, "сделай скриншот " + "!" * 100,
                   "скопируй в буфер: " + "текст " * 1000, "\x00", "скопируй в буфер: \n\t"]:
        reply = hands.handle(phrase)
        assert reply is None or isinstance(reply, str)


def test_handle_signature_and_defaults():
    import inspect
    sig = inspect.signature(hands.handle)
    assert list(sig.parameters) == ["text", "now", "cfg"]
    assert sig.parameters["now"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["cfg"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["now"].default is None
    assert sig.parameters["cfg"].default is None


def test_source_is_local_without_logging_or_network():
    source = Path(hands.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "requests" not in imported and "socket" not in imported and "logging" not in imported
    for banned in ("logging", "print(", "eval(", "exec(", "subprocess", "requests", "socket"):
        assert banned not in source
    assert "compile(" not in source.replace("re.compile(", "")
