"""Мия 3.1: время и ритуалы — секундомер, помодоро-фокус, кухня и дыхание.

Детерминированно: время передаётся через ``now``, напоминания подменяются
фейковым ``tools.call``, файл фокуса — в ``tmp_path``. Без сна и сети.
"""
from __future__ import annotations

import json
from datetime import datetime

import pytest

from app.brain import timing, tools
from app.brain.timing import (
    KITCHEN_PRESETS,
    STOPWATCH,
    FocusStore,
    Stopwatch,
    format_duration,
    handle,
)

# ВАЖНО: путь к файлу фокуса берём из модуля на момент теста (его подменяет
# autouse-фикстура). Импортированная по значению константа осталась бы старой
# и увела бы тесты в настоящий config/focus.json.


def at(hour: int = 14, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, 21, hour, minute, second)


@pytest.fixture(autouse=True)
def _isolated_state(monkeypatch, tmp_path):
    """Свой файл фокуса и чистый общий секундомер для каждого теста."""
    monkeypatch.setattr(timing, "FOCUS_PATH", tmp_path / "focus.json")
    STOPWATCH.reset()
    yield
    STOPWATCH.reset()


@pytest.fixture
def timers(monkeypatch):
    """Фейковый tools.call: записывает вызовы и отвечает как настоящий timer."""
    calls: list[tuple[str, dict]] = []

    def fake_call(name, args):
        calls.append((name, dict(args)))
        return f"напомню 14:35 — {args.get('label', '')}"

    monkeypatch.setattr(tools, "call", fake_call)
    return calls


# ------------------------------------------------------------------ чужие фразы
@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "привет",
        "который час",
        "сколько времени",
        "какое сегодня число",
        "напомни через 5 минут чай",
        "открой блокнот",
        "поставь таймер на 5 минут",
        "свари суп",
        "сколько прошло с прошлой встречи",
        "переключи фокус на окно блокнота",
        "сфокусируй окно браузера",
        "в фокусе окно проводника",
        "какая сегодня погода",
        "расскажи сказку на ночь",
    ],
)
def test_foreign_phrases_return_none(text, timers) -> None:
    assert handle(text, now=at()) is None
    assert timers == []


def test_handle_never_raises(monkeypatch) -> None:
    assert handle(None) is None  # type: ignore[arg-type]
    assert handle(123) is None  # type: ignore[arg-type]
    assert handle(["запусти секундомер"]) is None  # type: ignore[arg-type]
    broken = {"start": lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))}
    monkeypatch.setattr(STOPWATCH, "start", broken["start"])
    assert handle("запусти секундомер", now=at()) is None


# ------------------------------------------------------------------ секундомер
def test_stopwatch_flow_matches_contract(timers) -> None:
    assert handle("запусти секундомер", now=at(14, 0)) == "Секундомер запущен."
    assert handle("сколько прошло", now=at(14, 1, 23)) == "Прошло 1 мин 23 с."
    assert handle("сколько времени на секундомере", now=at(14, 1, 23)) == "Прошло 1 мин 23 с."
    assert handle("останови секундомер", now=at(14, 2, 5)) == "Секундомер остановлен: 2 мин 05 с."
    assert handle("сколько прошло", now=at(14, 9, 0)) == "На секундомере 2 мин 05 с — остановлен."
    assert handle("сбрось секундомер", now=at(14, 9, 0)) == "Секундомер сброшен."
    assert handle("сколько прошло", now=at(14, 9, 0)) == "Секундомер не запущен."
    assert timers == []  # секундомер не ставит напоминаний


def test_stopwatch_pause_resume_and_double_start() -> None:
    assert handle("запусти секундомер", now=at(14, 0)) == "Секундомер запущен."
    assert handle("запусти секундомер", now=at(14, 0, 10)) == "Секундомер уже идёт: прошло 10 с."
    assert STOPWATCH.stop(now=at(14, 0, 30)) is True
    assert STOPWATCH.elapsed(now=at(14, 5, 0)) == pytest.approx(30.0)
    reply = handle("включи секундомер", now=at(14, 5, 0))
    assert reply == "Секундомер запущен. Продолжаю с 30 с."
    assert handle("сколько прошло", now=at(14, 5, 15)) == "Прошло 45 с."
    assert handle("останови секундомер", now=at(14, 5, 15)) == "Секундомер остановлен: 45 с."
    assert handle("выключи секундомер", now=at(14, 6, 0)) == "Секундомер уже остановлен: 45 с."


