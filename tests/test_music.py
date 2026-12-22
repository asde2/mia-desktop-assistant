"""Мия 3.0: собственный композитор — теория, MIDI, WAV, библиотека и инструмент."""
from __future__ import annotations

import json
import struct
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app import music as music_pkg
from app.brain import tools as tools_mod
from app.music import composer
from app.music.composer import (
    MusicError,
    build_composition,
    compose_music,
    list_compositions,
    parse_key,
    resolve_style,
)


# --------------------------------------------------------------- MIDI reader
def _vlq(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    while True:
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, pos


def _parse_midi(path: Path) -> dict:
    raw = path.read_bytes()
    assert raw[:4] == b"MThd"
    length, fmt, ntracks, division = struct.unpack(">IHHH", raw[4:14])
    assert length == 6 and fmt == 1 and division == 480
    pos = 14
    tracks = []
    for _ in range(ntracks):
        assert raw[pos : pos + 4] == b"MTrk"
        (size,) = struct.unpack(">I", raw[pos + 4 : pos + 8])
        data = raw[pos + 8 : pos + 8 + size]
        pos += 8 + size
        i = 0
        tick = 0
        events = []
        while i < len(data):
            delta, i = _vlq(data, i)
            tick += delta
            status = data[i]
            i += 1
            if status == 0xFF:
                kind = data[i]
                i += 1
                ln, i = _vlq(data, i)
                payload = data[i : i + ln]
                i += ln
                events.append(("meta", tick, kind, payload))
            elif status in (0xF0, 0xF7):
                ln, i = _vlq(data, i)
                i += ln
            elif status & 0xF0 in (0xC0, 0xD0):
                events.append(("midi", tick, status, data[i : i + 1]))
                i += 1
            else:
                events.append(("midi", tick, status, data[i : i + 2]))
                i += 2
        assert i == len(data)
        tracks.append(events)
    assert pos == len(raw)
    return {"format": fmt, "ntracks": ntracks, "division": division, "tracks": tracks}


# ------------------------------------------------------------------- theory
@pytest.mark.parametrize(
    ("prompt", "style"),
    [
        ("весёлая весенняя мелодия", "happy"),
        ("грустный дождливый вечер", "sad"),
        ("энергичный танец", "energetic"),
        ("спокойная колыбельная", "calm"),
        ("эпичная битва", "epic"),
        ("таинственный ночной лес", "mysterious"),
        ("уютный lo-fi бит", "lofi"),
        ("романтический вальс", "romantic"),
        ("просто музыка", "happy"),
    ],
)
def test_resolve_style_from_prompt(prompt: str, style: str) -> None:
    assert resolve_style(prompt) == style
    assert resolve_style("", style) == style
    assert resolve_style("грустная мелодия", "happy") == "happy"


def test_parse_key_supports_latin_and_russian() -> None:
    assert parse_key("C") == 0
    assert parse_key("до") == 0
    assert parse_key("до-диез") == 1
    assert parse_key("D#") == 3
    assert parse_key("Bb") == 10
    assert parse_key("ля минор") == 9
    assert parse_key("непонятно") is None


# ---------------------------------------------------------------- composition
def test_build_composition_is_deterministic_and_style_aware() -> None:
    a = build_composition("весёлая весна", style="auto", bars=4, seed=42)
    b = build_composition("весёлая весна", style="auto", bars=4, seed=42)
    assert a["title"] == b["title"] and a["notes"] == b["notes"]
    assert a["style"] == "happy" and a["bars"] == 4
    assert a["notes_count"] if "notes_count" in a else True
    parts = {n["part"] for n in a["notes"]}
    assert {"melody", "pad", "bass", "drums", "arp"} <= parts
    for note in a["notes"]:
        assert 0 <= note["pitch"] <= 127
        assert 1 <= note["velocity"] <= 127
        assert note["start"] >= 0 and note["duration"] > 0
        assert note["start"] + note["duration"] <= a["bars"] * 4 + 0.01

    sad = build_composition("грустная осенняя история", style="auto", bars=4, seed=42)
    assert sad["style"] == "sad" and sad["scale"] == "minor"
    assert "drums" not in {n["part"] for n in sad["notes"]}
    assert sad["notes"] != a["notes"]

    other = build_composition("весёлая весна", style="happy", bars=4, seed=43)
    assert other["notes"] != a["notes"]


def test_build_composition_validates_and_limits_arguments() -> None:
    piece = build_composition("тест", style="happy", bars=999, tempo=999, seed=-5)
    assert piece["bars"] == 32
    assert piece["bpm"] == 180.0
    assert piece["seed"] >= 0
    tiny = build_composition("тест", style="calm", bars=0, tempo=10, seed=1)
    assert tiny["bars"] == 2 and tiny["bpm"] == 50.0
    with pytest.raises(MusicError):
        build_composition("тест", seed="not-a-number")
    calm = build_composition("", style="calm", bars=2, seed=5)
    melody = [n for n in calm["notes"] if n["part"] == "melody"]
    assert melody and all(55 <= n["pitch"] <= 88 for n in melody)


# ------------------------------------------------------------------ files
def test_compose_music_writes_valid_wav_midi_and_library(tmp_path: Path) -> None:
    started = time.monotonic()
    piece = compose_music(
        "весёлая весенняя мелодия", style="auto", tempo=120, bars=4, seed=42,
        output_dir=tmp_path,
    )
    assert time.monotonic() - started < 8.0
    midi_path, wav_path = Path(piece["midi_path"]), Path(piece["wav_path"])
    assert midi_path.exists() and wav_path.exists()
    assert piece["style"] == "happy" and piece["bpm"] == pytest.approx(120.0)
    assert piece["notes_count"] > 50
    assert "notes" not in piece
    assert piece["title"] and piece["seed"] == 42

    midi = _parse_midi(midi_path)
    assert midi["ntracks"] == 6 and midi["division"] == 480
    # Темп 120 bpm = 500000 микросекунд на четверть.
    metas = [e for e in midi["tracks"][0] if e[0] == "meta"]
    tempo_events = [e for e in metas if e[2] == 0x51]
    assert tempo_events and tempo_events[0][3] == (500000).to_bytes(3, "big")
    note_ons = [
        (track_idx, e)
        for track_idx, track in enumerate(midi["tracks"])
        for e in track
        if e[0] == "midi" and (e[2] & 0xF0) == 0x90 and e[3][1] > 0
    ]
    note_offs = [
        e for track in midi["tracks"] for e in track
        if e[0] == "midi" and (e[2] & 0xF0) == 0x80
    ]
    assert len(note_ons) == piece["notes_count"]
    assert len(note_offs) == piece["notes_count"]
    assert any((e[2] & 0x0F) == 9 for _t, e in note_ons), "в весёлой пьесе есть ударные (канал 10)"
    channels = {e[2] & 0x0F for _t, e in note_ons}
    assert {0, 1, 2, 3, 9} <= channels

    data, sr = sf.read(str(wav_path), always_2d=True)
    assert sr == 44100 and data.shape[1] == 2
    audible = 4 * 4 * 60.0 / 120.0
    duration = data.shape[0] / sr
    assert audible < duration < audible + 4.0
    assert float(np.max(np.abs(data))) <= 1.0
    assert float(np.sqrt(np.mean(data**2))) > 0.01
    assert not np.allclose(data[:, 0], data[:, 1]), "стерео-панорама должна присутствовать"

    library = list_compositions(tmp_path)
    assert len(library) == 1
    entry = library[0]
    assert entry["title"] == piece["title"] and entry["wav"] == wav_path.name
    assert entry["midi"] == midi_path.name and entry["seed"] == 42
    saved = json.loads((tmp_path / "library.json").read_text(encoding="utf-8"))
    assert saved["pieces"][0]["style"] == "happy"


def test_compose_music_can_repeat_same_seed_and_library_grows(tmp_path: Path) -> None:
    first = build_composition("спокойный вечер", style="calm", bars=3, seed=77)
    second = build_composition("спокойный вечер", style="calm", bars=3, seed=77)
    assert first["notes"] == second["notes"] and first["title"] == second["title"]
    p1 = compose_music("спокойный вечер", style="calm", bars=2, seed=1, output_dir=tmp_path)
    p2 = compose_music("энергичный танец", style="energetic", bars=2, seed=2, output_dir=tmp_path)
    assert p1["wav_path"] != p2["wav_path"]
    assert [x["seed"] for x in list_compositions(tmp_path)] == [2, 1]
    assert Path(p1["wav_path"]).parent == tmp_path


# -------------------------------------------------------------------- tool
def test_music_tool_compose_list_play_and_gate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(composer, "MUSIC_DIR", tmp_path)
    monkeypatch.setattr(tools_mod, "_feature_enabled", lambda attr: True)
    played: list[str] = []
    monkeypatch.setattr(music_pkg, "play_wav", lambda path: played.append(str(path)) or True)

    out = tools_mod.call("music", {
        "action": "compose", "prompt": "весёлая морская прогулка", "style": "happy",
        "bars": 2, "seed": 12, "play": True,
    })
    assert "Сочинила" in out and "happy" in out and "Включаю" in out
    assert played and Path(played[0]).exists()
    assert len(list(tmp_path.glob("*.wav"))) == 1
    assert len(list(tmp_path.glob("*.mid"))) == 1

    listed = tools_mod.call("music", {"action": "list"})
    assert "Мои последние пьесы" in listed
    assert "Весёлая" in listed or "Солнечный" in listed or "Rain" in listed or "happy" in listed
    assert str(Path(played[0]).name) in listed

    monkeypatch.setattr(tools_mod, "_feature_enabled", lambda attr: False)
    refused = tools_mod.call("music", {"action": "compose", "prompt": "тест"})
    assert "отключено" in refused


def test_music_tool_lists_empty_and_handles_bad_action(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(composer, "MUSIC_DIR", tmp_path)
    monkeypatch.setattr(tools_mod, "_feature_enabled", lambda attr: True)
    assert "не сочинила" in tools_mod.call("music", {"action": "list"})
    assert "не поняла" in tools_mod.call("music", {"action": "dance"})


def test_compose_cli_writes_files(monkeypatch, tmp_path: Path, capsys) -> None:
    from app.music import __main__ as cli

    monkeypatch.setattr(composer, "MUSIC_DIR", tmp_path)
    code = cli.main(["--style", "calm", "--bars", "2", "--seed", "3", "--tempo", "100", "тихий вечер"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["style"] == "calm" and payload["bars"] == 2 and payload["seed"] == 3
    assert Path(payload["wav"]).exists() and Path(payload["midi"]).exists()
    assert cli.main(["--list"]) == 0
    listed = capsys.readouterr().out
    assert Path(payload["wav"]).name in listed and "calm" in listed
    assert list_compositions(tmp_path)[0]["seed"] == 3
