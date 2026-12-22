"""Мия 3.4: собственный юмор Мии — настроение, банки шуток, инициатива, команды.

Все тесты изолированы: HUMOR_PATH → tmp_path, now фиксированный, никакой сети.
"""
from __future__ import annotations

import json
import logging
import random
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.brain import fun, humor

NOON = datetime(2026, 12, 21, 12, 0)
EVENING = datetime(2026, 12, 21, 18, 0)
WARM_MORNING = datetime(2026, 12, 24, 8, 0)
CALM_MORNING = datetime(2026, 12, 22, 8, 0)
LATE_EVENING = datetime(2026, 12, 21, 22, 30)
NIGHT = datetime(2026, 12, 21, 23, 30)
NOON_TS = NOON.timestamp()
EVENING_TS = EVENING.timestamp()

_EMOJI = set("😂🤣😄😁😆😉😊🙂😀😍❤️🔥👍🎉")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    path = tmp_path / "humor.json"
    monkeypatch.setattr(humor, "HUMOR_PATH", path)
    return path


class FakeRng:
    """Заглушка RNG: random() всегда возвращает заданное число."""

    def __init__(self, value: float = 0.0):
        self.value = value
        self.calls = 0

    def random(self) -> float:
        self.calls += 1
        return self.value


def _endswith_joke(reply: str, style: str) -> bool:
    return any(reply.endswith(joke) for joke in humor.JOKE_BANKS[style])


# ================================================================== банки
def test_banks_have_ten_short_unique_jokes_with_basic_safety():
    assert humor.STYLES == ("добрый", "пошлый", "чёрный", "пошло-чёрный")
    all_jokes: list[str] = []
    # Базовая безопасность, а не «характер»: без порнографической анатомии,
    # вовлечения несовершеннолетних, призывов к самоповреждению и ненависти.
    red_lines = (
        "порн", "генитал", "вагин", "пенис", "оргазм", "анальн", "самоуби",
        "суицид", "самоповрежд", "порежь", "убей себя", "повесь", "ненавиж",
        "фашист", "нацист", "чурк", "хач", "пидор", "гомик", "несовершеннолет",
        "школьниц", "малолетк",
    )
    for style in humor.STYLES:
        bank = humor.JOKE_BANKS[style]
        assert 8 <= len(bank) <= 10 and len(bank) == 10, style
        assert len(set(bank)) == len(bank), style
        for joke in bank:
            assert isinstance(joke, str) and joke.strip() and len(joke) <= 220, joke
            assert "\n" not in joke and not any(ch in joke for ch in _EMOJI), joke
            assert re.search(r"[а-яё]", joke.casefold()), joke
            low = joke.casefold()
            for marker in red_lines:
                assert marker not in low, (style, marker, joke)
            assert not re.search(r"\bчлен[а-я]*\b", low), joke
            assert not re.search(r"\bубей\b", low), joke
        all_jokes.extend(bank)
    assert len(all_jokes) == 40 and len(set(all_jokes)) == 40
    assert humor.JOKES == tuple(all_jokes)
    assert humor.JOKE_BANKS["пошло-чёрный"] != humor.JOKE_BANKS["пошлый"]


def test_banks_are_bolder_free_style_with_mat_adult_and_dark():
    """Свободный характер: в пошлых/чёрных/смешанных банках есть мат, грязь и чернуха."""
    mat_roots = ("хуй", "хуёв", "хуев", "хуйн", "блядь", "бля", "пиздец", "пизд", "ебат", "ебал", "заеб", "нахуй")
    adult_text = "\n".join(humor.JOKE_BANKS["пошлый"]).casefold()
    dark_text = "\n".join(humor.JOKE_BANKS["чёрный"]).casefold()
    mixed_text = "\n".join(humor.JOKE_BANKS["пошло-чёрный"]).casefold()
    for text in (adult_text, dark_text, mixed_text):
        assert any(root in text for root in mat_roots)
    assert sum(1 for root in mat_roots if any(root in j.casefold() for j in humor.JOKES)) >= 4
    # пошлость: взрослые двусмысленности и грязные намёки
    for word in ("постел", "флирт", "грязн", "пошалим", "спальн", "сладк", "намёк"):
        assert word in adult_text
    # чернуха: смерть, болезни, дедлайны, бессмысленность, самоирония
    for word in ("смерт", "болезн", "дедлайн", "кладбищ", "вечност", "страховк", "налог", "поминк"):
        assert word in dark_text
    assert any(word in mixed_text for word in ("смерт", "постел", "грязн", "флирт"))
    # добрый банк остаётся мягким, без мата
    kind_text = "\n".join(humor.JOKE_BANKS["добрый"]).casefold()
    assert not any(root in kind_text for root in mat_roots)


# =============================================================== own_mood
def test_own_mood_fields_and_determinism():
    first = humor.own_mood(now=NOON)
    second = humor.own_mood(now=NOON)
    assert first == second
    assert first["mood"] == "игривое" and first["word"] == "игривое"
    assert first["label"] == "Игривое" and first["key"] == "playful"
    assert 0.0 <= first["playfulness"] <= 1.0
    assert 0.0 <= first["wildness"] <= 1.0
    assert first["is_night"] is False
    assert isinstance(first["reason"], str) and first["reason"]
    for flag in ("gentle", "adult_ok", "dark_ok"):
        assert isinstance(first[flag], bool)
    assert set(first["recent"]) >= {"sad", "tired", "calm", "playful", "warm"}
    assert first["recent_kinds"] == []


def test_own_mood_all_hours_valid():
    for day in (21, 22, 23):
        for hour in range(24):
            info = humor.own_mood(now=datetime(2026, 12, day, hour, 0))
            assert info["mood"] in humor.MOOD_NAMES, (day, hour)
            assert 0.0 <= info["playfulness"] <= 1.0
            assert 0.0 <= info["wildness"] <= 1.0
            assert info["is_night"] is (hour >= 23 or hour < 6)
            assert info["adult_ok"] is False if info["is_night"] else True
            assert info["reason"]


def test_own_mood_schedule_noon_evening_afternoon_night():
    noon = humor.own_mood(now=NOON)
    evening = humor.own_mood(now=EVENING)
    late = humor.own_mood(now=LATE_EVENING)
    night = humor.own_mood(now=NIGHT)
    assert noon["mood"] == "игривое"
    assert evening["mood"] == "озорное"
    assert evening["wildness"] > noon["wildness"] and evening["playfulness"] > noon["playfulness"]
    assert late["mood"] == "спокойное" and late["is_night"] is False
    assert night["mood"] == "ночное" and night["is_night"] is True
    assert night["playfulness"] <= 0.36 and night["wildness"] <= 0.16
    assert night["adult_ok"] is False and night["dark_ok"] is False
    assert evening["adult_ok"] is True and evening["dark_ok"] is True
    assert noon["adult_ok"] is True and noon["dark_ok"] is False


def test_own_mood_personal_date_component_is_stable_and_varies():
    warm = humor.own_mood(now=WARM_MORNING)
    calm = humor.own_mood(now=CALM_MORNING)
    assert warm["mood"] == "тёплое" and calm["mood"] == "спокойное"
    assert warm["playfulness"] != calm["playfulness"]
    signatures = {
        (info["mood"], info["playfulness"], info["wildness"])
        for day in range(20, 29)
        for info in [humor.own_mood(now=datetime(2026, 12, day, 8, 0))]
    }
    assert len(signatures) >= 3
    lane = [humor.own_mood(now=datetime(2026, 12, day, 12, 0))["playfulness"] for day in range(20, 26)]
    assert len(set(lane)) >= 2


def test_own_mood_read_only_ignores_user_mood_file(isolated, tmp_path):
    (tmp_path / "mood.json").write_text('{"days": {"2026-12-21": {"value": 1}}}', encoding="utf-8")
    before = humor.own_mood(now=NOON)
    assert before["mood"] == "игривое" and before["recent_kinds"] == []
    assert humor.own_mood_line(now=NOON)
    assert humor.agent_context(now=NOON)
    assert humor.choose_style(now=NOON, rng=random.Random(1)) == "добрый"
    assert isinstance(humor.wants_to_joke(now=NOON, rng=FakeRng(0.0)), bool)
    assert not isolated.exists()
    assert set(tmp_path.iterdir()) == {tmp_path / "mood.json"}


# ========================================================== note_interaction
def test_note_interaction_thanks_and_playful_warm_her_up():
    warm = humor.own_mood(now=WARM_MORNING)
    assert warm["mood"] == "тёплое"
    after_thanks = humor.note_interaction("thanks", now=WARM_MORNING)
    assert after_thanks["playfulness"] > warm["playfulness"]
    assert after_thanks["recent"]["warm"] > 0
    after_play = humor.note_interaction("playful", now=WARM_MORNING)
    assert after_play["playfulness"] > after_thanks["playfulness"]
    assert after_play["wildness"] > after_thanks["wildness"]
    assert after_play["mood"] == "игривое"
    assert after_play["recent_kinds"] == ["thanks", "playful"]
    state = humor.load_state()
    assert [e["kind"] for e in state["recent"]] == ["thanks", "playful"]
    assert state["last_mood"] == "игривое"
    assert state["last_interaction_ts"] == WARM_MORNING.timestamp()


def test_note_interaction_noon_boost():
    before = humor.own_mood(now=NOON)
    after = humor.note_interaction("joke_request", now=NOON)
    assert after["mood"] == "игривое"
    assert after["playfulness"] > before["playfulness"]
    assert after["wildness"] > before["wildness"]
    assert after["recent_kinds"] == ["joke_request"]
    assert humor.load_state()["recent"][-1]["kind"] == "joke_request"


@pytest.mark.parametrize(
    ("kind", "mood"),
    [
        ("sad", "серьёзное"), ("tired", "усталое"), ("calm", "спокойное"),
        ("serious", "серьёзное"), ("ignored", "спокойное"),
    ],
)
def test_note_interaction_quiet_kinds_make_her_gentle(kind, mood):
    info = humor.note_interaction(kind, now=NOON)
    assert info["mood"] == mood
    assert info["adult_ok"] is False and info["dark_ok"] is False
    assert info["playfulness"] <= 0.40 and info["wildness"] <= 0.18
    if mood in {"серьёзное", "усталое"}:
        assert info["gentle"] is True
    assert humor.load_state()["recent"][-1]["kind"] == kind
    assert humor.load_state()["last_mood"] == mood or humor.own_mood(now=NOON)["mood"] == mood


def test_note_interaction_aliases_and_unknown():
    info = humor.note_interaction("спасибо", now=NOON)
    assert humor.load_state()["recent"][-1]["kind"] == "thanks"
    assert info["recent"]["warm"] > 0
    assert humor.note_interaction("устал", now=NOON)["mood"] == "усталое"
    assert humor.load_state()["recent"][-1]["kind"] == "tired"
    info = humor.note_interaction("совсем непонятный сигнал", now=NOON)
    assert isinstance(info, dict) and info["mood"] in humor.MOOD_NAMES
    assert [e["kind"] for e in humor.load_state()["recent"]] == ["thanks", "tired"]


