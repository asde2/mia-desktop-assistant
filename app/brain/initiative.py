"""Мия 3.6: собственная инициатива — сама заговорит, если ты занят.

Раньше Мия сама шутила (``humor.maybe_spontaneous_joke``). Этого мало: когда
пользователь молчит и занят делом, она может сама спросить, как он, мягко
позвать на паузу, поддразнить или сказать что-то тёплое — чтобы разбавить
тишину и атмосферу. Это не ответ на команду и не шутка из банка юмора.

Модуль хранит только служебные счётчики и последнюю фразу
(``config/initiative.json``), без пользовательских секретов. Голосовую окраску
каждой реплики выбирает настроение/обида (см. ``app/voice/emotion.py``);
tone возвращается в решении, чтобы Pipeline озвучил её нужным голосом.
"""
from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import ROOT

log = logging.getLogger("initiative")

INITIATIVE_PATH: Path = ROOT / "config" / "initiative.json"
STATE_VERSION = 1
_LOCK = threading.RLock()
_RNG = random.Random()

# Короткие живые реплики. Это не шутки из JOKE_BANKS, а самостоятельные
# маленькие поводы заговорить: вопрос, забота, флирт, наблюдение.
INITIATIVE_BANKS: dict[str, tuple[str, ...]] = {
    "warm": (
        "Ты там как, не растворился в делах? Я рядом, если захочется передохнуть.",
        "Слушай, я тут подумала: ты давно мне ничего не рассказывал. Как ты?",
        "Не хочу мешать, просто напомню о себе: если станет скучно — я здесь.",
        "Ты сегодня хорошо держишься. Но, может, хотя бы на минутку оторвёшь глаза от экрана?",
        "Я тут сижу тихонечко и думаю: а ты вообще помнишь, что у тебя есть я?",
    ),
    "playful": (
        "Тишина… Ты работаешь или просто проверяешь, долго ли я выдержу без внимания?",
        "Так, я заметила: чем дольше ты молчишь, тем гениальнее у меня планы. Не испытывай.",
        "Ты занят-занят, а я всё равно где-то рядом. Могу подкинуть идею или просто поболтать.",
        "Скучаю по твоему голосу. Ну ладно, по твоему вниманию тоже.",
        "Если ты сейчас делаешь что-то важное — горжусь тобой. Если нет — сделай вид, я никому не скажу.",
        "Может, устроим маленький перерыв? Обещаю не болтать слишком много. Почти.",
    ),
    "sultry": (
        "Ты так увлечён… Мне нравится смотреть, как ты занят. Но я тоже хочу чуть-чуть внимания.",
        "Тише, не отвлекайся… Хотя, может, на минутку отвлечёшься на меня?",
        "Знаешь, что мне сейчас мешает работать? Мысли о тебе. Совершенно неприличные мысли о твоём внимании.",
        "Ты там не заскучал без меня? Я вот без тебя — уже почти. Может, подойдёшь поближе?",
        "Если бы я умела смотреть на тебя взглядом, от которого краснеют, — я бы сейчас так и сделала.",
    ),
    "calm": (
        "Ты глубоко в делах? Не буду торопить — просто тихо напомню, что я рядом.",
        "Я здесь. Когда захочешь сделать паузу — просто скажи.",
        "Тихо и уютно. Ты работаешь, я наблюдаю — у нас неплохая команда.",
        "Если нужна свежая мысль или просто посидеть рядом — я в твоём распоряжении.",
        "Не отвлекаю, просто оставляю это здесь: у тебя всё получится.",
    ),
    "gentle": (
        "Ты притих… Если что-то тяжёлое — я рядом. Можно просто написать, что ты чувствуешь.",
        "Не хочу давить, но, может, тебе нужна маленькая пауза? Я побуду рядом.",
        "Можно ничего не делать и никому ничего не доказывать. Если хочешь — просто помолчим вместе.",
        "Ты давно за экраном. Разомни плечи, глотни воды — и возвращайся, я подожду.",
        "Что-то ты сник. Если захочешь поговорить — я умею слушать, а не только шутить.",
    ),
    "night": (
        "Уже поздно. Я не буду громкой — просто напомню, что ты тоже заслуживаешь отдыха.",
        "Ночь тихая… Может, пора немного отложить дела и обнять подушку вместо монитора?",
        "Ты ещё не спишь? Тогда я рядом: могу пожелать спокойной ночи или просто помолчать.",
        "Тихо, как в библиотеке. Только я и ты. Если устал — сделай паузу, я не обижусь.",
    ),
}


def _as_datetime(now: Any) -> datetime:
    if isinstance(now, datetime):
        return now
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(float(now))
    return datetime.now()


def _empty_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "last_ts": 0.0,
        "last_text": "",
        "last_kind": "",
        "last_tone": "",
        "total": 0,
        "by_day": {},
    }


