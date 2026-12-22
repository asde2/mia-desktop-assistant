"""Мия 3.3: companion — тон, память о привычках/настроении, тёплые ответы.

Все хранилища перенаправлены в tmp_path; now фиксированный; сеть не нужна.
"""
from __future__ import annotations

import logging
import random
import re
from datetime import datetime

import pytest

from app.brain import companion, memory, mood, personal, wellbeing
from app.brain.companion import (
    PLAYFUL_REPLY,
    THANKS_REPLIES,
    TIRED_REPLY_DAY,
    TIRED_REPLY_NIGHT,
    TIRED_REPLY_SLEEP,
    assess_tone,
    build_agent_context,
    care_snapshot,
    handle,
    memory_context,
    memory_summary,
    thanks_reply,
    tone_guidance,
)

NOON = datetime(2026, 12, 21, 12, 0)
NIGHT = datetime(2026, 12, 21, 23, 30)
_EMOJI = set("😂🤣😄😁😆😉😊🙂😀😍❤️🔥👍🎉")
_SENT_END_RE = re.compile(r"[.!?…]+(?:\s|$)")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(mood, "MOOD_PATH", tmp_path / "mood.json")
    monkeypatch.setattr(personal, "HABITS_PATH", tmp_path / "habits.json")
    monkeypatch.setattr(personal, "WATER_PATH", tmp_path / "water.json")
    monkeypatch.setattr(personal, "BIRTHDAYS_PATH", tmp_path / "birthdays.json")
    monkeypatch.setattr(wellbeing, "SLEEP_PATH", tmp_path / "sleep.json")
    monkeypatch.setattr(memory, "MEMORY_PATH", tmp_path / "memory.json")
    return tmp_path


def _sentences(text: str) -> int:
    return len(_SENT_END_RE.findall(text))


def seed_mood(items: list[tuple[str, int, str]], now: datetime = NOON) -> None:
    store = mood.MoodStore(now_fn=lambda: now)
    for day, value, word in items:
        store.set(day, value, word)


def seed_habits(mapping: dict[str, list[str]], now: datetime = NOON) -> None:
    store = personal.HabitsStore(now_fn=lambda: now.timestamp())
    for name, days in mapping.items():
        store.add(name)
        for day in days:
            store.mark_done(name, day=day)


def seed_water(ml: int, now: datetime = NOON) -> None:
    personal.WaterStore(now_fn=lambda: now.timestamp()).add_ml(ml)


def seed_sleep(bed: str, wake: str, now: datetime = NOON) -> None:
    wellbeing.SleepStore(now_fn=lambda: now).record(bed, wake)


def seed_birthdays(items: list[tuple[str, int, int, int]], now: datetime = NOON) -> None:
    store = personal.BirthdayStore(now_fn=lambda: now.timestamp())
    for name, day, month, year in items:
        store.add(name, day, month, year)


def seed_facts(items: list[dict]) -> None:
    memory.save_facts(items)


def seed_full(now: datetime = NOON) -> None:
    seed_mood([("2026-12-15", 3, "плохое"), ("2026-12-19", 8, "хорошее"),
               ("2026-12-21", 8, "хорошее")], now=now)
    seed_habits({"Зарядка": ["2026-12-20", "2026-12-21"], "Чтение": []}, now=now)
    seed_water(1500, now=now)
    seed_sleep("23:30", "7:15", now=now)
    seed_birthdays([("Аня", 26, 12, 2000), ("Папа", 21, 12, 1970),
                    ("Далеко", 10, 6, 1990)], now=now)


# ================================================================== assess_tone
def test_assess_tone_neutral_day():
    result = assess_tone("привет", now=NOON)
    assert result["tone"] == "neutral"
    assert result["is_night"] is False
    assert result["humor_allowed"] is True
    assert result["signals"] == []
    assert result["mood_today"] is None and result["mood_avg_7"] is None
    assert result["mood_low"] is False


@pytest.mark.parametrize(
    "phrase",
    [
        "я устал", "Я устала!", "очень устал", "так устала", "совсем устал",
        "нет сил", "сил нет", "я без сил", "сил больше нет", "я выгорел",
        "выгорела", "я вымотан", "вымотана", "измотан", "не выспался",
        "не выспалась", "я не выспалась", "хочу спать", "устал ждать",
        "устал(а)", "совсем нет сил",
    ],
)
def test_assess_tone_tired_signals(phrase):
    result = assess_tone(phrase, now=NOON)
    assert result["tone"] == "tired", phrase
    assert "tired" in result["signals"]
    assert result["humor_allowed"] is False


@pytest.mark.parametrize(
    "phrase",
    [
        "мне грустно", "плохо", "мне плохо", "мне тяжело", "тяжело",
        "тревожно", "мне тревожно", "я переживаю", "переживаю", "я подавлен",
        "подавлена", "я расстроен", "расстроена", "бесит", "меня бесит",
        "я не могу больше", "не могу больше", "я на пределе", "на пределе",
        "грустно", "плохо и тяжело",
    ],
)
def test_assess_tone_low_signals(phrase):
    result = assess_tone(phrase, now=NOON)
    assert result["tone"] == "low", phrase
    assert "low" in result["signals"]
    assert result["humor_allowed"] is False


