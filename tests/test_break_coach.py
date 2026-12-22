"""Мия 3.5: мягкие напоминания о паузе — тесты break_coach (без сети/сна).

Время и idle всегда внедряются (now=/idle_fn=/clock=), состояние — только
во временном каталоге tmp_path.
"""
from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.brain import break_coach as bc
from app.brain.break_coach import (
    BREAK_ACK_REPLY,
    DISABLED_REPLY,
    ENABLED_REPLY,
    NO_DATA_REPLY,
    REMINDER_TEXTS,
    BreakCoach,
    format_duration,
)

ZERO = 0.0


def ts_at(hour: int = 10, minute: int = 0, *, day: int = 21, second: int = 0) -> float:
    return datetime(2026, 12, day, hour, minute, second).timestamp()


def read_state(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def state_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "break_state.json"
    monkeypatch.setattr(bc, "BREAK_STATE_PATH", path)
    return path


@pytest.fixture
def coach(state_path: Path) -> BreakCoach:
    return BreakCoach()


def run_from(
    coach: BreakCoach,
    start: float,
    minutes: int,
    *,
    idle: Any = ZERO,
    cfg: Any = None,
) -> list[tuple[int, dict[str, Any]]]:
    """Тик на start и по тику каждую минуту; вернуть (минута, напоминание)."""
    idle_fn = idle if callable(idle) else (lambda: idle)
    events: list[tuple[int, dict[str, Any]]] = []
    reminder = coach.tick(now=start, idle_fn=idle_fn, cfg=cfg)
    if reminder is not None:
        events.append((0, reminder))
    for minute in range(1, minutes + 1):
        reminder = coach.tick(now=start + minute * 60, idle_fn=idle_fn, cfg=cfg)
        if reminder is not None:
            events.append((minute, reminder))
    return events


# --------------------------------------------------------------------------- #
# константы, тональность, форматирование
# --------------------------------------------------------------------------- #


def test_soft_defaults_and_no_practical_daily_limit() -> None:
    assert bc.DEFAULT_BREAK_AFTER_MINUTES == 45
    assert bc.DEFAULT_BREAK_COOLDOWN_MINUTES == 5
    assert bc.DEFAULT_BREAK_MAX_PER_DAY == 100
    assert bc.DEFAULT_BREAK_IDLE_RESET_SECONDS == 300
    assert bc.MAX_TICK_DELTA_SECONDS == 180.0
    assert bc.QUIET_START_HOUR == 23 and bc.QUIET_END_HOUR == 7


def test_reminder_texts_are_soft_short_and_vary_by_duration() -> None:
    short = REMINDER_TEXTS["short"]
    long = REMINDER_TEXTS["long"]
    very_long = REMINDER_TEXTS["very_long"]
    night = REMINDER_TEXTS["night"]
    assert len({short, long, very_long, night}) == 4
    for text in (short, long, very_long, night):
        assert len(text) <= 220
        assert text.count(".") + text.count("?") + text.count("!") == 2
        low = text.lower()
        assert "пауз" in low or "воды" in low
        assert "должен" not in low and "засидел" not in low
        assert not any(ch in text for ch in "😀🙂😊✨💧⏰")
        assert "диагноз" not in low and "врач" not in low
    assert len(night) < len(long)
    assert len(night) < len(very_long)
    assert "поздно" in night.lower()

    assert bc._reminder_text(45 * 60) == short
    assert bc._reminder_text(69 * 60) == short
    assert bc._reminder_text(70 * 60) == long
    assert bc._reminder_text(99 * 60) == long
    assert bc._reminder_text(100 * 60) == very_long
    assert bc._reminder_text(180 * 60) == very_long


@pytest.mark.parametrize("hour", [23, 0, 2, 6])
def test_reminder_text_at_night_is_calm_and_short(hour: int) -> None:
    assert bc._reminder_text(90 * 60, hour) == REMINDER_TEXTS["night"]


@pytest.mark.parametrize("hour", [7, 12, 18, 22])
def test_reminder_text_during_day_uses_duration_variants(hour: int) -> None:
    assert bc._reminder_text(50 * 60, hour) == REMINDER_TEXTS["short"]
    assert bc._reminder_text(80 * 60, hour) == REMINDER_TEXTS["long"]
    assert bc._reminder_text(120 * 60, hour) == REMINDER_TEXTS["very_long"]


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "0 мин"),
        (20, "меньше минуты"),
        (47 * 60, "47 мин"),
        (3600, "1 ч"),
        (4800, "1 ч 20 мин"),
        (45 * 60, "45 мин"),
        (-500, "0 мин"),
        ("abc", "0 мин"),
    ],
)
def test_format_duration(seconds: Any, expected: str) -> None:
    assert format_duration(seconds) == expected


