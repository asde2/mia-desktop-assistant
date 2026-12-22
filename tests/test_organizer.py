"""Мия 3.1: органайзер — покупки, пятничная разборка, недельный штаб и экспорт."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.brain import diary as diary_mod
from app.brain import learning as learning_mod
from app.brain import notes as notes_mod
from app.brain import organizer
from app.brain.diary import DiaryStore
from app.brain.learning import LessonStore
from app.brain.notes import NotesStore
from app.brain.organizer import (
    EXPORT_DIR,
    MAX_SHOPPING,
    SHOPPING_PATH,
    WEEK_GROUPS,
    ShoppingStore,
    export_notes,
    friday_review,
    handle,
    parse_review_days,
    split_shopping_items,
    stale_tasks,
    week_plan,
    weekly_hq,
)

NOW = datetime(2026, 12, 21, 14, 30)
TODAY = NOW.date()


def _wire_paths(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    """Изолировать все пути органайзера и читаемых хранилищ в tmp_path."""
    base = tmp_path / "storage"
    paths = {
        "shopping": base / "shopping.json",
        "notes": base / "notes.json",
        "diary": base / "diary.json",
        "lessons": base / "lessons.json",
        "exports": tmp_path / "exports",
    }
    monkeypatch.setattr(organizer, "SHOPPING_PATH", paths["shopping"])
    monkeypatch.setattr(organizer, "EXPORT_DIR", paths["exports"])
    monkeypatch.setattr(notes_mod, "NOTES_PATH", paths["notes"])
    monkeypatch.setattr(diary_mod, "DIARY_PATH", paths["diary"])
    monkeypatch.setattr(learning_mod, "LESSONS_PATH", paths["lessons"])
    return paths


def _due(days_from_today: int) -> str:
    return (TODAY + timedelta(days=days_from_today)).isoformat()


def _add_note(
    path: Path,
    text: str,
    *,
    age_days: float = 0.0,
    kind: str = "task",
    priority: str = "normal",
    due: str | None = None,
    done: bool = False,
) -> dict:
    ts = (NOW - timedelta(days=age_days)).timestamp()
    store = NotesStore(path, now_fn=lambda: ts)
    entry, created = store.add(text, kind, priority, due)
    assert created and entry is not None
    if done:
        done_store = NotesStore(path, now_fn=lambda: ts + 3600.0)
        assert done_store.complete(entry["id"]) is not None
    return entry


# ------------------------------------------------------------ shopping store
def test_shopping_store_crud_persist_and_reopen(tmp_path: Path) -> None:
    clock = {"now": 1000.0}
    path = tmp_path / "shopping.json"
    store = ShoppingStore(path, now_fn=lambda: clock["now"])

    milk, created = store.add("  молоко ")
    assert created is True and milk is not None
    assert set(milk) == {"id", "text", "done", "created", "done_at"}
    assert milk["text"] == "молоко" and milk["done"] is False
    assert milk["created"] == 1000.0 and milk["done_at"] is None
    assert isinstance(milk["id"], str) and milk["id"]

    clock["now"] = 1010.0
    bread, created_bread = store.add("хлеб")
    assert created_bread and bread is not None
    assert store.count() == 2 and store.count(include_done=False) == 2

    reloaded = ShoppingStore(path)
    loaded = reloaded.load()
    assert [item["text"] for item in loaded] == ["молоко", "хлеб"]
    assert loaded[0] == milk and loaded[1] == bread

    clock["now"] = 1020.0
    marked = store.mark_done("молок")
    assert [item["text"] for item in marked] == ["молоко"]
    assert marked[0]["done"] is True and marked[0]["done_at"] == 1020.0
    assert store.count() == 2 and store.count(include_done=False) == 1
    assert [item["text"] for item in store.list()] == ["хлеб"]
    assert [item["text"] for item in store.list(include_done=True)] == ["хлеб", "молоко"]

    reopened = ShoppingStore(path)
    assert reopened.count(include_done=False) == 1
    assert reopened.load()[0]["done"] is True and reopened.load()[0]["done_at"] == 1020.0
    assert reopened.format_list() == "В списке покупок:\n☐ хлеб"
    assert reopened.format_list(include_done=True) == "В списке покупок:\n☐ хлеб\n☑ молоко"

    assert store.remove_done() == 1
    assert [item["text"] for item in store.load()] == ["хлеб"]
    assert store.remove("хлеб") == [bread]
    assert store.count() == 0
    assert store.format_list() == "Список покупок пуст."


def test_shopping_store_dedupe_active_and_readd_after_done(tmp_path: Path) -> None:
    clock = {"now": 1000.0}
    store = ShoppingStore(tmp_path / "shopping.json", now_fn=lambda: clock["now"])
    first, created = store.add("Молоко")
    assert created is True and first is not None
    duplicate, created_again = store.add("  молоко!!! ")
    assert created_again is False and duplicate is not None and duplicate["id"] == first["id"]
    assert store.count() == 1

    clock["now"] = 1010.0
    liters, created_liters = store.add("2 литра молока")
    assert created_liters is True and liters is not None and liters["id"] != first["id"]
    assert store.count() == 2

    clock["now"] = 1020.0
    marked = store.mark_done("2 литра")
    assert [item["id"] for item in marked] == [liters["id"]]
    clock["now"] = 1030.0
    renewed, created_renewed = store.add("2 литра молока")
    assert created_renewed is True and renewed is not None and renewed["id"] != liters["id"]
    assert renewed["done"] is False and renewed["created"] == 1030.0
    assert store.count(include_done=True) == 3 and store.count(include_done=False) == 2


def test_shopping_store_mark_done_multiple_matches_and_done_at(tmp_path: Path) -> None:
    clock = {"now": 500.0}
    store = ShoppingStore(tmp_path / "shopping.json", now_fn=lambda: clock["now"])
    milk, _ = store.add("молоко")
    liters, _ = store.add("2 литра молока")
    bread, _ = store.add("хлеб")
    assert all(item is not None for item in (milk, liters, bread))

    clock["now"] = 600.0
    marked = store.mark_done("МОЛОКО")
    assert [item["text"] for item in marked] == ["молоко", "2 литра молока"]
    assert all(item["done"] is True and item["done_at"] == 600.0 for item in marked)
    assert [item["text"] for item in store.list()] == ["хлеб"]

    assert store.mark_done("нет такого") == []
    assert store.mark_done("") == []
    assert store.mark_done("молоко") == []  # уже отмечено
    assert store.count(include_done=False) == 1

    by_id = store.mark_done(bread["id"])
    assert [item["text"] for item in by_id] == ["хлеб"]
    assert store.count(include_done=False) == 0


def test_shopping_store_remove_and_clear(tmp_path: Path) -> None:
    store = ShoppingStore(tmp_path / "shopping.json", now_fn=lambda: 100.0)
    a, _ = store.add("молоко")
    b, _ = store.add("хлеб и молоко")
    c, _ = store.add("сыр")
    assert store.remove("") == []
    assert store.remove("нет такого") == []
    removed = store.remove("молоко")  # подстрока: обе позиции
    assert {item["id"] for item in removed} == {a["id"], b["id"]}
    assert [item["text"] for item in store.load()] == ["сыр"]
    assert store.remove(c["id"]) == [c]
    assert store.count() == 0 and store.clear() == 0

    store.add("яблоки")
    store.add("груши")
    assert store.clear() == 2
    assert store.load() == []
    assert store.count(include_done=True) == 0


@pytest.mark.parametrize(
    "content",
    [
        "",
        "  \n",
        "{битый json",
        "null",
        "42",
        '"строка"',
        "{}",
        '{"items": 5}',
        '{"items": [null, 3, "x", {"text": "  "}]}',
    ],
)
def test_shopping_store_tolerates_bad_json(tmp_path: Path, content: str) -> None:
    path = tmp_path / "shopping.json"
    path.write_text(content, encoding="utf-8")
    store = ShoppingStore(path)
    assert store.load() == []
    assert store.count() == 0
    assert store.format_list() == "Список покупок пуст."
    assert store.mark_done("молоко") == []
    assert store.remove("молоко") == []
    entry, created = store.add("После сбоя")
    assert created and entry is not None
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw == {"version": 1, "items": [entry]}


def test_shopping_store_load_normalizes_entries(tmp_path: Path) -> None:
    path = tmp_path / "shopping.json"
    payload = [
        "мусор",
        {"text": "  "},
        {"id": "same", "text": "  Молоко\nцельное ", "created": 10, "done": "false"},
        {"id": "same", "text": "Хлеб", "done": "true", "created": 20, "done_at": 30},
        {"text": "Без id", "done": 1, "ts": 40},
    ]
    path.write_text(json.dumps({"items": payload}, ensure_ascii=False), encoding="utf-8")
    loaded = ShoppingStore(path).load()
    assert [item["text"] for item in loaded] == ["Молоко цельное", "Хлеб", "Без id"]
    assert loaded[0]["id"] == "same" and loaded[0]["done"] is False and loaded[0]["done_at"] is None
    assert loaded[1]["id"] != "same" and loaded[1]["done"] is True and loaded[1]["done_at"] == 30.0
    assert loaded[2]["done"] is True and loaded[2]["done_at"] == 40.0
    assert all(set(item) == {"id", "text", "done", "created", "done_at"} for item in loaded)


def test_shopping_store_limit_100(tmp_path: Path) -> None:
    path = tmp_path / "shopping.json"
    clock = {"now": 1000.0}
    store = ShoppingStore(path, now_fn=lambda: clock["now"])
    assert MAX_SHOPPING == 100
    for index in range(105):
        clock["now"] = 1000.0 + index
        entry, created = store.add(f"Товар номер {index}")
        assert created and entry is not None
    loaded = store.load()
    assert len(loaded) == 100 == store.count()
    assert loaded[0]["text"] == "Товар номер 5"
    assert loaded[-1]["text"] == "Товар номер 104"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert len(raw["items"]) == 100


def test_shopping_store_small_limit_and_concurrency(tmp_path: Path) -> None:
    path = tmp_path / "shopping.json"
    store = ShoppingStore(path, now_fn=lambda: 1000.0)
    total = 32
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda i: store.add(f"Товар {i}"), range(total)))
    assert all(entry is not None and created for entry, created in results)
    assert store.count() == total == len(store.load())
    assert len({entry["id"] for entry, _ in results}) == total
    assert json.loads(path.read_text(encoding="utf-8"))["items"]
    assert [item.name for item in path.parent.iterdir()] == [path.name]

    with ThreadPoolExecutor(max_workers=8) as pool:
        duplicates = list(pool.map(lambda _: store.add("Одинаковый товар"), range(12)))
    assert sum(1 for _, created in duplicates if created) == 1
    assert len({entry["id"] for entry, _ in duplicates}) == 1
    assert store.count() == total + 1

    small = ShoppingStore(tmp_path / "small.json", now_fn=lambda: 5.0, max_items=3)
    small.add("A")
    small.add("B")
    small.add("C")
    small.add("D")
    assert [item["text"] for item in small.load()] == ["B", "C", "D"]


# ---------------------------------------------------- shopping phrase parsing
def test_split_shopping_items_commas_and_conjunction() -> None:
    assert split_shopping_items("молоко и хлеб") == ["молоко", "хлеб"]
    assert split_shopping_items("молоко, хлеб, сыр") == ["молоко", "хлеб", "сыр"]
    assert split_shopping_items("2 литра молока и 1 батон") == ["2 литра молока", "1 батон"]
    # «и» внутри слов не разрезает слова.
    assert split_shopping_items("ирис, сушки и пряники") == ["ирис", "сушки", "пряники"]
    assert split_shopping_items("йогурт и чипсы") == ["йогурт", "чипсы"]
    assert split_shopping_items("  молоко , Молоко и хлеб, пожалуйста ") == ["молоко", "хлеб"]
    assert split_shopping_items("") == []
    assert split_shopping_items(" , ; ") == []


def test_handle_shopping_add_show_mark_remove_flow(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)

    assert handle("добавь в список покупок молоко и хлеб", now=NOW) == (
        "Добавила в список покупок: молоко, хлеб."
    )
    mixed = handle("добавь покупки: молоко, сыр", now=NOW)
    assert mixed == "Добавила в список покупок: сыр. Уже в списке: молоко."
    assert handle("запиши в покупки 2 литра сока", now=NOW) == (
        "Добавила в список покупок: 2 литра сока."
    )
    expected_list = "В списке покупок:\n☐ молоко\n☐ хлеб\n☐ сыр\n☐ 2 литра сока"
    assert handle("покажи список покупок", now=NOW) == expected_list
    assert handle("что купить", now=NOW) == expected_list
    assert handle("покажи список покупок, пожалуйста", now=NOW) == expected_list
    assert handle("Мия, покажи список покупок!", now=NOW) == expected_list

    assert handle("я купил молоко", now=NOW) == "Отметила купленным: молоко."
    assert handle("отметь купленным сыр", now=NOW) == "Отметила купленным: сыр."
    assert handle("вычеркни хлеб", now=NOW) == "Отметила купленным: хлеб."
    assert handle("покажи список покупок", now=NOW) == "В списке покупок:\n☐ 2 литра сока"
    assert handle("что купить", now=NOW) == "В списке покупок:\n☐ 2 литра сока"

    store = ShoppingStore(paths["shopping"])
    marked = {item["text"]: item["done"] for item in store.load()}
    assert marked == {"молоко": True, "хлеб": True, "сыр": True, "2 литра сока": False}

    assert handle("убери купленное", now=NOW) == "Убрала купленное из списка покупок."
    assert [item["text"] for item in store.load()] == ["2 литра сока"]
    assert handle("очисти купленное", now=NOW) == "Купленного в списке покупок пока нет."
    assert handle("удали из покупок 2 литра сока", now=NOW) == (
        "Удалила из списка покупок: 2 литра сока."
    )
    assert handle("покажи список покупок", now=NOW) == "Список покупок пуст."
    assert handle("убери купленное", now=NOW) == "Список покупок пуст."


def test_handle_shopping_mark_multiple_duplicate_and_errors(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    assert handle("добавь в покупки молоко, 2 литра молока и хлеб", now=NOW) == (
        "Добавила в список покупок: молоко, 2 литра молока, хлеб."
    )
    assert handle("добавь покупки: хлеб", now=NOW) == "Уже в списке покупок: хлеб."
    assert handle("добавь в список покупок", now=NOW) == "Что добавить в список покупок?"
    assert handle("я купил ананас", now=NOW) == "Не нашла в списке покупок: ананас."

    assert handle("я купила молоко и хлеб", now=NOW) == (
        "Отметила купленным: молоко, 2 литра молока, хлеб."
    )
    store = ShoppingStore(paths["shopping"])
    assert store.count(include_done=False) == 0
    assert handle("я купил молоко", now=NOW) == "Список покупок пуст."

    assert handle("добавь в список покупок сыр и хлеб", now=NOW) == (
        "Добавила в список покупок: сыр, хлеб."
    )
    assert handle("вычеркни сыр и хлеб", now=NOW) == "Отметила купленным: сыр, хлеб."
    assert handle("удали купленное из списка покупок", now=NOW) == (
        "Убрала купленное из списка покупок."
    )
    assert store.count() == 0


def test_handle_shopping_remove_variants(tmp_path: Path, monkeypatch) -> None:
    _wire_paths(tmp_path, monkeypatch)
    handle("добавь в список покупок молоко, хлеб, сыр", now=NOW)
    assert handle("удали молоко из списка покупок", now=NOW) == (
        "Удалила из списка покупок: молоко."
    )
    assert handle("убери из покупок хлеб", now=NOW) == "Удалила из списка покупок: хлеб."
    assert handle("удали из покупок сыр", now=NOW) == "Удалила из списка покупок: сыр."
    assert handle("удали из покупок сыр", now=NOW) == "Список покупок пуст."
    assert handle("убери из покупок молоко", now=NOW) == "Список покупок пуст."


def test_handle_shopping_write_error_is_friendly(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    # Путь «файла» — существующая папка: чтение пустое, запись невозможна.
    paths["shopping"].mkdir(parents=True)
    reply = handle("добавь в список покупок молоко", now=NOW)
    assert isinstance(reply, str)
    assert reply.startswith("Не получилось обновить список покупок")
    assert "молоко" not in reply


# ---------------------------------------------------------- friday review
def test_stale_tasks_age_boundaries_and_filters(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    old = _add_note(path, "Старое важное дело", age_days=20, priority="high")
    boundary = _add_note(path, "Ровно две недели", age_days=14)
    _add_note(path, "Чуть моложе порога", age_days=14 - 1 / 24)  # 13 дней 23 часа
    _add_note(path, "Свежее дело", age_days=3)
    _add_note(path, "Выполненное старое", age_days=30, done=True)
    _add_note(path, "Старая заметка", age_days=40, kind="note")

    stale = stale_tasks(path, now=NOW)
    assert [item["id"] for item in stale] == [boundary["id"], old["id"]] or [
        item["id"] for item in stale
    ] == [old["id"], boundary["id"]]
    by_id = {item["id"]: item for item in stale}
    assert set(by_id) == {old["id"], boundary["id"]}
    assert by_id[old["id"]]["age_days"] == 20
    assert by_id[boundary["id"]]["age_days"] == 14

    # Порог можно задать явно; старые заметки и выполненные дела не попадают.
    _add_note(path, "Совсем старое дело", age_days=35)
    assert [item["text"] for item in stale_tasks(path, now=NOW, days=30)] == [
        "Совсем старое дело"
    ]
    assert stale_tasks(path, now=NOW, limit=1)[0]["text"] == "Совсем старое дело"
    assert stale_tasks(tmp_path / "missing.json", now=NOW) == []


def test_stale_tasks_ignores_invalid_created(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    payload = [
        {"id": "zero", "text": "Без времени", "kind": "task", "done": False, "created": 0},
        {
            "id": "future",
            "text": "Из будущего",
            "kind": "task",
            "done": False,
            "created": (NOW + timedelta(days=5)).timestamp(),
        },
    ]
    path.write_text(json.dumps({"notes": payload}, ensure_ascii=False), encoding="utf-8")
    assert stale_tasks(path, now=NOW) == []
    assert friday_review(path, now=NOW) == "Зависших дел нет — можно гордиться."


def test_friday_review_text_and_no_mutation(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    old = _add_note(
        path, "Позвонить маме", age_days=21, priority="high", due=_due(4)
    )
    low = _add_note(path, "Полить цветы", age_days=15, priority="low")
    _add_note(path, "Свежее", age_days=1)
    _add_note(path, "Заметка", age_days=30, kind="note")
    _add_note(path, "Сделанное", age_days=30, done=True)
    raw_before = path.read_bytes()
    entries_before = NotesStore(path).load()

    text = friday_review(path, now=NOW)
    assert text.startswith("Пятничная разборка")
    assert "всего 2" in text
    assert "Позвонить маме" in text and "Полить цветы" in text
    assert "21 день" in text and "15 дней" in text
    assert "высокий приоритет" in text and "срок " + _due(4) in text
    assert "низкий приоритет" in text
    assert "оставить, разбить на шаги или отпустить?" in text
    assert text.count("отпустить?") == 2
    for absent in ("Свежее", "Заметка", "Сделанное"):
        assert absent not in text

    # Разборка только читает: файл и записи не изменились.
    assert path.read_bytes() == raw_before
    assert NotesStore(path).load() == entries_before
    assert {entry["id"] for entry in notes_entries(path)} == {old["id"], low["id"]} | {
        entry["id"] for entry in entries_before if entry["text"] in ("Свежее", "Заметка", "Сделанное")
    }


def notes_entries(path: Path) -> list[dict]:
    return NotesStore(path).load()


def test_handle_friday_review_phrases_and_days(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    twenty = _add_note(paths["notes"], "Двадцатидневное дело", age_days=20)
    thirty_five = _add_note(paths["notes"], "Очень старое дело", age_days=35)
    _add_note(paths["notes"], "Свежее дело", age_days=2)

    for phrase in (
        "пятничная разборка",
        "разбери зависшие дела",
        "что зависло",
        "покажи старые дела",
        "что у меня зависло",
    ):
        reply = handle(phrase, now=NOW)
        assert isinstance(reply, str) and reply.startswith("Пятничная разборка"), phrase
        assert "Двадцатидневное дело" in reply and "Очень старое дело" in reply
        assert "Свежее дело" not in reply

    reply_30 = handle("разбери зависшие дела за 30 дней", now=NOW)
    assert "Очень старое дело" in reply_30 and "Двадцатидневное дело" not in reply_30
    reply_month = handle("пятничная разборка за месяц", now=NOW)
    assert "Очень старое дело" in reply_month and "Двадцатидневное дело" not in reply_month

    assert parse_review_days("пятничная разборка") == 14
    assert parse_review_days("разбери зависшие дела за 30 дней") == 30
    assert parse_review_days("покажи старые дела старше 21 дня") == 21
    assert parse_review_days("пятничная разборка за две недели") == 14
    assert parse_review_days("за неделю") == 7
    assert parse_review_days("за месяц") == 30
    assert parse_review_days("за 2 месяца") == 60

    ids = {entry["id"] for entry in NotesStore(paths["notes"]).load()}
    assert twenty["id"] in ids and thirty_five["id"] in ids


def test_friday_review_empty_and_limit_8(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    assert handle("пятничная разборка", now=NOW) == "Зависших дел нет — можно гордиться."
    assert handle("что зависло", now=NOW) == "Зависших дел нет — можно гордиться."

    for index in range(10):
        _add_note(paths["notes"], f"Зависшее дело {index}", age_days=15 + index)
    raw_before = paths["notes"].read_bytes()
    reply = handle("пятничная разборка", now=NOW)
    assert "всего 10" in reply
    assert reply.count("отпустить?") == 8
    assert "…и ещё 2." in reply
    assert "Зависшее дело 9" in reply  # самое старое сверху
    assert "Зависшее дело 0" not in reply
    assert paths["notes"].read_bytes() == raw_before
    assert NotesStore(paths["notes"]).count(include_done=False) == 10


# ------------------------------------------------------------- weekly HQ
def test_week_plan_groups_boundaries_and_sorting(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    _add_note(path, "Просрочено вчера", age_days=5, due=_due(-1))
    _add_note(path, "Просрочено давно", age_days=5, due=_due(-3), priority="high")
    _add_note(path, "Сегодня важное", age_days=5, due=_due(0), priority="high")
    _add_note(path, "Завтра", age_days=5, due=_due(1))
    _add_note(path, "Послезавтра", age_days=5, due=_due(2))
    _add_note(path, "Ровно через неделю", age_days=5, due=_due(7))
    _add_note(path, "Через восемь дней", age_days=5, due=_due(8))
    _add_note(path, "Без срока важное", age_days=5, priority="high")
    _add_note(path, "Без срока обычное", age_days=5)
    _add_note(path, "Выполненное", age_days=5, due=_due(-1), done=True)
    _add_note(path, "Заметка со сроком", age_days=5, kind="note", due=_due(0))

    groups = week_plan(path, now=NOW)
    assert tuple(groups) == WEEK_GROUPS
    texts = {title: [item["text"] for item in items] for title, items in groups.items()}
    assert texts["Просрочено"] == ["Просрочено давно", "Просрочено вчера"]
    assert texts["Сегодня"] == ["Сегодня важное"]
    assert texts["Завтра"] == ["Завтра"]
    assert texts["На этой неделе"] == ["Послезавтра", "Ровно через неделю"]
    assert texts["Позже"] == ["Через восемь дней"]
    assert texts["Без срока"] == ["Без срока важное", "Без срока обычное"]
    assert all("Выполненное" not in values for values in texts.values())
    assert all("Заметка со сроком" not in values for values in texts.values())
    # Исходное хранилище не изменилось.
    assert len(NotesStore(path).load()) == 11


def test_weekly_hq_text_priority_and_phrases(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    _add_note(paths["notes"], "Сдать отчёт", due=_due(-1), priority="high")
    _add_note(paths["notes"], "Купить хлеб", due=_due(0))
    _add_note(paths["notes"], "Позвонить врачу", due=_due(1), priority="high")
    _add_note(paths["notes"], "Полить цветы", due=_due(3))
    _add_note(paths["notes"], "Отпуск", due=_due(20))
    _add_note(paths["notes"], "Прочитать книгу")

    reply = handle("покажи план на неделю", now=NOW)
    assert isinstance(reply, str) and reply.startswith("Недельный штаб:")
    lines = reply.splitlines()
    assert lines[0] == "Недельный штаб:"
    assert any(line.startswith("Просрочено: ") and "Сдать отчёт" in line for line in lines)
    assert any(line.startswith("Сегодня: ") and "Купить хлеб" in line for line in lines)
    assert any(line.startswith("Завтра: ") and "Позвонить врачу" in line for line in lines)
    assert any(line.startswith("На этой неделе: ") and "Полить цветы" in line for line in lines)
    assert any(line.startswith("Позже: ") and "Отпуск" in line for line in lines)
    assert any(line.startswith("Без срока: ") and "Прочитать книгу" in line for line in lines)
    assert "важно" in reply and "высокий приоритет" in reply
    # У обычных дел нет пометки о важности.
    today_line = next(line for line in lines if line.startswith("Сегодня: "))
    assert "важно" not in today_line and "приоритет" not in today_line

    for phrase in ("план на неделю", "недельный штаб", "какие планы на неделю", "покажи неделю"):
        assert handle(phrase, now=NOW) == reply, phrase
    assert weekly_hq(paths["notes"], now=NOW) == reply


def test_weekly_hq_empty_states(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    empty_reply = "На неделю планов нет — свободная неделя!"
    for phrase in ("план на неделю", "недельный штаб", "какие планы на неделю"):
        assert handle(phrase, now=NOW) == empty_reply
    assert weekly_hq(paths["notes"], now=NOW) == empty_reply

    # Только выполненные дела и заметки — планов на неделю нет.
    _add_note(paths["notes"], "Сделанное дело", due=_due(1), done=True)
    _add_note(paths["notes"], "Заметка", kind="note", due=_due(1))
    assert handle("покажи план на неделю", now=NOW) == empty_reply


# ---------------------------------------------------------------- export
def _seed_all(paths: dict[str, Path]) -> None:
    notes_store = NotesStore(paths["notes"], now_fn=lambda: NOW.timestamp())
    notes_store.add("Позвонить маме", "task", "high", "2026-12-25")
    done_task, _ = notes_store.add("Купить хлеб", "task")
    notes_store.complete(done_task["id"])
    notes_store.add("Рецепт борща: свёкла, капуста", "note")

    diary_store = DiaryStore(paths["diary"], now_fn=lambda: NOW.timestamp())
    diary_store.add("Сегодня был тёплый и спокойный день.", date_value="2026-12-20")
    diary_store.add("Сегодня мы закрыли два дела.", date_value="2026-12-21")

    lesson_store = LessonStore(paths["lessons"])
    lesson_store.add("Пользователь любит спокойную музыку", "preference")
    lesson_store.add("В Telegram сначала открыть чат", "workflow")


def test_export_notes_markdown_content_and_source_untouched(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    _seed_all(paths)
    raw_before = paths["notes"].read_bytes()
    entries_before = NotesStore(paths["notes"]).load()

    reply = handle("экспортируй заметки", now=NOW)
    target = paths["exports"] / "notes-20261221-143000.md"
    assert reply == f"Экспортировала заметки в файл: {target}."
    assert target.exists()
    content = target.read_text(encoding="utf-8")

    assert "# Заметки и дела Мии" in content
    assert "Дата экспорта: 2026-12-21 14:30" in content
    assert "## Дела" in content and "## Заметки" in content
    assert "| Статус | Дело | Приоритет | Срок | Создано | Выполнено |" in content
    assert "Позвонить маме" in content and "Купить хлеб" in content
    assert "высокий" in content and "обычный" in content and "2026-12-25" in content
    assert "☐" in content and "☑" in content
    assert "Рецепт борща: свёкла, капуста" in content

    # Исходники не изменились.
    assert paths["notes"].read_bytes() == raw_before
    assert NotesStore(paths["notes"]).load() == entries_before


def test_export_diary_and_lessons_markdown(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    _seed_all(paths)
    diary_before = paths["diary"].read_bytes()
    lessons_before = paths["lessons"].read_bytes()

    diary_reply = handle("сохрани дневник в файл", now=NOW)
    diary_target = paths["exports"] / "diary-20261221-143000.md"
    assert diary_reply == f"Экспортировала дневник в файл: {diary_target}."
    diary_text = diary_target.read_text(encoding="utf-8")
    assert "# Дневник Мии" in diary_text and "Дата экспорта: 2026-12-21 14:30" in diary_text
    assert "| Дата | Запись |" in diary_text
    assert "| 2026-12-21 | Сегодня мы закрыли два дела. |" in diary_text
    assert "| 2026-12-20 | Сегодня был тёплый и спокойный день. |" in diary_text
    assert diary_text.index("2026-12-21") < diary_text.index("2026-12-20")

    lessons_reply = handle("экспортируй уроки", now=NOW)
    lessons_target = paths["exports"] / "lessons-20261221-143000.md"
    assert lessons_reply == f"Экспортировала уроки в файл: {lessons_target}."
    lessons_text = lessons_target.read_text(encoding="utf-8")
    assert "# Уроки Мии" in lessons_text and "| Тип | Урок | Источник | Создано |" in lessons_text
    assert "Пользователь любит спокойную музыку" in lessons_text
    assert "В Telegram сначала открыть чат" in lessons_text
    assert "предпочтение" in lessons_text and "приём" in lessons_text
    assert "пользователь" in lessons_text

    assert paths["diary"].read_bytes() == diary_before
    assert paths["lessons"].read_bytes() == lessons_before


def test_handle_export_variants_and_all_combined(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    _seed_all(paths)

    assert handle("сохрани заметки в файл", now=NOW) == (
        f"Экспортировала заметки в файл: {paths['exports'] / 'notes-20261221-143000.md'}."
    )
    assert handle("экспортируй дневник", now=NOW) == (
        f"Экспортировала дневник в файл: {paths['exports'] / 'diary-20261221-143000.md'}."
    )
    all_reply = handle("экспортируй всё", now=NOW)
    all_target = paths["exports"] / "all-20261221-143000.md"
    assert all_reply == f"Экспортировала всё в файл: {all_target}."
    content = all_target.read_text(encoding="utf-8")
    assert "# Экспорт Мии" in content
    assert "## Заметки и дела" in content and "### Дела" in content and "### Заметки" in content
    assert "## Дневник" in content and "## Уроки" in content
    assert content.index("## Заметки и дела") < content.index("## Дневник") < content.index("## Уроки")
    assert "Позвонить маме" in content and "Рецепт борща" in content
    assert "Сегодня мы закрыли два дела." in content
    assert "Пользователь любит спокойную музыку" in content
    assert sorted(item.name for item in paths["exports"].iterdir()) == [
        "all-20261221-143000.md",
        "diary-20261221-143000.md",
        "notes-20261221-143000.md",
    ]

    assert handle("сохрани всё в файл", now=NOW) == (
        f"Экспортировала всё в файл: {paths['exports'] / 'all-20261221-143000-2.md'}."
    )
    assert handle("выгрузи заметки", now=NOW) == (
        f"Экспортировала заметки в файл: {paths['exports'] / 'notes-20261221-143000-2.md'}."
    )
    assert handle("сделай экспорт уроков", now=NOW) == (
        f"Экспортировала уроки в файл: {paths['exports'] / 'lessons-20261221-143000.md'}."
    )


def test_export_empty_stores_creates_valid_files(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    notes_reply = handle("экспортируй заметки", now=NOW)
    diary_reply = handle("экспортируй дневник", now=NOW)
    lessons_reply = handle("экспортируй уроки", now=NOW)
    all_reply = handle("экспортируй всё", now=NOW)
    assert notes_reply and "notes-20261221-143000.md" in notes_reply
    assert diary_reply and "diary-20261221-143000.md" in diary_reply
    assert lessons_reply and "lessons-20261221-143000.md" in lessons_reply
    assert all_reply and "all-20261221-143000.md" in all_reply

    notes_text = (paths["exports"] / "notes-20261221-143000.md").read_text(encoding="utf-8")
    assert "Дел пока нет." in notes_text and "Заметок пока нет." in notes_text
    diary_text = (paths["exports"] / "diary-20261221-143000.md").read_text(encoding="utf-8")
    assert "Дневник пока пуст." in diary_text
    lessons_text = (paths["exports"] / "lessons-20261221-143000.md").read_text(encoding="utf-8")
    assert "Уроков пока нет." in lessons_text
    all_text = (paths["exports"] / "all-20261221-143000.md").read_text(encoding="utf-8")
    assert all(
        phrase in all_text
        for phrase in ("Дел пока нет.", "Заметок пока нет.", "Дневник пока пуст.", "Уроков пока нет.")
    )
    assert len(list(paths["exports"].glob("*.md"))) == 4


def test_export_unique_names_never_overwrite(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    notes_store = NotesStore(paths["notes"], now_fn=lambda: NOW.timestamp())
    notes_store.add("Первая заметка", "note")

    first_reply = handle("экспортируй заметки", now=NOW)
    first_path = paths["exports"] / "notes-20261221-143000.md"
    assert first_reply and str(first_path) in first_reply
    first_content = first_path.read_text(encoding="utf-8")
    assert "Первая заметка" in first_content

    notes_store.add("Вторая заметка", "note")
    second_reply = handle("экспортируй заметки", now=NOW)
    second_path = paths["exports"] / "notes-20261221-143000-2.md"
    assert second_reply and str(second_path) in second_reply
    third_reply = handle("экспортируй заметки", now=NOW)
    third_path = paths["exports"] / "notes-20261221-143000-3.md"
    assert third_reply and str(third_path) in third_reply

    # Ранние файлы не перезаписаны поздними экспортами.
    assert first_path.read_text(encoding="utf-8") == first_content
    assert "Первая заметка" in first_content and "Вторая заметка" not in first_content
    assert "Первая заметка" in second_path.read_text(encoding="utf-8")
    assert "Вторая заметка" in second_path.read_text(encoding="utf-8")
    assert sorted(item.name for item in paths["exports"].iterdir()) == [
        "notes-20261221-143000-2.md",
        "notes-20261221-143000-3.md",
        "notes-20261221-143000.md",
    ]


def test_export_write_failure_returns_friendly_message(tmp_path: Path, monkeypatch) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    _seed_all(paths)
    # Папка экспорта занята обычным файлом — записать ничего нельзя.
    paths["exports"].write_text("я не папка", encoding="utf-8")
    for phrase in ("экспортируй заметки", "экспортируй дневник", "экспортируй уроки", "экспортируй всё"):
        reply = handle(phrase, now=NOW)
        assert isinstance(reply, str), phrase
        assert reply.startswith("Не получилось сохранить "), phrase
        assert "проверь доступ к папке exports" in reply

    paths["exports"].unlink()
    monkeypatch.setattr(
        organizer, "_write_unique_markdown", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
    )
    reply = handle("экспортируй всё", now=NOW)
    assert reply.startswith("Не получилось сохранить всё в файл")
    assert not list(paths["exports"].glob("*.tmp")) if paths["exports"].exists() else True


def test_export_markdown_escapes_pipes(tmp_path: Path) -> None:
    store_path = tmp_path / "notes.json"
    store = NotesStore(store_path, now_fn=lambda: NOW.timestamp())
    store.add("Рецепт | с секретом", "note")
    store.add("Дело | важное", "task", "high", "2026-12-25")
    target = export_notes(tmp_path / "exports", now=NOW, store=NotesStore(store_path))
    content = target.read_text(encoding="utf-8")
    assert "Рецепт \\| с секретом" in content
    assert "Дело \\| важное" in content
    table_rows = [line for line in content.splitlines() if line.startswith("| ☐ |")]
    assert len(table_rows) == 1
    # 7 разделителей колонок + экранированная черта внутри текста.
    assert table_rows[0].count("|") == 8
    assert not list((tmp_path / "exports").glob("*.tmp"))


# ------------------------------------------------------ handle contract/other
def test_handle_returns_none_for_foreign_phrases(tmp_path: Path, monkeypatch) -> None:
    _wire_paths(tmp_path, monkeypatch)
    foreign = [
        "",
        "   ",
        "привет",
        "как дела?",
        "какая погода в Москве",
        "открой блокнот",
        "посчитай два плюс два",
        "переведи слово cat",
        "включи музыку",
        "расскажи сказку",
        "напиши код",
        "покажи заметки",
        "покажи дела",
        "запиши заметку купить хлеб",
        "добавь заметку про книгу",
        "сохрани это в заметки",
        "сохрани файл настроек",
        "я не купил молоко",
        "купи молоко",
        "удали заметку про книгу",
        "что на сегодня",
    ]
    for phrase in foreign:
        assert handle(phrase, now=NOW) is None, phrase
    assert handle(None, now=NOW) is None  # type: ignore[arg-type]
    assert handle("экспортируй", now=NOW) == (
        "Что экспортировать: заметки, дневник, уроки или всё?"
    )


def test_handle_accepts_cfg_and_does_not_log_user_text(tmp_path: Path, monkeypatch, caplog) -> None:
    paths = _wire_paths(tmp_path, monkeypatch)
    reply = handle("добавь в список покупок молоко", now=NOW, cfg={"city": "Москва"})
    assert reply == "Добавила в список покупок: молоко."
    assert handle("покажи список покупок", now=NOW, cfg=None) == "В списке покупок:\n☐ молоко"
    assert handle("добавь в список покупок соль", now=NOW, cfg=object()) == (
        "Добавила в список покупок: соль."
    )
    assert ShoppingStore(paths["shopping"]).count() == 2

    # Сбой записи логирует только тип исключения, но не текст пользователя.
    secret_item = "секретное молоко"
    with caplog.at_level("WARNING", logger="organizer"):
        paths["shopping"].unlink()
        paths["shopping"].mkdir()
        failed = handle(f"добавь в список покупок {secret_item}", now=NOW, cfg={"x": 1})
    assert failed and failed.startswith("Не получилось")
    assert all(secret_item not in record.getMessage() for record in caplog.records)


def test_module_constants_point_into_project_root() -> None:
    from app import config as app_config

    assert SHOPPING_PATH == app_config.ROOT / "config" / "shopping.json"
    assert EXPORT_DIR == app_config.ROOT / "exports"
    assert WEEK_GROUPS == (
        "Просрочено", "Сегодня", "Завтра", "На этой неделе", "Позже", "Без срока",
    )
