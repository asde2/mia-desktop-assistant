"""Мия 3.7: голосовые команды про сам голос («смени голос», «говори медленнее»)."""
from __future__ import annotations

import re

from .silero import SPEAKER_LABELS, SPEAKERS

_NAMES = {"ксения": "xenia", "ксению": "xenia", "ксении": "xenia",
          "бая": "baya", "баю": "baya", "баи": "baya",
          "ксюша": "kseniya", "ксюшу": "kseniya", "ксюши": "kseniya"}
_CHANGE = re.compile(r"^(?:смени|поменяй|измени|другой) (?:свой )?голос$|^давай другой голос$")
_PICK = re.compile(r"^(?:включи |поставь |выбери |говори )?голос(?:ом)? (\w+)$")
_LIST = re.compile(r"^(?:какие у тебя (?:есть )?голоса|покажи голоса|список голосов)$")
_SPEED = (
    (re.compile(r"^(?:говори|рассказывай) (?:чуть |немного )?(?:медленнее|помедленнее)$"), -0.1),
    (re.compile(r"^(?:говори|рассказывай) (?:чуть |немного )?(?:быстрее|побыстрее)$"), 0.1),
    (re.compile(r"^(?:говори с обычной скоростью|верни обычную скорость|обычная скорость)$"), None),
)


_ACCENT = (
    (re.compile(r"^(?:убери|выключи|отключи) (?:китайский )?акцент$|^(?:говори|скажи) без акцента$"), 0),
    (re.compile(r"^(?:верни|включи) (?:китайский )?акцент$|^(?:говори )?с (?:легким |китайским )?акцентом$"), 1),
    (re.compile(r"^(?:включи |говори с )?сильн(?:ый|ым) акцент(?:ом)?$"), 2),
    (re.compile(r"^(?:сделай )?акцент (?:по)?сильнее$|^больше акцента$"), "+"),
    (re.compile(r"^(?:сделай )?акцент (?:по)?слабее$|^меньше акцента$"), "-"),
)
_ACCENT_REPLIES = {0: "Хорошо, говорю без акцента.", 1: "Хао, пусть будет лёгкий акцент.",
                   2: "Айя, теперь акцент сильный! Разберёшь?"}


def _accent(norm: str, cfg, tts) -> str | None:
    for pattern, target in _ACCENT:
        if not pattern.match(norm):
            continue
        current = int(getattr(cfg, "accent_level", 0))
        level = max(0, min(2, current + (1 if target == "+" else -1))) if isinstance(target, str) else target
        if level and not (tts.silero.ready and tts.silero.accent_ready):
            return "Для акцента запусти ещё раз install_voice в моей папке, там появился новый шаг."
        cfg.accent_level = tts.accent_level = level
        cfg.save()
        return _ACCENT_REPLIES[level]
    return None


def handle(text: str, cfg, tts) -> str | None:
    """Выполнить команду и вернуть ответ (он уже прозвучит новым голосом)."""
    norm = re.sub(r"[^\w\s]+", " ", str(text or "").casefold().replace("ё", "е"))
    norm = re.sub(r"\b(?:мия|миа|пожалуйста)\b", " ", norm)
    norm = " ".join(norm.split())
    for pattern, step in _SPEED:
        if pattern.match(norm):
            current = float(getattr(cfg, "voice_speed", 1.0))
            speed = 1.0 if step is None else round(max(0.7, min(1.4, current + step)), 2)
            if step is not None and speed == current:
                return "Дальше уже будет неразборчиво, оставлю так."
            cfg.voice_speed = tts.speed = speed
            cfg.save()
            return "Хорошо, вот так лучше?" if step is not None else "Вернула обычную скорость."
    accent = _accent(norm, cfg, tts)
    if accent:
        return accent
    picked = _PICK.match(norm)
    speaker = _NAMES.get(picked.group(1)) if picked else None
    if not (speaker or _CHANGE.match(norm) or _LIST.match(norm)):
        return None
    if not tts.silero.ready:
        return ("Живые голоса пока не установлены. Запусти файл install_voice в моей папке, "
                "и я смогу их переключать.")
    current = str(getattr(cfg, "silero_speaker", SPEAKERS[0]))
    if _LIST.match(norm):
        names = ", ".join(SPEAKER_LABELS[s] for s in SPEAKERS)
        return f"У меня три голоса: {names}. Сейчас {SPEAKER_LABELS.get(current, current)}."
    if speaker is None:
        index = SPEAKERS.index(current) if current in SPEAKERS else -1
        speaker = SPEAKERS[(index + 1) % len(SPEAKERS)]
    cfg.silero_speaker = tts.silero_speaker = speaker
    cfg.save()
    return f"Теперь я говорю голосом «{SPEAKER_LABELS[speaker]}». Как тебе?"


__all__ = ["handle"]