# --------------------------------------------------------------------------- #
# базовый tick: порог 45 минут, запись состояния, счётчики
# --------------------------------------------------------------------------- #


def test_first_tick_creates_state_without_reminder(coach: BreakCoach, state_path: Path) -> None:
    start = ts_at(10, 0)
    assert coach.tick(now=start, idle_fn=lambda: 0.0) is None
    state = read_state(state_path)
    assert state["day"] == "2026-12-21"
    assert state["active_seconds"] == 0.0
    assert state["active_today_seconds"] == 0.0
    assert state["last_tick_ts"] == start
    assert state["last_reminder_ts"] == 0.0
    assert state["last_break_ts"] == 0.0
    assert state["reminders_today"] == 0
    assert state["reminders_by_day"] == {}
    assert state["total_reminders"] == 0
    assert state["enabled"] is True
    assert state["interval_override_minutes"] is None


def test_44_minutes_silent_then_45th_reminds(coach: BreakCoach, state_path: Path) -> None:
    start = ts_at(10, 0)
    events = run_from(coach, start, 44)
    assert events == []
    state = read_state(state_path)
    assert state["active_seconds"] == 44 * 60
    assert state["active_today_seconds"] == 44 * 60
    assert state["total_reminders"] == 0

    reminder = coach.tick(now=start + 45 * 60, idle_fn=lambda: 0.0)
    assert reminder is not None
    assert set(reminder) == {"kind", "text", "active_minutes", "idle_seconds"}
    assert reminder["kind"] == "break"
    assert reminder["active_minutes"] == 45
    assert reminder["idle_seconds"] == 0.0
    assert reminder["text"] == REMINDER_TEXTS["short"]

    state = read_state(state_path)
    assert state["active_seconds"] == 0.0  # начался новый цикл
    assert state["active_today_seconds"] == 45 * 60  # но сегодняшний итог сохранён
    assert state["last_reminder_ts"] == start + 45 * 60
    assert state["last_tick_ts"] == start + 45 * 60
    assert state["reminders_today"] == 1
    assert state["reminders_by_day"] == {"2026-12-21": 1}
    assert state["total_reminders"] == 1


def test_second_cycle_after_another_45_minutes_and_totals(coach: BreakCoach) -> None:
    start = ts_at(10, 0)
    events = run_from(coach, start, 90)
    assert [minute for minute, _ in events] == [45, 90]
    assert [item["active_minutes"] for _, item in events] == [45, 45]
    assert all(item["text"] == REMINDER_TEXTS["short"] for _, item in events)
    state = read_state(coach.path)
    assert state["active_seconds"] == 0.0
    assert state["active_today_seconds"] == 90 * 60
    assert state["reminders_today"] == 2
    assert state["reminders_by_day"] == {"2026-12-21": 2}
    assert state["total_reminders"] == 2


def test_duration_specific_phrases_in_real_tick(coach: BreakCoach) -> None:
    start = ts_at(10, 0)
    # порог 70 минут: active_seconds перед тиком 70*60 - 60, тик добавляет 60
    state = {
        "day": "2026-12-21",
        "active_seconds": 70 * 60 - 60,
        "active_today_seconds": 70 * 60 - 60,
        "last_tick_ts": start - 60,
        "enabled": True,
    }
    coach.path.write_text(json.dumps(state), encoding="utf-8")
    reminder = coach.tick(now=start, idle_fn=lambda: 0.0)
    assert reminder is not None
    assert reminder["active_minutes"] == 70
    assert reminder["text"] == REMINDER_TEXTS["long"]

    state.update(
        {
            "active_seconds": 110 * 60 - 60,
            "active_today_seconds": 110 * 60 - 60,
            "last_tick_ts": start,
        }
    )
    coach.path.write_text(json.dumps(state), encoding="utf-8")
    reminder = coach.tick(now=start + 60, idle_fn=lambda: 0.0)
    assert reminder is not None
    assert reminder["active_minutes"] == 110
    assert reminder["text"] == REMINDER_TEXTS["very_long"]


# --------------------------------------------------------------------------- #
# cooldown, ночь, настраиваемые cfg
# --------------------------------------------------------------------------- #


def test_cooldown_five_minutes_suppresses_early_repeat(coach: BreakCoach) -> None:
    cfg = SimpleNamespace(break_after_minutes=1, break_cooldown_minutes=5)
    start = ts_at(10, 0)
    events = run_from(coach, start, 11, cfg=cfg)
    # порог 1 мин; после напоминания 5 минут cooldown: 1 → 6 → 11
    assert [minute for minute, _ in events] == [1, 6, 11]
    state = read_state(coach.path)
    assert state["total_reminders"] == 3
    assert state["reminders_today"] == 3