@pytest.mark.parametrize(
    "phrase",
    [
        "я не устал", "я не устала", "вовсе не устала", "не очень устал",
        "не грустно", "мне не грустно", "не плохо", "мне не плохо",
        "не тревожно", "я не переживаю", "не подавлена", "не расстроен",
        "не бесит", "мне не тяжело", "не вымотана", "не на пределе",
        "не так уж плохо", "не всё плохо", "я не хочу спать", "я не без сил",
        "не грустно и не плохо", "я не очень-то устал", "я не сильно устала",
        "не то чтобы устал", "не особенно грустно", "всё не так плохо",
    ],
)
def test_assess_tone_negations_are_not_signals(phrase):
    result = assess_tone(phrase, now=NOON)
    assert result["tone"] == "neutral", phrase
    assert "tired" not in result["signals"] and "low" not in result["signals"]
    assert result["humor_allowed"] is True


def test_not_slept_is_tired_not_negation():
    for phrase in ("не выспался", "не выспалась", "я совсем не выспался", "не выспалась сегодня"):
        result = assess_tone(phrase, now=NOON)
        assert result["tone"] == "tired"
        assert "tired" in result["signals"] and "не выспался" in result["signals"]


@pytest.mark.parametrize(
    "phrase",
    [
        "ха-ха", "хаха", "ахаха", "ха-ха-ха", "ха ха", "лол", "хихи", "😂",
        "🤣", "😄", "смешно", "мне смешно", "я шучу", "это шутка", "шучу",
        "разыгрываю", "подколоть", "я тебя разыгрываю", "просто шутка", "шутка",
        "хаха, смешно",
    ],
)
def test_assess_tone_playful_signals(phrase):
    result = assess_tone(phrase, now=NOON)
    assert result["tone"] == "playful", phrase
    assert "playful" in result["signals"]
    assert result["humor_allowed"] is True


@pytest.mark.parametrize(
    "phrase",
    [
        "не смешно", "мне не смешно", "это не смешно", "не до шуток",
        "мне не до шуток", "я не шучу", "не шучу", "это не шутка",
        "не разыгрываю", "не подкалываю", "ахинея? нет",
    ],
)
def test_assess_tone_playful_negations(phrase):
    result = assess_tone(phrase, now=NOON)
    assert result["tone"] != "playful", phrase
    assert "playful" not in result["signals"]
    assert "смех" not in result["signals"] and "шутка" not in result["signals"]


def test_no_humor_negation_blocks_humor():
    result = assess_tone("мне не до шуток", now=NOON)
    assert result["tone"] == "neutral"
    assert result["humor_allowed"] is False
    assert "no_humor" in result["signals"]
    # «не смешно» и «не шучу» — просто нейтральные отрицания без сигналов
    for phrase in ("не смешно", "я не шучу", "ахинея? нет"):
        clean = assess_tone(phrase, now=NOON)
        assert clean["tone"] == "neutral" and clean["signals"] == []
        assert clean["humor_allowed"] is True


def test_priority_tired_over_playful_and_low():
    assert assess_tone("устал, но ха-ха", now=NOON)["tone"] == "tired"
    assert assess_tone("мне грустно, но это шутка", now=NOON)["tone"] == "low"
    assert assess_tone("не устал, а просто шучу", now=NOON)["tone"] == "playful"


@pytest.mark.parametrize(
    ("hour", "minute", "is_night", "humor"),
    [(22, 59, False, True), (23, 0, True, False), (0, 30, True, False),
     (3, 15, True, False), (5, 59, True, False), (6, 0, False, True), (12, 0, False, True)],
)
def test_assess_tone_night_boundaries(hour, minute, is_night, humor):
    result = assess_tone("привет", now=datetime(2026, 12, 21, hour, minute))
    assert result["is_night"] is is_night
    assert result["tone"] == "neutral"
    assert result["humor_allowed"] is humor


def test_night_playful_keeps_humor_tired_does_not():
    playful = assess_tone("ха-ха", now=NIGHT)
    assert playful["tone"] == "playful" and playful["is_night"] is True
    assert playful["humor_allowed"] is True
    tired = assess_tone("я устал", now=NIGHT)
    assert tired["tone"] == "tired" and tired["is_night"] is True
    assert tired["humor_allowed"] is False


def test_tracker_low_mood_with_neutral_text_makes_low():
    seed_mood([("2026-12-21", 2, "плохое")])
    result = assess_tone("привет", now=NOON)
    assert result["tone"] == "low"
    assert result["mood_today"] == 2
    assert result["mood_avg_7"] == 2.0
    assert result["mood_low"] is True
    assert result["humor_allowed"] is False
    assert result["signals"] == []