def test_stopwatch_reset_while_running_and_restart() -> None:
    handle("запусти секундомер", now=at(14, 0))
    STOPWATCH.elapsed(now=at(14, 0, 30))
    assert handle("сбрось секундомер", now=at(14, 1)) == "Секундомер сброшен."
    assert STOPWATCH.status(now=at(14, 1)) == "idle"
    assert handle("останови секундомер", now=at(14, 1)) == "Секундомер ещё не запущен — скажи «запусти секундомер»."
    handle("запусти секундомер", now=at(14, 2))
    assert handle("запусти секундомер заново", now=at(14, 2, 10)) == "Секундомер запущен заново."
    assert handle("сколько прошло", now=at(14, 2, 15)) == "Прошло 5 с."


def test_stopwatch_hours_and_zero_padding() -> None:
    handle("запусти секундомер", now=at(10, 0, 0))
    assert handle("сколько прошло", now=at(11, 2, 5)) == "Прошло 1 ч 02 мин 05 с."


def test_stopwatch_without_word_and_polite_words() -> None:
    handle("запусти секундомер", now=at(14, 0))
    assert handle("Сколько прошло, пожалуйста?", now=at(14, 1, 5)) == "Прошло 1 мин 05 с."
    assert handle("ну сколько уже прошло", now=at(14, 1, 5)) == "Прошло 1 мин 05 с."
    assert handle("сколько прошло на секундомере", now=at(14, 1, 5)) == "Прошло 1 мин 05 с."
    # «сколько времени» без уточнения — не наше (это вопрос о времени суток).
    assert handle("сколько времени", now=at(14, 1, 5)) is None


def test_stopwatch_class_with_now_fn() -> None:
    clock = [at(9, 0, 0)]
    watch = Stopwatch(now_fn=lambda: clock[0])
    assert watch.status() == "idle" and watch.elapsed() == 0.0
    assert watch.start() is True
    assert watch.start() is False  # уже идём
    assert watch.status() == "running"
    clock[0] = at(9, 1, 30)
    assert watch.elapsed() == pytest.approx(90.0)
    assert watch.stop() is True
    assert watch.stop() is False
    assert watch.status() == "stopped"
    clock[0] = at(9, 10, 0)
    assert watch.elapsed() == pytest.approx(90.0)  # после остановки не растёт
    assert watch.start() is True  # продолжаем
    clock[0] = at(9, 10, 30)
    assert watch.elapsed() == pytest.approx(120.0)
    watch.reset()
    assert watch.status() == "idle" and watch.elapsed() == 0.0
    assert watch.stop() is False


def test_stopwatch_clock_going_backwards_does_not_go_negative() -> None:
    watch = Stopwatch(now_fn=lambda: at(14, 0, 0))
    watch.start(now=at(14, 0, 0))
    assert watch.elapsed(now=at(13, 59, 0)) == 0.0
    watch.stop(now=at(13, 59, 0))
    assert watch.elapsed(now=at(14, 0, 0)) == 0.0


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (0, "0 с"),
        (-5, "0 с"),
        (5, "5 с"),
        (59.9, "59 с"),
        (60, "1 мин 00 с"),
        (65, "1 мин 05 с"),
        (83, "1 мин 23 с"),
        (3600, "1 ч 00 мин 00 с"),
        (3725, "1 ч 02 мин 05 с"),
        (90061, "25 ч 01 мин 01 с"),
    ],
)
def test_format_duration(seconds, expected) -> None:
    assert format_duration(seconds) == expected