def test_zero_cooldown_and_hundred_per_day_limit(coach: BreakCoach) -> None:
    cfg = SimpleNamespace(
        break_after_minutes=1, break_cooldown_minutes=0, break_max_per_day=100
    )
    start = ts_at(10, 0)
    events = run_from(coach, start, 105, cfg=cfg)
    assert len(events) == 100  # дефолтный лимит 100 — практически не мешает
    assert events[0][0] == 1 and events[-1][0] == 100
    state = read_state(coach.path)
    assert state["reminders_today"] == 100
    assert state["total_reminders"] == 100
    # после исчерпания лимита в тот же день — тишина
    extra = run_from(coach, start + 105 * 60, 5, cfg=cfg)
    assert extra == []


def test_explicit_max_per_day_is_respected(coach: BreakCoach) -> None:
    cfg = SimpleNamespace(
        break_after_minutes=1, break_cooldown_minutes=0, break_max_per_day=1
    )
    events = run_from(coach, ts_at(10, 0), 3, cfg=cfg)
    assert [minute for minute, _ in events] == [1]
    # на следующий день счётчик дня начинается заново
    events = run_from(coach, ts_at(10, 0, day=22), 3, cfg=cfg)
    assert [minute for minute, _ in events] == [1]
    state = read_state(coach.path)
    assert state["total_reminders"] == 2
    assert state["reminders_by_day"] == {"2026-12-21": 1, "2026-12-22": 1}
    assert state["day"] == "2026-12-22"


@pytest.mark.parametrize(
    ("hour", "expected_night"),
    [(23, True), (0, True), (2, True), (6, True), (7, False), (22, False)],
)
def test_night_is_not_blocked_just_calmer(
    coach: BreakCoach, hour: int, expected_night: bool
) -> None:
    start = ts_at(hour, 0)
    events = run_from(coach, start, 45)
    assert [minute for minute, _ in events] == [45]
    item = events[0][1]
    if expected_night:
        assert item["text"] == REMINDER_TEXTS["night"]
    else:
        assert item["text"] == REMINDER_TEXTS["short"]
    assert item["active_minutes"] == 45
    assert read_state(coach.path)["total_reminders"] == 1


def test_night_reminders_follow_regular_cooldown_and_repeat(coach: BreakCoach) -> None:
    cfg = SimpleNamespace(break_after_minutes=1, break_cooldown_minutes=5)
    start = ts_at(23, 30)
    events = run_from(coach, start, 11, cfg=cfg)
    assert [minute for minute, _ in events] == [1, 6, 11]
    assert all(item["text"] == REMINDER_TEXTS["night"] for _, item in events)
    state = read_state(coach.path)
    assert state["total_reminders"] == 3
    assert state["reminders_today"] == 3


def test_custom_break_after_minutes_cfg(coach: BreakCoach, state_path: Path) -> None:
    cfg = SimpleNamespace(break_after_minutes=20)
    start = ts_at(12, 0)
    events = run_from(coach, start, 21, cfg=cfg)
    assert [minute for minute, _ in events] == [20]
    item = events[0][1]
    assert item["active_minutes"] == 20
    assert item["text"] == REMINDER_TEXTS["short"]


def test_cfg_none_uses_soft_defaults(coach: BreakCoach) -> None:
    events = run_from(coach, ts_at(10, 0), 45, cfg=None)
    assert [minute for minute, _ in events] == [45]


# --------------------------------------------------------------------------- #
# idle: сброс по бездействию, cap дельты, fallback без idle
# --------------------------------------------------------------------------- #


def test_idle_at_reset_threshold_resets_active_but_keeps_today_total(
    coach: BreakCoach, state_path: Path
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 20)
    assert read_state(state_path)["active_seconds"] == 20 * 60

    rest_at = start + 25 * 60
    assert coach.tick(now=rest_at, idle_fn=lambda: 300.0) is None
    state = read_state(state_path)
    assert state["active_seconds"] == 0.0
    assert state["active_today_seconds"] == 20 * 60  # отдых не отменяет сделанного
    assert state["last_break_ts"] == rest_at
    assert state["last_tick_ts"] == rest_at
    assert state["total_reminders"] == 0

    assert coach.tick(now=rest_at + 60, idle_fn=lambda: 0.0) is None
    assert read_state(state_path)["active_seconds"] == 60.0