def test_tracker_mood_boundaries_and_only_today_matters():
    seed_mood([("2026-12-21", 3, "плохое")])
    assert assess_tone("привет", now=NOON)["tone"] == "low"
    seed_mood([("2026-12-21", 4, "так себе")])
    at_four = assess_tone("привет", now=NOON)
    assert at_four["tone"] == "neutral" and at_four["mood_low"] is False
    assert at_four["mood_today"] == 4 and at_four["mood_avg_7"] == 4.0


def test_tracker_low_yesterday_does_not_force_low_today():
    seed_mood([("2026-12-20", 1, "ужасное")])
    result = assess_tone("привет", now=NOON)
    assert result["mood_today"] is None
    assert result["mood_avg_7"] == 1.0
    assert result["mood_low"] is False
    assert result["tone"] == "neutral" and result["humor_allowed"] is True


def test_tracker_low_playful_stays_playful_and_tired_stays_tired():
    seed_mood([("2026-12-21", 2, "плохое")])
    playful = assess_tone("ха-ха", now=NOON)
    assert playful["tone"] == "playful" and playful["humor_allowed"] is True
    assert playful["mood_low"] is True and playful["mood_today"] == 2
    assert "playful" in playful["signals"]
    tired = assess_tone("я устал", now=NOON)
    assert tired["tone"] == "tired" and tired["mood_low"] is True


def test_corrupt_mood_file_is_tolerated(isolated):
    (isolated / "mood.json").write_text("{битый json", encoding="utf-8")
    result = assess_tone("привет", now=NOON)
    assert result["tone"] == "neutral"
    assert result["mood_today"] is None and result["mood_avg_7"] is None


# ================================================================= tone_guidance
def test_guidance_neutral_day_is_empty():
    assert tone_guidance("привет", now=NOON) == ""


@pytest.mark.parametrize("phrase", ["я устал", "мне грустно", "тревожно"])
def test_guidance_tired_and_low_keywords(phrase):
    text = tone_guidance(phrase, now=NOON).lower()
    for needle in ("не шути", "коротко", "тепло", "без нотаций", "диагнозов",
                   "длинных списков", "маленькую опору"):
        assert needle in text, (needle, text)
    assert 1 <= _sentences(text) <= 3


def test_guidance_playful_keywords():
    text = tone_guidance("ха-ха", now=NOON).lower()
    for needle in ("легко", "поддержать шутку", "одной фразой", "не переигрывая"):
        assert needle in text
    assert "не шути" not in text
    assert 1 <= _sentences(text) <= 3


def test_guidance_night_keywords_and_safety():
    text = tone_guidance("привет", now=NIGHT).lower()
    for needle in ("поздно", "спокойно", "коротко", "долгие задачи", "отдых"):
        assert needle in text
    assert 1 <= _sentences(text) <= 3
    for bad in ("депресс", "диагноз:", "лекарств", "терапевт"):
        assert bad not in text


def test_guidance_low_mood_tracker_adds_care_for_playful():
    seed_mood([("2026-12-21", 2, "плохое")])
    text = tone_guidance("ха-ха", now=NOON).lower()
    assert "поддержать шутку" in text and "бережн" in text
    assert 1 <= _sentences(text) <= 3
    # при нейтральном тексте тон уже low — базовая бережная инструкция
    low_text = tone_guidance("привет", now=NOON).lower()
    assert "не шути" in low_text and "маленькую опору" in low_text


def test_guidance_night_tired_combines_but_not_too_long():
    text = tone_guidance("я устал", now=NIGHT).lower()
    assert "не шути" in text and "поздно" in text
    assert 1 <= _sentences(text) <= 3


def test_guidance_night_low_tracker_returns_gentle_low_night_text():
    seed_mood([("2026-12-21", 1, "ужасное")])
    text = tone_guidance("привет", now=NIGHT).lower()
    assert "не шути" in text and "поздно" in text
    assert 1 <= _sentences(text) <= 3


# ================================================================= care_snapshot
def test_snapshot_empty_has_defaults_and_writes_nothing(isolated):
    snap = care_snapshot(now=NOON)
    assert snap["date"] == "2026-12-21"
    assert snap["mood_today"] is None and snap["mood_avg_7"] is None
    assert snap["mood_count_7"] == 0 and snap["mood_trend"] is None
    assert snap["mood"]["today"] is None and snap["mood"]["entries_7"] == []
    assert snap["habits"] == []
    assert snap["water"] is None and snap["sleep"] is None
    assert snap["birthdays_total"] == 0 and snap["birthdays_upcoming_30"] == []
    assert snap["birthdays"] == {"total": 0, "upcoming_30": []}
    assert list(isolated.iterdir()) == []


