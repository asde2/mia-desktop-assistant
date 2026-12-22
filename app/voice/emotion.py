"""Мия 3.6: эмоциональная окраска голоса.

Голос Мии меняется вместе с её настроением и обидой.  Модуль не синтезирует
звук — он описывает *профиль просодии* (тон, темп, громкость, небольшую
дрожь) и умеет превратить его в параметры для Piper, Edge TTS и SAPI.
Реальные эффекты живут в ``app/voice/tts.py`` и ``app/voice/fx.py``.

Ключи профилей совпадают с английскими ключами ``humor.own_mood()["key"]``
(``warm``, ``playful``, ``mischievous``, ``calm``, ``tired``, ``serious``,
``night``) плюс ``neutral`` и ``offended``.  Обида важнее настроения: пока
уровень обиды не ниже порога, звучит профиль ``offended``.

Все величины дельты заданы относительно обычного голоса Мии и множатся на
``voice_emotion_strength`` (0 — ровный голос, 1 — обычная выразительность,
2 — подчёркнуто). :
    tone:     полутона к базовому питчу (положительные — выше и звонче)
    pace:     множитель скорости речи относительно нейтральной (1.0 = как было)
    gain:     множитель громкости относительно нейтральной
    edge_rate_delta_percent / edge_pitch_delta_hz: добавка к базовым Edge-строкам
    piper noise: выразительность/вариативность оффлайн-голоса
    tremolo:  лёгкая дрожь (для обиды), Гц и глубина 0..1
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

__all__ = [
    "VOICE_EMOTIONS",
    "ANGER_THRESHOLD",
    "MOOD_TO_EMOTION",
    "EMOTION_LABELS",
    "VOICE_EMOTION_LABELS",
    "VoiceProfile",
    "PROFILES",
    "profile_for",
    "resolve_emotion",
    "current_emotion",
    "requested_emotion",
    "format_edge_rate",
    "format_edge_pitch",
    "format_edge_volume",
    "describe_emotion",
    "clamp_strength",
]

# Ключи в порядке «от нейтрального к эмоциям» — удобно для документации/QA.
VOICE_EMOTIONS: tuple[str, ...] = (
    "neutral", "warm", "playful", "mischievous", "sultry", "calm",
    "tired", "sad", "serious", "night", "offended", "angry",
)

# Английские ключи humor.own_mood() → профиль голоса.
MOOD_TO_EMOTION: dict[str, str] = {
    "warm": "warm",
    "playful": "playful",
    "mischievous": "mischievous",
    "calm": "calm",
    "tired": "tired",
    "serious": "serious",
    "night": "night",
}

# Русские названия (для логов/документов/команды нормализации).
EMOTION_LABELS: dict[str, str] = {
    "neutral": "обычный",
    "warm": "тёплый",
    "playful": "игривый и возбуждённый",
    "mischievous": "озорной и возбуждённый",
    "sultry": "пошлый, томный",
    "calm": "спокойный",
    "tired": "усталый",
    "sad": "грустный",
    "serious": "серьёзный",
    "night": "ночной, притихший",
    "offended": "обиженный",
    "angry": "злой",
}
VOICE_EMOTION_LABELS = EMOTION_LABELS

# Русские названия настроений/эмоций, которые тоже принимаем как алиасы.
_ALIASES: dict[str, str] = {
    "обычный": "neutral", "нейтральный": "neutral", "neutral": "neutral",
    "теплый": "warm", "тёплый": "warm", "теплое": "warm", "тёплое": "warm", "warm": "warm",
    "игривый": "playful", "игривая": "playful", "игривое": "playful",
    "игриво": "playful", "игрива": "playful", "playful": "playful", "возбужденный": "playful",
    "возбуждённый": "playful", "возбуждена": "playful",
    "пошлый": "sultry", "пошлая": "sultry", "пошлое": "sultry", "пошло": "sultry",
    "пошлым": "sultry", "пошлой": "sultry", "томный": "sultry", "томная": "sultry",
    "томно": "sultry", "соблазнительный": "sultry", "соблазнительно": "sultry",
    "томным": "sultry", "томной": "sultry",
    "страстный": "sultry", "страстно": "sultry", "похотливый": "sultry",
    "похотливо": "sultry", "флирт": "sultry", "флиртовый": "sultry", "sultry": "sultry",
    "озорной": "mischievous", "озорная": "mischievous", "озорное": "mischievous",
    "озорно": "mischievous", "mischievous": "mischievous", "шаловливый": "mischievous",
    "спокойный": "calm", "спокойная": "calm", "спокойное": "calm",
    "спокойно": "calm", "calm": "calm",
    "усталый": "tired", "усталая": "tired", "усталое": "tired",
    "устала": "tired", "устал": "tired", "tired": "tired",
    "грустный": "sad", "грустная": "sad", "грустное": "sad", "грустно": "sad",
    "печальный": "sad", "печально": "sad", "унылый": "sad", "уныло": "sad",
    "жалобный": "sad", "жалобно": "sad", "тоскливый": "sad", "тоскливо": "sad",
    "грустным": "sad", "грустной": "sad",
    "sad": "sad",
    "серьезный": "serious", "серьёзный": "serious", "серьезная": "serious",
    "серьёзная": "serious", "серьезное": "serious", "серьёзное": "serious", "serious": "serious",
    "ночной": "night", "ночная": "night", "ночное": "night", "night": "night",
    "обиженный": "offended", "обиженная": "offended", "обиженное": "offended",
    "обижена": "offended", "обиделся": "offended", "обиделась": "offended",
    "обида": "offended", "обиженно": "offended", "offended": "offended",
    "злой": "angry", "злая": "angry", "злое": "angry", "зло": "angry",
    "злым": "angry", "злой": "angry",
    "сердитый": "angry", "сердито": "angry", "гневный": "angry", "гневно": "angry",
    "агрессивный": "angry", "агрессивно": "angry", "раздраженный": "angry",
    "раздражённый": "angry", "бешеный": "angry", "рычать": "angry", "angry": "angry",
}

_BASE_NOISE = 0.667
_BASE_NOISE_W = 0.8
# Уровень обиды, после которого обиженный голос переходит в злой (два оскорбления
# подряд без извинения: 0.4 + 0.4 = 0.8 ≥ 0.65).
ANGER_THRESHOLD = 0.65


@dataclass(frozen=True)
class VoiceProfile:
    """Готовая просодия одного эмоционального состояния (уже с силой)."""

    key: str
    label: str
    pitch_semitones: float = 0.0      # дельта к общей высоте голоса
    pace: float = 1.0                # множитель скорости речи к нейтральной
    gain: float = 1.0                # множитель громкости к нейтральной
    edge_rate_delta_percent: int = 0
    edge_pitch_delta_hz: int = 0
    noise_scale: float = _BASE_NOISE
    noise_w_scale: float = _BASE_NOISE_W
    tremolo_hz: float = 0.0
    tremolo_depth: float = 0.0

    @property
    def piper_length_scale(self) -> float:
        """Скомпенсированный ``length_scale`` для Piper.

        Подъём тона ресемплингом ускоряет речь; Piper замедляется заранее,
        чтобы итоговая скорость равнялась ровно ``pace``.  Для нейтрального
        профиля (0 полутонов, pace=1) длина остаётся 1.0 — прежний голос.
        """
        return float(2.0 ** (self.pitch_semitones / 12.0) / self.pace)

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "pitch_semitones": round(self.pitch_semitones, 3),
            "pace": round(self.pace, 3),
            "gain": round(self.gain, 3),
            "edge_rate_delta_percent": self.edge_rate_delta_percent,
            "edge_pitch_delta_hz": self.edge_pitch_delta_hz,
            "piper_length_scale": round(self.piper_length_scale, 3),
            "noise_scale": round(self.noise_scale, 3),
            "noise_w_scale": round(self.noise_w_scale, 3),
            "tremolo_hz": self.tremolo_hz,
            "tremolo_depth": round(self.tremolo_depth, 3),
        }


# Сырые (сила = 1) параметры.  Названия профилей — в EMOTION_LABELS.
_RAW: dict[str, dict[str, float]] = {
    "neutral": dict(
        pitch=0.0, pace=1.0, gain=1.0, edge_rate=0, edge_pitch=0,
        noise=_BASE_NOISE, noise_w=_BASE_NOISE_W, trem_hz=0.0, trem=0.0,
    ),
    # Тёплый: чуть ниже/медленнее и мягче, как домашний вечер.
    "warm": dict(
        pitch=-0.25, pace=0.96, gain=1.0, edge_rate=-3, edge_pitch=-3,
        noise=0.68, noise_w=0.82, trem_hz=0.0, trem=0.0,
    ),
    # Игривый: заметно выше, быстрее и громче — «возбуждённый», но ещё не озорной.
    "playful": dict(
        pitch=1.0, pace=1.20, gain=1.10, edge_rate=12, edge_pitch=12,
        noise=0.72, noise_w=0.86, trem_hz=0.0, trem=0.0,
    ),
    # Озорной: самый звонкий и быстрый, с искрой и напором.
    "mischievous": dict(
        pitch=1.35, pace=1.28, gain=1.15, edge_rate=18, edge_pitch=18,
        noise=0.78, noise_w=0.92, trem_hz=0.0, trem=0.0,
    ),
    # Пошлый/томный: ниже, медленнее, тише, «бархатнее» и вариативнее — с ленцой.
    "sultry": dict(
        pitch=-0.15, pace=0.88, gain=0.98, edge_rate=-8, edge_pitch=-2,
        noise=0.76, noise_w=0.95, trem_hz=3.2, trem=0.035,
    ),
    # Спокойный: чуть ниже, заметно медленнее, тише и ровнее.
    "calm": dict(
        pitch=-0.4, pace=0.90, gain=0.94, edge_rate=-8, edge_pitch=-5,
        noise=0.62, noise_w=0.75, trem_hz=0.0, trem=0.0,
    ),
    # Усталый: низкий, медленный, тихий, как после длинного дня.
    "tired": dict(
        pitch=-1.6, pace=0.78, gain=0.82, edge_rate=-16, edge_pitch=-12,
        noise=0.58, noise_w=0.68, trem_hz=0.0, trem=0.0,
    ),
    # Грустный: ниже, медленнее, тише, с лёгкой дрожью.
    "sad": dict(
        pitch=-1.1, pace=0.80, gain=0.80, edge_rate=-14, edge_pitch=-8,
        noise=0.58, noise_w=0.72, trem_hz=4.0, trem=0.04,
    ),
    # Серьёзный: ниже, медленнее, тише, без игривой звонкости.
    "serious": dict(
        pitch=-1.2, pace=0.86, gain=0.94, edge_rate=-8, edge_pitch=-8,
        noise=0.60, noise_w=0.72, trem_hz=0.0, trem=0.0,
    ),
    # Ночной: притихший, низкий и тихий, бережёт твой сон.
    "night": dict(
        pitch=-1.0, pace=0.80, gain=0.82, edge_rate=-12, edge_pitch=-8,
        noise=0.58, noise_w=0.70, trem_hz=0.0, trem=0.0,
    ),
    # Обиженный: ниже, медленнее, тише, с лёгкой дрожью в голосе.
    "offended": dict(
        pitch=-1.3, pace=0.84, gain=0.86, edge_rate=-12, edge_pitch=-10,
        noise=0.56, noise_w=0.66, trem_hz=4.6, trem=0.06,
    ),
    # Злой: ниже, быстрее, громче, резче — голос «поднялся» от обиды.
    "angry": dict(
        pitch=-0.6, pace=1.12, gain=1.20, edge_rate=10, edge_pitch=-5,
        noise=0.55, noise_w=0.60, trem_hz=0.0, trem=0.0,
    ),
}


def clamp_strength(value: Any) -> float:
    """Привести ``voice_emotion_strength`` к 0..2 (терпит None/строки)."""
    try:
        s = float(value)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(s):
        return 1.0
    return max(0.0, min(2.0, s))


def _normalize(text: Any) -> str:
    return str(text or "").strip().casefold().replace("ё", "е")


def resolve_emotion(style: Any) -> str:
    """Нормализовать ключ/русское название эмоции; неизвестное → neutral."""
    raw = str(style or "").strip()
    if raw in _RAW:
        return raw
    low = _normalize(raw)
    if low in _RAW:
        return low
    if low in _ALIASES:
        return _ALIASES[low]
    # «игривое настроение» / «обиженный голос» — ищем известное слово.
    for word in re.split(r"[^a-zа-я0-9]+", low):
        if word in _ALIASES:
            return _ALIASES[word]
        if word in _RAW:
            return word
    return "neutral"


def profile_for(style: Any = None, *, strength: Any = 1.0) -> VoiceProfile:
    """Вернуть профиль просодии для эмоции с учётом силы выразительности."""
    key = resolve_emotion(style)
    s = clamp_strength(strength)
    raw = _RAW[key]
    if key == "neutral" or s == 0.0:
        return VoiceProfile(key="neutral", label=EMOTION_LABELS["neutral"])
    pitch = float(raw["pitch"]) * s
    pace = 1.0 + (float(raw["pace"]) - 1.0) * s
    gain = 1.0 + (float(raw["gain"]) - 1.0) * s
    # Нижняя граница темпа/громкости — чтобы при strength=2 голос не исчез.
    pace = max(0.55, min(1.6, pace))
    gain = max(0.55, min(1.4, gain))
    return VoiceProfile(
        key=key,
        label=EMOTION_LABELS[key],
        pitch_semitones=round(pitch, 3),
        pace=round(pace, 3),
        gain=round(gain, 3),
        edge_rate_delta_percent=int(round(float(raw["edge_rate"]) * s)),
        edge_pitch_delta_hz=int(round(float(raw["edge_pitch"]) * s)),
        noise_scale=round(_BASE_NOISE + (float(raw["noise"]) - _BASE_NOISE) * s, 3),
        noise_w_scale=round(_BASE_NOISE_W + (float(raw["noise_w"]) - _BASE_NOISE_W) * s, 3),
        tremolo_hz=float(raw["trem_hz"]),
        tremolo_depth=round(float(raw["trem"]) * s, 4),
    )


# Предвычисленные профили по умолчанию (сила 1) — удобно для документации/QA.
PROFILES: dict[str, VoiceProfile] = {key: profile_for(key) for key in VOICE_EMOTIONS}


def format_edge_rate(base_rate: Any, profile: VoiceProfile) -> str:
    """Прибавить к Edge-строке темпа (``+6%``) дельту профиля."""
    base = _parse_signed_number(base_rate, suffix_percent=True)
    value = int(round(base + profile.edge_rate_delta_percent))
    value = max(-60, min(100, value))
    return f"{value:+d}%"


def format_edge_pitch(base_pitch: Any, profile: VoiceProfile) -> str:
    """Прибавить к Edge-строке тона (``+22Hz``) дельту профиля."""
    base = _parse_signed_number(base_pitch, suffix_percent=False)
    value = int(round(base + profile.edge_pitch_delta_hz))
    value = max(-80, min(120, value))
    return f"{value:+d}Hz"


def format_edge_volume(profile: VoiceProfile) -> str:
    """Громкость Edge как дельта в процентах от обычной."""
    value = int(round((profile.gain - 1.0) * 100))
    value = max(-50, min(50, value))
    return f"{value:+d}%"


def _parse_signed_number(value: Any, *, suffix_percent: bool) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value or "").strip().casefold()
    match = re.search(r"[+-]?\d+(?:[.,]\d+)?", text)
    if not match:
        return 0.0
    try:
        number = float(match.group(0).replace(",", "."))
    except ValueError:
        return 0.0
    if suffix_percent and "%" not in text:
        return number  # число без % считаем уже percent-числом
    return number


def describe_emotion(style: Any = None) -> str:
    """Короткая строка для лога/документации."""
    p = PROFILES.get(resolve_emotion(style)) or profile_for(style)
    return (
        f"{p.key} ({p.label}): {p.pitch_semitones:+.2f} полутона, "
        f"темп ×{p.pace:.2f}, громкость ×{p.gain:.2f}"
        + (f", дрожь {p.tremolo_hz:.1f} Гц / {p.tremolo_depth:.2f}" if p.tremolo_depth else "")
    )


def current_emotion(*, now: datetime | None = None, cfg: Any = None) -> str:
    """Текущий голосовой профиль Мии: обида важнее настроения.

    Не бросает исключений: при сбое/недоступности состояния возвращает
    ``neutral``.  Уважает ``cfg.voice_emotion_enabled``.  Силу профиля
    применяет :func:`profile_for` (в TTS), здесь возвращается только ключ.
    """
    if cfg is not None and not bool(getattr(cfg, "voice_emotion_enabled", True)):
        return "neutral"
    try:
        from ..brain import humor

        moment = now or datetime.now()
        level = float(humor.offense_level(now=moment, cfg=cfg) or 0.0)
        threshold = float(getattr(humor, "OFFENSE_THRESHOLD", 0.25) or 0.25)
        if level >= ANGER_THRESHOLD:
            return "angry"
        if level >= threshold:
            return "offended"
        info = humor.own_mood(now=moment, cfg=cfg) or {}
        if isinstance(info, Mapping):
            key = str(info.get("key") or "").strip().casefold()
            if key in MOOD_TO_EMOTION:
                mapped = MOOD_TO_EMOTION[key]
                # Серьёзность после твоей грусти звучит не строго, а по-грустному
                # сочувственно (если недавняя грусть в настроении заметна).
                try:
                    recent = info.get("recent") or {}
                    if mapped == "serious" and float(recent.get("sad", 0.0) or 0.0) >= 0.15:
                        return "sad"
                except Exception:
                    pass
                return mapped
            mood = str(info.get("mood") or "").strip().casefold().replace("ё", "е")
            legacy = {
                "теплое": "warm", "игривое": "playful", "озорное": "mischievous",
                "спокойное": "calm", "усталое": "tired", "серьезное": "serious",
                "ночное": "night",
            }
            if mood in legacy:
                return legacy[mood]
    except Exception:
        return "neutral"
    return "neutral"


_TONE_CUES = (
    "голос", "интонац", "тоном", "тон ", "скажи", "говори", "ответь",
    "произнеси", "звучи", "пошути", "рычи", "поговори",
)


def requested_emotion(text: Any) -> str | None:
    """Явная просьба о тоне: «скажи томно/грустно/зло/обычным голосом».

    Возвращает ключ профиля или None.  Без слов-подсказок (голос/тон/скажи/
    пошути/…) обычные фразы («мне грустно», «злая шутка») тон не навязывают —
    там голос сам следует за настроением/обидой.  Отрицание «не говори злым
    голосом» не переключает на злой тон.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    low = raw.casefold().replace("ё", "е")
    if not any(cue in low for cue in _TONE_CUES):
        return None
    # Явные пары «тон + характер» проверяем раньше отдельных слов.
    patterns: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("neutral", ("обычн", "нейтральн", "нормальн", "ровн", "без эмоц")),
        ("sultry", ("пошл", "томн", "соблазн", "сладк", "страстн", "похотл", "флирт", "возбужд")),
        ("sad", ("груст", "печальн", "уныл", "жалобн", "тосклив", "слез")),
        ("angry", ("зл", "сердит", "гневн", "агрессивн", "раздражен", "бешен", "рыч")),
        ("playful", ("игрив", "игрив", "весел", "радостн")),
        ("mischievous", ("озорн", "шаловлив", "дерзк")),
        ("tired", ("устал", "уставш", "сонн")),
        ("serious", ("серьезн", "строг")),
        ("night", ("ночн", "шепот", "тих")),
        ("warm", ("тепл", "нежн", "мягк", "ласков")),
    )
    # «не говори злым голосом» — отрицание перед тоном: не навязываем.
    for pattern, words in patterns:
        for word in words:
            pos = low.find(word)
            if pos < 0:
                continue
            before = low[max(0, pos - 18):pos]
            if any(neg in before for neg in ("не говори", "не скажи", "без ", "не надо", "не таким")):
                continue
            return pattern
    return None