def test_idle_below_reset_accumulates_and_large_delta_is_capped(
    coach: BreakCoach, state_path: Path
) -> None:
    start = ts_at(10, 0)
    coach.tick(now=start, idle_fn=lambda: 0.0)
    coach.tick(now=start + 90, idle_fn=lambda: 0.0)
    assert read_state(state_path)["active_seconds"] == 90.0
    # пользователь был активен (idle=0), но тик جاء بعد 8.5 минут → не больше 180 с
    coach.tick(now=start + 600, idle_fn=lambda: 0.0)
    assert read_state(state_path)["active_seconds"] == 90.0 + 180.0
    coach.tick(now=start + 630, idle_fn=lambda: 0.0)
    assert read_state(state_path)["active_seconds"] == 90.0 + 180.0 + 30.0
    assert read_state(state_path)["active_today_seconds"] == 300.0


def test_idle_299_is_still_active_and_300_resets(coach: BreakCoach, state_path: Path) -> None:
    start = ts_at(10, 0)
    coach.tick(now=start, idle_fn=lambda: 0.0)
    assert coach.tick(now=start + 299, idle_fn=lambda: 299.0) is None
    assert read_state(state_path)["active_seconds"] == 180.0  # cap на дельту
    assert read_state(state_path)["last_break_ts"] == 0.0
    assert coach.tick(now=start + 360, idle_fn=lambda: 300.0) is None
    assert read_state(state_path)["active_seconds"] == 0.0
    assert read_state(state_path)["last_break_ts"] == start + 360


def test_idle_none_fallback_accumulates_and_reminds(coach: BreakCoach, state_path: Path) -> None:
    start = ts_at(10, 0)
    events = run_from(coach, start, 45, idle=lambda: None)
    assert [minute for minute, _ in events] == [45]
    item = events[0][1]
    assert item["kind"] == "break"
    assert item["active_minutes"] == 45
    assert item["idle_seconds"] is None
    state = read_state(state_path)
    assert state["total_reminders"] == 1
    assert state["active_seconds"] == 0.0
    assert state["active_today_seconds"] == 45 * 60


def test_idle_none_large_gap_is_a_pause(coach: BreakCoach, state_path: Path) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 20, idle=lambda: None)
    assert read_state(state_path)["active_seconds"] == 20 * 60
    pause_at = start + 20 * 60 + 301
    assert coach.tick(now=pause_at, idle_fn=lambda: None) is None
    state = read_state(state_path)
    assert state["active_seconds"] == 0.0
    assert state["active_today_seconds"] == 20 * 60
    assert state["last_break_ts"] == pause_at
    assert state["last_tick_ts"] == pause_at
    assert state["total_reminders"] == 0
    assert coach.tick(now=pause_at + 60, idle_fn=lambda: None) is None
    assert read_state(state_path)["active_seconds"] == 60.0


def test_idle_none_gap_exactly_reset_threshold_is_not_pause(
    coach: BreakCoach, state_path: Path
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 10, idle=lambda: None)  # last_tick = start+600, active=600
    assert coach.tick(now=start + 600 + 300, idle_fn=lambda: None) is None
    state = read_state(state_path)
    # разрыв ровно 300 не «> reset», дельта 300 обрезана cap 180
    assert state["active_seconds"] == 600.0 + 180.0
    assert state["last_break_ts"] == 0.0


def test_idle_fn_exception_falls_back_to_delta(coach: BreakCoach, state_path: Path) -> None:
    def boom() -> float:
        raise RuntimeError("нет доступа к idle")

    start = ts_at(10, 0)
    events = run_from(coach, start, 3, idle=boom)
    assert events == []
    state = read_state(state_path)
    assert state["active_seconds"] == 3 * 60
    assert state["total_reminders"] == 0


def test_idle_fn_numeric_constant_and_coach_idle_fn(state_path: Path) -> None:
    start = ts_at(10, 0)
    # idle_fn можно передать числом
    coach = BreakCoach(clock=lambda: ts_at(10, 1))
    assert coach.tick(now=start, idle_fn=0) is None
    assert read_state(state_path)["last_break_ts"] == 0.0
    # конструкторский idle_fn используется, если в tick не передан
    coach2 = BreakCoach(clock=lambda: ts_at(10, 1), idle_fn=lambda: 999)
    assert coach2.tick(now=start) is None
    state = read_state(state_path)
    assert state["last_break_ts"] == start  # 999 >= 300 → пауза
    assert state["active_seconds"] == 0.0


# --------------------------------------------------------------------------- #
# выключатели: cfg и пользовательский override
# --------------------------------------------------------------------------- #