def test_snapshot_collects_mood_habits_water_sleep_birthdays():
    seed_full()
    snap = care_snapshot(now=NOON)
    assert snap["date"] == "2026-12-21"

    mood_part = snap["mood"]
    assert mood_part["today"] == 8 and mood_part["word"] == "хорошее"
    assert mood_part["avg_7"] == round((3 + 8 + 8) / 3, 2)
    assert mood_part["count_7"] == 3
    assert mood_part["trend"] == "up" and mood_part["delta"] > 0
    assert [e["value"] for e in mood_part["entries_7"]] == [3, 8, 8]
    assert [e["date"] for e in mood_part["entries_7"]] == ["2026-12-15", "2026-12-19", "2026-12-21"]
    assert snap["mood_today"] == 8 and snap["mood_avg_7"] == mood_part["avg_7"]
    assert snap["mood_count_7"] == 3 and snap["mood_trend"] == "up"

    habits = {h["name"]: h for h in snap["habits"]}
    assert set(habits) == {"Зарядка", "Чтение"}
    assert habits["Зарядка"]["done_today"] is True and habits["Зарядка"]["streak"] == 2
    assert habits["Чтение"]["done_today"] is False and habits["Чтение"]["streak"] == 0

    assert snap["water"] == {"ml": 1500, "glasses": 6, "goal_glasses": 8}
    assert snap["sleep"] == {
        "date": "2026-12-21", "bedtime": "23:30", "waketime": "07:15", "duration_hours": 7.75,
    }
    assert snap["birthdays_total"] == 3
    upcoming = snap["birthdays_upcoming_30"]
    assert [b["name"] for b in upcoming] == ["Папа", "Аня"]
    assert [b["days_left"] for b in upcoming] == [0, 5]
    assert upcoming[1]["date"] == "2026-12-26"
    assert snap["birthdays"]["total"] == 3 and snap["birthdays"]["upcoming_30"] == upcoming


def test_snapshot_habits_respect_today_argument():
    seed_habits({"Зарядка": ["2026-12-20", "2026-12-21"], "Чтение": []})
    tomorrow = care_snapshot(now=datetime(2026, 12, 22, 9, 0))
    habit = {h["name"]: h for h in tomorrow["habits"]}["Зарядка"]
    assert habit["done_today"] is False and habit["streak"] == 2
    assert tomorrow["sleep"] is None
    # сон от 21-го не считается сном на 22-е
    seed_sleep("23:30", "7:15", now=NOON)
    assert care_snapshot(now=NOON)["sleep"] is not None
    assert care_snapshot(now=datetime(2026, 12, 22, 9, 0))["sleep"] is None


def test_snapshot_trend_down_and_same():
    seed_mood([("2026-12-18", 8, ""), ("2026-12-19", 8, ""), ("2026-12-21", 2, "плохое")])
    down = care_snapshot(now=NOON)
    assert down["mood_trend"] == "down" and down["mood"]["delta"] < 0
    assert down["mood_avg_7"] == round((8 + 8 + 2) / 3, 2)


def test_snapshot_trend_same():
    seed_mood([("2026-12-19", 6, ""), ("2026-12-21", 6, "")])
    same = care_snapshot(now=NOON)
    assert same["mood_trend"] == "same"
    assert same["mood"]["delta"] == 0.0


def test_snapshot_excludes_old_and_future_mood_from_week_but_keeps_today():
    seed_mood([("2026-12-01", 10, ""), ("2026-12-21", 5, "среднее"), ("2026-12-25", 10, "")])
    snap = care_snapshot(now=NOON)
    assert snap["mood_today"] == 5
    assert snap["mood_count_7"] == 1
    assert snap["mood_avg_7"] == 5.0
    assert [e["date"] for e in snap["mood"]["entries_7"]] == ["2026-12-21"]


def test_snapshot_tolerates_corrupt_and_missing_files(isolated):
    for name in ("mood.json", "habits.json", "water.json", "birthdays.json", "sleep.json"):
        (isolated / name).write_text("{ это не json", encoding="utf-8")
    snap = care_snapshot(now=NOON)
    assert snap["mood_today"] is None and snap["habits"] == []
    assert snap["water"] is None and snap["sleep"] is None
    assert snap["birthdays_total"] == 0


def test_snapshot_is_read_only_and_does_not_touch_files():
    seed_full()
    paths = [mood.MOOD_PATH, personal.HABITS_PATH, personal.WATER_PATH, personal.BIRTHDAYS_PATH,
             wellbeing.SLEEP_PATH, memory.MEMORY_PATH]
    snapshot_before = {str(p): p.read_bytes() for p in paths if p.exists()}
    care_snapshot(now=NOON)
    memory_context(now=NOON)
    memory_summary(now=NOON)
    build_agent_context("ха-ха", now=NOON)
    handle("ха-ха", now=NOON)
    handle("что ты обо мне помнишь?", now=NOON)
    snapshot_after = {str(p): p.read_bytes() for p in paths if p.exists()}
    assert snapshot_after == snapshot_before


# ================================================================= memory_context
def test_memory_context_empty_when_no_data():
    assert memory_context(now=NOON) == ""


