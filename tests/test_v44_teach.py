"""Мия 4.4: свои команды и сценки на языках."""
from __future__ import annotations

import threading
import time

import pytest

from app.brain import sessions as ses
from app.brain.skills import Skills, split_steps
from tests.test_v40_life import pipe  # noqa: F401
from tests.test_v43_languages import FakeForeign


@pytest.fixture()
def skills(tmp_path):
    return Skills(tmp_path / "s.json")


@pytest.mark.parametrize("text,name,steps", [
    ("Мия, запомни команду учёба: включи дождь, фокус на 40 минут, надень очки", "учёба", ["включи дождь", "фокус на 40 минут", "надень очки"]),
    ("Когда я скажу «пора спать», выключи музыку, потом поспи", "пора спать", ["выключи музыку", "поспи"]),
    ("когда я скажу поехали, включи музыку и потом открой Word", "поехали", ["включи музыку", "открой Word"]),
    ("новая команда утро - покажи погоду; что у меня сегодня", "утро", ["покажи погоду", "что у меня сегодня"]),
    ("запомни команду письмо: напиши Пете, что я опоздаю, потом открой почту", "письмо", ["напиши Пете, что я опоздаю", "открой почту"]),
])
def test_teach_in_one_phrase(skills, text, name, steps) -> None:
    answer, run = skills.handle(text)
    assert answer.startswith("Выучила") and run == []
    assert Skills(skills.path).find(name)["steps"] == steps
    assert skills.handle(name.upper())[1] == steps and skills.handle(f"включи {name}")[1] == steps


@pytest.mark.parametrize("text", [
    "когда я скажу ему правду, он обидится", "если я скажу, что устал, ты поймёшь?", "когда я говорю, меня не слушают",
    "привет", "научи меня китайскому", "какие команды есть в git", "запомни, что я люблю чай", "",
])
def test_ordinary_talk_is_not_teaching(skills, text) -> None:
    assert skills.handle(text) is None and not skills.items


def test_teach_step_by_step(skills) -> None:
    assert "назовём" in skills.handle("научу тебя новой команде")[0]
    assert "другое название" in skills.handle("да нет")[0] or skills.teaching
    skills.cancel()
    skills.handle("Мия, запомни команду")
    assert "короткое" in skills.handle("я")[0] or skills.teaching
    skills.handle("режим кино")
    skills.handle("выключи свет")
    assert "ни одного" not in skills.handle("включи камин, потом надень пижаму")[0]
    assert "3 шага" in skills.handle("Готово!")[0]
    assert skills.handle("режим кино")[1] == ["выключи свет", "включи камин", "надень пижаму"]
    assert skills.handle("кино") is None


def test_manage(skills) -> None:
    assert "ничему" in skills.handle("мои команды")[0]
    skills.handle("запомни команду учёба: включи дождь")
    assert "учёба" in skills.handle("Какие команды ты выучила?")[0]
    assert "дождь" in skills.handle("что делает команда учёба")[0]
    assert "закручусь" in skills.handle("запомни команду день: учёба, включи музыку")[0]
    assert "Переучилась" in skills.handle("запомни команду учёба: включи море")[0]
    assert "Забыла" in skills.handle("забудь команду учёба")[0] and not Skills(skills.path).items
    assert "нужно" in skills.handle("запомни команду стоп: включи море")[0]
    skills.handle("научу тебя новой команде")
    assert "не запоминаю" in skills.handle("отмена")[0] and not skills.teaching


def test_broken_file_is_kept_aside(tmp_path) -> None:
    path = tmp_path / "s.json"
    path.write_text("{oops", encoding="utf-8")
    assert not Skills(path).items and (tmp_path / "s.broken.json").exists()


def test_steps_split() -> None:
    assert split_steps("сначала включи дождь, а потом скажи, что пора") == ["включи дождь", "скажи, что пора"]


def test_skill_runs_in_order_and_new_words_stop_it(pipe, monkeypatch) -> None:  # noqa: F811
    done, fake_busy = [], threading.Event()
    monkeypatch.setattr(pipe, "_submit", lambda step, fast=False: done.append((step, pipe._own_command(step) is not None)))
    pipe._own_command("запомни команду учёба: надень очки, покрась волосы в розовый, надень бантик")
    assert "Выполняю" in pipe._own_command("учёба")
    deadline = time.time() + 12
    while len(done) < 3 and time.time() < deadline:
        time.sleep(0.05)
    assert [d[0] for d in done] == ["надень очки", "покрась волосы в розовый", "надень бантик"] and all(d[1] for d in done)
    done.clear()
    pipe._busy.set()  # первый шаг ещё ждёт, а он передумал
    pipe._own_command("учёба")
    pipe._skill_run += 1
    pipe._busy.clear()
    time.sleep(1.2)
    assert done == [] and not fake_busy.is_set()


@pytest.mark.parametrize("text,lang,theme", [
    ("давай сценку в кафе на английском", "en", "в кафе"), ("сценка на японском языке про магазин", "ja", "про магазин"),
    ("разыграем диалог на немецком на вокзале", "de", "на вокзале"), ("давай потренируемся говорить по-корейски", "ko", ""),
    ("потренируй меня в китайском", "zh", ""),
])
def test_scene_commands(text, lang, theme) -> None:
    said = []

    def brain(messages, **_):
        said.append(messages[0]["content"])
        return "Мы в кафе, я официантка.\nHi! What would you like?"

    room = ses.Sessions(brain, enabled=lambda: True, roots=list, clipboard=str)
    assert "Hi!" in room.handle(text)
    scene = room.active
    assert isinstance(scene, ses.Scene) and scene.lang == lang and (scene.topic == theme or not theme)
    for _ in range(5):
        assert room.handle("What do you have today?") and room.active is scene
        assert "Это конец" not in said[-1]
    room.handle("Thank you!")
    assert "Это конец" in said[-1] and room.active is None


def test_plain_words_do_not_start_a_scene() -> None:
    room = ses.Sessions(lambda *a, **k: "x", enabled=lambda: True, roots=list, clipboard=str)
    for text in ("диалог в фильме был на английском скучный", "фильм на английском", "сценка была смешная", "мне трудно в английском"):
        if room.handle(text) is not None:
            raise AssertionError(text)


def test_scene_tunes_ear_and_voice(pipe) -> None:  # noqa: F811
    pipe.tts.foreign = FakeForeign()
    pipe.sessions.complete = lambda *a, **k: "Мы на вокзале.\n東京。"
    pipe.sessions.enabled = lambda: True
    assert pipe._own_command("сценка на японском")
    pipe._tune_ear()
    assert pipe.stt.second_language == "ja" and pipe.tts.language_hint == "ja" and pipe.tts.language == "ru"
    pipe.sessions.stop()
    pipe._tune_ear()
    assert pipe.stt.second_language is None


def test_silence_around_foreign_phrase_is_cut() -> None:
    import numpy as np

    from app.voice.tts import trim_silence

    voice = np.sin(np.arange(24000) * 0.1).astype("f4") * 0.2
    padded = np.concatenate([np.zeros(14400, "f4"), voice, np.zeros(16800, "f4")])
    out = trim_silence(padded)
    assert 1.1 < out.size / 24000 < 1.2 and abs(float(np.abs(out).max()) - 0.2) < 1e-3
    assert trim_silence(np.zeros(24000, "f4")).size == 24000
