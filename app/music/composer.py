"""Мия 3.0 — собственный композитор: от настроения к MIDI и WAV.

Алгоритм детерминирован по ``seed``: одна и та же идея и seed дают одну и ту же
партитуру.  Мелодия строится из повторяющихся мотивов с вариацией, аккомпанемент
следует выбранной аккордовой последовательности, а стиль задаёт лад, темп,
ритм, тембры и наличие ударных.
"""
from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any

from .. import config as _config
from .midi import write_midi
from .synth import render_wav

log = logging.getLogger("music.composer")

MUSIC_DIR = _config.MUSIC_DIR

NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
_NOTE_ALIASES = {
    "c": 0, "до": 0, "d": 2, "ре": 2, "e": 4, "ми": 4, "f": 5, "фа": 5,
    "g": 7, "соль": 7, "a": 9, "ля": 9, "b": 11, "си": 11, "h": 11,
    "c#": 1, "c-диез": 1, "cis": 1, "db": 1, "ре-бемоль": 1,
    "d#": 3, "d-диез": 3, "dis": 3, "eb": 3, "ми-бемоль": 3,
    "f#": 6, "f-диез": 6, "fis": 6, "gb": 6, "соль-бемоль": 6,
    "g#": 8, "g-диез": 8, "gis": 8, "ab": 8, "ля-бемоль": 8,
    "a#": 10, "a-диез": 10, "ais": 10, "bb": 10, "си-бемоль": 10,
}
SCALES: dict[str, tuple[int, ...]] = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "minor": (0, 2, 3, 5, 7, 8, 10),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10),
}

_R_FAST = [(0, .5), (.5, .5), (1, 1), (2, .5), (2.5, .5), (3, 1)]
_R_WALK = [(0, 1), (1, .5), (1.5, .5), (2, 1), (3, 1)]
_R_BOUNCE = [(0, .5), (.5, .5), (1, .5), (1.5, .5), (2, 1), (3, 1)]
_R_STEP = [(0, 1), (1, 1), (2, .5), (2.5, .5), (3, 1)]
_R_DRIVE_A = [(0, .5), (.5, .5), (1, .5), (1.5, .5), (2, .5), (2.5, .5), (3, .5), (3.5, .5)]
_R_DRIVE_B = [(0, .75), (.75, .75), (1.5, .5), (2, .5), (2.5, .5), (3, .5), (3.5, .5)]
_R_DRIVE_C = [(0, .5), (.5, .5), (1, 1), (2, .5), (2.5, .5), (3, .5), (3.5, .5)]
_R_LONG_A = [(0, 1.5), (1.5, .5), (2, 2)]
_R_LONG_B = [(0, 1), (1, 1), (2, 1.5), (3.5, .5)]
_R_LONG_C = [(0, 2), (2, 1), (3, 1)]
_R_SOFT_A = [(0, .5), (.5, .5), (1, 1), (2, .5), (2.5, .5), (3, 1)]
_R_SOFT_B = [(0, 1), (1, .5), (1.5, .5), (2, 1), (3, 1)]
_R_SOFT_C = [(0, 1.5), (1.5, .5), (2, 1), (3, 1)]
_R_EPIC_A = [(0, 1), (1, 1), (2, .5), (2.5, .5), (3, 1)]
_R_EPIC_B = [(0, .5), (.5, .5), (1, .5), (1.5, .5), (2, 1), (3, 1)]
_R_EPIC_C = [(0, 1), (1, .5), (1.5, .5), (2, 1), (3, .5), (3.5, .5)]
_R_EPIC_D = [(0, 1.5), (1.5, .5), (2, 1), (3, 1)]
_R_MYST_A = [(0, 1.5), (1.5, .5), (2, 1), (3, 1)]
_R_MYST_B = [(0, 1), (1, 1.5), (2.5, .5), (3, 1)]
_R_MYST_C = [(0, .5), (.5, .5), (1, 1), (2, 1.5), (3.5, .5)]
_R_LOFI_A = [(0, .75), (.75, .75), (1.5, .5), (2, 1), (3, .5), (3.5, .5)]
_R_LOFI_B = [(0, 1), (1, .5), (1.5, .5), (2, 1.5), (3.5, .5)]