def test_cfg_disabled_does_not_count_or_remind(coach: BreakCoach, state_path: Path) -> None:
    start = ts_at(10, 0)
    cfg_off = SimpleNamespace(break_reminders_enabled=False)
    events = run_from(coach, start, 50, cfg=cfg_off)
    assert events == []
    state = read_state(state_path)
    assert state["active_seconds"] == 0.0
    assert state["active_today_seconds"] == 0.0
    assert state["total_reminders"] == 0
    assert state["last_tick_ts"] == start + 50 * 60
    # включили настройку — счёт начинается с этого момента без прыжка
    assert coach.tick(now=start + 51 * 60, idle_fn=lambda: 0.0, cfg=None) is None
    assert read_state(state_path)["active_seconds"] == 60.0


def test_state_disabled_via_handle_stops_counting_until_enabled(
    coach: BreakCoach, state_path: Path
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 20)
    now = start + 20 * 60
    assert coach.handle("выключи напоминания о паузе", now=now) == DISABLED_REPLY
    assert read_state(state_path)["enabled"] is False
    events = run_from(coach, now, 30)
    assert events == []
    state = read_state(state_path)
    assert state["active_seconds"] == 20 * 60  # не растёт, пока выключено
    assert state["total_reminders"] == 0

    later = now + 30 * 60
    assert coach.handle("включи напоминания о паузе", now=later) == ENABLED_REPLY
    assert read_state(state_path)["enabled"] is True
    events = run_from(coach, later, 25)
    assert [minute for minute, _ in events] == [25]  # 20+25 = 45 минут
    assert read_state(state_path)["total_reminders"] == 1


# --------------------------------------------------------------------------- #
# handle: статус, «я встал», выключатели, override
# --------------------------------------------------------------------------- #


def test_handle_status_no_data_does_not_create_file(coach: BreakCoach, state_path: Path) -> None:
    assert coach.handle("как долго я сижу?") == NO_DATA_REPLY
    assert not state_path.exists()
    assert coach.handle("сколько я уже за компьютером?") == NO_DATA_REPLY
    assert not state_path.exists()


@pytest.mark.parametrize(
    "phrase",
    [
        "как долго я сижу?",
        "Как долго я сижу за компьютером?",
        "сколько я уже за компьютером?",
        "Сколько времени я сегодня за компьютером?",
        "сколько времени я за компьютером",
    ],
)
def test_handle_status_reports_total_and_current(coach: BreakCoach, phrase: str) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 45)  # напоминание, active сброшен; всего 45 мин
    run_from(coach, start + 45 * 60, 35)  # ещё 35 мин без паузы; всего 1 ч 20 мин
    now = start + 80 * 60
    assert coach.handle(phrase, now=now) == (
        "Сегодня за компьютером примерно 1 ч 20 мин; без паузы — 35 мин. "
        "Напоминания о паузе включены."
    )


def test_handle_status_reflects_disabled_and_works_with_punctuation(
    coach: BreakCoach, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 10)
    assert coach.handle("  Скажи, пожалуйста, как долго я сижу??  ", now=start + 600) == (
        "Сегодня за компьютером примерно 10 мин; без паузы — 10 мин. "
        "Напоминания о паузе включены."
    )
    assert (
        coach.handle("Выключи, пожалуйста, напоминания о паузе.", now=start + 600)
        == DISABLED_REPLY
    )
    assert coach.handle("как долго я сижу?", now=start + 600).endswith(
        "Напоминания о паузе выключены."
    )
    assert coach.handle("не напоминай про паузу", now=start + 600) == DISABLED_REPLY
    assert coach.handle("напоминай про паузу", now=start + 600) == ENABLED_REPLY
    assert read_state(coach.path)["enabled"] is True


@pytest.mark.parametrize(
    "phrase",
    [
        "я встал",
        "Я встала!",
        "я размялся",
        "я размялась",
        "я сделал паузу",
        "я сделала паузу",
        "я сделал перерыв",
        "я сделала перерыв",
        "я вернулся",
        "я вернулась",
    ],
)
def test_handle_break_ack_resets_cycle_and_records_break(
    coach: BreakCoach, state_path: Path, phrase: str
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 20)
    now = start + 20 * 60
    assert coach.handle(phrase, now=now) == BREAK_ACK_REPLY
    state = read_state(state_path)
    assert state["active_seconds"] == 0.0
    assert state["last_break_ts"] == now
    assert state["last_tick_ts"] == now
    assert state["active_today_seconds"] == 20 * 60
    assert state["total_reminders"] == 0
    # после паузы счёт начинается заново
    assert coach.tick(now=now + 60, idle_fn=lambda: 0.0) is None
    assert read_state(state_path)["active_seconds"] == 60.0