# ------------------------------------------------------------------ помодоро
def test_focus_start_default_exact_reply_and_timer(timers) -> None:
    reply = handle("начни помодоро", now=at(14, 10))
    assert reply == "Фокус на 25 минут запущен. Закончится в 14:35. Ты справишься!"
    assert timers == [("timer", {"minutes": 25.0, "label": "Помодоро завершён — сделай паузу"})]
    active = FocusStore().active(at(14, 10))
    assert active is not None and active["duration_min"] == 25
    assert active["remaining_sec"] == pytest.approx(1500.0)
    assert timing.FOCUS_PATH.exists()


@pytest.mark.parametrize(
    "phrase, minutes, end_time",
    [
        ("запусти фокус на 15 минут", 15, "10:15"),
        ("помодоро на 40 минут", 40, "10:40"),
        ("помодоро на 1 минуту", 1, "10:01"),
        ("начни помодоро", 25, "10:25"),
        ("фокус на 30 минут", 30, "10:30"),
        ("запусти фокус 60 минут", 60, "11:00"),
        ("хочу фокус на 5 минут", 5, "10:05"),
    ],
)
def test_focus_start_variants(timers, phrase, minutes, end_time) -> None:
    reply = handle(phrase, now=at(10, 0))
    assert reply.startswith(f"Фокус на {minutes} ")
    assert f"Закончится в {end_time}." in reply
    assert reply.endswith("Ты справишься!")
    assert timers == [("timer", {"minutes": float(minutes), "label": "Помодоро завершён — сделай паузу"})]
    assert FocusStore().active(at(10, 0))["duration_min"] == minutes


@pytest.mark.parametrize(
    "phrase, minutes, note",
    [
        ("фокус на 500 минут", 180, "Максимум — 180 минут."),
        ("помодоро на 0 минут", 1, "Минимум — 1 минута."),
    ],
)
def test_focus_start_clamps_duration(timers, phrase, minutes, note) -> None:
    reply = handle(phrase, now=at(10, 0))
    assert reply.startswith(note)
    assert f"Фокус на {minutes} " in reply
    assert timers[0][1]["minutes"] == float(minutes)


def test_focus_status_progress_and_completion(timers) -> None:
    handle("начни помодоро", now=at(14, 0))
    reply = handle("статус помодоро", now=at(14, 10))
    assert "осталось 15 мин 00 с" in reply and "14:25" in reply
    assert handle("сколько осталось фокуса", now=at(14, 10)) == reply
    assert handle("фокус идёт?", now=at(14, 10)) == reply
    assert handle("во сколько закончится фокус?", now=at(14, 10)) == reply
    assert handle("сколько осталось до конца фокуса", now=at(14, 10)) == reply
    finished = handle("сколько осталось фокуса", now=at(14, 25))
    assert finished.startswith("Фокус завершён: 25 минут.")
    assert "сделать паузу" in finished.casefold()
    assert handle("статус помодоро", now=at(14, 30)) == "Фокус сейчас не идёт. Скажи «начни помодоро», когда будешь готов."
    assert timers == [("timer", {"minutes": 25.0, "label": "Помодоро завершён — сделай паузу"})]


def test_focus_completion_is_written_to_history(timers) -> None:
    handle("начни помодоро", now=at(14, 0))
    handle("статус помодоро", now=at(14, 40))
    data = json.loads(timing.FOCUS_PATH.read_text(encoding="utf-8"))
    assert data["active"] is None
    assert len(data["history"]) == 1
    entry = data["history"][0]
    assert entry["completed"] is True
    assert entry["minutes"] == 25.0 and entry["seconds"] == 1500
    assert entry["planned_minutes"] == 25
    assert entry["started"].startswith("2026-12-21T14:00:00")
    assert entry["ended"].startswith("2026-12-21T14:25:00")  # конец сессии, а не момент опроса