def test_memory_context_with_data_has_all_lines_and_limit():
    seed_full()
    ctx = memory_context(now=NOON)
    assert ctx
    assert len(ctx) <= 700
    for needle in (
        "Настроение (по записям)", "сегодня 8 из 10 — хорошее", "за 7 дней в среднем 6.3",
        "записей 3", "динамика — вверх",
        "Привычки (ты отмечал(а) по записям)", "✓ Зарядка — серия 2",
        "не отмечено: Чтение — серия 0",
        "сон — 7 ч 45 мин", "23:30–7:15",
        "вода — 6 стаканов из 8 (1500 мл)",
        "Скоро день рождения: Папа — 21 декабря (сегодня).",
    ):
        assert needle in ctx, (needle, ctx)
    assert not any(ch in ctx for ch in _EMOJI)
    assert "/config" not in ctx and "config/" not in ctx


def test_memory_context_limits_habits_to_four_and_clamps_length():
    long = "очень длинная привычка " + "а" * 60
    seed_habits({
        f"Привычка {i} {long}": [] for i in range(1, 7)
    })
    ctx = memory_context(now=NOON)
    assert ctx and len(ctx) <= 700
    assert "Привычка 1" in ctx and "Привычка 4" in ctx
    assert "Привычка 5" not in ctx and "Привычка 6" not in ctx
    assert "и ещё 2" in ctx


@pytest.mark.parametrize(
    ("entries", "fragment"),
    [
        ([("2026-12-18", 8, ""), ("2026-12-19", 8, ""), ("2026-12-21", 2, "плохое")], "динамика — вниз"),
        ([("2026-12-19", 6, ""), ("2026-12-21", 6, "")], "динамика — ровная"),
    ],
)
def test_memory_context_trend_words(entries, fragment):
    seed_mood(entries)
    assert fragment in memory_context(now=NOON)


def test_memory_context_only_mood_has_no_invented_habits():
    seed_mood([("2026-12-21", 7, "хорошее")])
    ctx = memory_context(now=NOON)
    assert "Настроение" in ctx and "Привычки" not in ctx
    assert "Вода" not in ctx and "Сон" not in ctx


# ============================================================== build_agent_context
def test_build_agent_context_empty_and_neutral():
    assert build_agent_context("", now=NOON) == ""
    assert build_agent_context("привет", now=NOON) == ""
    assert build_agent_context(None, now=NOON) == ""
    assert build_agent_context("   ", now=NOON) == ""


def test_build_agent_context_combines_memory_and_tone_without_duplication():
    seed_full()
    memory_part = memory_context(now=NOON)
    tone_part = tone_guidance("я устал", now=NOON)
    result = build_agent_context("я устал", now=NOON)
    assert memory_part in result and tone_part in result
    assert result.count(memory_part) == 1 and result.count(tone_part) == 1
    assert result == f"{memory_part}\n\n{tone_part}"
    playful_mem = build_agent_context("ха-ха", now=NOON)
    assert playful_mem == f"{memory_part}\n\n{tone_guidance('ха-ха', now=NOON)}"


def test_build_agent_context_dedupes_identical_parts(monkeypatch):
    monkeypatch.setattr(companion, "memory_context", lambda *, now=None, cfg=None: "Один блок.")
    monkeypatch.setattr(companion, "tone_guidance", lambda text, *, now=None, cfg=None: "Один блок.")
    assert build_agent_context("привет", now=NOON) == "Один блок."


# ================================================================= memory_summary
def test_memory_summary_empty_is_honest_and_suggests():
    text = memory_summary(now=NOON)
    assert text.startswith("Пока я мало о тебе знаю…")
    for needle in ("запомни, что…", "настроение", "привычк"):
        assert needle in text
    assert len(text) <= 1000
    assert "config" not in text and "tmp" not in text.lower()


def test_memory_summary_filters_secrets_and_shows_safe_facts():
    seed_facts([
        {"key": "имя", "value": "Аня"},
        {"key": "любимый напиток", "value": "какао"},
        {"key": "пароль", "value": "S3CRET-PAROL"},
        {"key": "пин-код", "value": "PIN-9999"},
        {"key": "ключ api", "value": "KEY-ABC"},
        {"key": "секрет", "value": "SEKRET-XYZ"},
        {"key": "токен", "value": "TOKEN-QQQ"},
        {"key": "номер карты", "value": "CARD-4111"},
        {"key": "паспорт", "value": "PASSPORT-777"},
        {"key": "банк", "value": "BANK-555"},
        {"key": "люблю", "value": "секретные заметки"},
    ])
    text = memory_summary(now=NOON)
    assert "Вот что я помню о тебе:" in text
    assert "имя" in text and "Аня" in text
    assert "любимый напиток" in text and "какао" in text
    low = text.casefold()
    for marker in ("парол", "пин", "ключ", "секрет", "токен", "карт", "паспорт", "банк"):
        assert marker not in low, (marker, text)
    for value in ("S3CRET-PAROL", "PIN-9999", "KEY-ABC", "SEKRET-XYZ", "TOKEN-QQQ",
                  "CARD-4111", "PASSPORT-777", "BANK-555", "секретные заметки"):
        assert value not in text
    assert len(text) <= 1000


