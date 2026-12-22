"""Мия 4.0: тело, чувство момента, память о жизни, занятия, микрофон."""
from __future__ import annotations

import json
import random
import time
import zipfile
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from app import body
from app import pipeline as pmod
from app.audio import devices
from app.brain import life as life_mod
from app.brain import sessions as ses
from app.brain.life import Life, has_event_hint, parse_json
from app.brain.presence import Presence, parse_minutes
from app.config import Config
from app.voice.normalize import normalize


# ------------------------------------------------------------- тело
def test_moves_and_commands() -> None:
    assert body.move_for("playful", "удивлённо", 3)[:2] == ("face", "shock")
    assert body.move_for("offended", None, 3) == ("face", "pout", 3000)
    assert body.move_for("neutral", None, 3) is None
    assert body.command("Мия, потанцуй!")[0][1] == "dance"
    assert body.command("какие танцы популярны") is None


# ------------------------------------------------------------- тишина
def test_presence_commands() -> None:
    p = Presence()
    assert "25 минут" in p.handle("Мия, фокус на 25 минут") and p.active() and p.left() == 25
    assert p.handle("сколько осталось")
    assert p.handle("можешь говорить") and not p.active()
    assert "30 минут" in p.handle("не мешай полчаса")
    p._until = time.time() - 1
    assert p.finished() == ("quiet", 30) and p.finished() is None
    for text in ("не мешай больше соль", "расскажи про фокусников", "привет", "не мешай больше"):
        assert p.handle(text) is None, text
    assert parse_minutes("на 2 часа", 5) == 120 and parse_minutes("на сорок пять минут", 5) == 45


# ------------------------------------------------------------- память о жизни
NOW = datetime(2026, 12, 22, 12, 0)


def test_life_notes_filter_dedupe_and_followup(tmp_path) -> None:
    life = Life(tmp_path / "life.json")
    answer = {"facts": ["Учится в институте", "учится в институте!", "Пароль от почты 12345", 5],
              "events": [{"text": "экзамен по истории", "ask_at": "2026-12-23T18:00", "question": "Как экзамен?"},
                         {"text": "экзамен по истории", "ask_at": "2026-12-23T19:00", "question": "Как экзамен?"},
                         {"text": "прошлое", "ask_at": "2020-01-01T10:00", "question": "?"}, {"text": "мусор"}]}
    raw = "Вот:\n```json\n" + json.dumps(answer, ensure_ascii=False) + "\n```"
    history = [{"role": "user", "content": "завтра экзамен"}]
    assert life.reflect(lambda *a, **k: raw, history, NOW) == 2
    again = Life(tmp_path / "life.json")
    assert again.data["facts"] == ["Учится в институте"]
    assert again.due_event(NOW.timestamp()) is None
    after = datetime(2026, 12, 23, 18, 5).timestamp()
    event = again.due_event(after)
    assert event["question"] == "Как экзамен?"
    again.mark_asked(event)
    assert again.due_event(after) is None
    assert again.handle("забудь про экзамен") and not again.data["events"]
    assert again.handle("забудь про динозавров") is None


def test_life_survives_bad_file_and_bad_model(tmp_path) -> None:
    path = tmp_path / "life.json"
    path.write_text('{"facts": 5, "events": [1, {}], "story": []', encoding="utf-8")
    life = Life(path)
    assert life.reflect(lambda *a, **k: "не json", [{"role": "user", "content": "x"}], NOW) == 0
    assert life.ensure_story(lambda *a, **k: "ой", NOW) is False
    good = json.dumps({"утро": "у", "день": "д", "вечер": "в", "ночь": "н", "итог": "и"}, ensure_ascii=False)
    assert life.ensure_story(lambda *a, **k: good, NOW) and not life.ensure_story(lambda *a, **k: good, NOW)
    assert life.story_now(NOW) == "у д" and "у д" in life.context("", NOW)
    assert parse_json("[1, 2]") == [1, 2] and parse_json("нет") is None
    assert has_event_hint("завтра зачёт") and not has_event_hint("привет")


# ------------------------------------------------------------- китайский
def test_deck_is_well_formed() -> None:
    assert len(ses.DECK) >= 55 and len({w["hanzi"] for w in ses.DECK}) == len(ses.DECK)
    assert all(len(w) == 4 and all(w.values()) for w in ses.DECK)


