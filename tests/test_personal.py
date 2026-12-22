"""Мия 3.2: личное — дни рождения, трекер воды и трекер привычек."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.brain import personal
from app.brain.personal import (
    BIRTHDAYS_PATH,
    DEFAULT_GOAL_GLASSES,
    GLASS_ML,
    HABITS_PATH,
    WATER_PATH,
    BirthdayStore,
    HabitsStore,
    WaterStore,
    format_water_summary,
    handle,
)

NOW = datetime(2026, 12, 21, 14, 30)
TODAY = NOW.date()


def _wire(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    paths = {
        "birthdays": tmp_path / "config" / "birthdays.json",
        "water": tmp_path / "config" / "water.json",
        "habits": tmp_path / "config" / "habits.json",
    }
    monkeypatch.setattr(personal, "BIRTHDAYS_PATH", paths["birthdays"])
    monkeypatch.setattr(personal, "WATER_PATH", paths["water"])
    monkeypatch.setattr(personal, "HABITS_PATH", paths["habits"])
    return paths


# ================================================================ birthdays
def test_birthday_store_add_update_find_remove_persist(tmp_path: Path) -> None:
    clock = {"now": 1000.0}
    path = tmp_path / "birthdays.json"
    store = BirthdayStore(path, now_fn=lambda: clock["now"])

    mom, created = store.add("мамы", 5, 5)
    assert created is True
    assert mom == {"name": "мамы", "day": 5, "month": 5, "year": None, "created": 1000.0}

    clock["now"] = 1100.0
    anya, created_a = store.add("Ани", 14, 3, 1998)
    assert created_a is True and anya is not None
    assert anya["year"] == 1998 and anya["created"] == 1100.0
    assert store.count() == 2

    # Повтор с другим падежом/регистром обновляет запись, сохраняя created.
    clock["now"] = 1200.0
    updated, created_u = store.add("мама", 6, 5, 1960)
    assert created_u is False and updated is not None
    assert updated["name"] == "мама" and updated["day"] == 6 and updated["year"] == 1960
    assert updated["created"] == 1000.0 and store.count() == 2

    assert store.find("мамы")["name"] == "мама"
    assert store.find("Аня")["name"] == "Ани"
    assert store.find("нет такой") is None

    reloaded = BirthdayStore(path).load()
    assert [item["name"] for item in reloaded] == ["мама", "Ани"]
    assert reloaded[0] == updated and reloaded[1] == anya

    assert store.remove("мамы") == 1
    assert store.count() == 1
    assert store.remove("нет такой") == 0
    assert store.remove("Аня") == 1
    assert store.count() == 0 and store.clear() == 0

    assert store.add("", 1, 1) == (None, False)
    assert store.add("Ошибка", 30, 2) == (None, False)
    assert store.add("Ошибка", 31, 4, 2000) == (None, False)
    assert store.add("Ошибка", 29, 2, 1999) == (None, False)


@pytest.mark.parametrize(
    "content",
    ["", "  \n", "{битый json", "null", "42", '"строка"', "{}", '{"birthdays": 5}', '{"birthdays": [null, 1]}'],
)
def test_birthday_store_tolerates_corrupt_json(tmp_path: Path, content: str) -> None:
    path = tmp_path / "birthdays.json"
    path.write_text(content, encoding="utf-8")
    store = BirthdayStore(path)
    assert store.load() == [] and store.count() == 0
    assert store.find("мама") is None
    assert store.remove("мама") == 0
    entry, created = store.add("мамы", 5, 5)
    assert created is True and entry is not None
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 1,
        "birthdays": [entry],
    }


def test_birthday_store_filters_bad_entries_and_keeps_feb29(tmp_path: Path) -> None:
    payload = [
        None,
        5,
        "строка",
        {"name": "", "day": 1, "month": 1},
        {"name": "Плохой день", "day": 32, "month": 1},
        {"name": "Апрель 31", "day": 31, "month": 4, "year": 2000},
        {"name": "Оля", "day": 29, "month": 2, "year": 1999},
        {"name": "Лёша", "day": 29, "month": 2, "year": None},
        {"name": "Високосная Оля", "day": 29, "month": 2, "year": 2000},
        {"name": "  Мама  ", "day": 5, "month": 5, "year": "1960", "created": "12"},
        {"name": "Мамы", "day": 7, "month": 5, "year": None, "created": 25},
    ]
    path = tmp_path / "birthdays.json"
    path.write_text(json.dumps({"items": payload}, ensure_ascii=False), encoding="utf-8")
    loaded = BirthdayStore(path).load()
    assert [item["name"] for item in loaded] == ["Лёша", "Високосная Оля", "Мамы"]
    assert loaded[0] == {"name": "Лёша", "day": 29, "month": 2, "year": None, "created": 0.0}
    assert loaded[1]["year"] == 2000
    assert loaded[2]["day"] == 7 and loaded[2]["created"] == 12.0

    # Голый список тоже читается.
    path.write_text(json.dumps([{"name": "Из списка", "day": 1, "month": 9}], ensure_ascii=False), encoding="utf-8")
    assert [item["name"] for item in BirthdayStore(path).load()] == ["Из списка"]


def test_handle_birthday_add_query_and_update(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    assert handle("запомни день рождения мамы 5 мая", now=NOW) == (
        "Запомнила: день рождения мамы — 5 мая."
    )
    first = BirthdayStore(paths["birthdays"]).load()[0]
    assert first["name"] == "мамы" and first["day"] == 5 and first["month"] == 5
    assert first["year"] is None

    assert handle("день рождения Ани 14 марта 1998", now=NOW) == (
        "Запомнила: день рождения Ани — 14 марта 1998."
    )
    reply = handle("день рождения папы 14.03.1970", now=NOW)
    assert "Запомнила" in reply and "14 марта 1970" in reply and "папы" in reply
    assert BirthdayStore(paths["birthdays"]).count() == 3

    reply = handle("запомни день рождения мамы 6 мая 1960", now=NOW)
    assert reply.startswith("Обновила") and "6 мая 1960" in reply and "мамы" in reply
    store = BirthdayStore(paths["birthdays"])
    assert store.count() == 3
    mom = store.find("мама")
    assert (mom["day"], mom["month"], mom["year"]) == (6, 5, 1960)

    reply = handle("когда день рождения у мамы?", now=NOW)
    days_mom = (date(2027, 5, 6) - TODAY).days
    assert "День рождения мамы" in reply and "6 мая 1960" in reply
    assert f"Через {days_mom} дней" in reply and "исполнится 67 лет" in reply

    reply = handle("сколько дней до дня рождения Ани?", now=NOW)
    days_anya = (date(2027, 3, 14) - TODAY).days
    assert "14 марта 1998" in reply and f"Через {days_anya} дня" in reply
    assert "исполнится 29 лет" in reply


def test_handle_birthday_today_and_upcoming_boundaries(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    store = BirthdayStore(paths["birthdays"], now_fn=lambda: 1000.0)

    def day_plus(delta: int) -> date:
        return TODAY + timedelta(days=delta)

    store.add("Маша", TODAY.day, TODAY.month, 1990)
    store.add("Петя", day_plus(1).day, day_plus(1).month)
    store.add("Оля", day_plus(10).day, day_plus(10).month)
    store.add("Вася", day_plus(30).day, day_plus(30).month, 1985)
    store.add("Коля", day_plus(31).day, day_plus(31).month)
    store.add("Таня", day_plus(-40).day, day_plus(-40).month)

    today_reply = handle("когда день рождения у Маши?", now=NOW)
    assert today_reply.startswith("Сегодня день рождения Маша")
    assert "21 декабря" in today_reply and "исполняется 36 лет" in today_reply

    vasya_reply = handle("сколько дней до дня рождения Васи?", now=NOW)
    assert "Через 30 дней" in vasya_reply and "исполнится 42 года" in vasya_reply

    upcoming = handle("у кого скоро день рождения?", now=NOW)
    assert upcoming.startswith("Скоро день рождения")
    for present in ("Маша", "Петя", "Оля", "Вася"):
        assert present in upcoming
    for absent in ("Коля", "Таня"):
        assert absent not in upcoming
    assert "сегодня, 21 декабря" in upcoming
    assert "через 1 день" in upcoming and "через 10 дней" in upcoming and "через 30 дней" in upcoming

    all_birthdays = handle("у кого дни рождения?", now=NOW)
    assert all_birthdays.startswith("Дни рождения:")
    for name in ("Маша", "Петя", "Оля", "Вася", "Коля", "Таня"):
        assert name in all_birthdays
    assert all_birthdays.index("Маша") < all_birthdays.index("Петя") < all_birthdays.index("Оля")
    assert "14 марта 1998" not in all_birthdays
    assert "Покажи дни рождения" == "Покажи дни рождения"  # проверка регистра ниже
    assert handle("покажи дни рождения", now=NOW) == all_birthdays


def test_handle_birthday_invalid_dates_and_feb29(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    for phrase in (
        "запомни день рождения мамы 32 мая",
        "день рождения Васи 31 апреля 2000",
        "день рождения Оли 29 февраля 1999",
        "день рождения Пети 14.13.1998",
    ):
        reply = handle(phrase, now=NOW)
        assert isinstance(reply, str), phrase
        assert "не бывает" in reply or "не поняла" in reply, phrase
    assert BirthdayStore(paths["birthdays"]).count() == 0

    reply = handle("день рождения Лёши 29 февраля", now=NOW)
    assert "29 февраля" in reply
    entry = BirthdayStore(paths["birthdays"]).find("Лёша")
    assert (entry["day"], entry["month"], entry["year"]) == (29, 2, None)
    reply = handle("день рождения Оли 29 февраля 2000", now=NOW)
    assert "29 февраля 2000" in reply

    answer = handle("когда день рождения у Лёши?", now=NOW)
    expected_days = (date(2027, 3, 1) - TODAY).days
    assert isinstance(answer, str) and "29 февраля" in answer
    assert f"Через {expected_days} дней" in answer


def test_handle_birthday_forget_list_empty_and_date_forms(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    assert "пока не записаны" in handle("у кого дни рождения?", now=NOW)
    assert "пока не записаны" in handle("у кого скоро день рождения?", now=NOW)
    assert "пока не записаны" in handle("забудь день рождения мамы", now=NOW)

    # Другие формы фраз и дат.
    assert "Запомнила" in handle("у мамы день рождения 5 мая", now=NOW)
    assert "Запомнила" in handle("запиши день рождения Ани — 14 марта 1998 года", now=NOW)
    store = BirthdayStore(paths["birthdays"])
    assert store.find("мамы")["day"] == 5
    assert store.find("Ани")["year"] == 1998
    assert "Запомнила" in handle("добавь день рождения папы 1 января 1970", now=NOW)

    assert handle("забудь день рождения мамы", now=NOW) == "Забыла день рождения: мамы."
    assert store.find("мамы") is None
    assert handle("забудь день рождения мамы", now=NOW) == "Не нашла день рождения про «мамы»."
    assert "Не нашла" in handle("забудь день рождения Коли", now=NOW)
    assert "Не нашла" in handle("когда день рождения у Коли?", now=NOW)
    assert store.count() == 2

    # Уточняющие вопросы для неполной фразы.
    assert "Чей день рождения" in handle("день рождения", now=NOW)
    assert "Когда день рождения" in handle("запомни день рождения мамы", now=NOW)
    assert handle("напомни день рождения мамы завтра", now=NOW) is None


# ===================================================================== water
def test_water_store_defaults_add_goal_reset_persist(tmp_path: Path) -> None:
    clock = {"now": NOW.timestamp()}
    path = tmp_path / "water.json"
    store = WaterStore(path, now_fn=lambda: clock["now"])
    assert DEFAULT_GOAL_GLASSES == 8 and GLASS_ML == 250
    assert store.load() == {"goal_glasses": 8, "days": {}}
    assert store.goal_glasses == 8
    assert store.today() == {
        "date": "2026-12-21", "ml": 0, "glasses": 0, "goal_glasses": 8, "goal_ml": 2000,
    }

    rec = store.add_glasses(1)
    assert rec["ml"] == 250 and rec["glasses"] == 1 and rec["goal_glasses"] == 8
    assert store.add_glasses(1, day="2026-12-21")["ml"] == 500
    rec = store.add_ml(300)
    assert rec["ml"] == 800 and rec["glasses"] == 3.2
    assert store.load()["days"]["2026-12-21"] == {"ml": 800, "glasses": 3.2}

    assert store.set_goal(10) == 10 and store.goal_glasses == 10
    reopened = WaterStore(path, now_fn=lambda: clock["now"])
    assert reopened.today()["ml"] == 800 and reopened.today()["goal_glasses"] == 10
    assert reopened.reset() == 800 and reopened.today()["ml"] == 0
    assert reopened.load() == {"goal_glasses": 10, "days": {}}

    reopened.add_glasses(2, day="2026-12-22")
    assert reopened.today("2026-12-22")["ml"] == 500
    assert reopened.today("2026-12-21")["ml"] == 0
    assert format_water_summary({"ml": 500, "goal_glasses": 8}) == (
        "Ты выпил(а) 2 из 8 стаканов (500 мл); осталось 6 стаканов."
    )


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{битый json",
        "null",
        "[]",
        "{}",
        '{"goal_glasses": 0, "days": 5}',
        '{"goal_glasses": "x", "days": {"2026-12-21": "bad", "bad": {"ml": 100}, "2026-12-20": {"glasses": 2}}}',
    ],
)
def test_water_store_tolerates_corrupt_json(tmp_path: Path, content: str) -> None:
    path = tmp_path / "water.json"
    path.write_text(content, encoding="utf-8")
    store = WaterStore(path, now_fn=lambda: NOW.timestamp())
    doc = store.load()
    assert doc["goal_glasses"] == 8
    assert all(len(key) == 10 for key in doc["days"])
    assert "bad" not in doc["days"] and "1970-01-01" not in doc["days"]
    rec = store.add_glasses(1)
    assert rec["ml"] == 250
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1 and raw["days"]["2026-12-21"]["ml"] == 250


def test_handle_water_add_variants_and_show_format(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    assert handle("выпил стакан воды", now=NOW) == (
        "Записала +1 стакан воды (250 мл). "
        "Ты выпил(а) 1 из 8 стаканов (250 мл); осталось 7 стаканов."
    )
    reply = handle("выпила ещё один стакан воды", now=NOW)
    assert "2 из 8 стаканов (500 мл)" in reply and "осталось 6 стаканов" in reply
    reply = handle("выпил 300 мл воды", now=NOW)
    assert "+300 мл" in reply and "3,2 из 8 стаканов (800 мл)" in reply
    assert "осталось 4,8 стакана" in reply
    assert WaterStore(paths["water"]).today("2026-12-21")["ml"] == 800

    reply = handle("я выпила два стакана воды", now=NOW)
    assert "+2 стакана" in reply and "5,2 из 8 стаканов (1300 мл)" in reply
    reply = handle("выпил 1 литр воды", now=NOW)
    assert "+1000 мл" in reply and "9,2 из 8 стаканов (2300 мл)" in reply

    show = handle("сколько воды я выпил сегодня?", now=NOW)
    assert show == "Ты выпил(а) 9,2 из 8 стаканов (2300 мл); осталось 0 стаканов."
    assert handle("сколько воды я выпила сегодня?", now=NOW) == show
    assert handle("сколько я выпил воды?", now=NOW) == show
    assert handle("сколько выпито воды сегодня?", now=NOW) == show
    assert handle("как моя вода сегодня?", now=NOW) == show


def test_handle_water_show_exact_example_goal_and_reset(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    assert handle("сколько воды я выпил сегодня?", now=NOW) == (
        "Ты выпил(а) 0 из 8 стаканов (0 мл); осталось 8 стаканов."
    )
    for _ in range(4):
        handle("выпил стакан воды", now=NOW)
    assert handle("сколько воды я выпил сегодня?", now=NOW) == (
        "Ты выпил(а) 4 из 8 стаканов (1000 мл); осталось 4 стакана."
    )

    goal_reply = handle("цель по воде 10 стаканов", now=NOW)
    assert goal_reply == "Цель по воде: 10 стаканов (2500 мл) в день."
    assert WaterStore(paths["water"]).goal_glasses == 10
    assert handle("сколько воды я выпил сегодня?", now=NOW) == (
        "Ты выпил(а) 4 из 10 стаканов (1000 мл); осталось 6 стаканов."
    )
    assert handle("поставь цель по воде 2 литра", now=NOW) == (
        "Цель по воде: 8 стаканов (2000 мл) в день."
    )
    assert handle("сбрось воду за сегодня", now=NOW) == (
        "Сбросила воду за сегодня: 0 из 8 стаканов (0 мл)."
    )
    assert handle("сколько воды я выпил сегодня?", now=NOW) == (
        "Ты выпил(а) 0 из 8 стаканов (0 мл); осталось 8 стаканов."
    )

    # Цель сохраняется между днями, а выпитое — по дате.
    handle("цель по воде 10 стаканов", now=NOW)
    handle("выпил два стакана воды", now=NOW)
    next_day = NOW + timedelta(days=1)
    assert handle("сколько воды я выпил сегодня?", now=next_day) == (
        "Ты выпил(а) 0 из 10 стаканов (0 мл); осталось 10 стаканов."
    )
    assert "из 10 стаканов" in handle("сколько воды я выпил сегодня?", now=NOW)


def test_handle_water_goal_invalid_and_foreign(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    reply = handle("цель по воде 0 стаканов", now=NOW)
    assert "от 1 до 50" in reply
    assert WaterStore(paths["water"]).goal_glasses == 8
    reply = handle("цель по воде", now=NOW)
    assert "Сколько стаканов" in reply

    for phrase in (
        "привет",
        "я выпил кофе",
        "выпил стакан сока",
        "выпил таблетку",
        "сколько воды в океане",
        "налей воды",
        "сколько воды осталось в чайнике",
        "открой блокнот",
    ):
        assert handle(phrase, now=NOW) is None, phrase
    assert handle(None, now=NOW) is None  # type: ignore[arg-type]
    assert handle("", now=NOW) is None


# ==================================================================== habits
def test_habits_store_add_mark_streak_and_persist(tmp_path: Path) -> None:
    clock = {"now": 1000.0}
    path = tmp_path / "habits.json"
    store = HabitsStore(path, now_fn=lambda: clock["now"])

    charge, created = store.add("делать зарядку")
    assert created is True and charge is not None
    assert set(charge) == {"id", "name", "created", "dates_done", "streak"}
    assert charge["name"] == "делать зарядку" and charge["created"] == 1000.0
    assert charge["dates_done"] == [] and charge["streak"] == 0

    duplicate, created_dup = store.add("Делать зарядку!")
    assert created_dup is False and duplicate is not None and duplicate["id"] == charge["id"]
    assert store.count() == 1
    read, created_read = store.add("читать 20 минут")
    assert created_read and read is not None

    first = store.mark_done(charge["id"], day="2026-12-19", today="2026-12-21")
    assert first is not None
    assert first["dates_done"] == ["2026-12-19"] and first["streak"] == 0
    second = store.mark_done("зарядку", day="2026-12-20", today="2026-12-21")
    assert second is not None
    assert second["dates_done"] == ["2026-12-19", "2026-12-20"] and second["streak"] == 2
    third = store.mark_done("зарядку", day="2026-12-21", today="2026-12-21")
    assert third is not None
    assert third["dates_done"] == ["2026-12-19", "2026-12-20", "2026-12-21"]
    assert third["streak"] == 3
    again = store.mark_done("зарядку", day="2026-12-21", today="2026-12-21")
    assert again is not None and again["dates_done"] == third["dates_done"] and again["streak"] == 3
    assert store.mark_done("танцевать", today="2026-12-21") is None
    assert store.mark_done("", today="2026-12-21") is None

    # Серия: до сегодня, а если сегодня не отмечено — до вчера.
    assert HabitsStore(path).load(today="2026-12-21")[0]["streak"] == 3
    assert HabitsStore(path).load(today="2026-12-22")[0]["streak"] == 3
    assert HabitsStore(path).load(today="2026-12-23")[0]["streak"] == 0
    assert store.streak("зарядка", today="2026-12-22") == 3
    assert store.streak("нет", today="2026-12-22") is None

    assert store.find("зарядка")["name"] == "делать зарядку"
    assert store.find("читать")["name"] == "читать 20 минут"
    assert store.remove("читать") == 1 and store.remove("читать") == 0
    assert store.count() == 1
    assert store.clear() == 1 and store.load() == []


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{битый json",
        "null",
        "42",
        "{}",
        '{"habits": 5}',
        '{"habits": [null, "x", {"name": ""}, {"name": "Зарядка", "dates_done": ["2026-12-21", "bad", "2026-12-21", 5, 3], "id": "same"}, {"name": "Чтение", "id": "same"}]}',
    ],
)
def test_habits_store_tolerates_corrupt_json(tmp_path: Path, content: str) -> None:
    path = tmp_path / "habits.json"
    path.write_text(content, encoding="utf-8")
    store = HabitsStore(path, now_fn=lambda: NOW.timestamp())
    items = store.load(today="2026-12-21")
    fields = {"id", "name", "created", "dates_done", "streak"}
    assert all(set(item) == fields for item in items)
    assert len({item["id"] for item in items}) == len(items)
    for item in items:
        assert item["dates_done"] == sorted(set(item["dates_done"]))
        assert all(len(day) == 10 for day in item["dates_done"])
    entry, created = store.add("Новая привычка")
    assert created is True and entry is not None
    assert NotesJsonVersion(path) == 1


def NotesJsonVersion(path: Path) -> int:
    return int(json.loads(path.read_text(encoding="utf-8"))["version"])


def test_handle_habits_add_show_mark_idempotent(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    assert "Привычек пока нет" in handle("мои привычки сегодня", now=NOW)
    assert handle("заведи привычку делать зарядку", now=NOW) == (
        "Завела привычку: делать зарядку."
    )
    assert handle("добавь привычку читать 20 минут", now=NOW) == (
        "Завела привычку: читать 20 минут."
    )
    assert handle("добавь привычку читать 20 минут", now=NOW) == (
        "Привычка уже есть: читать 20 минут."
    )
    assert "Какую привычку завести" in handle("заведи привычку", now=NOW)

    show = handle("мои привычки сегодня", now=NOW)
    assert show.splitlines() == [
        "Мои привычки на сегодня:",
        "☐ делать зарядку — серия 0 дней",
        "☐ читать 20 минут — серия 0 дней",
    ]
    assert handle("как мои привычки?", now=NOW) == show
    assert handle("какие у меня привычки?", now=NOW) == show
    assert handle("покажи привычки", now=NOW) == show

    mark = handle("я сделал зарядку", now=NOW)
    assert mark == "Отметила привычку «делать зарядку» на сегодня. Серия: 1 день."
    mark2 = handle("отметь привычку читать", now=NOW)
    assert mark2 == "Отметила привычку «читать 20 минут» на сегодня. Серия: 1 день."
    again = handle("я сделал зарядку", now=NOW)
    assert again == "Уже отмечено сегодня: делать зарядку. Серия: 1 день."

    store = HabitsStore(paths["habits"])
    habit = store.find("зарядка")
    assert habit["dates_done"] == ["2026-12-21"] and habit["streak"] == 1
    show2 = handle("мои привычки сегодня", now=NOW)
    assert "✓ делать зарядку — серия 1 день" in show2
    assert "✓ читать 20 минут — серия 1 день" in show2


def test_handle_habits_streaks_over_days_and_missing_day(tmp_path: Path, monkeypatch) -> None:
    _wire(tmp_path, monkeypatch)
    handle("заведи привычку делать зарядку", now=NOW)
    day1 = datetime(2026, 12, 18, 9, 0)
    day2 = day1 + timedelta(days=1)
    day3 = day2 + timedelta(days=1)
    assert "Серия: 1 день." in handle("я сделал зарядку", now=day1)
    assert "Серия: 2 дня." in handle("я сделал зарядку", now=day2)

    # Утром следующего дня ещё не отмечено — серия сохраняется до вчера.
    show = handle("мои привычки сегодня", now=day3)
    assert "☐ делать зарядку — серия 2 дня" in show
    assert "Серия: 3 дня." in handle("я сделал зарядку", now=day3)
    assert handle("серия привычки зарядка", now=day3) == (
        "Серия привычки «делать зарядку»: 3 дня подряд."
    )
    assert handle("какая серия у привычки делать зарядку?", now=day3) == (
        "Серия привычки «делать зарядку»: 3 дня подряд."
    )

    # Пропуск дня сбрасывает серию.
    day4 = day3 + timedelta(days=1)
    day5 = day4 + timedelta(days=1)
    assert "Серия: 1 день." in handle("я сделал зарядку", now=day5)
    assert handle("серия привычки зарядка", now=day5) == (
        "Серия привычки «делать зарядку»: 1 день подряд."
    )


def test_handle_habits_remove_unknown_and_empty(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    assert "Привычек пока нет" in handle("мои привычки сегодня", now=NOW)
    assert handle("удали привычку зарядка", now=NOW) == "Привычек пока нет."
    assert handle("серия привычки зарядка", now=NOW) == "Привычек пока нет."

    handle("заведи привычку делать зарядку", now=NOW)
    handle("заведи привычку читать 20 минут", now=NOW)
    assert handle("серия привычки зарядка", now=NOW) == (
        "Серия привычки «делать зарядку»: 0 дней подряд."
    )
    assert handle("серия привычки танцевать", now=NOW) == "Не нашла такую привычку: танцевать."
    assert handle("удали привычку танцевать", now=NOW) == "Не нашла такую привычку: танцевать."
    assert handle("удали привычку зарядку", now=NOW) == "Удалила привычку: делать зарядку."
    assert HabitsStore(paths["habits"]).count() == 1
    assert handle("удали привычку", now=NOW) == (
        "Какую привычку удалить? Например: «удали привычку зарядка»."
    )


def test_handle_habits_does_not_hijack_lessons_or_chores(tmp_path: Path, monkeypatch) -> None:
    _wire(tmp_path, monkeypatch)
    assert handle("я сделал уроки", now=NOW) is None
    assert handle("я сделала дела", now=NOW) is None
    assert handle("я сделал зарядку", now=NOW) is None
    assert handle("я сделал уборку", now=NOW) is None

    handle("заведи привычку делать зарядку", now=NOW)
    assert handle("я сделал уроки", now=NOW) is None
    assert handle("я сделала дела", now=NOW) is None
    assert handle("я сделал уборку", now=NOW) is None
    assert handle("отметь привычку танцевать", now=NOW) == (
        "Не нашла такую привычку: танцевать."
    )
    assert "Отметила привычку «делать зарядку»" in handle("я сделала зарядку", now=NOW)


# ============================================================ personal handle
def test_personal_handle_foreign_phrases_return_none(tmp_path: Path, monkeypatch) -> None:
    _wire(tmp_path, monkeypatch)
    foreign = [
        "привет",
        "как дела?",
        "какая погода в Москве",
        "открой блокнот",
        "сколько воды в океане",
        "налей воды",
        "я выпил кофе",
        "выпил стакан сока",
        "я сделал уроки",
        "я сделала дела",
        "расскажи о дне рождения",
        "напомни день рождения мамы завтра",
        "посчитай два плюс два",
        "покажи заметки",
        "включи музыку",
        "запиши заметку купить хлеб",
        "удали заметку про книгу",
    ]
    for phrase in foreign:
        assert handle(phrase, now=NOW) is None, phrase
    assert handle(None, now=NOW) is None  # type: ignore[arg-type]
    assert handle("", now=NOW) is None
    assert handle("   ", now=NOW) is None


def test_personal_handle_wake_polite_cfg_and_logging(tmp_path: Path, monkeypatch, caplog) -> None:
    _wire(tmp_path, monkeypatch)
    assert handle("Мия, выпил стакан воды, пожалуйста", now=NOW, cfg={"x": 1}) == (
        "Записала +1 стакан воды (250 мл). "
        "Ты выпил(а) 1 из 8 стаканов (250 мл); осталось 7 стаканов."
    )
    reply = handle("Мия, запомни, пожалуйста, день рождения мамы 5 мая", now=NOW, cfg=None)
    assert reply == "Запомнила: день рождения мамы — 5 мая."
    assert "Завела привычку" in handle(
        "пожалуйста, заведи привычку делать зарядку", now=NOW, cfg=object()
    )

    # Сбой записи не бросает наружу и не логирует пользовательский текст.
    secret_text = "день рождения Секретного Человека 5 мая"
    blocked = tmp_path / "blocked" / "birthdays.json"
    blocked.mkdir(parents=True)
    monkeypatch.setattr(personal, "BIRTHDAYS_PATH", blocked)
    with caplog.at_level("WARNING", logger="personal"):
        failed = handle(secret_text, now=NOW)
    assert isinstance(failed, str) and "Не получилось" in failed
    assert all("Секретного" not in record.getMessage() for record in caplog.records)


def test_personal_constants_point_into_project_root() -> None:
    from app import config as app_config

    assert BIRTHDAYS_PATH == app_config.ROOT / "config" / "birthdays.json"
    assert WATER_PATH == app_config.ROOT / "config" / "water.json"
    assert HABITS_PATH == app_config.ROOT / "config" / "habits.json"