def test_memory_summary_all_secret_facts_are_not_leaked():
    seed_facts([
        {"key": "пароль от почты", "value": "parol-123"},
        {"key": "банковская карта", "value": "4111-2222-3333-4444"},
        {"key": "секретный код", "value": "007-007"},
    ])
    text = memory_summary(now=NOON)
    assert "Пока я мало о тебе знаю…" in text
    assert "запомни, что…" in text
    for forbidden in ("parol-123", "4111-2222-3333-4444", "007-007", "парол", "банк", "секрет"):
        assert forbidden not in text.casefold()


def test_memory_summary_limits_six_facts_and_truncates_values():
    items = [{"key": "факт1", "value": "длинное " + "очень " * 60}]
    items += [{"key": f"факт{i}", "value": f"значение {i}"} for i in range(2, 9)]
    seed_facts(items)
    text = memory_summary(now=NOON)
    bullets = [line for line in text.split("\n") if line.startswith("• ")]
    assert len(bullets) == 6
    assert "факт1" in text and "факт6" in text
    assert "факт7" not in text and "факт8" not in text
    assert ("очень " * 60).strip() not in text
    assert len(text) <= 1000
    # значение в строке факта не длиннее 120 знаков (+ оформление)
    first = bullets[0]
    assert len(first.split(": ", 1)[1]) <= 120


def test_memory_summary_with_full_data():
    seed_full()
    seed_facts([{"key": "имя", "value": "Аня"}])
    text = memory_summary(now=NOON)
    for needle in (
        "Вот что я помню о тебе:", "• имя: Аня",
        "Дни рождения: всего 3; ближайший — Папа, 21 декабря (сегодня).",
        "Настроение: сегодня 8 из 10 (хорошее), за 7 дней в среднем 6.3 (записей 3).",
        "Привычки сегодня: ✓ Зарядка (серия 2); не отмечено: Чтение (серия 0).",
        "Вода: 6 стаканов из 8 (1500 мл).",
        "Сон: 7 ч 45 мин (7.75 ч) (23:30–7:15).",
    ):
        assert needle in text, (needle, text)
    assert len(text) <= 1000
    assert "config" not in text and "\\\\" not in text and "/tmp" not in text.lower()


def test_memory_summary_without_facts_but_with_mood_birthday_habits():
    seed_mood([("2026-12-21", 9, "отличное")])
    seed_habits({"Прогулка": ["2026-12-21"]})
    seed_birthdays([("Аня", 26, 12, 2000)])
    text = memory_summary(now=NOON)
    assert text.startswith("Пока я мало о тебе знаю…")
    assert "Настроение: сегодня 9 из 10 (отличное)" in text
    assert "Привычки сегодня: ✓ Прогулка (серия 1)." in text
    assert "Дни рождения: всего 1; ближайший — Аня, 26 декабря (через 5 дней)." in text
    assert "запомни, что…" in text
    assert len(text) <= 1000


def test_memory_summary_mood_only_average_without_today():
    seed_mood([("2026-12-19", 6, "нормальное"), ("2026-12-20", 8, "хорошее")])
    text = memory_summary(now=NOON)
    assert "сегодня ещё не отмечено" in text
    assert "за 7 дней в среднем 7.0 (записей 2)" in text


def test_memory_summary_clamped_to_1000_with_long_names():
    seed_habits({f"Очень длинная привычка номер {i} " + "я" * 80: [] for i in range(1, 7)})
    seed_birthdays([("Очень длинное имя " + "а" * 100, 1, 1, 2000)])
    seed_facts([{"key": f"факт{i}", "value": "з" * 300} for i in range(1, 9)])
    text = memory_summary(now=NOON)
    assert len(text) <= 1000


def test_memory_summary_corrupt_files_tolerant(isolated):
    for name in ("mood.json", "habits.json", "water.json", "birthdays.json", "sleep.json", "memory.json"):
        (isolated / name).write_text("{битый", encoding="utf-8")
    text = memory_summary(now=NOON)
    assert text.startswith("Пока я мало о тебе знаю…")
    assert len(text) <= 1000


# =================================================================== thanks_reply
def test_thanks_bank_format_and_length():
    assert 5 <= len(THANKS_REPLIES) <= 6
    for reply in THANKS_REPLIES:
        assert isinstance(reply, str) and reply.strip() and len(reply) <= 120
        assert "\n" not in reply
        assert not any(ch in reply for ch in _EMOJI)
        assert reply != "Пожалуйста! Обращайся."
    assert len(set(THANKS_REPLIES)) == len(THANKS_REPLIES)