STYLES: dict[str, dict[str, Any]] = {
    "happy": dict(
        scale="major", bpm=118, progressions=((0, 4, 5, 3), (0, 3, 4, 0), (0, 5, 3, 4)),
        rhythms=(_R_FAST, _R_WALK, _R_BOUNCE, _R_STEP), bass="bounce", arp="soft_eighth",
        drums="pop", seventh=False, melody_vel=78, pad_vel=48, bass_vel=72, arp_vel=34, drum_vel=78,
        keys=("C", "G", "D", "F", "A"),
    ),
    "energetic": dict(
        scale="major", bpm=138, progressions=((0, 5, 3, 4), (0, 4, 5, 3), (0, 3, 4, 0)),
        rhythms=(_R_DRIVE_A, _R_DRIVE_B, _R_DRIVE_C, _R_FAST), bass="pulse", arp="eighth",
        drums="four", seventh=False, melody_vel=88, pad_vel=52, bass_vel=80, arp_vel=38, drum_vel=92,
        keys=("C", "D", "E", "G", "A"),
    ),
    "calm": dict(
        scale="lydian", bpm=74, progressions=((0, 3, 5, 4), (0, 5, 3, 4), (0, 3, 0, 4)),
        rhythms=(_R_LONG_A, _R_LONG_B, _R_LONG_C, _R_SOFT_C), bass="long", arp="soft_quarter",
        drums="none", seventh=True, melody_vel=64, pad_vel=46, bass_vel=55, arp_vel=30, drum_vel=0,
        keys=("C", "F", "G", "D", "A"),
    ),
    "sad": dict(
        scale="minor", bpm=70, progressions=((0, 5, 2, 6), (0, 3, 4, 0), (0, 5, 3, 4)),
        rhythms=(_R_LONG_A, _R_LONG_B, _R_SOFT_C, _R_SOFT_B), bass="long", arp="soft_quarter",
        drums="none", seventh=False, melody_vel=60, pad_vel=44, bass_vel=52, arp_vel=28, drum_vel=0,
        keys=("A", "D", "E", "C", "F"),
    ),
    "romantic": dict(
        scale="major", bpm=84, progressions=((0, 3, 4, 0), (0, 5, 3, 4), (0, 4, 5, 3)),
        rhythms=(_R_SOFT_A, _R_SOFT_B, _R_SOFT_C, _R_FAST), bass="long", arp="soft_eighth",
        drums="none", seventh=True, melody_vel=70, pad_vel=48, bass_vel=58, arp_vel=32, drum_vel=0,
        keys=("F", "C", "G", "A", "D"),
    ),
    "epic": dict(
        scale="minor", bpm=100, progressions=((0, 5, 2, 6), (0, 3, 5, 4), (0, 5, 6, 4)),
        rhythms=(_R_EPIC_A, _R_EPIC_B, _R_EPIC_C, _R_EPIC_D), bass="anthem", arp="eighth",
        drums="epic", seventh=False, melody_vel=94, pad_vel=62, bass_vel=86, arp_vel=42, drum_vel=96,
        keys=("A", "D", "E", "C", "G"),
    ),
    "mysterious": dict(
        scale="dorian", bpm=88, progressions=((0, 1, 0, 6), (0, 5, 1, 4), (0, 2, 5, 1)),
        rhythms=(_R_MYST_A, _R_MYST_B, _R_MYST_C, _R_LONG_C), bass="long", arp="soft_eighth",
        drums="none", seventh=True, melody_vel=68, pad_vel=52, bass_vel=58, arp_vel=36, drum_vel=0,
        keys=("D", "A", "E", "C", "G"),
    ),
    "lofi": dict(
        scale="major", bpm=80, progressions=((0, 5, 3, 4), (0, 3, 5, 4), (0, 4, 3, 5)),
        rhythms=(_R_LOFI_A, _R_LOFI_B, _R_SOFT_B, _R_SOFT_C), bass="lofi", arp="none",
        drums="lofi", seventh=True, melody_vel=68, pad_vel=50, bass_vel=62, arp_vel=30, drum_vel=62,
        keys=("F", "C", "G", "A", "D"),
    ),
}