def test_focus_early_stop_records_actual_minutes(timers) -> None:
    handle("начни помодоро", now=at(14, 0))
    reply = handle("заверши помодоро", now=at(14, 10))
    assert reply == "Фокус остановлен: прошло 10 минут. Сессия записана в историю."
    history = FocusStore().history()
    assert len(history) == 1
    entry = history[0]
    assert entry["completed"] is False
    assert entry["minutes"] == 10.0 and entry["planned_minutes"] == 25
    assert entry["seconds"] == 600
    assert "10 минут" in handle("статистика фокуса", now=at(14, 11))
    assert timers == [("timer", {"minutes": 25.0, "label": "Помодоро завершён — сделай паузу"})]


def test_focus_stop_when_nothing_is_running(timers) -> None:
    assert handle("останови фокус", now=at(14, 0)) == "Фокус сейчас не идёт — останавливать нечего."
    assert handle("заверши помодоро", now=at(14, 1)) == "Фокус сейчас не идёт — останавливать нечего."
    assert FocusStore().history() == [] and timers == []
    handle("начни помодоро", now=at(14, 2))
    handle("статус помодоро", now=at(14, 27))  # истёк → completed
    assert handle("заверши помодоро", now=at(14, 28)) == "Фокус сейчас не идёт — останавливать нечего."
    assert len(FocusStore().history()) == 1


def test_focus_double_start_does_not_restart_or_duplicate_timer(timers) -> None:
    handle("начни помодоро", now=at(14, 0))
    reply = handle("начни помодоро", now=at(14, 5))
    assert reply.startswith("Фокус уже идёт: осталось 20 мин 00 с.")
    assert "заверши помодоро" in reply
    assert len(timers) == 1
    active = FocusStore().active(at(14, 5))
    assert active is not None and active["duration_min"] == 25
    assert active["remaining_sec"] == pytest.approx(1200.0)
    # «на 15 минут» во время идущей сессии не меняет её молча
    assert handle("запусти фокус на 15 минут", now=at(14, 6)).startswith("Фокус уже идёт")
    assert len(timers) == 1 and FocusStore().active(at(14, 6))["duration_min"] == 25


def test_focus_stats_empty_and_plural_forms(timers) -> None:
    assert handle("статистика фокуса", now=at(9, 0)) == "Сегодня фокус-сессий ещё не было. Скажи «начни помодоро» — начнём!"
    assert handle("сколько я фокусировалась сегодня", now=at(9, 1)) == "Сегодня фокус-сессий ещё не было. Скажи «начни помодоро» — начнём!"
    handle("начни помодоро", now=at(9, 0))
    handle("останови фокус", now=at(9, 10))  # 10 минут, completed=False — тоже в статистике
    assert handle("статистика фокуса", now=at(9, 11)) == "Сегодня у тебя 1 сессия фокуса — 10 минут."
    handle("начни фокус на 25 минут", now=at(10, 0))
    handle("заверши фокус", now=at(10, 25))
    assert handle("сколько я фокусировалась сегодня", now=at(10, 30)) == "Сегодня у тебя 2 сессии фокуса — 35 минут."
    assert handle("итоги фокуса", now=at(10, 30)) == "Сегодня у тебя 2 сессии фокуса — 35 минут."


def test_focus_stats_ignores_other_days_and_counts_expired_once(timers) -> None:
    handle("начни помодоро", now=at(14, 0))
    first = handle("статистика фокуса", now=at(14, 30))
    assert "1 сессия фокуса — 25 минут" in first
    assert "Фокус завершён" in first  # только что истёкшая сессия — сообщаем
    second = handle("статистика фокуса", now=at(14, 31))
    assert second == "Сегодня у тебя 1 сессия фокуса — 25 минут."
    # чужая вчерашняя запись не попадает в «сегодня»
    data = json.loads(timing.FOCUS_PATH.read_text(encoding="utf-8"))
    data["history"].insert(0, {
        "started": "2026-12-20T10:00:00", "ended": "2026-12-20T10:50:00",
        "minutes": 50.0, "seconds": 3000, "planned_minutes": 50, "completed": True,
    })
    timing.FOCUS_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert handle("статистика фокуса", now=at(14, 32)) == "Сегодня у тебя 1 сессия фокуса — 25 минут."