def test_chinese_lesson_progress_and_repeat(tmp_path) -> None:
    path = tmp_path / "cn.json"
    lesson = ses.ChineseLesson(path, random.Random(1), date(2026, 12, 22))
    text = lesson.start()
    assert "你好" in text and "Поехали" in text
    wrong_once = False
    for _ in range(20):
        if lesson.current is None:
            break
        word, side = lesson.current
        if not wrong_once:
            wrong_once = True
            assert "Не совсем" in lesson.answer("ерунда")
            continue
        lesson.answer(word["meaning"].split("/")[0] if side == "ru" else word["sound"])
    assert lesson.current is None
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["你好"]["box"] == 0 and saved["谢谢"]["box"] == 1
    tomorrow = ses.ChineseLesson(path, random.Random(1), date(2026, 12, 23))
    assert {"谢谢", "你好"} <= {w["hanzi"] for w, _ in tomorrow.queue}


def test_chinese_answers_accept_many_forms(tmp_path) -> None:
    word = next(w for w in ses.DECK if w["hanzi"] == "谢谢")
    for given in ("се се", "сесе", "xiexie", "xièxie", "谢谢"):
        lesson = ses.ChineseLesson(tmp_path / f"{given}.json", random.Random(1))
        lesson.current = (word, "cn")
        assert "Не совсем" not in lesson.answer(given), given


def test_spoken_text_has_no_hanzi_or_pinyin() -> None:
    assert normalize("Что значит 你好 nǐ hǎo (ни хао)?") == "Что значит ни хао?"


# ------------------------------------------------------------- экзамен
def _brain(messages, **_):
    system = messages[0]["content"]
    if "составляешь" in system:
        return json.dumps([{"q": f"Вопрос {i}", "a": f"ответ {i}"} for i in range(5)], ensure_ascii=False)
    return json.dumps({"score": 0.5 if "плохо" in messages[1]["content"] else 1, "comment": "Ясно."}, ensure_ascii=False)


def _sessions(tmp_path, monkeypatch, complete=_brain, clip="") -> ses.Sessions:
    monkeypatch.setattr(ses, "WEAK_PATH", tmp_path / "weak.json")
    monkeypatch.setattr(ses.Exam.__init__, "__defaults__", ("", tmp_path / "weak.json"))
    monkeypatch.setattr(ses.ChineseLesson.__init__, "__defaults__", (tmp_path / "cn.json", None, None))
    return ses.Sessions(complete, enabled=lambda: True, roots=lambda: [str(tmp_path)], clipboard=lambda: clip)


def test_exam_full_run_weak_spots_and_side_question(tmp_path, monkeypatch) -> None:
    s = _sessions(tmp_path, monkeypatch)
    assert "Вопрос 0" in s.handle("Мия, проверь меня по теме древний Рим")
    assert s.handle("А что вообще такое матрица переходов?") is None and s.active is not None
    assert "ответ 0" in s.handle("не знаю")
    s.handle("плохо")
    s.handle("хорошо"); s.handle("хорошо")
    last = s.handle("хорошо")
    assert "3.5 из 5" in last and "ставлю 4" in last and s.active is None
    assert "Вопрос 0" in s.handle("повторим слабые места")
    assert "Итог" not in s.handle("хватит") and s.active is None


def test_exam_from_docx_and_failures(tmp_path, monkeypatch) -> None:
    path = tmp_path / "Конспект по сетям.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", "<w:p><w:t>" + "Модель OSI. " * 40 + "</w:t></w:p>")
    s = _sessions(tmp_path, monkeypatch)
    assert "Конспект по сетям" in s.handle("проверь меня по файлу конспект по сетям")
    s.stop()
    assert "Не нашла" in s.handle("проверь меня по файлу квантовая физика")
    assert "маловато" in s.handle("проверь меня по буферу")
    broken = _sessions(tmp_path, monkeypatch, complete=lambda *a, **k: "ой")
    assert "Не получилось" in broken.handle("проверь меня по теме сети") and broken.active is None


def test_ordinary_phrases_do_not_start_sessions(tmp_path, monkeypatch) -> None:
    s = _sessions(tmp_path, monkeypatch)
    for text in ("привет", "расскажи про китайский новый год", "проверь меня", "проверь погоду", "хватит"):
        assert s.handle(text) is None, text
    assert s.handle("давай учить китайский") and s.active is not None