STYLE_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("sad", ("груст", "печаль", "тоск", "sad", "melanchol", "лиричн", "дожд", "осенн")),
    ("calm", ("спокой", "нежн", "умиротвор", "расслаб", "колыбель", "медитац", "мягк", "воздушн", "calm", "relax", "gentle", "dream", "sleep")),
    ("mysterious", ("таинств", "загадоч", "мрач", "тёмн", "темн", "mysterious", "mystic", "dark", "ночн")),
    ("lofi", ("лоу-фай", "лоу фай", "лоуфай", "lo-fi", "lofi", "чилл", "chill", "уютн", "warm", "trap")),
    ("romantic", ("романт", "любов", "романс", "romantic", "love", "лирическ")),
    ("epic", ("эпич", "эпик", "героич", "оркестр", "битв", "epic", "heroic", "cinematic", "battle")),
    ("energetic", ("энерг", "бодр", "танц", "быстр", "драйв", "спорт", "вечерин", "energetic", "dance", "fast", "drive", "party")),
    ("happy", ("весел", "весёл", "радост", "жизнерадост", "солнечн", "празднич", "игрив", "светл", "happy", "joy", "sunny", "bright", "playful")),
)

_TITLE_PARTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "happy": (("Солнечный", "Радостный", "Светлый", "Весёлый", "Тёплый"), ("рассвет", "полёт", "день", "лучик", "вальс")),
    "energetic": (("Яркий", "Быстрый", "Огненный", "Смелый"), ("ритм", "порыв", "бег", "танец")),
    "calm": (("Тихий", "Лунный", "Мягкий", "Утренний"), ("вечер", "дождь", "ветер", "свет")),
    "sad": (("Грустный", "Осенний", "Тихий", "Далёкий"), ("дождь", "вечер", "мотив", "след")),
    "romantic": (("Нежный", "Романтический", "Лунный", "Тёплый"), ("вальс", "сон", "рассвет", "взгляд")),
    "epic": (("Великий", "Грозный", "Звёздный", "Отважный"), ("поход", "рассвет", "герой", "миф")),
    "mysterious": (("Таинственный", "Ночной", "Тёмный", "Загадочный"), ("лес", "мираж", "шёпот", "путь")),
    "lofi": (("Тёплый", "Уютный", "Вечерний", "Ленивый"), ("бит", "эскиз", "уголок", "дождь")),
}

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


class MusicError(RuntimeError):
    """Raised for invalid composition parameters."""


def _norm_prompt(text: Any) -> str:
    return str(text or "").casefold().replace("ё", "е")


def resolve_style(prompt: str = "", style: str | None = None) -> str:
    """Map explicit style or prompt keywords to one of :data:`STYLES`."""
    raw = _norm_prompt(style).strip()
    if raw and raw not in ("auto", "любой", "любая", "сам", "сама", "авто", "any"):
        if raw in STYLES:
            return raw
        for known, aliases in STYLE_ALIASES:
            if raw == known or any(alias in raw for alias in aliases):
                return known
    text = _norm_prompt(prompt)
    for known, aliases in STYLE_ALIASES:
        if any(alias in text for alias in aliases):
            return known
    return "happy"


def parse_key(value: Any) -> int | None:
    raw = _norm_prompt(value).strip()
    if not raw:
        return None
    # Принимаем «до», «до-диез», «C», «C#», «Bb», «ля минор».
    raw = raw.replace("♯", "#").replace("♭", "b")
    words = raw.replace("-", " ").replace("_", " ").split()
    if not words:
        return None
    first = words[0]
    if len(words) > 1 and first in _NOTE_ALIASES:
        modifier = words[1]
        if modifier in ("диез", "diesz", "sharp"):
            return (_NOTE_ALIASES[first] + 1) % 12
        if modifier in ("бемоль", "flat", "bemol"):
            return (_NOTE_ALIASES[first] - 1) % 12
    if first in _NOTE_ALIASES:
        return _NOTE_ALIASES[first]
    joined = "".join(words[:2])
    if joined in _NOTE_ALIASES:
        return _NOTE_ALIASES[joined]
    return None


def _clean_key_display(root_pc: int, scale_name: str) -> str:
    return f"{NOTE_NAMES[root_pc % 12]} {scale_name}"


def _scale_pitch(root_pc: int, scale: tuple[int, ...], degree: int, base: int = 60) -> int:
    octave, idx = divmod(int(degree), 7)
    return int(base + octave * 12 + root_pc + scale[idx % 7])


def _make_motif(rng: random.Random, rhythms: tuple, *, energy: int = 75) -> list[list[tuple[int, float, float]]]:
    """Build a two-bar motif as (scale-offset, beat-start, duration) lists."""
    motif: list[list[tuple[int, float, float]]] = []
    previous = 2
    for _bar in range(2):
        rhythm = rhythms[rng.randrange(len(rhythms))]
        notes: list[tuple[int, float, float]] = []
        total = len(rhythm)
        for idx, (beat, dur) in enumerate(rhythm):
            strong = beat in (0.0, 2.0) or idx == 0 or (idx == total - 1 and rng.random() < 0.55)
            if strong:
                choices = [0, 2, 4, 7]
                if energy >= 85:
                    choices = [0, 2, 4, 7, 9]
            else:
                choices = [0, 1, 2, 3, 4, 5, 6]
            near = [value for value in choices if abs(value - previous) <= 3]
            offset = rng.choice(near or choices)
            notes.append((int(offset), float(beat), float(dur)))
            previous = offset
        motif.append(notes)
    return motif