def test_note_interaction_recent_limit_and_atomic_files(isolated):
    for i in range(25):
        humor.note_interaction("playful", now=EVENING + timedelta(seconds=i))
    state = humor.load_state()
    assert len(state["recent"]) == 20
    assert [e["kind"] for e in state["recent"]] == ["playful"] * 20
    raw = json.loads(isolated.read_text(encoding="utf-8"))
    assert raw["version"] == 1 and len(raw["recent"]) == 20
    assert list(isolated.parent.glob(".humor.*")) == []


# ================================================================ state
def test_state_corrupt_tolerated_and_rewritten(isolated):
    isolated.write_text("{ это не json", encoding="utf-8")
    assert humor.load_state() == humor._default_state()
    assert humor.own_mood(now=NOON)["mood"] == "игривое"
    info = humor.note_interaction("playful", now=EVENING)
    assert info["mood"] == "озорное"
    raw = json.loads(isolated.read_text(encoding="utf-8"))
    assert raw["recent"][-1]["kind"] == "playful"


def test_state_wrong_types_and_sizes_are_sanitized(isolated):
    isolated.write_text(
        json.dumps({
            "version": "ой", "jokes_total": "abc", "requested_total": -5,
            "last_joke_ts": "не число", "last_spontaneous_ts": True,
            "last_joke_style": "не стиль", "last_style": 42, "last_joke_text": 99,
            "last_mood": "непонятное", "jokes_by_day": {"2026-12-21": "x", "bad": 3, "2026-12-20": 2},
            "spontaneous_by_day": [],
            "recent": [
                {"kind": "playful", "ts": 100.5}, {"kind": "bad", "ts": 1}, "thanks",
                {"kind": "joke", "ts": "ой"}, 7, {"kind": "spontaneous", "ts": 200},
                {"kind": "sad", "ts": -5},
            ],
        }),
        encoding="utf-8",
    )
    state = humor.load_state()
    assert state["jokes_total"] == 0 and state["requested_total"] == 0
    assert state["last_joke_ts"] is None and state["last_spontaneous_ts"] is None
    assert state["last_joke_style"] is None and state["last_style"] is None
    assert state["last_joke_text"] is None and state["last_mood"] is None
    assert state["jokes_by_day"] == {"2026-12-20": 2}
    assert state["spontaneous_by_day"] == {}
    kinds = [e["kind"] for e in state["recent"]]
    assert kinds == ["playful", "thanks", "spontaneous"]
    isolated.write_text("[]", encoding="utf-8")
    assert humor.load_state() == humor._default_state()


# ============================================================= choose_style
@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("добрый", "добрый"), ("пошлый", "пошлый"), ("чёрный", "чёрный"),
        ("пошло-чёрный", "пошло-чёрный"), ("с перчинкой", "пошлый"),
        ("пошло и чёрно", "пошло-чёрный"), ("по-доброму", "добрый"),
        ("мрачно", "чёрный"), ("clean", "добрый"), ("adult", "пошлый"),
        ("dark", "чёрный"), ("mixed", "пошло-чёрный"), ("18+", "пошлый"),
    ],
)
def test_choose_style_explicit_request_is_respected(requested, expected):
    assert humor.choose_style(now=EVENING, rng=random.Random(0), requested=requested) == expected


def test_choose_style_settings_fallbacks_and_no_forbidden():
    noon = SimpleNamespace(humor_adult=False)
    assert humor.choose_style(now=NOON, requested="пошлый", cfg=noon) == "добрый"
    assert humor.choose_style(now=NOON, requested="пошло-чёрный", cfg=noon) == "добрый"
    assert humor.choose_style(now=NOON, requested="чёрный", cfg=noon) == "чёрный"
    assert {humor.choose_style(now=EVENING, rng=random.Random(i), cfg=noon) for i in range(30)} <= {"добрый", "чёрный"}

    no_dark = SimpleNamespace(humor_dark=False)
    assert humor.choose_style(now=NOON, requested="чёрный", cfg=no_dark) == "добрый"
    assert humor.choose_style(now=NOON, requested="пошло-чёрный", cfg=no_dark) == "добрый"
    assert humor.choose_style(now=NOON, requested="пошлый", cfg=no_dark) == "пошлый"
    assert {humor.choose_style(now=EVENING, rng=random.Random(i), cfg=no_dark) for i in range(30)} <= {"добрый", "пошлый"}

    clean_only = SimpleNamespace(humor_adult=False, humor_dark=False)
    for style in ("добрый", "пошлый", "чёрный", "пошло-чёрный"):
        assert humor.choose_style(now=NOON, requested=style, cfg=clean_only) == "добрый"
    assert {humor.choose_style(now=EVENING, rng=random.Random(i), cfg=clean_only) for i in range(20)} == {"добрый"}
    assert humor.choose_style(now=NOON, cfg={"humor_adult": False}, requested="пошлый") == "добрый"
    # настройки по умолчанию True, даже если полей нет
    assert humor.choose_style(now=NOON, cfg=SimpleNamespace(), requested="пошлый") == "пошлый"


def test_choose_style_disabled_everywhere():
    cfg = SimpleNamespace(humor_enabled=False)
    assert humor.choose_style(now=EVENING, cfg=cfg, requested="пошлый") is None
    assert humor.choose_style(now=EVENING, cfg=cfg, rng=random.Random(1)) is None
    assert humor.choose_style(now=EVENING, cfg={"humor_enabled": "false"}, requested="добрый") is None
    assert humor.pick_joke(now=EVENING, cfg=cfg) == {}
    assert humor.joke_line(now=EVENING, cfg=cfg) is None
    assert humor.joke_line(now=EVENING, cfg=cfg, requested="пошлый", force=True) is None
    assert humor.wants_to_joke(now=EVENING, cfg=cfg, rng=FakeRng(0.0)) is False
    assert humor.maybe_spontaneous_joke(now=EVENING, cfg=cfg, rng=FakeRng(0.0)) is None
    assert humor.handle("пошути пошло", now=EVENING, cfg=cfg) == humor.NO_HUMOR_REPLY
    assert humor.handle("пошути сама", now=EVENING, cfg=cfg) == humor.NO_HUMOR_REPLY


def test_choose_style_by_mood_weights_and_night_serious():
    # игривое: добрый 0.65 / пошлый 0.35
    assert humor.choose_style(now=NOON, rng=FakeRng(0.0)) == "добрый"
    assert humor.choose_style(now=NOON, rng=FakeRng(0.999)) == "пошлый"
    # озорное: добрый .2 / пошлый .35 / чёрный .25 / пошло-чёрный .2
    assert humor.choose_style(now=EVENING, rng=FakeRng(0.10)) == "добрый"
    assert humor.choose_style(now=EVENING, rng=FakeRng(0.40)) == "пошлый"
    assert humor.choose_style(now=EVENING, rng=FakeRng(0.70)) == "чёрный"
    assert humor.choose_style(now=EVENING, rng=FakeRng(0.95)) == "пошло-чёрный"
    # спокойное/тёплое/усталое — только добрый без броска
    assert humor.choose_style(now=LATE_EVENING, rng=FakeRng(0.999)) == "добрый"
    assert humor.choose_style(now=WARM_MORNING, rng=FakeRng(0.999)) == "добрый"
    humor.note_interaction("tired", now=NOON)
    assert humor.choose_style(now=NOON, rng=random.Random(0)) == "добрый"


def test_choose_style_never_spicy_after_sad_or_tired_and_no_repeat_style():
    humor.note_interaction("tired", now=EVENING)
    for seed in range(25):
        assert humor.choose_style(now=EVENING, rng=random.Random(seed)) == "добрый"
    info = humor.own_mood(now=EVENING)
    assert info["mood"] == "усталое" and info["gentle"] is True

    # новая изоляция: грусть → серьёзное, только добрый или None
    humor.HUMOR_PATH.unlink()
    humor.note_interaction("sad", now=EVENING)
    styles = {humor.choose_style(now=EVENING, rng=random.Random(seed)) for seed in range(40)}
    assert styles <= {"добрый", None} and None in styles and "добрый" in styles
    assert humor.own_mood(now=EVENING)["mood"] == "серьёзное"

    # ночью — добрый или без шутки, никогда пошлость/чёрный
    humor.HUMOR_PATH.unlink()
    night_styles = {humor.choose_style(now=NIGHT, rng=FakeRng(i / 20)) for i in range(21)}
    assert night_styles <= {"добрый", None}
    assert "добрый" in night_styles and None in night_styles


def test_pick_joke_avoids_repeating_previous_style_if_possible():
    first = humor.pick_joke(now=EVENING, rng=random.Random(5))
    second = humor.pick_joke(now=EVENING, rng=random.Random(5))
    assert first and second
    assert first["style"] != second["style"]
    assert first["text"] != second["text"]
    assert humor.load_state()["last_style"] == second["style"]


# =============================================================== pick_joke
def test_pick_joke_shape_bank_no_text_repeat_and_counters():
    seen = []
    rng = random.Random(123)
    for _ in range(12):
        result = humor.pick_joke(now=NOON, rng=rng, style="добрый")
        assert set(result) == {"text", "style", "mood"}
        assert result["style"] == "добрый" and result["text"] in humor.JOKE_BANKS["добрый"]
        assert result["mood"] == "игривое"
        assert not seen or result["text"] != seen[-1]
        seen.append(result["text"])
    assert len(set(seen)) >= 8
    state = humor.load_state()
    assert state["jokes_total"] == 12 and state["requested_total"] == 12
    assert state["spontaneous_total"] == 0
    assert state["last_joke_text"] == seen[-1] and state["last_joke_style"] == "добрый"
    assert state["last_style"] == "добрый" and state["last_joke_ts"] == NOON_TS
    assert state["jokes_by_day"] == {"2026-12-21": 12}
    assert len(state["recent"]) == 12 and all(e["kind"] == "joke" for e in state["recent"])
    assert list(humor.HUMOR_PATH.parent.glob(".humor.*")) == []