def test_focus_store_persists_active_between_instances() -> None:
    store = FocusStore()
    started = store.start(30, at(9, 0))
    assert started["duration_min"] == 30
    other = FocusStore()
    active = other.active(at(9, 5))
    assert active is not None
    assert active["duration_min"] == 30
    assert active["remaining_sec"] == pytest.approx(1500.0)
    assert active["ends"].startswith("2026-12-21T09:30:00")
    # Новая «жизнь» процесса видит статус через handle
    assert "осталось 25 мин 00 с" in handle("статус помодоро", now=at(9, 5))
    assert other.load()["active"]["duration_min"] == 30


@pytest.mark.parametrize(
    "garbage",
    [
        "это не json {{{",
        "[]",
        '"строка"',
        '{"active": "чепуха", "history": "тоже"}',
        '{"active": {"started": "вчера", "duration_min": 25}, "history": [1, 2, "x"]}',
        '{"active": null, "history": [{"ended": "2026-12-21T10:00:00", "minutes": "abc"}]}',
    ],
)
def test_focus_broken_json_is_tolerated(timers, garbage) -> None:
    timing.FOCUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    timing.FOCUS_PATH.write_text(garbage, encoding="utf-8")
    reply = handle("статус помодоро", now=at(14, 0))
    assert reply is not None and "Фокус" in reply
    stats_reply = handle("статистика фокуса", now=at(14, 0))
    assert stats_reply is not None
    reply = handle("начни помодоро", now=at(14, 1))
    assert reply == "Фокус на 25 минут запущен. Закончится в 14:26. Ты справишься!"
    data = json.loads(timing.FOCUS_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and data["active"]["duration_min"] == 25


def test_focus_history_is_trimmed_and_bad_entries_ignored(timers) -> None:
    old = [
        {"started": "2026-12-21T08:00:00", "ended": "2026-12-21T08:01:00",
         "minutes": 1.0, "seconds": 60, "planned_minutes": 1, "completed": True}
        for _ in range(205)
    ]
    timing.FOCUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    timing.FOCUS_PATH.write_text(
        json.dumps({"version": 1, "active": None, "history": old + ["мусор", 42]}),
        encoding="utf-8",
    )
    handle("начни помодоро", now=at(14, 0))
    handle("заверши помодоро", now=at(14, 10))
    history = FocusStore().history()
    assert len(history) == timing.MAX_HISTORY == 200
    assert all(isinstance(item, dict) for item in history)
    assert history[-1]["completed"] is False and history[-1]["minutes"] == 10.0
    stats = FocusStore().stats(at(14, 11))
    assert stats["sessions"] == 200
    assert stats["minutes"] == pytest.approx(199 * 1.0 + 10.0)
    assert list(timing.FOCUS_PATH.parent.glob("*.tmp")) == []  # временных файлов не осталось


def test_focus_timer_failure_does_not_start_session(monkeypatch) -> None:
    def boom(name, args):
        raise RuntimeError("нет связи с таймером")

    monkeypatch.setattr(tools, "call", boom)
    reply = handle("начни помодоро", now=at(14, 0))
    assert isinstance(reply, str) and "Не получилось" in reply
    assert FocusStore().active(at(14, 0)) is None
    assert handle("статус помодоро", now=at(14, 1)).startswith("Фокус сейчас не идёт")


def test_focus_window_talk_is_not_hijacked() -> None:
    for phrase in ("переключи фокус на окно блокнота", "сфокусируй окно браузера", "в фокусе окно проводника", "фокусировка на задаче"):
        assert handle(phrase, now=at()) is None, phrase


def test_focus_with_real_now_still_works(timers) -> None:
    reply = handle("начни помодоро")
    assert isinstance(reply, str) and reply.startswith("Фокус на 25 минут запущен. Закончится в ")
    assert FocusStore().active() is not None


# ------------------------------------------------------------------ кухня
@pytest.mark.parametrize(
    "phrase, minutes, label",
    [
        ("поставь таймер на яйцо вкрутую", 9.0, "яйцо вкрутую"),
        ("свари яйцо всмятку", 4.0, "яйцо всмятку"),
        ("яйцо в мешочек", 6.0, "яйцо в мешочек"),
        ("поставь таймер на яйцо", 7.0, "яйцо"),
        ("свари яйцо", 7.0, "яйцо"),
        ("таймер на пасту", 8.0, "паста"),
        ("свари пасту", 8.0, "паста"),
        ("завари чай", 3.0, "чай"),
        ("таймер на чай", 3.0, "чай"),
        ("завари кофе", 4.0, "кофе"),
        ("кофе", 4.0, "кофе"),
    ],
)
def test_kitchen_presets(timers, phrase, minutes, label) -> None:
    reply = handle(phrase, now=at())
    assert isinstance(reply, str)
    assert reply.startswith(f"напомню 14:35 — {label}.")
    assert len(reply) > len(f"напомню 14:35 — {label}.")  # есть короткая подсказка
    assert timers == [("timer", {"minutes": minutes, "label": label})]


@pytest.mark.parametrize(
    "phrase, minutes, label",
    [
        ("сварить яйца вкрутую", 9.0, "яйцо вкрутую"),
        ("поставь таймер для яйца всмятку", 4.0, "яйцо всмятку"),
        ("запусти таймер на яйца в мешочек", 6.0, "яйцо в мешочек"),
        ("свари макароны", 8.0, "паста"),
        ("свари лапшу", 8.0, "паста"),
        ("хочу кофе", 4.0, "кофе"),
        ("кофе с молоком", 4.0, "кофе"),
        ("зелёный чай", 3.0, "чай"),
        ("таймер на зелёный чай", 3.0, "чай"),
        ("приготовь кофе с молоком", 4.0, "кофе"),
        ("сделай яйцо в мешочек", 6.0, "яйцо в мешочек"),
        ("включи таймер на кофе", 4.0, "кофе"),
    ],
)
def test_kitchen_synonyms_and_fillers(timers, phrase, minutes, label) -> None:
    reply = handle(phrase, now=at())
    assert isinstance(reply, str) and reply.startswith(f"напомню 14:35 — {label}.")
    assert timers == [("timer", {"minutes": minutes, "label": label})]


@pytest.mark.parametrize(
    "phrase",
    [
        "напомни через 5 минут чай",
        "напоминание через 10 минут про яйца",
        "поставь таймер на 5 минут",
        "поставь будильник на 7 утра",
        "свари суп",
        "свари пельмени",
        "я люблю кофе",
        "мы пили чай вчера",
        "расскажи про пасту",
        "завари чай через 10 минут",
        "свари яйцо и завари чай",
        "сделай уроки",
        "приготовь ужин",
        "сколько осталось до чая",
        "включи музыку",
        "яйцо в мешочек и кофе",
        "напомни про духовку через 12 минут",
    ],
)
def test_kitchen_does_not_hijack_other_phrases(phrase, timers) -> None:
    assert handle(phrase, now=at()) is None, phrase
    assert timers == []


def test_kitchen_presets_table_and_hints() -> None:
    expected = {
        "egg_soft": (4.0, "яйцо всмятку"),
        "egg_medium": (6.0, "яйцо в мешочек"),
        "egg_hard": (9.0, "яйцо вкрутую"),
        "egg": (7.0, "яйцо"),
        "pasta": (8.0, "паста"),
        "tea": (3.0, "чай"),
        "coffee": (4.0, "кофе"),
    }
    assert set(KITCHEN_PRESETS) == set(expected)
    for key, (minutes, label) in expected.items():
        preset = KITCHEN_PRESETS[key]
        assert preset["minutes"] == minutes and preset["label"] == label
        assert isinstance(preset["hint"], str) and len(preset["hint"]) > 10


def test_kitchen_timer_failure_is_friendly(monkeypatch) -> None:
    def boom(name, args):
        raise RuntimeError("таймер сломался")

    monkeypatch.setattr(tools, "call", boom)
    reply = handle("завари чай", now=at())
    assert isinstance(reply, str) and "Не получилось" in reply
    monkeypatch.setattr(tools, "call", lambda name, args: "")
    reply = handle("завари чай", now=at())
    assert isinstance(reply, str) and "Не получилось" in reply


# ------------------------------------------------------------------ дыхание
@pytest.mark.parametrize(
    "phrase",
    [
        "подыши со мной",
        "Дыхательная минутка",
        "дыхательная пауза, пожалуйста",
        "помоги успокоиться",
        "мне нужно успокоиться",
        "дыхание 4 7 8",
        "4-7-8",
        "подыши",
    ],
)
def test_breathing_default_478(phrase, timers) -> None:
    reply = handle(phrase, now=at())
    assert isinstance(reply, str)
    for piece in ("4–7–8", "четыре круга", "вдох", "на 4", "задержка на 7", "выдох ртом на 8", "Я рядом"):
        assert piece in reply, piece
    assert timers == []  # дыхание не ставит таймеров
    assert "лечит" not in reply.casefold()


@pytest.mark.parametrize(
    "phrase",
    ["дыхание квадратом", "4 4 4 4", "дыхательная пауза квадратом", "квадратное дыхание", "подыши квадратом"],
)
def test_breathing_square(phrase, timers) -> None:
    reply = handle(phrase, now=at())
    assert isinstance(reply, str)
    for piece in ("квадратом", "четыре круга", "вдох на 4", "задержка на 4", "выдох на 4", "снова задержка на 4", "Я рядом"):
        assert piece in reply, piece
    assert timers == []
    assert "лечит" not in reply.casefold()


def test_breathing_is_warm_and_has_no_medical_promises(timers) -> None:
    for phrase in ("подыши со мной", "дыхание квадратом"):
        reply = handle(phrase, now=at())
        lowered = reply.casefold()
        assert "я рядом" in lowered
        assert "если закружится голова" in lowered
        for banned in ("лечит", "излеч", "гарантир", "диагноз", "обязательно поможет"):
            assert banned not in lowered
    # дыхание не вызывает таймер вообще
    assert timers == []


@pytest.mark.parametrize(
    "phrase",
    [
        "дыхательная недостаточность",
        "у меня одышка и болит сердце, помоги успокоиться",
        "кашель и высокая температура",
        "мне тяжело дышать",
        "сколько стоит дыхательная гимнастика",
        "врач сказал делать дыхательную гимнастику",
    ],
)
def test_breathing_does_not_hijack_medical_or_other(phrase, timers) -> None:
    assert handle(phrase, now=at()) is None, phrase
    assert timers == []


def test_breathing_and_other_handlers_never_raise_when_timers_broken(monkeypatch) -> None:
    def boom(name, args):
        raise RuntimeError("нет таймера")

    monkeypatch.setattr(tools, "call", boom)
    assert isinstance(handle("подыши со мной", now=at()), str)
    assert isinstance(handle("дыхание квадратом", now=at()), str)


# ------------------------------------------------------------------ общее
def test_dispatch_order_and_cfg_argument(timers) -> None:
    # cfg может быть объектом или dict/None — на эти навыки он не влияет
    assert handle("запусти секундомер", now=at(), cfg={"city": "Москва"}) == "Секундомер запущен."
    assert handle("сколько прошло", now=at(14, 0, 7), cfg=None) == "Прошло 7 с."
    assert handle("начни помодоро", now=at(14, 0), cfg=object()).startswith("Фокус на 25 минут запущен.")
    assert handle("завари чай", now=at(14, 0), cfg={"x": 1}).startswith("напомню 14:35 — чай.")
    assert isinstance(handle("дыхательная минутка", now=at(14, 0), cfg={"x": 1}), str)


def test_same_phrase_different_handlers_do_not_collide(timers) -> None:
    # «сколько прошло» — секундомер; «сколько осталось фокуса» — помодоро;
    # «сколько осталось до чая» — не наше.
    assert handle("сколько прошло", now=at(14, 0)) == "Секундомер не запущен."
    assert handle("сколько осталось фокуса", now=at(14, 0)).startswith("Фокус сейчас не идёт")
    assert handle("сколько осталось до чая", now=at(14, 0)) is None
