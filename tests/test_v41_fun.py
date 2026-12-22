"""Мия 4.1: гардероб, фоновые звуки, чтение вслух, приключения, смена динамиков."""
from __future__ import annotations

import json
import threading
import time
from datetime import date
from types import SimpleNamespace

import numpy as np
import pytest

from app import body
from app.audio import out as out_mod
from app.audio.ambient import RATE, Ambient, render
from app.audio.system import SystemAudio
from app.brain import reader as reader_mod
from app.brain import sessions as ses
from app.brain.wardrobe import ITEMS, Wardrobe, season_item
from tests.test_v40_life import pipe  # noqa: F401  (готовый конвейер)

SUMMER, WINTER = date(2026, 7, 1), date(2026, 12, 22)


# ------------------------------------------------------------- гардероб
def test_points_unlock_and_never_burn(tmp_path) -> None:
    w = Wardrobe(tmp_path / "w.json")
    assert not w.owned("scarf") and w.owned("santa")
    opened = []
    for day in range(1, 5):
        for _ in range(40):
            opened += w.earn("talk", 1, date(2026, 7, day))
    assert w.data["points"] == 60 and opened == ["scarf", "headphones"]  # не больше 15 в день
    again = Wardrobe(tmp_path / "w.json")
    assert again.data["points"] == 60 and again.level() == "друзья"
    assert again.earn("talk", 1, date(2027, 7, 1)) == [] and again.data["points"] == 61


def test_wardrobe_commands(tmp_path) -> None:
    w = Wardrobe(tmp_path / "w.json")
    assert "Смотри" in w.handle("Мия, надень цветок") and w.outfit(today=SUMMER) == "flower"
    assert "ещё 140 очков" in w.handle("надень корону").lower() and w.outfit(today=SUMMER) == "flower"
    w.handle("надень очки")
    assert set(w.outfit().split(",")) == {"flower", "glasses"}
    w.handle("надень бантик")
    assert set(w.outfit().split(",")) == {"bow", "glasses"}  # одно место на голове
    assert w.outfit("sleep") == "glasses,nightcap"
    assert w.handle("сними очки") and w.outfit() == "bow"
    assert w.handle("сними всё") and w.outfit(today=WINTER) == ""
    assert w.handle("переоденься") and w.outfit(today=WINTER) == "santa" and w.outfit(today=SUMMER) == ""
    assert "пятёрку" in w.handle("надень шапку выпускницы")
    assert "В гардеробе" in w.handle("что у тебя в гардеробе") and "знакомые" in w.handle("уровень дружбы")
    for text in ("привет", "надень", "сними квартиру", "сними видео", "что мне надеть завтра", "очки сломались"):
        assert w.handle(text) is None, text


def test_wardrobe_survives_garbage_and_seasons(tmp_path) -> None:
    path = tmp_path / "w.json"
    path.write_text('{"points": "x", "wear": 5}', encoding="utf-8")
    assert Wardrobe(path).data["points"] == 0
    assert season_item(date(2027, 1, 14)) == "santa" and season_item(date(2027, 1, 15)) is None
    source = (body.__file__).replace("app/body.py", "").replace("app\\body.py", "") + "assets/chan3d_pet/outfits.js"
    try:
        page = open(source, encoding="utf-8").read()
    except FileNotFoundError:
        pytest.skip("нет страницы модели")
    assert all(f"  {name}(g)" in page for name in ITEMS)


# ------------------------------------------------------------- фоновые звуки
@pytest.mark.parametrize("kind", ["rain", "sea", "fire", "noise"])
def test_ambient_loops_are_clean(kind) -> None:
    wave = render(kind)
    assert np.isfinite(wave).all() and 0.5 < np.abs(wave).max() <= 0.81
    inner = np.abs(np.diff(wave))
    assert abs(float(wave[0] - wave[-1])) <= inner.max()  # стык не щёлкает