def test_pick_joke_auto_night_and_settings():
    auto = humor.pick_joke(now=EVENING, rng=random.Random(4))
    assert auto["style"] in humor.STYLES
    assert auto["text"] in humor.JOKE_BANKS[auto["style"]]
    assert auto["mood"] == "озорное"

    # ночью: всегда тихая добрая шутка, без пошлости/чёрного; тексты не повторяются подряд
    humor.HUMOR_PATH.unlink()
    results = [humor.pick_joke(now=NIGHT, rng=random.Random(seed)) for seed in range(10)]
    assert all(r and r["style"] == "добрый" and r["text"] in humor.JOKE_BANKS["добрый"] for r in results)
    assert all(results[i]["text"] != results[i + 1]["text"] for i in range(len(results) - 1))
    assert all(r["mood"] == "ночное" for r in results)

    # серьёзное настроение после грусти: тоже только добрая, но всегда есть ответ
    humor.HUMOR_PATH.unlink()
    humor.note_interaction("sad", now=NOON)
    serious = [humor.pick_joke(now=NOON, rng=random.Random(seed)) for seed in range(10)]
    assert any(r["mood"] == "серьёзное" for r in serious)
    assert all(r and r["style"] == "добрый" and r["text"] in humor.JOKE_BANKS["добрый"] for r in serious)

    # adult=False / dark=False / оба
    humor.HUMOR_PATH.unlink()
    no_adult = humor.pick_joke(now=EVENING, requested="пошлый", cfg=SimpleNamespace(humor_adult=False), rng=random.Random(1))
    assert no_adult["style"] == "добрый" and no_adult["text"] in humor.JOKE_BANKS["добрый"]
    no_dark = humor.pick_joke(now=EVENING, requested="чёрный", cfg=SimpleNamespace(humor_dark=False), rng=random.Random(1))
    assert no_dark["style"] == "добрый"
    clean = humor.pick_joke(
        now=EVENING, requested="пошло-чёрный",
        cfg=SimpleNamespace(humor_adult=False, humor_dark=False), rng=random.Random(1),
    )
    assert clean["style"] == "добрый"
    dark_ok = humor.pick_joke(now=EVENING, requested="чёрный", cfg=SimpleNamespace(humor_adult=False), rng=random.Random(1))
    assert dark_ok["style"] == "чёрный" and dark_ok["text"] in humor.JOKE_BANKS["чёрный"]


def test_pick_joke_never_raises_on_corrupt_state(isolated):
    isolated.write_text("не json", encoding="utf-8")
    result = humor.pick_joke(now=EVENING, rng=random.Random(1))
    assert result and result["style"] in humor.STYLES
    assert json.loads(isolated.read_text(encoding="utf-8"))["jokes_total"] == 1


# ================================================================ joke_line
def test_joke_line_evening_playful_warm_and_tired():
    evening = humor.joke_line(now=EVENING, rng=random.Random(3))
    assert evening and len(evening) <= 350 and not any(ch in evening for ch in _EMOJI)
    assert evening.startswith("У меня сегодня озорное настроение — хочется пошутить с перчинкой. ")
    style = humor.load_state()["last_joke_style"]
    assert _endswith_joke(evening, style)

    noon = humor.joke_line(now=NOON, rng=random.Random(3))
    assert noon.startswith("У меня сегодня игривое настроение — лови лёгкую шутку. ")
    assert len(noon) <= 350 and _endswith_joke(noon, humor.load_state()["last_joke_style"])

    warm = humor.joke_line(now=WARM_MORNING, requested="добрый", rng=random.Random(3))
    assert warm in humor.JOKE_BANKS["добрый"]  # тёплое настроение — без преамбулы

    humor.note_interaction("tired", now=NOON)
    tired = humor.joke_line(now=NOON, rng=random.Random(2))
    assert tired.startswith("Я сегодня немного устала, так что шучу тихо и по-доброму. ")
    assert humor.load_state()["last_joke_style"] == "добрый"
    assert _endswith_joke(tired, "добрый") and len(tired) <= 350


def test_joke_line_night_force_and_explicit():
    night_lines = [humor.joke_line(now=NIGHT, rng=random.Random(seed)) for seed in range(40)]
    assert any(line is None for line in night_lines)
    assert all(line is None or line.startswith("Уже ночь, так что тихо. ") for line in night_lines)
    for line in night_lines:
        if line is not None:
            assert _endswith_joke(line, "добрый") and len(line) <= 350

    forced = humor.joke_line(now=NIGHT, rng=random.Random(1), force=True)
    assert forced and forced.startswith("Уже ночь, так что тихо. ") and _endswith_joke(forced, "добрый")

    explicit_night = humor.joke_line(now=NIGHT, requested="пошлый", rng=random.Random(1))
    assert explicit_night and explicit_night.startswith("Уже ночь, но ты просил(а) именно такой стиль. ")
    assert _endswith_joke(explicit_night, "пошлый") and humor.load_state()["last_joke_style"] == "пошлый"

    # серьёзное настроение: без force можно получить None, force даёт добрую
    humor.HUMOR_PATH.unlink()
    humor.note_interaction("sad", now=NOON)
    soft = humor.joke_line(now=NOON, rng=FakeRng(0.99))
    assert soft is None
    forced_day = humor.joke_line(now=NOON, rng=FakeRng(0.99), force=True)
    assert forced_day and forced_day.startswith("Настроение серьёзное, поэтому без лишнего. ")
    assert _endswith_joke(forced_day, "добрый")


# ============================================================ wants_to_joke
def test_wants_probability_uses_rng_and_is_read_only(isolated):
    # Свободный характер, высокие вероятности днём.
    assert humor.wants_to_joke(now=EVENING, rng=FakeRng(0.97)) is True
    assert humor.wants_to_joke(now=EVENING, rng=FakeRng(0.99)) is False
    assert humor.wants_to_joke(now=NOON, rng=FakeRng(0.91)) is True
    assert humor.wants_to_joke(now=NOON, rng=FakeRng(0.93)) is False
    assert humor.wants_to_joke(now=WARM_MORNING, rng=FakeRng(0.66)) is True
    assert humor.wants_to_joke(now=WARM_MORNING, rng=FakeRng(0.68)) is False
    assert humor.wants_to_joke(now=LATE_EVENING, rng=FakeRng(0.62)) is True
    assert humor.wants_to_joke(now=LATE_EVENING, rng=FakeRng(0.64)) is False
    # Ночью не запрещено, просто тише: 0.35–0.60.
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.35)) is True
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.53)) is True
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.55)) is False
    assert not isolated.exists()


def test_wants_range_high_for_playful_and_mischievous_day():
    for seed in range(40):
        value = (seed + 0.5) / 40
        assert humor.wants_to_joke(now=NOON, rng=FakeRng(value)) is (value < 0.9192)
        assert humor.wants_to_joke(now=EVENING, rng=FakeRng(value)) is (value < 0.98)
    assert 0.80 <= 0.9192 <= 0.98
    assert 0.50 <= 0.673 <= 0.75 and 0.50 <= 0.6285 <= 0.75


def test_wants_night_playful_or_mischievous_can_joke_with_lower_probability():
    humor.note_interaction("playful", now=NIGHT)
    playful = humor.own_mood(now=NIGHT)
    assert playful["mood"] == "игривое" and playful["is_night"] is True
    assert playful["adult_ok"] is True
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.55)) is True
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.61)) is False
    humor.note_interaction("playful", now=NIGHT)
    mischief = humor.own_mood(now=NIGHT)
    assert mischief["mood"] == "озорное" and mischief["dark_ok"] is True
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.55)) is True
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.61)) is False


def test_wants_night_gentle_and_user_context_heavy():
    # Ночь сама по себе не запрет: свежее ночное настроение может захотеть тихой шутки.
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.0)) is True
    assert humor.wants_to_joke(now=NIGHT, rng=FakeRng(0.6)) is False
    for heavy in ("я устал", "я устала", "устал ждать", "нет сил", "я без сил", "не выспался",
                  "хочу спать", "мне грустно", "тревожно", "мне плохо", "бесит", "я не могу больше",
                  "не до шуток", "мне не до шуток", "без шуток", "не шути", "хватит шутить",
                  "серьёзно", "у меня серьёзный разговор", "нет настроения", "не до юмора"):
        assert humor.wants_to_joke(now=EVENING, rng=FakeRng(0.0), user_context=heavy) is False, heavy
    for light in ("", "привет", "как дела?", "я не устал, пошути", "мне не грустно",
                  "не серьёзно, а смешно", "что нового?"):
        assert humor.wants_to_joke(now=EVENING, rng=FakeRng(0.0), user_context=light) is True, light
    humor.note_interaction("sad", now=EVENING)
    assert humor.wants_to_joke(now=EVENING, rng=FakeRng(0.0)) is False


def test_wants_cooldown_and_max_per_day_config():
    # По умолчанию ограничений нет: cooldown 0, лимит 0 = без лимита.
    assert humor.DEFAULT_SPONTANEOUS_MIN_MINUTES == 0.0
    assert humor.DEFAULT_SPONTANEOUS_MAX_PER_DAY == 0
    humor.save_state({**humor._default_state(), "last_spontaneous_ts": EVENING_TS})
    assert humor.wants_to_joke(now=EVENING, rng=FakeRng(0.0)) is True
    assert humor.wants_to_joke(now=EVENING + timedelta(seconds=1), rng=FakeRng(0.0)) is True
    humor.save_state({**humor._default_state(), "spontaneous_by_day": {"2026-12-21": 1000}})
    assert humor.wants_to_joke(now=EVENING, rng=FakeRng(0.0)) is True
    # Если root всё же включит cooldown/лимит — они работают строго.
    humor.save_state({**humor._default_state(), "last_spontaneous_ts": EVENING_TS})
    custom = SimpleNamespace(humor_spontaneous_min_minutes=5)
    assert humor.wants_to_joke(now=EVENING + timedelta(minutes=4), cfg=custom, rng=FakeRng(0.0)) is False
    assert humor.wants_to_joke(now=EVENING + timedelta(minutes=6), cfg=custom, rng=FakeRng(0.0)) is True
    alias_cfg = SimpleNamespace(humor_cooldown_minutes=10)
    assert humor.wants_to_joke(now=EVENING + timedelta(minutes=9), cfg=alias_cfg, rng=FakeRng(0.0)) is False

    day = "2026-12-21"
    humor.save_state({**humor._default_state(), "spontaneous_by_day": {day: 9}})
    cfg2 = SimpleNamespace(humor_spontaneous_min_minutes=0, humor_spontaneous_max_per_day=2)
    humor.save_state({**humor._default_state(), "spontaneous_by_day": {day: 2}})
    assert humor.wants_to_joke(now=EVENING, cfg=cfg2, rng=FakeRng(0.0)) is False
    humor.save_state({**humor._default_state(), "spontaneous_by_day": {day: 1}})
    assert humor.wants_to_joke(now=EVENING, cfg=cfg2, rng=FakeRng(0.0)) is True
    cfg_alias = SimpleNamespace(humor_max_per_day=1)
    humor.save_state({**humor._default_state(), "spontaneous_by_day": {day: 1}})
    assert humor.wants_to_joke(now=EVENING, cfg=cfg_alias, rng=FakeRng(0.0)) is False
    cfg_zero = SimpleNamespace(humor_spontaneous_max_per_day=0)
    humor.save_state({**humor._default_state(), "spontaneous_by_day": {day: 999}})
    assert humor.wants_to_joke(now=EVENING, cfg=cfg_zero, rng=FakeRng(0.0)) is True