def test_thanks_reply_uses_rng_and_is_deterministic():
    rng = random.Random(7)
    seq = [thanks_reply(rng) for _ in range(24)]
    assert all(item in THANKS_REPLIES for item in seq)
    assert len(set(seq)) >= 2
    rng_a = random.Random(11)
    rng_b = random.Random(11)
    seq_a = [thanks_reply(rng_a) for _ in range(10)]
    seq_b = [thanks_reply(rng_b) for _ in range(10)]
    assert seq_a == seq_b and all(item in THANKS_REPLIES for item in seq_a)
    assert thanks_reply(random.Random(5)) == thanks_reply(random.Random(5))


def test_thanks_reply_without_rng_and_with_broken_rng(monkeypatch):
    assert thanks_reply() in THANKS_REPLIES
    monkeypatch.setattr(companion, "RNG", random.Random(3))
    first = [thanks_reply() for _ in range(12)]
    monkeypatch.setattr(companion, "RNG", random.Random(3))
    second = [thanks_reply() for _ in range(12)]
    assert first == second and all(item in THANKS_REPLIES for item in first)

    class NoChoice:
        pass

    assert thanks_reply(NoChoice()) in THANKS_REPLIES

    class Broken:
        def choice(self, seq):
            raise RuntimeError("секретный текст")

    assert thanks_reply(Broken()) == THANKS_REPLIES[0]


# ======================================================================= handle
MEMORY_PHRASES = [
    "что ты обо мне помнишь?",
    "что помнишь обо мне?",
    "расскажи, что ты обо мне знаешь",
    "что ты знаешь о моих привычках?",
    "что ты помнишь о моих привычках и настроении?",
    "как я сегодня?",
    "покажи, что ты обо мне помнишь",
    "что ты знаешь о моём настроении?",
    "Что ты помнишь?",
    "расскажи, что ты знаешь обо мне",
    "как я сегодня себя чувствую",
]


@pytest.mark.parametrize("phrase", MEMORY_PHRASES)
def test_handle_memory_questions(phrase):
    seed_mood([("2026-12-21", 7, "хорошее")])
    seed_habits({"Зарядка": ["2026-12-21"]})
    seed_facts([{"key": "имя", "value": "Аня"}])
    reply = handle(phrase, now=NOON, cfg=object())
    assert reply == memory_summary(now=NOON)
    assert "Аня" in reply and "Настроение: сегодня 7 из 10" in reply and "✓ Зарядка" in reply


@pytest.mark.parametrize(
    "phrase",
    ["как дела?", "как ты?", "что ты умеешь?", "что ты знаешь о погоде?",
     "как моё настроение?", "кто я?", "что ты помнишь о погоде?"],
)
def test_handle_non_memory_questions_return_none(phrase):
    assert handle(phrase, now=NOON) is None


TIRED_PHRASES = [
    "я устал", "Я устала!", "очень устал", "так устала", "совсем устал",
    "нет сил", "сил нет", "я без сил", "я выгорел", "выгорела", "я вымотан",
    "вымотана", "не выспался", "не выспалась", "хочу спать", "устал ждать",
    "Устал(а) очень",
]


@pytest.mark.parametrize("phrase", TIRED_PHRASES)
def test_handle_tired_standalone_gets_warm_reply(phrase):
    reply = handle(phrase, now=NOON, cfg=object())
    assert isinstance(reply, str) and reply
    assert _sentences(reply) == 2
    low = reply.lower()
    assert "рядом" in low
    assert any(word in low for word in ("пауз", "отдых", "помолч", "подышать"))
    assert not any(ch in reply for ch in _EMOJI)
    for bad in ("диагноз", "депресс", "лекарств", "терап", "должен", "должна", "советую", "рекомендую"):
        assert bad not in low


def test_handle_tired_specific_replies_and_night():
    assert handle("я устал", now=NOON) == TIRED_REPLY_DAY
    assert handle("хочу спать", now=NOON) == TIRED_REPLY_SLEEP
    assert handle("не выспался", now=NOON) == TIRED_REPLY_SLEEP
    night_reply = handle("я устал", now=NIGHT)
    assert night_reply == TIRED_REPLY_NIGHT
    assert "поздно" in night_reply.lower() and "отдохн" in night_reply.lower()
    assert handle("хочу спать", now=NIGHT) == TIRED_REPLY_NIGHT


PLAYFUL_PHRASES = [
    "ха-ха", "хаха", "ахаха", "лол", "хихи", "😂", "🤣", "😄", "смешно",
    "я шучу", "это шутка", "шучу", "разыгрываю", "подколоть", "ха ха ха",
]


@pytest.mark.parametrize("phrase", PLAYFUL_PHRASES)
def test_handle_playful_gets_light_short_reply(phrase):
    reply = handle(phrase, now=NOON)
    assert reply == PLAYFUL_REPLY
    assert len(reply) <= 120 and _sentences(reply) == 1
    assert not any(ch in reply for ch in _EMOJI)
    assert reply.endswith("!")
    assert handle(phrase, now=NIGHT) == PLAYFUL_REPLY  # ночью игра остаётся игрой