def test_ambient_commands_ducking_and_fade() -> None:
    talking = [False]
    stream = SimpleNamespace(start=lambda: None, stop=lambda: None, close=lambda: None)
    amb = Ambient(speaking=lambda: talking[0], open_stream=lambda cb: stream)
    assert amb.handle("включи свет") is None and amb.handle("включи музыку") is None
    assert "дождь" in amb.handle("Мия, включи шум дождя")
    block = np.zeros((RATE // 10, 1), dtype=np.float32)

    def loud() -> float:
        for _ in range(12):
            amb._callback(block, len(block), None, None)
        return float(np.sqrt(np.mean(block ** 2)))

    normal = loud()
    talking[0] = True
    assert 0 < loud() < normal * 0.6
    talking[0] = False
    assert amb.handle("фон громче") and loud() > normal
    assert amb.handle("выключи дождь") and loud() == 0.0
    assert amb.handle("включи море") and amb.kind == "sea"
    assert amb.handle("включи камин") and amb.kind == "fire"


# ------------------------------------------------------------- чтение вслух
def _wait(check, seconds=4.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_reader_stops_and_resumes_from_bookmark(tmp_path) -> None:
    file = tmp_path / "Лекция по сетям.txt"
    file.write_text("\n".join(f"Предложение номер {i}." for i in range(30)), encoding="utf-8")
    said, epoch, gate = [], [1], [6]

    def ready() -> bool:
        return len(said) < gate[0]

    def make() -> reader_mod.Reader:
        return reader_mod.Reader(said.append, ready, lambda: epoch[0], lambda: "", lambda: [str(tmp_path)], tmp_path / "r.json")

    r = make()
    assert "Читаю" in r.handle("почитай файл лекция по сетям")
    assert _wait(lambda: len(said) == 6)
    epoch[0] += 1  # «стоп» или новая реплика
    assert _wait(lambda: not r.active)
    assert r.index == 4
    said.clear()
    gate[0] = 100
    r2 = make()  # перезапуск программы
    assert r2.handle("читай дальше") == "Продолжаю."
    assert _wait(lambda: not r2.active, 8)
    assert said[0] == "Предложение номер 4." and said[-1] == "Всё, дочитала."


def test_reader_clipboard_and_plain_phrases(tmp_path) -> None:
    clip = [""]
    r = reader_mod.Reader(lambda s: None, lambda: True, lambda: 1, lambda: clip[0], lambda: [str(tmp_path)], tmp_path / "r.json")
    assert "нет текста" in r.handle("почитай буфер")
    clip[0] = "Раз. Два."
    assert "Читаю" in r.handle("прочитай мне вслух скопированное")
    assert "Не нашла" in r.handle("почитай файл квантовая физика")
    for text in ("что почитать вечером", "прочитай мои мысли", "читай между строк"):
        assert r.handle(text) is None, text


# ------------------------------------------------------------- приключение
def test_adventure_runs_saves_and_ends(tmp_path, monkeypatch) -> None:
    path = tmp_path / "a.json"
    monkeypatch.setattr(ses.Adventure.__init__, "__defaults__", ("", path))
    monkeypatch.setattr(ses.Adventure.resume.__func__, "__defaults__", (path,))
    seen = []

    def brain(messages, **_):
        seen.append(messages)
        return "Финал. КОНЕЦ." if "последняя сцена" in messages[0]["content"] else f"Сцена {len(seen)}. Куда идём?"

    done = []
    s = ses.Sessions(brain, enabled=lambda: True, roots=list, clipboard=str)
    s.on_done = lambda kind, share: done.append(kind)
    assert "Сцена 1" in s.handle("давай приключение про космос") and "космос" in seen[0][0]["content"]
    assert "Сцена 2" in s.handle("А что лежит в том старом сундуке?")
    assert "закладку" in s.handle("хватит") and s.active is None
    fresh = ses.Sessions(brain, enabled=lambda: True, roots=list, clipboard=str)
    fresh.on_done = s.on_done
    assert "Сцена 2" in fresh.handle("продолжим приключение")
    for _ in range(ses.Adventure.TURNS - 2):
        last = fresh.handle("иду налево")
    assert last == "Финал. Конец." and fresh.active is None and done == ["adventure"]
    assert "Незаконченных" in fresh.handle("продолжим приключение")


# ------------------------------------------------------------- смена динамиков
def test_output_follows_windows_default(monkeypatch) -> None:
    opened, closed = [], []

    class Stream:
        def __init__(self, device=None, **_):
            self.device = device
            opened.append(device)

        def start(self): pass
        def stop(self): pass
        def close(self): closed.append(self.device)

    fake = SimpleNamespace(OutputStream=Stream, query_devices=lambda: [
        {"name": "Микрофон", "max_output_channels": 0},
        {"name": "Динамики", "max_output_channels": 2},
        {"name": "Переназначение звуковых устр. - Output", "max_output_channels": 2}])
    monkeypatch.setattr(out_mod, "sd", fake)
    o = out_mod.AudioOut(device=1)
    o.enqueue(np.ones(5000, dtype=np.float32))
    o.reopen()
    assert opened == [1, 2] and closed == [1] and o.pending_seconds > 0.2


def test_loopback_recovers_and_reports_switch(monkeypatch) -> None:
    current, changes, logs = ["A"], [], []

    class Recorder:
        def __init__(self, name): self.name = name
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def record(self, numframes):
            time.sleep(0.01)
            if self.name != current[0]:
                raise RuntimeError("Error 0x88890004")
            return np.ones((numframes, 1), dtype=np.float32)

    sc = SimpleNamespace(
        default_speaker=lambda: SimpleNamespace(id=current[0], name=f"Динамик {current[0]}"),
        get_microphone=lambda id, include_loopback: SimpleNamespace(recorder=lambda samplerate, channels: Recorder(id)))
    monkeypatch.setitem(__import__("sys").modules, "soundcard", sc)
    from app.audio import system
    monkeypatch.setattr(system.log, "warning", lambda *a: logs.append(a))
    audio = SystemAudio(2)
    audio.on_output_change = lambda: changes.append(current[0])
    assert audio.start()
    current[0] = "B"
    assert _wait(lambda: changes == ["B"] and audio.available, 5)
    time.sleep(0.2)
    audio.stop()
    assert len(logs) == 1  # одна строка, а не тысячи


# ------------------------------------------------------------- конвейер
def test_pipeline_dresses_for_the_moment(pipe, tmp_path, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(pipe, "wardrobe", Wardrobe(tmp_path / "w.json"))
    monkeypatch.setattr(pipe, "_speak", lambda *a, **k: None)
    pipe.wardrobe.handle("надень цветок")
    pipe._life_tick(5)
    assert pipe.ui.wear == "flower"
    assert pipe._life_tick(700) == "sleep"
    assert pipe.ui.wear == "nightcap" and pipe.ui.effect.startswith("zzz")
    pipe._wake_body()
    assert pipe.ui.wear == "flower" and pipe.ui.effect.startswith(":0")
    pipe._own_command("потанцуй")
    assert pipe.ui.effect.startswith("notes")
    assert "снег" in pipe._own_command("пусть идёт снег") and pipe.ui.effect.startswith("snow")
    pipe._on_session_done("exam", 1.0)
    assert pipe.wardrobe.owned("gradcap") and pipe.ui.effect.startswith("confetti")