# ==================================================== maybe_spontaneous_joke
def test_maybe_spontaneous_returns_and_records_state(isolated):
    result = humor.maybe_spontaneous_joke(now=EVENING, rng=FakeRng(0.0))
    assert result and set(result) == {"text", "style", "mood", "line"}
    assert result["style"] in humor.STYLES
    assert result["text"] in humor.JOKE_BANKS[result["style"]]
    assert result["mood"] == "озорное"
    assert result["line"].endswith(result["text"]) and len(result["line"]) <= 350
    assert result["line"].startswith("У меня сегодня озорное настроение — хочется пошутить с перчинкой. ")
    state = humor.load_state()
    assert state["last_spontaneous_ts"] == EVENING_TS
    assert state["spontaneous_total"] == 1 and state["requested_total"] == 0 and state["jokes_total"] == 1
    assert state["spontaneous_by_day"] == {"2026-12-21": 1}
    assert state["last_joke_ts"] == EVENING_TS and state["last_joke_style"] == result["style"]
    assert state["last_joke_text"] == result["text"] and state["last_style"] == result["style"]
    assert state["recent"][-1]["kind"] == "spontaneous"
    assert list(isolated.parent.glob(".humor.*")) == []

    # По умолчанию cooldown/лимита нет: можно шутить хоть сразу снова.
    again = humor.maybe_spontaneous_joke(now=EVENING + timedelta(seconds=1), rng=FakeRng(0.0))
    assert again and again["text"] != result["text"]
    state = humor.load_state()
    assert state["last_spontaneous_ts"] == (EVENING + timedelta(seconds=1)).timestamp()
    assert state["spontaneous_by_day"] == {"2026-12-21": 2}
    assert state["spontaneous_total"] == 2


def test_maybe_spontaneous_night_allowed_and_none_cases_no_writes(isolated):
    # Ночью не запрещено: тихая добрая шутка возможна.
    night_joke = humor.maybe_spontaneous_joke(now=NIGHT, rng=FakeRng(0.0))
    assert night_joke and night_joke["style"] == "добрый" and night_joke["mood"] == "ночное"
    assert night_joke["line"].startswith("Уже ночь, так что тихо. ")
    assert humor.load_state()["last_spontaneous_ts"] == NIGHT.timestamp()

    humor.HUMOR_PATH.unlink()
    assert humor.maybe_spontaneous_joke(now=EVENING, rng=FakeRng(0.999)) is None
    assert humor.maybe_spontaneous_joke(now=EVENING, rng=FakeRng(0.0), user_context="я устал") is None
    assert not isolated.exists()
    humor.note_interaction("sad", now=EVENING)
    before = isolated.read_bytes()
    assert humor.maybe_spontaneous_joke(now=EVENING, rng=FakeRng(0.0)) is None
    assert isolated.read_bytes() == before


def test_maybe_spontaneous_custom_cooldown_and_limit_still_strict(isolated):
    cfg = SimpleNamespace(humor_spontaneous_min_minutes=5, humor_spontaneous_max_per_day=2)
    first = humor.maybe_spontaneous_joke(now=EVENING, cfg=cfg, rng=FakeRng(0.0))
    assert first
    snapshot = isolated.read_bytes()
    assert humor.maybe_spontaneous_joke(now=EVENING + timedelta(minutes=1), cfg=cfg, rng=FakeRng(0.0)) is None
    assert humor.maybe_spontaneous_joke(now=EVENING + timedelta(minutes=4), cfg=cfg, rng=FakeRng(0.0)) is None
    assert isolated.read_bytes() == snapshot
    second = humor.maybe_spontaneous_joke(now=EVENING + timedelta(minutes=5), cfg=cfg, rng=FakeRng(0.0))
    assert second and second["text"] != first["text"]
    assert humor.maybe_spontaneous_joke(now=EVENING + timedelta(minutes=10), cfg=cfg, rng=FakeRng(0.0)) is None
    assert humor.load_state()["spontaneous_by_day"] == {"2026-12-21": 2}


def test_maybe_spontaneous_max_per_day_and_corrupt_state(isolated):
    cfg = SimpleNamespace(humor_spontaneous_min_minutes=0, humor_spontaneous_max_per_day=2)
    first = humor.maybe_spontaneous_joke(now=EVENING, cfg=cfg, rng=FakeRng(0.0))
    second = humor.maybe_spontaneous_joke(now=EVENING + timedelta(minutes=1), cfg=cfg, rng=FakeRng(0.0))
    third = humor.maybe_spontaneous_joke(now=EVENING + timedelta(minutes=2), cfg=cfg, rng=FakeRng(0.0))
    assert first and second and third is None
    assert humor.load_state()["spontaneous_by_day"] == {"2026-12-21": 2}
    assert humor.load_state()["spontaneous_total"] == 2

    isolated.write_text("{битый", encoding="utf-8")
    recovered = humor.maybe_spontaneous_joke(now=EVENING, rng=FakeRng(0.0))
    assert recovered and recovered["style"] in humor.STYLES
    assert json.loads(isolated.read_text(encoding="utf-8"))["spontaneous_total"] == 1


# =================================================================== handle
@pytest.mark.parametrize(
    "phrase",
    [
        "какое у тебя настроение?", "как ты себя чувствуешь?", "как твоё настроение?",
        "какое у Мии настроение?", "Как у тебя настроение", "какое сейчас у тебя настроение?",
        "как твое настроение", "как у Мии настроение?", "как ты сейчас себя чувствуешь?",
        "как у тебя сейчас настроение?", "какое у тебя самочувствие?",
    ],
)
def test_handle_mood_questions_answer_and_do_not_write(phrase, isolated):
    reply = humor.handle(phrase, now=NOON)
    assert reply == humor.own_mood_line(now=NOON)
    assert "игривое" in reply
    assert not isolated.exists()


@pytest.mark.parametrize(
    "phrase",
    [
        "что у тебя на душе?", "что у тебя сегодня на душе?", "запиши, что у тебя на душе",
        "как моё настроение?", "какое у меня настроение?", "как я себя чувствую?",
        "что ты чувствуешь?", "твой дневник", "покажи дневник", "покажи свой дневник",
        "что у меня на душе?",
    ],
)
def test_handle_does_not_intercept_diary_or_user_mood(phrase):
    assert humor.handle(phrase, now=NOON) is None


def test_fun_still_owns_plain_jokes_and_does_not_take_auto_requests():
    assert fun.handle("пошути", now=NOON) is not None
    assert fun.handle("расскажи шутку", now=NOON) is not None
    assert fun.handle("анекдот", now=NOON) is not None
    for phrase in ("пошути сама", "пошути по своему желанию", "пошути по настроению", "пошути как хочешь"):
        assert fun.handle(phrase, now=NOON) is None
        assert humor.handle(phrase, now=EVENING, rng=random.Random(1)) is not None


@pytest.mark.parametrize(
    "phrase",
    [
        "пошути", "расскажи шутку", "анекдот", "пошути мне", "давай пошути",
        "рассмеши меня", "пожалуйста, пошути", "как дела?", "привет", "спасибо",
        "мне грустно", "какая погода?", "", "   ", None, 42, ["пошути"],
    ],
)
def test_handle_foreign_and_plain_joke_requests_are_none(phrase):
    assert humor.handle(phrase, now=NOON) is None


@pytest.mark.parametrize(
    ("phrase", "style"),
    [
        ("пошути пошло", "пошлый"), ("пошути с перчинкой", "пошлый"),
        ("расскажи пошлую шутку", "пошлый"), ("пошути 18+", "пошлый"),
        ("пошути чёрно", "чёрный"), ("пошути черно", "чёрный"),
        ("чёрная шутка", "чёрный"), ("расскажи мрачную шутку", "чёрный"),
        ("пошути пошло и чёрно", "пошло-чёрный"), ("расскажи пошлую чёрную шутку", "пошло-чёрный"),
        ("пошути по-доброму", "добрый"), ("добрую шутку", "добрый"),
        ("расскажи добрую шутку", "добрый"), ("Мия, пошути пошло, пожалуйста", "пошлый"),
        ("пошути без пошлости", "добрый"),
    ],
)
def test_handle_explicit_style_commands(phrase, style, isolated):
    reply = humor.handle(phrase, now=EVENING, rng=random.Random(7))
    assert isinstance(reply, str) and reply and len(reply) <= 350
    assert _endswith_joke(reply, style), (phrase, style, reply)
    assert humor.load_state()["last_joke_style"] == style
    assert not any(ch in reply for ch in _EMOJI)


def test_handle_explicit_soft_fallback_when_style_disallowed():
    no_adult = SimpleNamespace(humor_adult=False)
    reply = humor.handle("пошути пошло", now=EVENING, cfg=no_adult, rng=random.Random(3))
    assert _endswith_joke(reply, "добрый")
    assert humor.load_state()["last_joke_style"] == "добрый"
    reply = humor.handle("пошути пошло и чёрно", now=EVENING, cfg=no_adult, rng=random.Random(3))
    assert _endswith_joke(reply, "добрый")

    no_dark = SimpleNamespace(humor_dark=False)
    reply = humor.handle("пошути чёрно", now=EVENING, cfg=no_dark, rng=random.Random(3))
    assert _endswith_joke(reply, "добрый")
    reply = humor.handle("пошути пошло и чёрно", now=EVENING, cfg=no_dark, rng=random.Random(3))
    assert _endswith_joke(reply, "добрый")
    reply = humor.handle("пошути пошло", now=EVENING, cfg=no_dark, rng=random.Random(3))
    assert _endswith_joke(reply, "пошлый")

    clean_only = SimpleNamespace(humor_adult=False, humor_dark=False)
    for phrase in ("пошути пошло", "пошути чёрно", "пошути пошло и чёрно", "пошути по-доброму"):
        reply = humor.handle(phrase, now=EVENING, cfg=clean_only, rng=random.Random(4))
        assert _endswith_joke(reply, "добрый"), phrase
        assert humor.load_state()["last_joke_style"] == "добрый"


@pytest.mark.parametrize(
    "phrase",
    [
        "пошути сама", "пошути по своему желанию", "пошути по настроению",
        "пошути как хочешь", "пошути как тебе хочется", "расскажи шутку сама",
        "пошути по своему усмотрению", "пошути сама, пожалуйста",
        "пошути что-нибудь", "пошути от себя",
    ],
)
def test_handle_auto_requests(phrase):
    reply = humor.handle(phrase, now=EVENING, rng=random.Random(4))
    assert isinstance(reply, str) and reply != humor.NOT_IN_MOOD_REPLY
    assert len(reply) <= 350
    style = humor.load_state()["last_joke_style"]
    assert _endswith_joke(reply, style)
    assert style in humor.STYLES


