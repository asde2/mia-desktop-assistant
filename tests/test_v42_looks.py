"""Мия 4.2: краски, китёнок, дневник и спор."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from app.brain import sessions as ses
from app.brain.diary import DiaryStore
from app.brain.life import Life
from app.brain.looks import COLORS, Looks
from tests.test_v40_life import pipe  # noqa: F401


@pytest.mark.parametrize("phrase,dye", [
    ("Мия, покрась волосы в розовый", "hair-pink"), ("надень красное платье", "dress-red"),
    ("сделай зелёные глаза", "eyes-green"), ("смени цвет волос на белый", "hair-silver"),
    ("сделай волосы рыжие, а глаза зелёные", "hair-orange,eyes-green"), ("чёрное платье", "dress-black"),
])
def test_dye_commands(tmp_path, phrase, dye) -> None:
    looks = Looks(tmp_path / "l.json")
    assert looks.handle(phrase) and looks.dye() == dye
    assert Looks(tmp_path / "l.json").dye() == dye


def test_dye_reset_and_ordinary_talk(tmp_path) -> None:
    looks = Looks(tmp_path / "l.json")
    looks.handle("покрась волосы в мятный")
    assert looks.handle("сделай волосы синие") and looks.dye() == ""
    looks.handle("покрась волосы в мятный")
    assert looks.handle("верни свои цвета") and looks.dye() == ""
    for text in ("почему у тебя синие волосы", "купил красное платье сестре на праздник", "мне нравятся зелёные глаза",
                 "покрась забор в зелёный", "привет", "кит это рыба", "киты огромные", "расскажи про китов", "болят глаза"):
        assert looks.handle(text) is None, text


def test_whale_commands(tmp_path) -> None:
    looks = Looks(tmp_path / "l.json")
    assert "Пузырик" in looks.context()
    assert "Капитан Бублик" in looks.handle("Мия, назови китёнка капитан Бублик".replace("капитан", "Капитан"))[0]
    assert looks.handle("покорми китёнка")[1] == "flip"
    assert looks.handle("убери китёнка") and not looks.data["whale"] and looks.context() == ""
    assert looks.handle("покорми китёнка") is None
    assert looks.handle("позови китёнка")[1] == "flip" and Looks(tmp_path / "l.json").data["name"] == "Капитан Бублик"


def test_page_knows_every_colour() -> None:
    page = Path(__file__).resolve().parent.parent / "assets" / "chan3d_pet" / "outfits.js"
    if not page.exists():
        pytest.skip("нет страницы модели")
    text = page.read_text(encoding="utf-8")
    assert all(text.count(f"{key}: [") == 3 for key, _ in COLORS if key)


def test_debate_rounds_and_verdict() -> None:
    systems = []

    def brain(messages, **_):
        systems.append(messages[0]["content"])
        return f"Довод {len(systems)}."

    done = []
    s = ses.Sessions(brain, enabled=lambda: True, roots=list, clipboard=str)
    s.on_done = lambda kind, share: done.append(kind)
    assert "удаленка лучше офиса" in s.handle("давай поспорим о том, что удалёнка лучше офиса")
    assert s.handle("Почему я вообще должен ехать в офис?") == "Довод 1."  # вопрос тоже довод
    for _ in range(ses.Debate.ROUNDS - 1):
        s.handle("потому что дома тише")
    assert "Это финал" in systems[-1] and "Это финал" not in systems[-2]
    assert s.active is None and done == ["debate"]
    assert s.handle("хватит спорить") is None


def test_diary_entry_and_rewrite(tmp_path) -> None:
    life = Life(tmp_path / "life.json")
    now = datetime(2026, 12, 22, 21, 0)
    talk = [{"role": "user", "content": f"реплика {i}"} for i in range(3)]
    good = "Сегодня он показал мне, как танцуют пингвины, и я долго смеялась."
    assert life.diary_entry(lambda *a, **k: good, talk, now) == good
    assert life.diary_entry(lambda *a, **k: good, talk[:1], now) == ""
    assert life.diary_entry(lambda *a, **k: good + " Его пароль 12345.", talk, now) == ""
    store = DiaryStore(tmp_path / "d.json")
    store.add("старая строчка", now.date())
    assert store.rewrite(good, now.date()) and [e["text"] for e in store.load()] == [good]


def test_pipeline_writes_diary_and_changes_looks(pipe, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(pipe.llm, "complete", lambda *a, **k: "Хороший был день, мы говорили про море и чай лунцзин.")
    evening = datetime(2026, 12, 22, 21, 0)
    for _ in range(3):
        pipe._turns_today.append(("2026-12-22", {"role": "user", "content": "привет"}))
        pipe._turns_today.append(("2026-12-22", {"role": "assistant", "content": "ни хао"}))
    assert not pipe._write_diary(evening.replace(hour=15))
    assert pipe._write_diary(evening) and not pipe._write_diary(evening)
    assert "море" in DiaryStore().load()[0]["text"]
    pipe._life_tick(5)
    assert pipe.ui.whale.startswith("1:")
    assert pipe._own_command("покрась волосы в розовый") and pipe.ui.dye == "hair-pink" and ":flip:" in pipe.ui.whale
    assert pipe._own_command("убери китёнка") and pipe.ui.whale.startswith("0:")
