"""Мия 3.7: эмоция на каждую фразу, живые паузы, микро-вариации.

Модель сама помечает фразы интонацией: «[игриво] Ну наконец-то! [тепло] Я рада».
Метки слышны (меняют голос), но никогда не показываются на экране и не
произносятся вслух.
"""
from __future__ import annotations

import re
import zlib

# Метка -> ключ профиля из app/voice/emotion.py
TAGS: dict[str, str] = {
    "нейтрально": "neutral", "обычно": "neutral",
    "тепло": "warm", "нежно": "warm", "ласково": "warm", "с улыбкой": "warm",
    "игриво": "playful", "радостно": "playful", "весело": "playful",
    "удивлённо": "playful", "удивленно": "playful",
    "смеётся": "playful", "смеется": "playful", "смеясь": "playful",
    "озорно": "mischievous", "дерзко": "mischievous", "ехидно": "mischievous",
    "с иронией": "mischievous", "иронично": "mischievous",
    "томно": "sultry",
    "спокойно": "calm", "задумчиво": "calm", "вздыхает": "tired",
    "устало": "tired", "грустно": "sad", "сочувственно": "sad", "с сочувствием": "sad",
    "серьёзно": "serious", "серьезно": "serious", "уверенно": "serious",
    "шёпотом": "night", "шепотом": "night", "тихо": "night",
    "обиженно": "offended", "сердито": "angry", "раздражённо": "angry", "раздраженно": "angry",
}
# Обратный перевод: чем помечать прошлые ответы в истории диалога.
STYLE_TO_TAG: dict[str, str] = {
    "neutral": "спокойно", "warm": "тепло", "playful": "игриво",
    "mischievous": "озорно", "sultry": "томно", "calm": "спокойно",
    "tired": "устало", "sad": "сочувственно", "serious": "серьёзно",
    "night": "тихо", "offended": "обиженно", "angry": "сердито",
}

_TAG_ALT = "|".join(sorted((re.escape(tag) for tag in TAGS), key=len, reverse=True))
_TAG_RE = re.compile(rf"\[\s*({_TAG_ALT})\s*\][ \t]*", re.IGNORECASE)
_MAX_TAG = max(len(tag) for tag in TAGS) + 6


def strip_tags(text: str) -> str:
    """Убрать известные метки; обычные скобки вроде «[1]» остаются."""
    return _TAG_RE.sub("", str(text or ""))


def split_style(text: str) -> tuple[str | None, str]:
    """(стиль первой метки или None, текст без меток)."""
    match = _TAG_RE.search(str(text or ""))
    style = TAGS.get(match.group(1).casefold()) if match else None
    return style, strip_tags(text).strip()


def first_tag(text: str) -> str | None:
    """Сама метка («смеётся»): по ней выбирается движение тела."""
    match = _TAG_RE.search(str(text or ""))
    return match.group(1).casefold() if match else None


class TagFilter:
    """Потоковая чистка: метка может прийти разорванной на несколько кусков."""

    def __init__(self) -> None:
        self._tail = ""
        self._after_tag = False  # пробел после метки мог прийти следующим куском

    def feed(self, piece: str) -> str:
        raw = self._tail + str(piece or "")
        self._tail = ""
        if self._after_tag:
            raw = raw.lstrip(" \t")
            if not raw:
                return ""
        text = strip_tags(raw)
        matches = list(_TAG_RE.finditer(raw))
        self._after_tag = bool(matches) and matches[-1].end() == len(raw)
        start = text.rfind("[")
        if start >= 0 and "]" not in text[start:] and len(text) - start <= _MAX_TAG:
            text, self._tail = text[:start], text[start:]
        return text

    def flush(self) -> str:
        text, self._tail = strip_tags(self._tail), ""
        return text


# ------------------------------------------------------------------ паузы
_SLOW = {"calm": 1.2, "tired": 1.45, "sad": 1.45, "night": 1.35, "sultry": 1.3,
         "serious": 1.15, "warm": 1.1, "offended": 1.25,
         "playful": 0.8, "mischievous": 0.7, "angry": 0.7}


def pause_after(text: str, style: str | None = None) -> float:
    """Пауза после фразы в секундах: зависит от знака и настроения."""
    clean = str(text or "").rstrip(" »」』”\"')")
    if not clean:
        return 0.0
    if clean.endswith(("...", "…")):
        base = 0.42
    elif clean.endswith(("?", "？")):
        base = 0.30
    elif clean.endswith(("!", "！")):
        base = 0.20
    elif clean.endswith((".", "。")):
        base = 0.24
    else:
        base = 0.10
    return round(base * _SLOW.get(str(style or ""), 1.0), 3)


_LAUGH_RE = re.compile(r"\b(?:а?ха(?:-?ха)+|хи(?:-?хи)+)\b", re.IGNORECASE)
_SAD_RE = re.compile(r"\b(?:жаль|сочувствую|грустно|обидно|мне так жаль|тяжело)\b", re.IGNORECASE)


def guess_style(text: str) -> str | None:
    """Интонация по самой фразе, если модель или заготовка не поставили метку."""
    clean = str(text or "").strip()
    if _SAD_RE.search(clean):
        return "sad"
    if _LAUGH_RE.search(clean) or clean.endswith(("!", "?!", "!?", "！")):
        return "playful"
    if clean.endswith(("?", "？")):
        return "warm"
    return None


def micro_variation(text: str) -> tuple[float, float]:
    """(сдвиг тона в полутонах, множитель темпа): живой человек не метроном.

    Зависит только от текста, поэтому повтор фразы звучит так же и кэш работает.
    """
    seed = zlib.crc32(str(text or "").encode("utf-8"))
    a = (seed & 0xFFFF) / 0xFFFF * 2.0 - 1.0
    b = (seed >> 16) / 0xFFFF * 2.0 - 1.0
    return round(a * 0.22, 3), round(1.0 + b * 0.035, 4)


__all__ = ["TAGS", "STYLE_TO_TAG", "TagFilter", "strip_tags", "split_style", "first_tag",
           "pause_after", "guess_style", "micro_variation"]