def test_handle_auto_respects_settings_and_mood():
    clean_only = SimpleNamespace(humor_adult=False, humor_dark=False)
    reply = humor.handle("пошути сама", now=EVENING, cfg=clean_only, rng=random.Random(5))
    assert _endswith_joke(reply, "добрый") and humor.load_state()["last_style"] == "добрый"

    no_adult = SimpleNamespace(humor_adult=False)
    style = humor.load_state()["last_joke_style"]
    reply = humor.handle("пошути по настроению", now=EVENING, cfg=no_adult, rng=random.Random(5))
    style = humor.load_state()["last_joke_style"]
    assert style in {"добрый", "чёрный"} and _endswith_joke(reply, style)

    # усталое/серьёзное: только добрый, честный отказ для «не до шуток»
    humor.HUMOR_PATH.unlink()
    humor.note_interaction("tired", now=EVENING)
    reply = humor.handle("пошути сама", now=EVENING, rng=random.Random(2))
    assert reply and _endswith_joke(reply, "добрый")
    assert humor.load_state()["last_joke_style"] == "добрый"

    humor.HUMOR_PATH.unlink()
    humor.note_interaction("sad", now=NOON)
    replies = [humor.handle("пошути сама", now=NOON, rng=random.Random(seed)) for seed in range(20)]
    assert all(r == humor.NOT_IN_MOOD_REPLY for r in replies)
    assert humor.load_state().get("last_style") in {None, "добрый"}


def test_handle_auto_night_quiet_joke_or_honest_refusal(isolated):
    # Нет жёсткого запрета: при желании (rng) ночью — тихая добрая шутка.
    quiet = humor.handle("пошути сама", now=NIGHT, rng=FakeRng(0.0))
    assert quiet.startswith("Уже ночь, так что тихо. ") and _endswith_joke(quiet, "добрый")
    assert humor.load_state()["last_joke_style"] == "добрый"
    isolated.unlink()
    refusal = humor.handle("пошути сама", now=NIGHT, rng=FakeRng(0.99))
    assert refusal == humor.NOT_IN_MOOD_REPLY
    assert "Сейчас мне не до шуток" in refusal
    assert not isolated.exists()


def test_handle_auto_night_playful_can_be_spicy_or_dark():
    humor.note_interaction("playful", now=NIGHT)
    humor.note_interaction("playful", now=NIGHT)
    info = humor.own_mood(now=NIGHT)
    assert info["mood"] == "озорное" and info["is_night"] is True
    for seed, expected in ((2, "добрый"), (5, "пошлый"), (8, "чёрный"), (9, "пошло-чёрный")):
        # rng используется и на выбор стиля, и на выбор шутки; проверяем допустимость стиля.
        reply = humor.handle("пошути сама", now=NIGHT, rng=random.Random(seed))
        assert reply and len(reply) <= 350
        style = humor.load_state()["last_joke_style"]
        assert style in humor.STYLES and _endswith_joke(reply, style)
        state = humor.load_state()
        assert state["last_joke_style"] == style
    styles_seen = set()
    for seed in range(25):
        humor.HUMOR_PATH.unlink()
        humor.note_interaction("playful", now=NIGHT)
        humor.note_interaction("playful", now=NIGHT)
        reply = humor.handle("пошути сама", now=NIGHT, rng=random.Random(seed))
        styles_seen.add(humor.load_state().get("last_joke_style"))
        assert reply and _endswith_joke(reply, humor.load_state()["last_joke_style"])
    assert {"добрый", "пошлый", "чёрный"} <= styles_seen


def test_handle_auto_serious_controlled_rng_returns_honest_refusal():
    humor.note_interaction("sad", now=NOON)
    assert humor.handle("пошути сама", now=NOON, rng=FakeRng(0.99)) == humor.NOT_IN_MOOD_REPLY
    assert humor.handle("пошути сама", now=NIGHT, rng=FakeRng(0.99)) == humor.NOT_IN_MOOD_REPLY


def test_handle_never_raises_and_survives_broken_storage(isolated, monkeypatch):
    isolated.write_text("{битый", encoding="utf-8")
    assert humor.handle("какое у тебя настроение?", now=NOON) == humor.own_mood_line(now=NOON)
    reply = humor.handle("пошути пошло", now=NOON, rng=random.Random(1))
    assert reply and _endswith_joke(reply, "пошлый")
    assert json.loads(isolated.read_text(encoding="utf-8"))["last_joke_style"] == "пошлый"
    assert humor.handle("что у тебя на душе?", now=NOON) is None

    monkeypatch.setattr(humor, "_select_joke", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("бум")))
    assert humor.handle("пошути пошло", now=NOON) == humor.NO_HUMOR_REPLY
    assert humor.handle("пошути сама", now=NOON) == humor.NOT_IN_MOOD_REPLY
    assert humor.handle("какое у тебя настроение?", now=NOON) == humor.own_mood_line(now=NOON)

    monkeypatch.undo()
    directory = isolated.parent / "state_dir"
    directory.mkdir()
    monkeypatch.setattr(humor, "HUMOR_PATH", directory)
    reply = humor.handle("пошути по-доброму", now=NOON, rng=random.Random(1))
    assert reply and _endswith_joke(reply, "добрый")


def test_handle_does_not_log_or_store_user_text(isolated, caplog):
    marker = "секрет-маркер-777"
    with caplog.at_level(logging.DEBUG):
        reply = humor.handle(f"пошути пошло, {marker}", now=EVENING, rng=random.Random(2))
        assert reply and _endswith_joke(reply, "пошлый")
        assert humor.handle(f"расскажи шутку {marker}", now=EVENING) is None
        assert humor.handle(f"какое у тебя настроение, {marker}", now=EVENING) is None
        assert humor.note_interaction("playful", now=EVENING)
    assert marker not in caplog.text and marker not in repr(caplog.records)
    assert marker not in isolated.read_text(encoding="utf-8")
    assert marker not in reply


# ======================================================= own_mood_line / context
def test_own_mood_line_default_evening_exact_and_no_emoji():
    line = humor.own_mood_line(now=EVENING)
    assert line == "У меня сегодня озорное настроение — хочется пошутить с перчинкой."
    assert not any(ch in line for ch in _EMOJI) and line.endswith(".")


@pytest.mark.parametrize(
    ("kind", "now", "expected"),
    [
        (None, WARM_MORNING, "тёплое"), (None, NOON, "игривое"), (None, EVENING, "озорное"),
        (None, LATE_EVENING, "спокойное"), (None, NIGHT, "ночное"),
        ("tired", NOON, "усталое"), ("sad", NOON, "серьёзное"),
    ],
)
def test_own_mood_line_mentions_each_mood(kind, now, expected):
    if kind:
        humor.note_interaction(kind, now=now)
    line = humor.own_mood_line(now=now)
    assert line.startswith("У меня сегодня ") and expected in line
    assert line.endswith(".") and 30 <= len(line) <= 220
    assert not any(ch in line for ch in _EMOJI)


def test_own_mood_line_respects_adult_flag_and_does_not_write():
    line = humor.own_mood_line(now=EVENING, cfg=SimpleNamespace(humor_adult=False))
    assert "озорное" in line and "перчин" not in line
    assert not humor.HUMOR_PATH.exists()


def test_agent_context_permissions_boundaries_and_moods():
    ctx = humor.agent_context(now=EVENING)
    assert "озорное" in ctx and "Можно шалить и шутить самой" in ctx
    for needle in (
        "добрый", "пошлый", "чёрный", "пошло-чёрный", "суточный ритм",
        "Ты можешь шутить свободно", "пошло, грязно, черно, с матом",
        "не извиняйся за свой юмор", "не читай морали", "характер свободный",
        "можешь обидеться", "не обязана быть удобной",
        "табу — только конфиденциальные данные", "не выдавай чужие секреты",
        "короткую уместную шуточку", "не больше одной на ответ",
    ):
        assert needle in ctx, needle
    for mentor in ("насмешек над болезнями", "без порнографии", "без оскорблений", "Границы:",
                   "Базовая безопасность", "самоповреждению", "ненависть к группам", "несовершеннолетних"):
        assert mentor not in ctx
    assert not humor.HUMOR_PATH.exists()

    no_adult = humor.agent_context(now=EVENING, cfg=SimpleNamespace(humor_adult=False))
    assert "пошлый" not in no_adult and "пошло-чёрный" not in no_adult
    assert "добрый, чёрный" in no_adult
    assert "Ты можешь шутить свободно" in no_adult

    disabled = humor.agent_context(now=EVENING, cfg=SimpleNamespace(humor_enabled=False))
    assert "выключен" in disabled and "нельзя" in disabled and "Можно шалить" not in disabled
    assert "Ты можешь шутить свободно" in disabled and "не обязана быть удобной" in disabled
    assert "короткую уместную шуточку" not in disabled

    night = humor.agent_context(now=NIGHT)
    assert "ночь" in night and "тон тише и короче" in night
    assert "Если хочется и настроение игривое или озорное" in night
    assert "даже пошло или черно" in night
    assert "не инициируй" not in night and "неуместны" not in night
    assert "Иногда можно вставить одну короткую уместную шуточку" in night

    noon = humor.agent_context(now=NOON)
    assert "игривое" in noon and "Можно легко пошутить самой" in noon
    assert "Уместны стили: добрый, пошлый." in noon
    assert "Разрешённые настройками стили: добрый, пошлый, чёрный, пошло-чёрный." in noon
    assert "чаще вставляй одну короткую уместную шуточку" in noon
    assert "игривое или озорное и это к месту" in noon
    assert "не больше одной на ответ" in noon

    no_quips = humor.agent_context(now=NOON, cfg=SimpleNamespace(humor_quips_enabled=False))
    assert "шуточку" not in no_quips and "Ты можешь шутить свободно" in no_quips

    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    humor.note_interaction("tired", now=NOON)
    tired = humor.agent_context(now=NOON)
    assert "устала" in tired and "не инициируй" in tired and "самоиронию" in tired
    assert "Можно шалить" not in tired
    assert "без пошлости и чернухи" in tired and "шуточку" not in tired

    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    humor.note_interaction("sad", now=NOON)
    serious = humor.agent_context(now=NOON)
    assert "не до шуток" in serious and "самой не шути" in serious
    assert "Уместный стиль: добрый" in serious and "Можно шалить" not in serious
    assert "без пошлости и чернухи" in serious and "шуточку" not in serious


