"""Минимальный надёжный Standard MIDI File writer (без внешних зависимостей).

Формат 1, 480 тиков на четверть, отдельная дорожка на партию.  Реализация
намеренно простая: только то, что нужно композитору Мии — темп, размер,
названия дорожек, program change, note on/off и end-of-track.
"""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, Iterable

TICKS_PER_BEAT = 480

# партия -> (MIDI-канал 0..15, программа GM, название дорожки)
PART_CHANNELS: dict[str, tuple[int, int, str]] = {
    "melody": (0, 80, "Mia - Melody"),
    "pad": (1, 89, "Mia - Pad"),
    "bass": (2, 33, "Mia - Bass"),
    "arp": (3, 11, "Mia - Arpeggio"),
    "drums": (9, 0, "Mia - Drums"),
}


def _vlq(value: int) -> bytes:
    """Variable-length quantity used for MIDI delta times."""
    value = max(0, int(value))
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(out))


def _meta(kind: int, payload: bytes) -> bytes:
    return bytes([0xFF, kind]) + _vlq(len(payload)) + payload


def _track_name(name: str) -> bytes:
    return _meta(0x03, str(name).encode("utf-8", "replace")[:120])


def _ticks(beat: float) -> int:
    return max(0, int(round(float(beat) * TICKS_PER_BEAT)))


def _track_chunk(events: list[tuple[int, bytes]]) -> bytes:
    # (abs_tick, raw_event); на одном тике note-off должен идти раньше note-on
    # (иначе повторная нота той же высоты мгновенно погаснет).
    events = sorted(events, key=lambda item: item[0])
    data = bytearray()
    previous = 0
    for tick, raw in events:
        tick = max(previous, int(tick))
        data += _vlq(tick - previous)
        data += raw
        previous = tick
    data += _vlq(0) + _meta(0x2F, b"")
    return b"MTrk" + struct.pack(">I", len(data)) + bytes(data)


def build_midi_bytes(notes: Iterable[dict[str, Any]], bpm: float, *, title: str = "Mia composition") -> bytes:
    """Build a complete SMF byte string from composer note dicts.

    Each note: ``{"part": ..., "start": beats, "duration": beats,
    "pitch": midi, "velocity": 1..127}``.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for note in notes:
        part = str(note.get("part") or "melody")
        if part not in PART_CHANNELS:
            part = "melody"
        grouped.setdefault(part, []).append(note)

    # Дирижёрская дорожка: название, темп, размер 4/4.
    tempo_us = int(round(60_000_000 / max(30.0, float(bpm))))
    conductor = [
        (0, _track_name(title)),
        (0, _meta(0x51, tempo_us.to_bytes(3, "big"))),
        (0, _meta(0x58, bytes([4, 2, 24, 8]))),
    ]
    tracks = [_track_chunk(conductor)]

    for part in ("melody", "pad", "bass", "arp", "drums"):
        channel, program, name = PART_CHANNELS[part]
        events: list[tuple[int, bytes]] = [(0, _track_name(name))]
        if channel != 9:
            events.append((0, bytes([0xC0 | channel, program])))
        for note in grouped.get(part, []):
            pitch = max(0, min(127, int(note.get("pitch", 60))))
            velocity = max(1, min(127, int(note.get("velocity", 80))))
            start = _ticks(note.get("start", 0.0))
            end = max(start + 1, _ticks(float(note.get("start", 0.0)) + float(note.get("duration", 0.25))))
            events.append((start, bytes([0x90 | channel, pitch, velocity])))
            events.append((end, bytes([0x80 | channel, pitch, 0])))
        # На одном тике off (0x80) должен быть раньше on (0x90) — стабильная
        # сортировка сохраняет порядок добавления, поэтому сортируем по типу.
        events.sort(key=lambda item: (item[0], 0 if item[1][0] == 0x80 else 1))
        tracks.append(_track_chunk(events))

    header = b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), TICKS_PER_BEAT)
    return header + b"".join(tracks)


def write_midi(path: str | Path, notes: Iterable[dict[str, Any]], bpm: float, *, title: str = "Mia composition") -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(build_midi_bytes(notes, bpm, title=title))
    return target


__all__ = ["TICKS_PER_BEAT", "PART_CHANNELS", "build_midi_bytes", "write_midi"]