@pytest.mark.parametrize(
    "phrase",
    [
        "я встал в 7",
        "я встал в 7 часов",
        "я сегодня встал",
        "я устал",
        "разомни глаза",
        "разомни шею",
        "разомнись",
        "как долго я сплю?",
        "поставь таймер на 30 минут",
        "какая погода",
        "напоминай про паузу каждые много минут",
    ],
)
def test_handle_does_not_intercept_foreign_phrases(
    coach: BreakCoach, state_path: Path, phrase: str
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 10)
    before = state_path.read_bytes()
    assert coach.handle(phrase, now=start + 10 * 60) is None
    assert state_path.read_bytes() == before


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("напоминай про паузу каждые 40 минут", 40),
        ("напоминай о паузе через 30 минут", 30),
        ("Напоминай мне о паузе каждые 15 минут", 15),
        ("напоминай про паузу каждые 5 минут", 10),
        ("напоминай о паузе через 999 минут", 240),
    ],
)
def test_handle_interval_override(
    coach: BreakCoach, state_path: Path, phrase: str, expected: int
) -> None:
    now = ts_at(10, 0)
    reply = coach.handle(phrase, now=now)
    assert reply is not None
    assert f"каждые {expected} " in reply
    state = read_state(state_path)
    assert state["interval_override_minutes"] == expected
    assert state["active_seconds"] == 0.0


def test_interval_override_is_used_by_tick(coach: BreakCoach, state_path: Path) -> None:
    start = ts_at(10, 0)
    assert coach.handle("напоминай про паузу каждые 30 минут", now=start) is not None
    events = run_from(coach, start, 60)
    assert [minute for minute, _ in events] == [30, 60]
    assert read_state(state_path)["total_reminders"] == 2
    assert read_state(state_path)["interval_override_minutes"] == 30


def test_enable_disable_replies_and_persist(coach: BreakCoach, state_path: Path) -> None:
    now = ts_at(10, 0)
    assert coach.handle("выключи напоминания о паузе", now=now) == DISABLED_REPLY
    assert read_state(state_path)["enabled"] is False
    assert coach.handle("не напоминай про паузу", now=now) == DISABLED_REPLY
    assert coach.handle("включи напоминания о паузе", now=now) == ENABLED_REPLY
    assert read_state(state_path)["enabled"] is True
    assert coach.handle("напоминай мне о паузе", now=now) == ENABLED_REPLY
    assert read_state(state_path)["enabled"] is True