def _chord_degrees(degree: int, *, seventh: bool) -> list[int]:
    offsets = [0, 2, 4] + ([6] if seventh else [])
    return [degree + off for off in offsets]


def _drum_track(style_name: str, bars: int, preset: dict[str, Any], rng: random.Random) -> list[dict[str, Any]]:
    kind = str(preset.get("drums") or "none")
    if kind == "none":
        return []
    vel = int(preset.get("drum_vel") or 70)
    events: list[tuple[float, float, int, int]] = []
    for bar in range(bars):
        base = bar * 4.0
        if kind == "pop":
            kick_beats, snare_beats = (0.0, 2.0), (1.0, 3.0)
            hats = [i * 0.5 for i in range(8)]
        elif kind == "four":
            kick_beats, snare_beats = (0.0, 1.0, 2.0, 3.0), (1.0, 3.0)
            hats = [i * 0.5 for i in range(8)]
        elif kind == "epic":
            kick_beats, snare_beats = (0.0, 2.0, 2.75), (1.0, 3.0)
            hats = [0.0, 1.0, 2.0, 3.0, 3.5]
        elif kind == "lofi":
            kick_beats, snare_beats = (0.0, 2.5), (1.0, 3.0)
            hats = [0.0, 0.75, 1.5, 2.0, 2.75, 3.5]
        else:
            continue
        for b in kick_beats:
            events.append((base + b, 0, 36, max(40, vel)))
        for b in snare_beats:
            events.append((base + b, 0, 38, max(35, int(vel * 0.82))))
        for idx, b in enumerate(hats):
            events.append((base + b, 0, 42, max(24, int(vel * (0.52 if idx % 2 else 0.60)))))
        # Небольшой fill в конце каждой 4-тактной фразы.
        if bar % 4 == 3 and bars >= 4 and kind in ("pop", "four", "epic"):
            for b in (3.25, 3.5, 3.75):
                events.append((base + b, 0, 38, max(30, int(vel * 0.55))))
    return [
        {"part": "drums", "start": start, "duration": 0.25, "pitch": pitch, "velocity": velocity}
        for start, _dur, pitch, velocity in events
    ]