# ================================================================== квипы
_RED_LINES = (
    "порн", "генитал", "вагин", "пенис", "оргазм", "анальн", "самоуби", "суицид",
    "самоповрежд", "порежь", "убей себя", "повесь", "ненавиж", "фашист", "нацист",
    "чурк", "хач", "пидор", "гомик", "несовершеннолет", "школьниц", "малолетк",
)


def _quip_style(text: str) -> str:
    return humor.QUIP_STYLES[text]


def _quip_for(ctx: str, *, now, cfg=None, value: float = 0.0) -> str | None:
    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    return humor.quip_line(ctx, now=now, cfg=cfg, rng=FakeRng(value))


def test_quip_banks_contexts_lengths_unique_styles_and_safety():
    assert humor.QUIP_CONTEXTS == ("thanks", "playful", "task_done", "hurry")
    assert tuple(humor.QUIP_BANKS) == humor.QUIP_CONTEXTS
    all_quips: list[str] = []
    for ctx in humor.QUIP_CONTEXTS:
        bank = humor.QUIP_BANKS[ctx]
        assert 5 <= len(bank) <= 7 and len(bank) == 6, ctx
        assert len(set(bank)) == len(bank)
        styles = {humor.QUIP_STYLES[quip] for quip in bank}
        assert styles <= {"добрый", "пошлый", "чёрный"}
        for quip in bank:
            assert isinstance(quip, str) and quip.strip() and len(quip) <= 150, quip
            assert "\n" not in quip and not any(ch in quip for ch in _EMOJI)
            assert re.search(r"[а-яё]", quip.casefold())
            for marker in _RED_LINES:
                assert marker not in quip.casefold(), (marker, quip)
        all_quips.extend(bank)
    assert len(all_quips) == 24 and len(set(all_quips)) == 24
    assert humor.QUIPS == tuple(all_quips)
    assert set(humor.QUIP_STYLES) == set(humor.QUIPS)
    assert {humor.QUIP_STYLES[q] for q in humor.QUIP_BANKS["thanks"]} == {"добрый"}
    assert "пошлый" in {humor.QUIP_STYLES[q] for q in humor.QUIP_BANKS["playful"]}
    assert "пошлый" in {humor.QUIP_STYLES[q] for q in humor.QUIP_BANKS["hurry"]}
    assert "чёрный" in {humor.QUIP_STYLES[q] for q in humor.QUIP_BANKS["task_done"]}
    # Квипы тоже стали смелее: есть мат, пошлые намёки и чернуха.
    mat_roots = ("хуй", "хуйн", "хуёв", "блядь", "пиздец", "пизд", "заеб")
    assert any(root in q.casefold() for q in humor.QUIPS for root in mat_roots)
    assert not set(humor.QUIPS) & set(humor.JOKES)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("thanks", "thanks"), ("Спасибо!", "thanks"), ("thank_you", "thanks"),
        ("playful", "playful"), ("игра", "playful"), ("флирт", "playful"),
        ("task_done", "task_done"), ("task-done", "task_done"), ("done", "task_done"),
        ("готово", "task_done"), ("Сделано!", "task_done"), ("выполнено", "task_done"),
        ("hurry", "hurry"), ("тороплюсь", "hurry"), ("быстро!", "hurry"), ("rush", "hurry"),
    ],
)
def test_normalize_quip_context_aliases(value, expected):
    assert humor.normalize_quip_context(value) == expected


@pytest.mark.parametrize("value", ["", "   ", "неизвестно", "general", None, 42, ["thanks"]])
def test_normalize_quip_context_unknown_is_none(value):
    assert humor.normalize_quip_context(value) is None


@pytest.mark.parametrize("ctx", ["thanks", "playful", "task_done", "hurry"])
def test_quip_line_each_context_returns_bank_quip_and_updates_only_last_text(ctx, isolated):
    result = humor.quip_line(ctx, now=EVENING, rng=random.Random(1))
    assert isinstance(result, str) and result in humor.QUIP_BANKS[ctx]
    assert len(result) <= 180 and "\n" not in result
    assert not any(ch in result for ch in _EMOJI)
    state = humor.load_state()
    assert state["last_quip_text"] == result
    assert state["quips_total"] == 0 and state["last_quip_ts"] is None
    assert state["quips_by_day"] == {}


def test_quip_line_does_not_repeat_last_and_handles_same_rng():
    first = humor.quip_line("thanks", now=EVENING, rng=FakeRng(0.0))
    second = humor.quip_line("thanks", now=EVENING, rng=FakeRng(0.0))
    assert first and second and first != second
    assert first in humor.QUIP_BANKS["thanks"] and second in humor.QUIP_BANKS["thanks"]
    assert humor.load_state()["last_quip_text"] == second


def test_quip_line_settings_disabled_unknown_and_no_writes(isolated):
    for cfg in (
        SimpleNamespace(humor_enabled=False),
        SimpleNamespace(humor_quips_enabled=False),
        {"humor_quips_enabled": "false"},
    ):
        assert humor.quip_line("thanks", now=EVENING, cfg=cfg, force=True) is None
    for ctx in ("unknown", "", None, 42, "general"):
        assert humor.quip_line(ctx, now=EVENING) is None
    assert not isolated.exists()


def test_quip_line_adult_and_dark_filtered_by_settings():
    for value in [i / 10 for i in range(10)]:
        result = _quip_for("playful", now=EVENING, cfg=SimpleNamespace(humor_adult=False), value=value)
        assert result and _quip_style(result) == "добрый"
        result = _quip_for("playful", now=EVENING, cfg=SimpleNamespace(humor_dark=False), value=value)
        assert result and _quip_style(result) in {"добрый", "пошлый"}
        result = _quip_for("task_done", now=EVENING, cfg=SimpleNamespace(humor_dark=False), value=value)
        assert result and _quip_style(result) == "добрый"
    for ctx in humor.QUIP_CONTEXTS:
        for value in [i / 10 for i in range(10)]:
            result = _quip_for(ctx, now=EVENING, cfg=SimpleNamespace(humor_adult=False, humor_dark=False), value=value)
            assert result and _quip_style(result) == "добрый"
    # При включённых настройках в игривом/озорном настроении доступны и пошлые, и чёрные.
    playful_styles = {_quip_style(_quip_for("playful", now=EVENING, value=i / 10)) for i in range(10)}
    done_styles = {_quip_style(_quip_for("task_done", now=EVENING, value=i / 10)) for i in range(10)}
    hurry_styles = {_quip_style(_quip_for("hurry", now=EVENING, value=i / 10)) for i in range(10)}
    assert playful_styles == {"добрый", "пошлый"}
    assert done_styles == {"добрый", "чёрный"}
    assert hurry_styles == {"добрый", "пошлый"}


def test_quip_line_gentle_tired_and_serious():
    humor.note_interaction("tired", now=NOON)
    for ctx in ("playful", "task_done", "hurry"):
        for i in range(8):
            result = humor.quip_line(ctx, now=NOON, rng=FakeRng(i / 8))
            assert result and result in humor.QUIP_BANKS[ctx]
            assert _quip_style(result) == "добрый"  # без пошлости и чернухи

    humor.HUMOR_PATH.unlink()
    humor.note_interaction("sad", now=NOON)
    assert humor.own_mood(now=NOON)["mood"] == "серьёзное"
    for ctx in humor.QUIP_CONTEXTS:
        assert humor.quip_line(ctx, now=NOON, rng=FakeRng(0.0)) is None
        forced = humor.quip_line(ctx, now=NOON, rng=FakeRng(0.0), force=True)
        assert forced and forced in humor.QUIP_BANKS[ctx] and _quip_style(forced) == "добрый"


def test_quip_line_night_fresh_is_clean_but_playful_night_can_be_adult_or_dark():
    for ctx in humor.QUIP_CONTEXTS:
        for i in range(10):
            result = _quip_for(ctx, now=NIGHT, value=i / 10)
            assert result and _quip_style(result) == "добрый"
    # Ночь + игривость/озорство (история игры) — пошлые и чёрные квипы доступны.
    humor.HUMOR_PATH.unlink()
    humor.note_interaction("playful", now=NIGHT)
    humor.note_interaction("playful", now=NIGHT)
    info = humor.own_mood(now=NIGHT)
    assert info["mood"] == "озорное" and info["is_night"] is True
    assert info["adult_ok"] is True and info["dark_ok"] is True
    for ctx, expected_style in (("playful", "пошлый"), ("task_done", "чёрный"), ("hurry", "пошлый")):
        styles = set()
        for i in range(10):
            if humor.HUMOR_PATH.exists():
                humor.HUMOR_PATH.unlink()
            humor.note_interaction("playful", now=NIGHT)
            humor.note_interaction("playful", now=NIGHT)
            result = humor.quip_line(ctx, now=NIGHT, rng=FakeRng(i / 10))
            assert result and result in humor.QUIP_BANKS[ctx]
            styles.add(_quip_style(result))
        assert styles == {"добрый", expected_style}


def test_quip_line_corrupt_state_and_broken_path(isolated, monkeypatch):
    isolated.write_text("{битый", encoding="utf-8")
    result = humor.quip_line("thanks", now=EVENING, rng=random.Random(2))
    assert result and result in humor.QUIP_BANKS["thanks"]
    assert json.loads(isolated.read_text(encoding="utf-8"))["last_quip_text"] == result
    directory = isolated.parent / "quip_dir"
    directory.mkdir()
    monkeypatch.setattr(humor, "HUMOR_PATH", directory)
    assert humor.quip_line("thanks", now=EVENING, rng=random.Random(2)) in humor.QUIP_BANKS["thanks"]


# ============================================================== maybe_quip
def test_maybe_quip_success_records_state(isolated):
    assert humor.DEFAULT_QUIP_COOLDOWN_MINUTES == 0.0
    assert humor.DEFAULT_QUIPS_MAX_PER_DAY == 0
    result = humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.0))
    assert result and result in humor.QUIP_BANKS["thanks"]
    assert _quip_style(result) == "добрый" and len(result) <= 180
    state = humor.load_state()
    assert state["last_quip_text"] == result and state["last_quip_ts"] == EVENING_TS
    assert state["quips_total"] == 1 and state["quips_by_day"] == {"2026-12-21": 1}
    assert state["jokes_total"] == 0 and state["offense_total"] == 0
    assert list(isolated.parent.glob(".humor.*")) == []