def test_handle_never_raises_on_internal_failure(
    coach: BreakCoach, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("секретная-ошибка")

    monkeypatch.setattr(coach, "_load_locked", boom)
    assert coach.handle("я встал") is None
    assert coach.handle("как долго я сижу?") is None
    assert coach.handle(None) is None  # type: ignore[arg-type]
    assert coach.handle("") is None


# --------------------------------------------------------------------------- #
# смена дня, битый JSON, атомарность, RLock
# --------------------------------------------------------------------------- #


def test_day_change_resets_today_counters_but_keeps_history(coach: BreakCoach) -> None:
    start = ts_at(23, 40)
    run_from(coach, start, 10)  # до 23:50, active 600
    state = read_state(coach.path)
    assert state["active_seconds"] == 600.0

    after_midnight = ts_at(0, 5, day=22)
    assert coach.tick(now=after_midnight, idle_fn=lambda: 0.0) is None
    state = read_state(coach.path)
    assert state["day"] == "2026-12-22"
    assert state["active_seconds"] == 0.0
    assert state["active_today_seconds"] == 0.0
    assert state["reminders_today"] == 0
    assert state["last_tick_ts"] == after_midnight
    assert state["last_reminder_ts"] == 0.0
    assert state["total_reminders"] == 0
    assert coach.tick(now=after_midnight + 60, idle_fn=lambda: 0.0) is None
    assert read_state(coach.path)["active_seconds"] == 60.0


def test_handle_status_next_day_without_new_data_says_no_data(
    coach: BreakCoach, state_path: Path
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 10)
    assert coach.handle("как долго я сижу?", now=ts_at(9, 0, day=22)) == NO_DATA_REPLY
    state = read_state(state_path)
    assert state["day"] == "2026-12-22"
    assert state["active_seconds"] == 0.0
    assert state["active_today_seconds"] == 0.0
    assert state["last_tick_ts"] == 0.0


def test_day_change_keeps_yesterdays_reminder_history(coach: BreakCoach) -> None:
    start = ts_at(23, 0)
    cfg = SimpleNamespace(break_after_minutes=1, break_cooldown_minutes=5)
    run_from(coach, start, 1, cfg=cfg)  # 23:01 — одно ночное напоминание
    assert read_state(coach.path)["reminders_today"] == 1
    after_midnight = ts_at(0, 10, day=22)
    coach.tick(now=after_midnight, idle_fn=lambda: 0.0, cfg=cfg)
    state = read_state(coach.path)
    assert state["day"] == "2026-12-22"
    assert state["reminders_today"] == 0
    assert state["reminders_by_day"] == {"2026-12-21": 1}
    assert state["total_reminders"] == 1
    assert state["last_reminder_ts"] == start + 60  # cooldown помнит реальное время


def test_broken_json_and_garbage_state_are_tolerated(
    coach: BreakCoach, state_path: Path
) -> None:
    start = ts_at(10, 0)
    state_path.write_text("{это не json", encoding="utf-8")
    assert coach.tick(now=start, idle_fn=lambda: 0.0) is None
    state = read_state(state_path)
    assert state["day"] == "2026-12-21"
    assert state["last_tick_ts"] == start
    assert state["active_seconds"] == 0.0

    state_path.write_text("[1, 2, 3]", encoding="utf-8")
    assert coach.tick(now=start + 60, idle_fn=lambda: 0.0) is None
    assert read_state(state_path)["active_seconds"] == 0.0  # мусор → чистый старт
    assert coach.tick(now=start + 120, idle_fn=lambda: 0.0) is None
    assert read_state(state_path)["active_seconds"] == 60.0

    today = date.today().isoformat()
    state_path.write_text(
        json.dumps(
            {
                "day": "не-дата",
                "active_seconds": -100,
                "active_today_seconds": "abc",
                "last_tick_ts": "xxx",
                "enabled": "no",
                "interval_override_minutes": 999,
                "reminders_by_day": {today: 2, "bad": 5, today[:-1] + "x": 3},
                "reminders_today": 77,
                "total_reminders": -5,
            }
        ),
        encoding="utf-8",
    )
    loaded = coach.load()
    assert loaded["day"] == today
    assert loaded["active_seconds"] == 0.0
    assert loaded["active_today_seconds"] == 0.0
    assert loaded["enabled"] is True
    assert loaded["interval_override_minutes"] == 240
    assert loaded["reminders_by_day"] == {today: 2}
    assert loaded["reminders_today"] == 2
    assert loaded["total_reminders"] == 0


def test_reminders_by_day_limited_to_seven_dates(coach: BreakCoach) -> None:
    base = date(2026, 12, 1)
    by_day = {
        (base + timedelta(days=offset)).isoformat(): offset + 1 for offset in range(10)
    }
    coach.path.write_text(
        json.dumps({"day": "2026-12-21", "reminders_by_day": by_day, "total_reminders": 55}),
        encoding="utf-8",
    )
    loaded = coach.load()
    assert len(loaded["reminders_by_day"]) == 7
    assert set(loaded["reminders_by_day"]) == {
        (base + timedelta(days=offset)).isoformat() for offset in range(3, 10)
    }
    assert loaded["total_reminders"] == 55


def test_atomic_write_leaves_no_temp_files_and_state_has_no_user_text(
    coach: BreakCoach, state_path: Path
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 45)
    coach.handle("как долго я сижу?", now=start + 45 * 60)
    coach.handle("напоминай про паузу каждые 50 минут", now=start + 45 * 60)
    files = list(state_path.parent.iterdir())
    assert files == [state_path], "временные файлы не должны оставаться"
    raw = state_path.read_text(encoding="utf-8")
    state = json.loads(raw)
    allowed = {
        "version", "day", "active_seconds", "active_today_seconds", "last_tick_ts",
        "last_reminder_ts", "last_break_ts", "reminders_today", "reminders_by_day",
        "total_reminders", "enabled", "interval_override_minutes",
    }
    assert set(state) <= allowed
    assert "как долго" not in raw and "напоминай про паузу" not in raw
    assert not any(key in state for key in ("text", "question", "user_text", "last_text"))


def test_failed_os_replace_is_soft_and_cleans_temp_file(
    coach: BreakCoach, state_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = ts_at(10, 0)
    run_from(coach, start, 5)
    before = state_path.read_bytes()

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("диск недоступен")

    monkeypatch.setattr(bc.os, "replace", boom)
    # сбой записи не должен ронять цикл
    assert coach.tick(now=start + 6 * 60, idle_fn=lambda: 0.0) is None
    assert state_path.read_bytes() == before
    assert [item.name for item in state_path.parent.iterdir()] == [state_path.name]


def test_rlock_is_reentrant_and_serialises_threads(coach: BreakCoach, state_path: Path) -> None:
    rlock_type = type(threading.RLock())
    assert isinstance(coach._lock, rlock_type)
    with coach._lock:
        with coach._lock:  # RLock реентерабелен
            pass
    start = ts_at(10, 0)
    coach.tick(now=start, idle_fn=lambda: 0.0)
    results: list[str | None] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(8):
                results.append(coach.handle("как долго я сижу?", now=start + 60))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert errors == []
    assert len(results) == 64
    assert all(result and "Сегодня за компьютером" in result for result in results)
    assert json.loads(state_path.read_text(encoding="utf-8"))["day"] == "2026-12-21"


def test_module_level_tick_and_handle_use_patched_path(state_path: Path) -> None:
    start = ts_at(10, 0)
    assert bc.tick(now=start, idle_fn=lambda: 0.0) is None
    assert state_path.exists()
    assert bc.tick(now=start + 60, idle_fn=lambda: 0.0) is None
    reply = bc.handle("как долго я сижу?", now=start + 120)
    assert reply is not None and reply.startswith("Сегодня за компьютером примерно 1 мин")
    assert json.loads(state_path.read_text(encoding="utf-8"))["last_tick_ts"] == start + 60


# --------------------------------------------------------------------------- #
# idle_seconds: Windows ctypes, но без реального ввода; при сбое None
# --------------------------------------------------------------------------- #


def test_idle_seconds_non_windows_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bc.sys, "platform", "linux")
    assert bc._get_last_input_idle_ms() is None
    assert bc.idle_seconds() is None


def test_idle_seconds_converts_ms_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bc.sys, "platform", "win32")
    monkeypatch.setattr(bc, "_get_last_input_idle_ms", lambda: 12345)
    assert bc.idle_seconds() == pytest.approx(12.345)
    assert bc.idle_seconds(now=ts_at(10, 0)) == pytest.approx(12.345)

    monkeypatch.setattr(bc, "_get_last_input_idle_ms", lambda: 0)
    assert bc.idle_seconds() == 0.0

    monkeypatch.setattr(bc, "_get_last_input_idle_ms", lambda: None)
    assert bc.idle_seconds() is None

    monkeypatch.setattr(bc, "_get_last_input_idle_ms", lambda: -250)
    assert bc.idle_seconds() == 0.0

    monkeypatch.setattr(bc, "_get_last_input_idle_ms", lambda: float("nan"))
    assert bc.idle_seconds() is None

    def boom() -> int:
        raise OSError("GetLastInputInfo недоступен")

    monkeypatch.setattr(bc, "_get_last_input_idle_ms", boom)
    assert bc.idle_seconds() is None