# ------------------------------------------------------------- микрофон
def test_microphone_choice_skips_loopback_and_garbage(monkeypatch) -> None:
    names = ["Стерео микшер (Realtek)", "Лин. вход (Realtek)", "Микрофон (Realtek HD Audio Mic input)", "Микрофон USB"]

    def query(index=None):
        items = [{"name": n, "max_input_channels": 1, "hostapi": 0, "default_samplerate": 48000} for n in names]
        return items if index is None else items[index]

    def rec(n, device, dtype, **_):
        assert dtype == "int16"
        level = {0: 900, 1: 900, 2: 32000, 3: 60}[device]
        return np.full((n, 1), level, dtype=np.int16)

    fake = SimpleNamespace(rec=rec, query_devices=query, query_hostapis=lambda: [{"name": "WDM-KS"}],
                           default=SimpleNamespace(device=(0, 0)))
    monkeypatch.setattr(devices, "sd", fake)
    device, _rate, floor = devices.pick_input(0)
    assert device == 3 and 0.001 < floor < 0.01


# ------------------------------------------------------------- конвейер
@pytest.fixture()
def pipe(tmp_path, monkeypatch):
    from app import config as cfgmod
    from app.ui_state import UiState

    monkeypatch.setattr(cfgmod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(pmod, "HISTORY_PATH", tmp_path / "h.jsonl")
    monkeypatch.setattr(pmod, "LESSONS_PATH", tmp_path / "l.json")
    monkeypatch.setattr(life_mod, "LIFE_PATH", tmp_path / "life.json")
    from app.brain import reader as reader_mod, wardrobe as wardrobe_mod
    monkeypatch.setattr(wardrobe_mod, "PATH", tmp_path / "wardrobe.json")
    monkeypatch.setattr(reader_mod, "PATH", tmp_path / "reader.json")
    from app.brain import diary as diary_mod, looks as looks_mod
    monkeypatch.setattr(looks_mod, "PATH", tmp_path / "looks.json")
    from app.brain import skills as skills_mod
    monkeypatch.setattr(skills_mod, "PATH", tmp_path / "skills.json")
    monkeypatch.setattr(diary_mod, "DIARY_PATH", tmp_path / "diary.json")
    monkeypatch.setattr(pmod, "fullscreen_busy", lambda: False)
    p = pmod.Pipeline(Config(self_learning_enabled=False, system_audio_enabled=False), UiState(), silent_warmup=True)
    p._started = True
    monkeypatch.setattr(p, "_humor_offense_active", lambda: False)
    monkeypatch.setattr(p, "_live_greeting", lambda: False)
    yield p
    p._stop.set()


def test_life_tick_sleep_wake_event_and_focus(pipe, monkeypatch) -> None:
    said = []
    monkeypatch.setattr(pipe, "_speak", lambda text, bubble=None, style=None: said.append(text))
    pipe.life.touch()
    assert pipe._life_tick(5) is None
    assert pipe._life_tick(700) == "sleep" and pipe._quiet_now() and "sleep" in pipe.ui.move
    assert pipe._life_tick(5) is None  # только что уснула
    pipe._slept_at -= 100
    assert pipe._life_tick(5) == "wake" and not pipe._quiet_now()
    pipe.life.data["events"] = [{"text": "экзамен", "question": "Ну как экзамен?", "ask_at": time.time() - 60, "asked": False}]
    pipe.presence.start("focus", 25)
    assert pipe._life_tick(5) is None and not said
    pipe.presence._until = time.time() - 1
    assert pipe._life_tick(5) == "focus-end"
    assert pipe._life_tick(5) == "event" and said[-1] == "Ну как экзамен?"
    assert pipe._life_tick(5) is None
    assert pipe.agent.history[-1]["content"] == "Ну как экзамен?"


def test_quiet_blocks_own_initiative(pipe) -> None:
    pipe.presence.start("quiet", 10)
    assert pipe._maybe_initiative_now() is None and pipe._maybe_humor_now() is None and pipe._maybe_break_now() is None


def test_petting_and_clipboard(pipe, monkeypatch) -> None:
    said = []
    monkeypatch.setattr(pipe, "_speak", lambda text, bubble=None, style=None: said.append(text))
    pipe.on_petted(); pipe.on_petted()
    assert len(said) == 1 and "happy" in pipe.ui.move
    from app import desktop

    stored = []
    monkeypatch.setattr(desktop, "clipboard_get", lambda: "превет")
    monkeypatch.setattr(desktop, "clipboard_set", stored.append)
    monkeypatch.setattr(pipe.llm, "complete", lambda *a, **k: "привет")
    assert "буфере" in pipe._own_command("исправь буфер") and stored == ["привет"]
    assert pipe._own_command("объясни буфер") == "привет"
    assert pipe._own_command("объясни теорему") is None


def test_stop_never_blocks(pipe) -> None:
    for _ in range(8):
        pipe.stop()