@pytest.mark.parametrize(
    "phrase",
    ["мне грустно", "тревожно", "мне плохо", "мне тяжело", "я расстроен",
     "бесит", "я на пределе", "я не могу больше"],
)
def test_handle_low_self_talk_is_left_to_agent(phrase):
    assert handle(phrase, now=NOON) is None


@pytest.mark.parametrize(
    "phrase",
    ["я не устал", "я не устала", "не грустно", "мне не плохо", "не смешно",
     "не до шуток", "не шучу", "я не шучу", "это не шутка", "не разыгрываю",
     "я не вымотана", "не тревожно", "не устала, а просто шучу"],
)
def test_handle_negations_return_none(phrase):
    # последняя фраза — игривая, но с отрицанием усталости; локально не усталость
    if phrase == "не устала, а просто шучу":
        assert handle(phrase, now=NOON) == PLAYFUL_REPLY
    else:
        assert handle(phrase, now=NOON) is None


TASK_PHRASES = [
    "помоги, я устал", "я устала, сделай чай", "устал, надо ещё работать",
    "устал, нужно закончить", "устала, давай отдохнём", "можешь помочь, я устал",
    "я устал, расскажи сказку", "устала, покажи фото", "устал, включи музыку",
    "устал, поставь таймер", "устал, напиши письмо", "устал, открой окно",
    "устала, найди рецепт", "устал, посчитай два плюс два", "устал, переведи текст",
    "устал, убери со стола", "устал, проверь почту", "мне нужно помочь, я устал",
    "ха-ха, расскажи шутку", "лол, включи музыку", "смешно, покажи ещё",
    "я шучу, напиши стих", "устал, подскажи, что посмотреть",
    "я устал, что делать?", "почему я устал?", "устал, а что дальше?",
    "устала, как мне отдохнуть?", "ха-ха, сделай что-нибудь",
]
@pytest.mark.parametrize("phrase", TASK_PHRASES)
def test_handle_tasks_and_task_questions_return_none(phrase):
    assert handle(phrase, now=NOON) is None


@pytest.mark.parametrize(
    "phrase",
    ["спасибо", "Спасибо!", "спасибо большое", "благодарю", "пожалуйста",
     "привет", "доброе утро", "как дела?", "как ты?", "что ты умеешь?",
     "расскажи шутку", "пошути", "анекдот", "какая погода?", "включи музыку",
     "", "   ", None, 42, ["устал"], "мне грустно", "не смешно"],
)
def test_handle_foreign_and_thanks_return_none(phrase):
    assert handle(phrase, now=NOON) is None


def test_handle_memory_question_takes_priority_over_thanks_and_tone():
    seed_facts([{"key": "имя", "value": "Аня"}])
    assert handle("что ты обо мне помнишь?", now=NIGHT).startswith("Вот что я помню о тебе:")


def test_handle_never_raises_even_if_stores_or_assess_break(isolated, monkeypatch):
    # Битые файлы всех хранилищ не мешают тёплым ответам.
    for name in ("mood.json", "habits.json", "water.json", "birthdays.json", "sleep.json", "memory.json"):
        (isolated / name).write_text("{битый", encoding="utf-8")
    assert handle("я устал", now=NOON) == TIRED_REPLY_DAY
    assert handle("ха-ха", now=NOON) == PLAYFUL_REPLY
    assert handle("что ты обо мне помнишь?", now=NOON).startswith("Пока я мало")

    monkeypatch.setattr(companion, "assess_tone", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("бум")))
    assert handle("я устал", now=NOON) is None
    assert handle("ха-ха", now=NOON) is None


def test_assess_tone_and_helpers_never_raise_on_broken_stores(isolated, monkeypatch):
    class BrokenStore:
        def __init__(self, *a, **k):
            raise RuntimeError("бум")

    monkeypatch.setattr(companion.mood_mod, "MoodStore", BrokenStore)
    result = assess_tone("я устал", now=NOON)
    assert result["tone"] == "tired" and result["mood_today"] is None
    snap = care_snapshot(now=NOON)
    assert snap["mood_today"] is None and snap["habits"] == []
    assert memory_context(now=NOON) == "" or "Настроение" not in memory_context(now=NOON)
    assert isinstance(memory_summary(now=NOON), str)
    # кривой now не роняет
    assert assess_tone("привет", now="не дата")["tone"] == "neutral"
    assert assess_tone(None, now=NOON)["tone"] == "neutral"


def test_handle_does_not_log_user_text(caplog):
    marker = "секретный-маркер-54321"
    with caplog.at_level(logging.DEBUG):
        assert handle(f"я устал, {marker}", now=NOON) == TIRED_REPLY_DAY
        assert handle(f"мне грустно, {marker}", now=NOON) is None
        assert handle(f"расскажи сказку, {marker}", now=NOON) is None
        assert handle("ха-ха", now=NOON) == PLAYFUL_REPLY
    assert marker not in caplog.text
    assert marker not in repr(caplog.records)