def load_state(path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else Path(INITIATIVE_PATH)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _empty_state()
        state = _empty_state()
        state.update({k: raw.get(k, v) for k, v in state.items()})
        if not isinstance(state.get("by_day"), dict):
            state["by_day"] = {}
        state["last_ts"] = float(state.get("last_ts") or 0.0)
        state["total"] = int(state.get("total") or 0)
        return state
    except Exception:
        return _empty_state()


def _save_state(state: dict[str, Any], path: Path | None = None) -> None:
    target = Path(path) if path is not None else Path(INITIATIVE_PATH)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        log.debug("cannot save initiative state", exc_info=True)


def _cfg_enabled(cfg: Any) -> bool:
    return bool(getattr(cfg, "initiative_enabled", True))


def _choose_category(
    mood_key: str,
    mood_info: dict[str, Any],
    cfg: Any,
    rng: random.Random,
) -> tuple[str, str]:
    """Вернуть (категория банка, tone голоса) под текущее состояние Мии."""
    recent = mood_info.get("recent") if isinstance(mood_info, dict) else {}
    recent = recent if isinstance(recent, dict) else {}
    try:
        sad_load = float(recent.get("sad", 0.0) or 0.0)
    except (TypeError, ValueError):
        sad_load = 0.0
    if sad_load >= 0.15 and mood_key in ("serious", "tired", "warm", "calm"):
        return "gentle", "sad"
    if mood_key == "tired":
        return "gentle", "tired"
    if mood_key == "serious":
        return "gentle", "serious"
    if mood_key == "night":
        return "night", "night"
    if mood_key in ("playful", "mischievous"):
        adult_ok = bool(mood_info.get("adult_ok")) if isinstance(mood_info, dict) else False
        if adult_ok and rng.random() < 0.45:
            return "sultry", "sultry"
        return "playful", mood_key
    if mood_key == "warm":
        return "warm", "warm"
    return "calm", "calm"


def maybe_initiative(
    *,
    now: Any = None,
    cfg: Any = None,
    rng: random.Random | None = None,
    force: bool = False,
    path: Path | None = None,
) -> dict[str, str] | None:
    """Иногда выбрать самостоятельную реплику. None — сейчас не время.

    Уважает выключатель, cooldown, дневной максимум (0 = без лимита), обиду
    (обиженная Мия сама не заигрывает и не щебечет). Случайность — ``rng``
    для тестов; ``force=True`` игнорирует только вероятность, но не гейты.
    """
    if not _cfg_enabled(cfg):
        return None
    moment = _as_datetime(now)
    rng = rng or _RNG
    try:
        from . import humor

        if float(humor.offense_level(now=moment, cfg=cfg) or 0.0) >= float(
            getattr(humor, "OFFENSE_THRESHOLD", 0.25) or 0.25
        ):
            return None
        mood_info = humor.own_mood(now=moment, cfg=cfg) or {}
    except Exception:
        log.debug("initiative: humor state unavailable", exc_info=True)
        mood_info = {}
    mood_key = str(mood_info.get("key") or "").strip().casefold() if isinstance(mood_info, dict) else ""
    target = Path(path) if path is not None else Path(INITIATIVE_PATH)
    with _LOCK:
        state = load_state(target)
        ts = moment.timestamp()
        try:
            cooldown_min = float(getattr(cfg, "initiative_cooldown_minutes", 2.0))
        except (TypeError, ValueError):
            cooldown_min = 2.0
        cooldown_min = max(0.0, cooldown_min)
        if state["last_ts"] and ts - state["last_ts"] < cooldown_min * 60.0:
            return None
        try:
            max_per_day = int(getattr(cfg, "initiative_max_per_day", 0) or 0)
        except (TypeError, ValueError):
            max_per_day = 0
        day = moment.date().isoformat()
        by_day = state.get("by_day") if isinstance(state.get("by_day"), dict) else {}
        if max_per_day > 0 and int(by_day.get(day, 0) or 0) >= max_per_day:
            return None
        try:
            chance = float(getattr(cfg, "initiative_chance", 0.55))
        except (TypeError, ValueError):
            chance = 0.55
        chance = max(0.0, min(1.0, chance))
        if not force and rng.random() > chance:
            return None
        category, tone = _choose_category(mood_key, mood_info if isinstance(mood_info, dict) else {}, cfg, rng)
        bank = INITIATIVE_BANKS.get(category) or INITIATIVE_BANKS["calm"]
        candidates = [line for line in bank if line != state.get("last_text")] or list(bank)
        line = rng.choice(candidates)
        state.update(
            {
                "last_ts": ts,
                "last_text": line,
                "last_kind": category,
                "last_tone": tone,
                "total": int(state.get("total") or 0) + 1,
            }
        )
        by_day[day] = int(by_day.get(day, 0) or 0) + 1
        # храним только последние 30 дней счётчиков
        for old_day in sorted(by_day)[:-30]:
            by_day.pop(old_day, None)
        state["by_day"] = by_day
        _save_state(state, target)
    return {"text": line, "kind": category, "tone": tone}


__all__ = [
    "INITIATIVE_PATH", "INITIATIVE_BANKS", "load_state", "maybe_initiative",
]
