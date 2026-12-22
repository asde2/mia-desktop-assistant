"""Мия 3.6: собственная инициатива — сама заговорить, когда пользователь занят."""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.brain import initiative


def _cfg(**over):
    vals = dict(
        initiative_enabled=True, initiative_chance=0.55, initiative_cooldown_minutes=2.0,
        initiative_first_delay_seconds=55.0, initiative_poll_seconds=30.0,
        initiative_after_user_silence_seconds=20.0, initiative_max_per_day=0,
        voice_emotion_enabled=True,
    )
    vals.update(over)
    return SimpleNamespace(**vals)


def test_banks_are_varied_live_phrases_without_secrets() -> None:
    assert {"warm", "playful", "sultry", "calm", "gentle", "night"} <= set(initiative.INITIATIVE_BANKS)
    total = 0
    for bank in initiative.INITIATIVE_BANKS.values():
        assert len(bank) >= 4
        assert len(set(bank)) == len(bank)
        for line in bank:
            assert 20 <= len(line) <= 170 and "\n" not in line
            assert line.endswith((".", "?", "!"))
            total += 1
    assert total >= 28
    # реплики — живые, не только про работу; есть вопросы и забота
    flat = "\n".join(line for bank in initiative.INITIATIVE_BANKS.values() for line in bank)
    assert "?" in flat and "Ты" in flat and "паузу" in flat.casefold()
    assert "пароль" not in flat.casefold() and "qwerty" not in flat.casefold()


def test_choose_category_follows_mood_and_sadness() -> None:
    cfg = _cfg()
    rng = random.Random(1)  # первый random ≈0.134 < 0.45 → флирт
    assert initiative._choose_category("playful", {"adult_ok": True}, cfg, rng)[1] == "sultry"
    rng = random.Random(1)
    assert initiative._choose_category("playful", {"adult_ok": False}, cfg, rng) == ("playful", "playful")
    assert initiative._choose_category("mischievous", {"adult_ok": False}, cfg, random.Random(1)) == ("playful", "mischievous")
    assert initiative._choose_category("tired", {}, cfg, random.Random(1)) == ("gentle", "tired")
    assert initiative._choose_category("serious", {"recent": {"sad": 0.2}}, cfg, random.Random(1)) == ("gentle", "sad")
    assert initiative._choose_category("serious", {"recent": {"sad": 0.0}}, cfg, random.Random(1)) == ("gentle", "serious")
    assert initiative._choose_category("night", {}, cfg, random.Random(1)) == ("night", "night")
    assert initiative._choose_category("warm", {}, cfg, random.Random(1)) == ("warm", "warm")
    assert initiative._choose_category("calm", {}, cfg, random.Random(1)) == ("calm", "calm")
    assert initiative._choose_category("", {}, cfg, random.Random(1)) == ("calm", "calm")


def test_maybe_initiative_respects_gates_and_writes_tmp_state(tmp_path, monkeypatch) -> None:
    path = tmp_path / "initiative.json"
    cfg = _cfg(initiative_chance=1.0)
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: 0.0)
    monkeypatch.setattr("app.brain.humor.own_mood", lambda **kw: {"key": "playful", "adult_ok": False})
    now = datetime(2026, 12, 21, 18, 0)
    decision = initiative.maybe_initiative(now=now, cfg=cfg, rng=random.Random(1), path=path)
    assert decision and decision["kind"] == "playful" and decision["tone"] == "playful"
    assert decision["text"] in initiative.INITIATIVE_BANKS["playful"]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["total"] == 1 and saved["last_text"] == decision["text"]
    assert saved["by_day"] == {"2026-12-21": 1}
    # cooldown 2 минуты
    assert initiative.maybe_initiative(now=now + timedelta(seconds=119), cfg=cfg, force=True, path=path) is None
    second = initiative.maybe_initiative(now=now + timedelta(seconds=120), cfg=cfg, rng=random.Random(2), path=path)
    assert second and second["text"] != decision["text"]
    assert json.loads(path.read_text(encoding="utf-8"))["total"] == 2
    # выключено
    assert initiative.maybe_initiative(now=now + timedelta(hours=1), cfg=_cfg(initiative_enabled=False), force=True, path=path) is None
    # обида — сама не заигрывает и не щебечет
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: 0.4)
    assert initiative.maybe_initiative(now=now + timedelta(hours=2), cfg=cfg, force=True, path=path) is None
    # путь модуля тоже уважается (monkeypatch)
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: 0.0)
    monkeypatch.setattr(initiative, "INITIATIVE_PATH", tmp_path / "module_path.json")
    third = initiative.maybe_initiative(now=now + timedelta(hours=3), cfg=cfg, rng=random.Random(3))
    assert third and (tmp_path / "module_path.json").exists()


def test_maybe_initiative_chance_max_per_day_and_error_tolerance(tmp_path, monkeypatch) -> None:
    path = tmp_path / "initiative.json"
    now = datetime(2026, 12, 21, 19, 0)
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: 0.0)
    monkeypatch.setattr("app.brain.humor.own_mood", lambda **kw: {"key": "warm"})
    # chance=0 и не force → никогда
    assert initiative.maybe_initiative(now=now, cfg=_cfg(initiative_chance=0.0), rng=random.Random(1), path=path) is None
    # force игнорирует вероятность, но не лимит дня
    cfg = _cfg(initiative_max_per_day=2)
    a = initiative.maybe_initiative(now=now, cfg=cfg, force=True, path=path)
    b = initiative.maybe_initiative(now=now + timedelta(minutes=5), cfg=cfg, force=True, path=path)
    assert a and b
    assert initiative.maybe_initiative(now=now + timedelta(minutes=10), cfg=cfg, force=True, path=path) is None
    # на следующий день снова можно
    c = initiative.maybe_initiative(now=now + timedelta(days=1), cfg=cfg, force=True, path=path)
    assert c and c["kind"] == "warm"
    # ошибка состояния настроения не мешает инициативе (fallback calm)
    monkeypatch.setattr("app.brain.humor.own_mood", lambda **kw: (_ for _ in ()).throw(RuntimeError("mood fail")))
    d = initiative.maybe_initiative(now=now + timedelta(days=2), cfg=_cfg(initiative_chance=1.0), rng=random.Random(4), path=path)
    assert d and d["kind"] == "calm" and d["tone"] == "calm"
    # битый файл состояния терпится
    path.write_text("{broken", encoding="utf-8")
    e = initiative.maybe_initiative(now=now + timedelta(days=3), cfg=_cfg(initiative_chance=1.0), rng=random.Random(4), path=path)
    assert e and json.loads(path.read_text(encoding="utf-8"))["total"] == 1


def test_initiative_sultry_tone_for_playful_adult(tmp_path, monkeypatch) -> None:
    path = tmp_path / "initiative.json"
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: 0.0)
    monkeypatch.setattr("app.brain.humor.own_mood", lambda **kw: {"key": "mischievous", "adult_ok": True})
    # При rng, который даёт <0.45 на выбор категории, будет пошло-томная реплика.
    rng = random.Random(1)
    d = initiative.maybe_initiative(now=datetime(2026, 12, 21, 20, 0), cfg=_cfg(initiative_chance=1.0), rng=rng, force=True, path=path)
    assert d and d["kind"] == "sultry" and d["tone"] == "sultry"
    assert d["text"] in initiative.INITIATIVE_BANKS["sultry"]
    assert "пошл" in __import__("app.voice.emotion", fromlist=["x"]).EMOTION_LABELS["sultry"].casefold()