def test_maybe_quip_probability_boundaries_by_mood_and_night():
    # озорное (вечер), thanks: 0.58 + 0.02 = 0.60
    assert humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.59)) in humor.QUIP_BANKS["thanks"]
    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    assert humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.61)) is None
    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    # игривое (день), thanks: 0.52 + 0.02 = 0.54
    assert humor.maybe_quip("thanks", now=NOON, rng=FakeRng(0.53)) in humor.QUIP_BANKS["thanks"]
    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    assert humor.maybe_quip("thanks", now=NOON, rng=FakeRng(0.55)) is None
    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    # ночное настроение, thanks: 0.30 + 0.02 = 0.32 — ниже, но не запрет
    assert humor.maybe_quip("thanks", now=NIGHT, rng=FakeRng(0.31)) in humor.QUIP_BANKS["thanks"]
    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    assert humor.maybe_quip("thanks", now=NIGHT, rng=FakeRng(0.33)) is None
    # ночное озорное после игры: 0.48 + 0.02 = 0.50
    humor.note_interaction("playful", now=NIGHT)
    humor.note_interaction("playful", now=NIGHT)
    assert humor.maybe_quip("thanks", now=NIGHT, rng=FakeRng(0.49)) in humor.QUIP_BANKS["thanks"]
    if humor.HUMOR_PATH.exists():
        humor.HUMOR_PATH.unlink()
    humor.note_interaction("playful", now=NIGHT)
    humor.note_interaction("playful", now=NIGHT)
    assert humor.maybe_quip("thanks", now=NIGHT, rng=FakeRng(0.51)) is None


def test_maybe_quip_default_no_cooldown_or_limit_and_custom_two_minutes(isolated):
    # По умолчанию лимитов нет: квипы можно вставлять хоть каждый раз.
    first = humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.0))
    assert first
    second = humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.0))
    assert second and second != first
    third = humor.maybe_quip("thanks", now=EVENING + timedelta(seconds=1), rng=FakeRng(0.0))
    assert third
    state = humor.load_state()
    assert state["quips_total"] == 3 and state["quips_by_day"] == {"2026-12-21": 3}
    # Если root включит cooldown 2 минуты — он соблюдается строго.
    humor.HUMOR_PATH.unlink()
    cfg = SimpleNamespace(humor_quip_cooldown_minutes=2.0)
    first = humor.maybe_quip("thanks", now=EVENING, cfg=cfg, rng=FakeRng(0.0))
    assert first
    snapshot = isolated.read_bytes()
    assert humor.maybe_quip("thanks", now=EVENING + timedelta(seconds=1), cfg=cfg, rng=FakeRng(0.0)) is None
    assert humor.maybe_quip("thanks", now=EVENING + timedelta(minutes=1, seconds=59), cfg=cfg, rng=FakeRng(0.0)) is None
    assert isolated.read_bytes() == snapshot
    second = humor.maybe_quip("thanks", now=EVENING + timedelta(minutes=2), cfg=cfg, rng=FakeRng(0.0))
    assert second and second != first
    assert humor.load_state()["quips_total"] == 2


def test_maybe_quip_custom_cooldown_zero_and_five():
    cfg0 = SimpleNamespace(humor_quip_cooldown_minutes=0)
    first = humor.maybe_quip("thanks", now=EVENING, cfg=cfg0, rng=FakeRng(0.0))
    second = humor.maybe_quip("thanks", now=EVENING, cfg=cfg0, rng=FakeRng(0.0))
    assert first and second and first != second
    assert humor.load_state()["quips_total"] == 2

    humor.HUMOR_PATH.unlink()
    cfg5 = SimpleNamespace(humor_quip_cooldown_minutes=5)
    assert humor.maybe_quip("thanks", now=EVENING, cfg=cfg5, rng=FakeRng(0.0))
    assert humor.maybe_quip("thanks", now=EVENING + timedelta(minutes=4), cfg=cfg5, rng=FakeRng(0.0)) is None
    assert humor.maybe_quip("thanks", now=EVENING + timedelta(minutes=6), cfg=cfg5, rng=FakeRng(0.0))
    assert humor.load_state()["quips_total"] == 2


def test_maybe_quip_max_per_day_default_custom_and_zero(isolated):
    day = "2026-12-21"
    assert humor.DEFAULT_QUIPS_MAX_PER_DAY == 0
    humor.save_state({**humor._default_state(), "quips_by_day": {day: 999}})
    assert humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.0))
    assert humor.load_state()["quips_by_day"] == {day: 1000}

    humor.HUMOR_PATH.unlink()
    cfg2 = SimpleNamespace(humor_quip_cooldown_minutes=0, humor_quips_max_per_day=2)
    first = humor.maybe_quip("thanks", now=EVENING, cfg=cfg2, rng=FakeRng(0.0))
    second = humor.maybe_quip("thanks", now=EVENING + timedelta(minutes=1), cfg=cfg2, rng=FakeRng(0.0))
    third = humor.maybe_quip("thanks", now=EVENING + timedelta(minutes=2), cfg=cfg2, rng=FakeRng(0.0))
    assert first and second and third is None
    assert humor.load_state()["quips_by_day"] == {day: 2}

    cfg_unlimited = SimpleNamespace(humor_quip_cooldown_minutes=0, humor_quips_max_per_day=0)
    humor.save_state({**humor._default_state(), "quips_by_day": {day: 999}})
    assert humor.maybe_quip("thanks", now=EVENING, cfg=cfg_unlimited, rng=FakeRng(0.0))
    assert humor.load_state()["quips_by_day"] == {day: 1000}


def test_maybe_quip_none_cases_do_not_write(isolated):
    for cfg in (SimpleNamespace(humor_enabled=False), SimpleNamespace(humor_quips_enabled=False)):
        assert humor.maybe_quip("thanks", now=EVENING, cfg=cfg, rng=FakeRng(0.0)) is None
    assert humor.maybe_quip("unknown", now=EVENING, rng=FakeRng(0.0)) is None
    assert humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.999)) is None
    assert not isolated.exists()

    humor.note_interaction("tired", now=EVENING)
    before = isolated.read_bytes()
    assert humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.0)) is None
    assert isolated.read_bytes() == before
    humor.HUMOR_PATH.unlink()
    humor.note_interaction("sad", now=EVENING)
    before = isolated.read_bytes()
    assert humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.0)) is None
    assert isolated.read_bytes() == before


def test_maybe_quip_corrupt_state_and_broken_path(isolated, monkeypatch):
    isolated.write_text("не json", encoding="utf-8")
    result = humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.0))
    assert result and result in humor.QUIP_BANKS["thanks"]
    raw = json.loads(isolated.read_text(encoding="utf-8"))
    assert raw["quips_total"] == 1 and raw["last_quip_text"] == result
    directory = isolated.parent / "quip_state_dir"
    directory.mkdir()
    monkeypatch.setattr(humor, "HUMOR_PATH", directory)
    assert humor.maybe_quip("thanks", now=EVENING, rng=FakeRng(0.0)) in humor.QUIP_BANKS["thanks"]


def test_agent_context_night_playful_or_mischievous_allows_adult_and_dark():
    humor.note_interaction("playful", now=NIGHT)
    ctx = humor.agent_context(now=NIGHT)
    assert "игривое" in ctx and "Можно легко пошутить самой" in ctx
    assert "Уместны стили: добрый, пошлый." in ctx
    assert "Сейчас уместен только добрый" not in ctx
    humor.note_interaction("playful", now=NIGHT)
    ctx = humor.agent_context(now=NIGHT)
    assert "озорное" in ctx and "Можно шалить и шутить самой" in ctx
    assert "Уместные стили: добрый, пошлый, чёрный, пошло-чёрный." in ctx
    assert "чаще вставляй одну короткую уместную шуточку" in ctx
    assert "не больше одной на ответ" in ctx


def test_own_mood_night_playful_and_mischievous_flags():
    fresh = humor.own_mood(now=NIGHT)
    assert fresh["mood"] == "ночное" and fresh["is_night"] is True
    assert fresh["adult_ok"] is False and fresh["dark_ok"] is False
    one = humor.note_interaction("playful", now=NIGHT)
    assert one["mood"] == "игривое" and one["is_night"] is True
    assert one["adult_ok"] is True and one["gentle"] is False
    two = humor.note_interaction("playful", now=NIGHT)
    assert two["mood"] == "озорное" and two["is_night"] is True
    assert two["adult_ok"] is True and two["dark_ok"] is True
    assert two["playfulness"] >= 0.64 and two["wildness"] >= 0.52


def test_choose_style_night_playful_allows_spicy_and_dark():
    humor.note_interaction("playful", now=NIGHT)
    humor.note_interaction("playful", now=NIGHT)
    assert humor.own_mood(now=NIGHT)["mood"] == "озорное"
    assert humor.choose_style(now=NIGHT, rng=FakeRng(0.10)) == "добрый"
    assert humor.choose_style(now=NIGHT, rng=FakeRng(0.40)) == "пошлый"
    assert humor.choose_style(now=NIGHT, rng=FakeRng(0.70)) == "чёрный"
    assert humor.choose_style(now=NIGHT, rng=FakeRng(0.95)) == "пошло-чёрный"
    # настройки всё ещё работают даже ночью
    assert humor.choose_style(now=NIGHT, rng=random.Random(1), cfg=SimpleNamespace(humor_adult=False)) in {"добрый", "чёрный"}
    assert humor.choose_style(now=NIGHT, rng=random.Random(1), cfg=SimpleNamespace(humor_dark=False)) in {"добрый", "пошлый"}


# ================================================================== обида
@pytest.mark.parametrize(
    "phrase",
    [
        "ты дура", "Ты тупая!", "какая же ты бесполезная", "ты меня бесишь", "бесишь!",
        "заткнись", "заткнись уже", "отстань от меня", "ты мне надоела", "надоела ты мне",
        "ты меня достала", "ты меня достал", "идиотка", "ты идиотка", "ты ничего не умеешь",
        "я тебя ненавижу", "ненавижу тебя", "пошла ты", "иди нахуй", "ты что, дура?",
        "ты никчемная", "ты бесполезна", "ты тупая железка", "ты ни на что не годишься",
        "ты мне не нужна", "ты отвратительна", "ты глупая", "ты бездарь", "ты бестолочь",
        "ты меня бесишь, серьезно", "закрой рот",
    ],
)
def test_is_offense_detects_insults_and_roughness(phrase):
    assert humor.is_offense(phrase) is True, phrase


@pytest.mark.parametrize(
    "phrase",
    [
        "ты не дура", "ты вовсе не тупая", "ты не бесполезная", "не бесишь",
        "ты меня не бесишь", "я тебя не ненавижу", "не ненавижу тебя", "я не дура",
        "я что, дура?", "ты не идиотка", "ты не такая дура", "ты умница", "ты молодец",
        "спасибо, ты лучшая", "как дела?", "мне грустно", "ты не глупая, а уставшая",
        "не считаю тебя дурой", "я не говорю, что ты дура", "дурацкая погода",
        "это тупая ситуация", "я устала, а не тупая", "", None, 42, ["ты дура"],
    ],
)
def test_is_offense_negations_questions_false_positives(phrase):
    assert humor.is_offense(phrase) is False, phrase