def build_composition(
    prompt: str = "",
    style: str = "auto",
    tempo: float | None = None,
    bars: int = 8,
    key: str | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Build a deterministic composition: metadata + notes (no files written)."""
    try:
        bars_i = int(bars)
    except (TypeError, ValueError):
        raise MusicError("количество тактов должно быть числом")
    bars_i = max(2, min(32, bars_i))
    if seed is None:
        seed_i = secrets.randbelow(2**31 - 1) + 1
    else:
        try:
            seed_i = int(seed) & 0x7FFFFFFF
        except (TypeError, ValueError):
            raise MusicError("seed должен быть целым числом")
    style_name = resolve_style(prompt, style)
    preset = STYLES[style_name]
    rng = random.Random(seed_i)
    scale_name = str(preset["scale"])
    scale = SCALES[scale_name]
    root_pc = parse_key(key)
    if root_pc is None:
        keys = preset.get("keys") or ("C",)
        root_pc = parse_key(rng.choice(keys)) or 0
    try:
        bpm_val = float(tempo) if tempo is not None and float(tempo) > 0 else float(preset["bpm"]) + rng.uniform(-4.0, 4.0)
    except (TypeError, ValueError):
        bpm_val = float(preset["bpm"])
    bpm_val = round(max(50.0, min(180.0, bpm_val)), 1)
    progression = list(rng.choice(preset["progressions"]))
    seventh = bool(preset.get("seventh"))

    notes: list[dict[str, Any]] = []
    motif_a = _make_motif(rng, preset["rhythms"], energy=int(preset["melody_vel"]))
    motif_b = _make_motif(rng, preset["rhythms"], energy=int(preset["melody_vel"]))

    for bar in range(bars_i):
        bar_start = bar * 4.0
        chord_deg = progression[bar % len(progression)]
        # --- pad / chords
        for idx, degree in enumerate(_chord_degrees(chord_deg, seventh=seventh)):
            pitch = _scale_pitch(root_pc, scale, degree, base=48)
            notes.append({
                "part": "pad", "start": bar_start, "duration": 3.98,
                "pitch": pitch, "velocity": max(20, min(110, int(preset["pad_vel"]) - idx * 2)),
            })
        # --- bass line
        bass_base = 36
        root_deg = chord_deg
        fifth_deg = chord_deg + 4
        bass_style = str(preset["bass"])
        bass_vel = int(preset["bass_vel"])
        if bass_style == "pulse":
            for i in range(8):
                degree = root_deg if i % 4 in (0, 3) else fifth_deg
                notes.append({"part": "bass", "start": bar_start + i * 0.5, "duration": 0.43,
                              "pitch": _scale_pitch(root_pc, scale, degree, base=bass_base),
                              "velocity": max(30, bass_vel - (8 if i % 2 else 0))})
        elif bass_style == "bounce":
            for beat, degree, dur in ((0.0, root_deg, 1.35), (2.0, fifth_deg, 0.9), (3.0, root_deg, 0.85)):
                notes.append({"part": "bass", "start": bar_start + beat, "duration": dur,
                              "pitch": _scale_pitch(root_pc, scale, degree, base=bass_base),
                              "velocity": bass_vel})
        elif bass_style == "anthem":
            for beat, degree, dur in ((0.0, root_deg, 1.9), (2.0, root_deg, 1.45), (3.5, fifth_deg, 0.4)):
                notes.append({"part": "bass", "start": bar_start + beat, "duration": dur,
                              "pitch": _scale_pitch(root_pc, scale, degree, base=bass_base),
                              "velocity": bass_vel})
        elif bass_style == "lofi":
            for beat, degree, dur in ((0.0, root_deg, 1.7), (2.0, fifth_deg, 1.0)):
                notes.append({"part": "bass", "start": bar_start + beat, "duration": dur,
                              "pitch": _scale_pitch(root_pc, scale, degree, base=bass_base),
                              "velocity": bass_vel})
        else:  # long
            notes.append({"part": "bass", "start": bar_start, "duration": 3.7,
                          "pitch": _scale_pitch(root_pc, scale, root_deg, base=bass_base),
                          "velocity": bass_vel})
        # --- arpeggio / accompaniment
        arp_style = str(preset["arp"])
        if arp_style != "none":
            chord = _chord_degrees(chord_deg, seventh=seventh)
            pattern = [0, 2, 4, 2, 0, 2, 4, 2] if arp_style in ("eighth", "soft_eighth") else [0, 2, 4, 2]
            step = 0.5 if arp_style in ("eighth", "soft_eighth") else 1.0
            arp_vel = int(preset["arp_vel"])
            for i, chord_idx in enumerate(pattern):
                pitch = _scale_pitch(root_pc, scale, chord[chord_idx % len(chord)], base=60)
                notes.append({"part": "arp", "start": bar_start + i * step,
                              "duration": max(0.2, step * 0.86), "pitch": pitch,
                              "velocity": max(16, arp_vel + (4 if i == 0 else 0))})
        # --- melody: чередуем мотивы A/B по двухтактным фразам
        phrase = (bar // 2) % 2
        bar_in_motif = bar % 2
        motif = motif_b if phrase == 1 else motif_a
        for idx, (offset, beat, dur) in enumerate(motif[bar_in_motif]):
            degree = chord_deg + offset
            pitch = _scale_pitch(root_pc, scale, degree, base=60)
            if pitch > 88:
                pitch -= 12
            elif pitch < 55:
                pitch += 12
            velocity = int(preset["melody_vel"])
            # Лёгкая динамика: первая нота такта чуть громче, последняя — тише.
            if idx == 0:
                velocity += 4
            elif idx == len(motif[bar_in_motif]) - 1:
                velocity -= 4
            # Финальная нота пьесы приводит мелодию к тональному устою.
            if bar == bars_i - 1 and idx == len(motif[bar_in_motif]) - 1:
                pitch = _scale_pitch(root_pc, scale, chord_deg, base=60)
                dur = min(4.0 - beat, max(dur, 1.5))
            notes.append({"part": "melody", "start": bar_start + beat,
                          "duration": min(float(dur), 4.0 - float(beat)),
                          "pitch": int(pitch), "velocity": max(30, min(112, velocity))})

    notes.extend(_drum_track(style_name, bars_i, preset, rng))
    notes.sort(key=lambda item: (float(item["start"]), str(item["part"]), int(item["pitch"])))

    adj, nouns = _TITLE_PARTS[style_name]
    title = f"{rng.choice(adj)} {rng.choice(nouns)}"
    return {
        "title": title,
        "style": style_name,
        "prompt": str(prompt or "")[:300],
        "bpm": bpm_val,
        "bars": bars_i,
        "beats_per_bar": 4,
        "key": _clean_key_display(root_pc, scale_name),
        "root_pc": root_pc,
        "scale": scale_name,
        "seed": seed_i,
        "duration_s": round(bars_i * 4 * 60.0 / bpm_val, 2),
        "created": float(time.time()),
        "notes": notes,
    }


def _slugify(text: str) -> str:
    out: list[str] = []
    for ch in str(text or "").casefold():
        if ch in _TRANSLIT:
            out.append(_TRANSLIT[ch])
        elif ch.isalnum() and ord(ch) < 128:
            out.append(ch)
        else:
            out.append("-")
    slug = re.sub(r"-+", "-", "".join(out)).strip("-")
    return (slug[:48] or "mia-piece")


def _library_file(directory: Path) -> Path:
    return directory / "library.json"


def load_library(output_dir: str | Path | None = None) -> list[dict[str, Any]]:
    directory = Path(output_dir) if output_dir is not None else Path(MUSIC_DIR)
    try:
        raw = _library_file(directory).read_text(encoding="utf-8")
        data = json.loads(raw)
        items = data.get("pieces") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []
        return [dict(item) for item in items if isinstance(item, dict)]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        log.warning("music library is unreadable; ignoring")
        return []


def _save_library(output_dir: Path, entry: dict[str, Any]) -> None:
    items = load_library(output_dir)
    items.append(entry)
    items = items[-100:]
    target = _library_file(output_dir)
    payload = json.dumps({"version": 1, "pieces": items}, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".music-library.", suffix=".tmp", dir=str(output_dir))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def list_compositions(output_dir: str | Path | None = None, limit: int = 10) -> list[dict[str, Any]]:
    items = load_library(output_dir)
    items.sort(key=lambda item: float(item.get("created") or 0.0), reverse=True)
    try:
        limit_i = max(0, int(limit))
    except (TypeError, ValueError):
        limit_i = 10
    return items[:limit_i]


def compose_music(
    prompt: str = "",
    style: str = "auto",
    tempo: float | None = None,
    bars: int = 8,
    key: str | None = None,
    seed: int | None = None,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compose, write ``.mid`` + ``.wav`` and add the piece to the library."""
    piece = build_composition(prompt, style, tempo, bars, key, seed)
    directory = Path(output_dir) if output_dir is not None else Path(MUSIC_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    created_local = time.localtime()
    stamp = time.strftime("%Y%m%d-%H%M%S", created_local)
    stem = f"{_slugify(piece['title'])}_{piece['seed']}_{stamp}"
    midi_path = directory / f"{stem}.mid"
    wav_path = directory / f"{stem}.wav"
    write_midi(midi_path, piece["notes"], piece["bpm"], title=f"Mia - {_slugify(piece['title'])}")
    render_wav(
        wav_path,
        piece["notes"],
        bpm=piece["bpm"],
        total_beats=piece["bars"] * 4,
        seed=piece["seed"],
    )
    entry = {
        "id": stem,
        "title": piece["title"],
        "style": piece["style"],
        "prompt": piece["prompt"],
        "bpm": piece["bpm"],
        "bars": piece["bars"],
        "key": piece["key"],
        "seed": piece["seed"],
        "duration_s": piece["duration_s"],
        "created": piece["created"],
        "midi": midi_path.name,
        "wav": wav_path.name,
    }
    try:
        _save_library(directory, entry)
    except Exception:  # noqa: BLE001
        log.warning("could not update music library", exc_info=True)
    result = dict(piece)
    notes_count = len(piece["notes"])
    result.pop("notes", None)
    result.update({
        "midi_path": str(midi_path),
        "wav_path": str(wav_path),
        "midi": str(midi_path),
        "wav": str(wav_path),
        "entry": entry,
        "notes_count": notes_count,
    })
    return result


__all__ = [
    "MUSIC_DIR", "STYLES", "MusicError", "build_composition", "compose_music",
    "load_library", "list_compositions", "resolve_style", "parse_key",
]