def test_idle_seconds_uses_readonly_ctypes_structure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Проверяем логику GetLastInputInfo/GetTickCount на фейковом user32."""
    monkeypatch.setattr(bc.sys, "platform", "win32")

    class FakeInfo:
        cbSize = 0
        dwTime = 1000

    class FakeUser32:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def GetLastInputInfo(self, _ptr: Any) -> int:
            self.calls.append("GetLastInputInfo")
            return 1

        def GetTickCount(self) -> int:
            self.calls.append("GetTickCount")
            return 5000

    fake_user32 = FakeUser32()
    monkeypatch.setattr(bc, "_LASTINPUTINFO", FakeInfo)
    monkeypatch.setattr(bc.ctypes, "windll", SimpleNamespace(user32=fake_user32), raising=False)
    monkeypatch.setattr(bc.ctypes, "sizeof", lambda _obj: 8)
    monkeypatch.setattr(bc.ctypes, "byref", lambda obj: obj)
    assert bc._get_last_input_idle_ms() == 4000
    assert fake_user32.calls == ["GetLastInputInfo", "GetTickCount"]
    # только чтение: методов ввода (SendInput/keybd_event) никто не звал
    assert not hasattr(fake_user32, "SendInput")
    assert not hasattr(fake_user32, "keybd_event")


def test_idle_wraparound_is_handled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bc.sys, "platform", "win32")

    class FakeInfo:
        cbSize = 0
        dwTime = 0xFFFFFF00

    class FakeUser32:
        def GetLastInputInfo(self, _ptr: Any) -> int:
            return 1

        def GetTickCount(self) -> int:
            return 500

    monkeypatch.setattr(bc, "_LASTINPUTINFO", FakeInfo)
    monkeypatch.setattr(bc.ctypes, "windll", SimpleNamespace(user32=FakeUser32()), raising=False)
    monkeypatch.setattr(bc.ctypes, "sizeof", lambda _obj: 8)
    monkeypatch.setattr(bc.ctypes, "byref", lambda obj: obj)
    value = bc._get_last_input_idle_ms()
    assert value == ((500 - 0xFFFFFF00) & 0xFFFFFFFF)