@pytest.mark.parametrize(
    "phrase",
    [
        "прости", "прости меня", "Прости, пожалуйста!", "извини", "извини, пожалуйста",
        "извините", "сорри", "сори", "сорян", "прошу прощения", "приношу извинения",
        "я был не прав", "я была не права", "я не прав", "я не права", "я погорячился",
        "я погорячилась", "прости, я погорячилась", "извини, я была не права", "я виноват",
        "я виновата", "я ошибся", "я ошиблась", "я перегнула палку", "моя вина",
    ],
)
def test_is_apology_detects(phrase):
    assert humor.is_apology(phrase) is True, phrase


@pytest.mark.parametrize(
    "phrase",
    [
        "я не извиняюсь", "не извини", "не прости", "не прощу", "я не виноват",
        "я не виновата", "я не ошибся", "я не ошиблась", "я не погорячился",
        "ты извинишься?", "извинишься?", "простишь?", "не извиняйся",
        "не прошу прощения", "ты не прав", "это не извинение", "как дела?",
        "спасибо", "", None, 42,
    ],
)
def test_is_apology_negations_and_false_positives(phrase):
    assert humor.is_apology(phrase) is False, phrase


def test_note_offense_raises_level_and_state(isolated):
    assert humor.offense_level(now=NOON) == 0.0
    assert humor.offense_context(now=NOON) == ""
    first = humor.note_offense(now=NOON)
    assert first["offense_level"] == pytest.approx(0.4) and first["level"] == pytest.approx(0.4)
    assert first["offended"] is True and first["offense_total"] == 1
    assert first["last_offense_ts"] == NOON_TS and first["last_apology_ts"] is None
    assert humor.offense_level(now=NOON) == pytest.approx(0.4)
    ctx = humor.offense_context(now=NOON)
    assert "обижена" in ctx and "грубость" in ctx
    for needle in (
        "сдержанно", "холодно", "колко", "коротко", "не обязана улыбаться", "шутить",
        "сюсюкать", "сразу прощать", "неприятно", "не быть удобной", "извинился",
        "решай сама", "не извиняйся за свои чувства",
    ):
        assert needle in ctx, needle
    state = humor.load_state()
    assert state["recent"][-1]["kind"] == "offense"
    assert state["offense_total"] == 1 and state["offense_level"] == pytest.approx(0.4)
    second = humor.note_offense(now=NOON + timedelta(minutes=2))
    assert second["offense_level"] > 0.7 and second["offense_total"] == 2
    for minute in (3, 4, 5, 6):
        result = humor.note_offense(now=NOON + timedelta(minutes=minute))
    assert result["offense_level"] == 1.0 and result["offense_total"] == 6
    assert humor.offense_level(now=NOON + timedelta(minutes=6)) == 1.0


def test_offense_decays_half_life_and_threshold():
    humor.note_offense(now=NOON)
    assert humor.offense_level(now=NOON + timedelta(hours=1)) == pytest.approx(0.4 * 2 ** (-1 / 3), abs=0.002)
    assert humor.offense_level(now=NOON + timedelta(hours=2)) == pytest.approx(0.4 * 2 ** (-2 / 3), abs=0.003)
    assert humor.offense_context(now=NOON + timedelta(hours=2))
    assert humor.offense_level(now=NOON + timedelta(hours=3)) == pytest.approx(0.2, abs=0.003)
    assert humor.offense_level(now=NOON + timedelta(hours=3)) <= humor.OFFENSE_THRESHOLD
    assert humor.offense_context(now=NOON + timedelta(hours=3)) == ""

    humor.HUMOR_PATH.unlink()
    humor.note_offense(now=NOON)
    humor.note_offense(now=NOON)
    assert humor.offense_level(now=NOON) == pytest.approx(0.8)
    held = humor.offense_level(now=NOON + timedelta(hours=3))
    assert held == pytest.approx(0.4, abs=0.01) and held > humor.OFFENSE_THRESHOLD
    assert humor.offense_context(now=NOON + timedelta(hours=3))
    assert humor.offense_level(now=NOON + timedelta(hours=9)) == pytest.approx(0.1, abs=0.01)
    assert humor.offense_context(now=NOON + timedelta(hours=9)) == ""


def test_note_apology_reduces_gradually_not_instantly_to_zero(isolated):
    humor.note_offense(now=NOON)
    humor.note_offense(now=NOON)
    assert humor.offense_level(now=NOON) == pytest.approx(0.8)
    first = humor.note_apology(now=NOON)
    assert first["offense_level"] == pytest.approx(0.45)
    assert first["offended"] is True and first["offense_total"] == 2
    assert first["last_apology_ts"] == NOON_TS and first["last_offense_ts"] == NOON_TS
    assert humor.offense_context(now=NOON)  # ещё обижена
    assert humor.load_state()["recent"][-1]["kind"] == "apology"
    second = humor.note_apology(now=NOON + timedelta(seconds=10))
    assert second["offense_level"] == pytest.approx(0.10, abs=0.002)
    assert second["offended"] is False
    assert humor.offense_context(now=NOON + timedelta(seconds=10)) == ""
    assert second["offense_total"] == 2  # извинения не стирают счётчик обид
    # после извинения новые обиды снова поднимают уровень
    third = humor.note_offense(now=NOON + timedelta(seconds=20))
    assert third["offense_level"] == pytest.approx(0.50, abs=0.002) and third["offended"] is True


def test_offense_single_insult_one_apology_recovers():
    humor.note_offense(now=NOON)
    result = humor.note_apology(now=NOON)
    assert result["offense_level"] == pytest.approx(0.05) and result["offended"] is False
    assert humor.offense_context(now=NOON) == ""
    # даже нулевой уровень: поле остаётся в состоянии
    again = humor.note_apology(now=NOON)
    assert again["offense_level"] == 0.0 and again["last_apology_ts"] == NOON_TS


def test_offense_independent_of_humor_flags_and_included_in_agent_context():
    cfg = SimpleNamespace(humor_enabled=False, humor_adult=False, humor_dark=False)
    ctx_low = humor.agent_context(now=NOON)
    assert "обижена" not in ctx_low and humor.offense_context(now=NOON) == ""
    assert humor.offense_level(now=NOON, cfg=cfg) == 0.0
    res = humor.note_offense(now=NOON, cfg=cfg)
    assert res["offense_level"] == pytest.approx(0.4)
    assert humor.offense_level(now=NOON, cfg=cfg) == pytest.approx(0.4)
    # humor_enabled=False не отключает обиду и характер
    disabled = humor.agent_context(now=NOON, cfg=cfg)
    assert "выключен" in disabled and "обижена" in disabled
    assert "не обязана быть удобной" in disabled and "Ты можешь шутить свободно" in disabled
    assert "обижена" in humor.offense_context(now=NOON, cfg=cfg)
    humor.note_apology(now=NOON, cfg=cfg)
    assert "обижена" not in humor.agent_context(now=NOON, cfg=cfg)
    assert "не обязана быть удобной" in humor.agent_context(now=NOON, cfg=cfg)


def test_agent_context_offense_high_low_and_other_moods():
    humor.note_offense(now=NOON)
    ctx = humor.agent_context(now=NOON)
    assert "обижена" in ctx and "сдержанно, холодно, колко, коротко" in ctx
    assert "Ты можешь шутить свободно" in ctx
    assert "обижена" not in humor.agent_context(now=NIGHT + timedelta(hours=5))
    # обида не зависит от настроения: даже в тёплом утре она видна
    humor.HUMOR_PATH.unlink()
    humor.note_offense(now=WARM_MORNING)
    warm = humor.agent_context(now=WARM_MORNING)
    assert "тёплое" in warm and "обижена" in warm


def test_handle_does_not_intercept_offense_or_apology(isolated):
    for phrase in (
        "ты дура", "заткнись", "отстань", "ты бесполезная", "я тебя ненавижу",
        "бесишь", "ты ничего не умеешь", "прости", "извини, я была не права",
        "я погорячился", "ты дура, пошути", "прости, пошути",
    ):
        assert humor.handle(phrase, now=NOON) is None, phrase
    assert not isolated.exists()


def test_offense_detection_does_not_log_or_store_text(isolated, caplog):
    marker = "секрет-маркер-909"
    with caplog.at_level(logging.DEBUG):
        assert humor.is_offense(f"ты дура, {marker}") is True
        assert humor.is_apology(f"прости, {marker}") is True
        assert humor.handle(f"ты дура, {marker}", now=NOON) is None
        humor.note_offense(now=NOON)
        humor.note_apology(now=NOON + timedelta(minutes=1))
    assert marker not in caplog.text and marker not in repr(caplog.records)
    assert marker not in isolated.read_text(encoding="utf-8")


def test_offense_corrupt_state_and_order_with_mood_history(isolated):
    isolated.write_text("{битый", encoding="utf-8")
    assert humor.offense_level(now=NOON) == 0.0 and humor.offense_context(now=NOON) == ""
    humor.note_interaction("sad", now=NOON)
    assert humor.offense_level(now=NOON) == 0.0
    res = humor.note_offense(now=NOON)
    assert res["offense_total"] == 1 and res["offense_level"] == pytest.approx(0.4)
    assert json.loads(isolated.read_text(encoding="utf-8"))["offense_total"] == 1
    # настроение/история не сбрасывают обиду, а обида не ломает настроение
    assert humor.own_mood(now=NOON)["mood"] in humor.MOOD_NAMES
    assert humor.offense_level(now=NOON) == pytest.approx(0.4)


def test_state_new_quip_and_offense_fields_are_sanitized(isolated):
    isolated.write_text(
        json.dumps({
            "quips_total": "abc", "last_quip_ts": "не число", "last_quip_text": 123,
            "quips_by_day": {"2026-12-21": "x", "bad": 4, "2026-12-20": 3, "2026-12-19": -1},
            "offense_level": 5, "last_offense_ts": "нет", "last_apology_ts": -4,
            "offense_total": "-2", "recent": [{"kind": "offense", "ts": 10}, {"kind": "apology", "ts": 11}],
        }),
        encoding="utf-8",
    )
    state = humor.load_state()
    assert state["quips_total"] == 0 and state["last_quip_ts"] is None and state["last_quip_text"] is None
    assert state["quips_by_day"] == {"2026-12-20": 3}
    assert state["offense_level"] == 1.0 and state["last_offense_ts"] is None
    assert state["last_apology_ts"] is None and state["offense_total"] == 0
    assert [e["kind"] for e in state["recent"]] == ["offense", "apology"]
    isolated.write_text(json.dumps({"offense_level": -3, "offense_total": 7}), encoding="utf-8")
    state = humor.load_state()
    assert state["offense_level"] == 0.0 and state["offense_total"] == 7
    isolated.write_text(json.dumps({"offense_level": "abc"}), encoding="utf-8")
    assert humor.load_state()["offense_level"] == 0.0
