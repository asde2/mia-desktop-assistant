"""Мия 3.0: заметки и дела — хранилище, поиск, сортировка, лимиты и русский вывод."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import pytest

from app import config as app_config
from app.brain import notes
from app.brain.notes import NotesStore


class Clock:
    """Управляемые часы для now_fn: время идёт только по явному tick()."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def tick(self, delta: float = 10.0) -> float:
        self.now += float(delta)
        return self.now


def _store(tmp_path: Path, clock: Clock | None = None, **kwargs) -> NotesStore:
    return NotesStore(tmp_path / "notes.json", now_fn=clock or Clock(), **kwargs)


# ------------------------------------------------------------------ paths
def test_default_path_is_config_notes_and_can_be_monkeypatched(tmp_path, monkeypatch) -> None:
    assert notes.NOTES_PATH == app_config.ROOT / "config" / "notes.json"
    assert notes.NOTES_PATH.name == "notes.json"

    target = tmp_path / "nested" / "notes.json"
    monkeypatch.setattr(notes, "NOTES_PATH", target)
    store = NotesStore()
    assert store.path == target
    entry, created = store.add("Проверить путь по умолчанию", "note")
    assert created and entry is not None
    assert target.exists()
    assert json.loads(target.read_text(encoding="utf-8"))["notes"][0]["text"] == entry["text"]

    explicit = tmp_path / "explicit.json"
    other = NotesStore(explicit)
    assert other.path == explicit
    other.add("Отдельный файл", "task")
    assert explicit.exists()

    # Явный path важнее monkeypatch, а хранилище без path по-прежнему следует NOTES_PATH.
    assert [item["text"] for item in other.load()] == ["Отдельный файл"]
    assert [item["text"] for item in NotesStore().load()] == ["Проверить путь по умолчанию"]


def test_stores_are_isolated_and_accept_positional_now_fn(tmp_path: Path) -> None:
    clock = Clock(500.0)
    first = NotesStore(tmp_path / "a.json", clock)
    second = NotesStore(tmp_path / "b.json")
    first.add("Заметка A", "note")
    second.add("Заметка B", "note")
    assert [item["text"] for item in first.load()] == ["Заметка A"]
    assert [item["text"] for item in second.load()] == ["Заметка B"]
    assert first.load()[0]["created"] == 500.0
    assert not (tmp_path / "notes.json").exists()


# ------------------------------------------------------------ add / persist
def test_add_fields_persist_and_reopen(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    path = tmp_path / "notes.json"
    store = NotesStore(path, clock)
    task, created = store.add("  Купить молоко  ", "task", "high", "2026-12-31")
    assert created is True and task is not None
    assert set(task) == {
        "id", "text", "kind", "done", "priority", "created", "updated", "done_at", "due",
    }
    assert isinstance(task["id"], str) and task["id"]
    assert task["text"] == "Купить молоко"
    assert task["kind"] == "task" and task["done"] is False
    assert task["priority"] == "high"
    assert task["created"] == 1000.0 and task["updated"] == 1000.0
    assert task["done_at"] is None and task["due"] == "2026-12-31"

    clock.tick(50)
    note, created_note = store.add("Идея для подарка: книга", kind="note")
    assert created_note is True and note is not None
    assert note["kind"] == "note" and note["priority"] == "normal"
    assert note["due"] is None and note["created"] == 1050.0 and note["updated"] == 1050.0
    assert note["id"] != task["id"]

    assert store.count() == 2 and store.count(include_done=False) == 2
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert [item["text"] for item in raw["notes"]] == ["Купить молоко", "Идея для подарка: книга"]

    reopened = NotesStore(path)
    loaded = reopened.load()
    assert [item["id"] for item in loaded] == [task["id"], note["id"]]
    assert loaded[0] == task and loaded[1] == note

    # load отдаёт копии: правка результата не меняет хранилище.
    loaded[0]["text"] = "испорчено"
    loaded[0]["done"] = True
    assert reopened.load()[0]["text"] == "Купить молоко"
    assert reopened.load()[0]["done"] is False


def test_text_cleaning_and_empty_rejection(tmp_path: Path) -> None:
    store = _store(tmp_path)
    entry, created = store.add("  Позвонить\n\t маме \x00 срочно  ", "task")
    assert created and entry is not None
    assert entry["text"] == "Позвонить маме срочно"

    long_text = "а" * 400
    clipped, created_long = store.add(long_text, "note")
    assert created_long and clipped is not None
    assert len(clipped["text"]) == notes.MAX_NOTE_TEXT == 300
    assert clipped["text"] == "а" * 300

    spaced, created_spaced = store.add("б" * 299 + "   ввв", "note")
    assert created_spaced and spaced is not None
    assert spaced["text"] == "б" * 299  # хвостовой пробел после обрезки убран

    before = store.count()
    for bad in ("", "   ", "\n\t", None, "\x00\x01"):
        assert store.add(bad, "task") == (None, False)
    assert store.count() == before

    numeric, created_numeric = store.add(12345, "note")
    assert created_numeric and numeric is not None and numeric["text"] == "12345"
    assert NotesStore(store.path).count() == 4


def test_kind_priority_and_due_normalization(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    store = _store(tmp_path, clock)
    cases = [
        ("Дело: сдать отчёт", "Задача", "Высокий", "2026-12-25", "task", "high", "2026-12-25"),
        ("Дело: позвонить", "дело", "срочно", "25.12.2026", "task", "high", "2026-12-25"),
        ("Дело: полить цветы", "todo", "низкий", None, "task", "low", None),
        ("Дело: купить хлеб", "task", "medium", "завтра", "task", "normal", None),
        ("Заметка про кино", "заметка", "??", "2026-02-30", "note", "normal", None),
        ("Заметка про дату", "note", "важно", date(2026, 1, 5), "note", "high", "2026-01-05"),
        ("Заметка с временем", "notes", "обычный", "2026-01-05", "note", "normal", "2026-01-05"),
    ]
    for text, kind, priority, due, exp_kind, exp_priority, exp_due in cases:
        clock.tick(1)
        entry, created = store.add(text, kind, priority, due)
        assert created is True and entry is not None, text
        assert entry["kind"] == exp_kind, text
        assert entry["priority"] == exp_priority, text
        assert entry["due"] == exp_due, text

    dt_entry, created_dt = store.add("Заметка с datetime", "note", due=datetime(2026, 3, 8, 12, 30))
    assert created_dt and dt_entry is not None and dt_entry["due"] == "2026-03-08"
    assert all(len(item["due"]) == 10 for item in store.load() if item["due"])


def test_deduplication_of_active_entries(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    store = _store(tmp_path, clock)
    first, created = store.add("Купить молоко", "task", "normal")
    assert created is True and first is not None

    clock.tick(10)
    duplicate, created_again = store.add("  купить   МОЛОКО!!! ", "task", "high", "2026-12-31")
    assert created_again is False and duplicate is not None
    assert duplicate["id"] == first["id"]
    # Существующая запись не переписывается под новые параметры.
    assert duplicate["priority"] == "normal" and duplicate["due"] is None
    assert duplicate["updated"] == 1000.0

    # Регистр, «ё/е» и пунктуация не важны.
    note, created_note = store.add("Пойдём в кино", "note")
    assert created_note and note is not None
    same, created_same = store.add("пойдем в кино!", "note")
    assert created_same is False and same is not None and same["id"] == note["id"]

    # Одинаковый активный текст не дублируется, даже если тип другой.
    cross, created_cross = store.add("Купить молоко", "note")
    assert created_cross is False and cross is not None and cross["id"] == first["id"]

    assert store.count() == 2
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    assert len(raw["notes"]) == 2

    # После выполнения запись не активна — тот же текст можно добавить снова.
    clock.tick(20)
    done = store.complete(first["id"])
    assert done is not None and done["done"] is True and done["done_at"] == 1030.0
    clock.tick(20)
    renewed, created_renewed = store.add("Купить молоко", "task", "high")
    assert created_renewed is True and renewed is not None
    assert renewed["id"] != first["id"] and renewed["done"] is False
    assert renewed["priority"] == "high" and renewed["created"] == 1050.0
    assert store.count() == 3 and store.count(include_done=False) == 2


# --------------------------------------------------------------- complete
def test_complete_by_id_exact_text_and_unique_substring(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    path = tmp_path / "notes.json"
    store = NotesStore(path, clock)
    mom, _ = store.add("Позвонить маме", "task", "high")
    bread, _ = store.add("Купить хлеб", "task")
    milk, _ = store.add("Купить молоко", "task")
    assert all(item["done"] is False for item in store.load())

    clock.tick(100)  # 1100
    completed = store.complete(mom["id"])
    assert completed is not None
    assert completed["done"] is True and completed["done_at"] == 1100.0
    assert completed["updated"] == 1100.0 and completed["created"] == 1000.0
    assert completed["text"] == "Позвонить маме" and completed["priority"] == "high"

    clock.tick(100)  # 1200
    completed = store.complete("  КУПИТЬ ХЛЕБ! ")
    assert completed is not None and completed["id"] == bread["id"]
    assert completed["done"] is True and completed["done_at"] == 1200.0

    clock.tick(100)  # 1300
    completed = store.complete("молок")
    assert completed is not None and completed["id"] == milk["id"]
    assert completed["done"] is True and completed["done_at"] == 1300.0

    reopened = NotesStore(path).load()
    assert [item["done"] for item in reopened] == [True, True, True]
    assert [item["done_at"] for item in reopened] == [1100.0, 1200.0, 1300.0]
    assert store.count() == 3 and store.count(include_done=False) == 0

    assert store.complete("нет такого дела") is None
    assert store.complete("") is None
    assert store.complete("   ") is None
    assert store.complete("несуществующий-id") is None
    assert store.count() == 3 and store.count(include_done=False) == 0


def test_complete_ambiguity_exact_priority_and_idempotency(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    store = _store(tmp_path, clock)
    mom, _ = store.add("Позвонить маме", "task")
    dad, _ = store.add("Позвонить папе", "task")
    bread, _ = store.add("Купить хлеб", "task")
    longer, _ = store.add("Купить хлеб и молоко", "task")

    # Подстрока встречается в двух открытых делах — ничего не меняем.
    assert store.complete("позвонить") is None
    assert store.count() == 4 and store.count(include_done=False) == 4

    # Точное совпадение текста важнее подстроки в более длинной записи.
    clock.tick(10)  # 1010
    done_bread = store.complete("Купить хлеб!")
    assert done_bread is not None and done_bread["id"] == bread["id"]
    assert done_bread["done_at"] == 1010.0
    assert store.complete("позвонить") is None  # всё ещё два открытых дела

    clock.tick(10)  # 1020
    done_mom = store.complete("маме")
    assert done_mom is not None and done_mom["id"] == mom["id"]
    assert done_mom["done_at"] == 1020.0

    # После выполнения «маме» подстрока «позвонить» однозначна.
    clock.tick(10)  # 1030
    done_dad = store.complete("позвонить")
    assert done_dad is not None and done_dad["id"] == dad["id"]
    assert done_dad["done_at"] == 1030.0
    active = store.list(kind="task")
    assert [item["id"] for item in active] == [longer["id"]]
    assert store.count() == 4 and store.count(include_done=False) == 1

    # По тексту уже выполненные записи не ищутся.
    assert store.complete("маме") is None

    # Повторное завершение по id идемпотентно: время не переписывается.
    clock.tick(100)  # 1130
    again = store.complete(bread["id"])
    assert again is not None and again["done"] is True
    assert again["done_at"] == 1010.0 and again["updated"] == 1010.0
    assert store.count() == 4 and store.count(include_done=False) == 1

    # Неоднозначный точный текст (например, из ручного файла) тоже не меняется.
    path = tmp_path / "hand.json"
    manual = [
        {"id": "a1", "text": "Повтор", "kind": "task"},
        {"id": "a2", "text": "Повтор", "kind": "task"},
    ]
    path.write_text(json.dumps(manual, ensure_ascii=False), encoding="utf-8")
    assert NotesStore(path).complete("Повтор") is None
    assert NotesStore(path).count(include_done=False) == 2


# ---------------------------------------------------------------- remove
def test_remove_by_id_substring_and_edge_cases(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    path = tmp_path / "notes.json"
    store = NotesStore(path, clock)
    note, _ = store.add("Рецепт борща", "note")
    task1, _ = store.add("Купить хлеб", "task")
    task2, _ = store.add("Купить хлеб и молоко", "task")
    task3, _ = store.add("Позвонить маме", "task")

    assert store.remove("") == 0
    assert store.remove("   ") == 0
    assert store.remove("нет такого") == 0
    assert store.remove("deadbeef0000") == 0
    assert store.count() == 4

    # По точному id удаляется только эта запись.
    assert store.remove(task1["id"]) == 1
    assert [item["id"] for item in store.load()] == [note["id"], task2["id"], task3["id"]]

    # По подстроке удаляются все совпавшие (регистр и пунктуация не важны).
    assert store.remove("КУПИТЬ ХЛЕБ") == 1
    assert [item["id"] for item in store.load()] == [note["id"], task3["id"]]

    # Выполненные записи тоже находятся по подстроке.
    assert store.complete(task3["id"]) is not None
    assert store.remove("позвонить") == 1
    assert [item["id"] for item in store.load()] == [note["id"]]
    assert store.remove("борщ") == 1
    assert store.count() == 0

    store.add("Позвонить маме", "task")
    store.add("Позвонить папе", "task")
    store.add("Позвонить в сервис", "note")
    assert store.remove("позвонить") == 3
    assert store.load() == []
    assert NotesStore(path).count() == 0


# ----------------------------------------------------------------- clear
def test_clear_all_or_only_done(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    store = NotesStore(path, Clock())
    task_a, _ = store.add("Дело A", "task")
    store.add("Дело B", "task")
    store.add("Заметка C", "note")
    assert store.complete(task_a["id"]) is not None

    assert store.clear(include_done=False) == 1
    assert [item["text"] for item in store.load()] == ["Дело B", "Заметка C"]
    assert store.clear(include_done=False) == 0

    assert store.clear() == 2
    assert store.load() == []
    assert json.loads(path.read_text(encoding="utf-8")) == {"version": 1, "notes": []}
    assert store.clear() == 0

    fresh = NotesStore(tmp_path / "no-file.json")
    assert fresh.clear() == 0
    assert not (tmp_path / "no-file.json").exists()


# ----------------------------------------------------- list / search / sort
def test_list_sorting_filters_and_search(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    store = _store(tmp_path, clock)

    def add(text: str, kind: str = "task", priority: str = "normal") -> dict:
        clock.tick(10)
        entry, created = store.add(text, kind, priority)
        assert created and entry is not None
        return entry

    low = add("Полить цветы", "task", "low")
    high_old = add("Сдать отчёт", "task", "high")
    normal_old = add("Купить хлеб", "task", "normal")
    high_new = add("Позвонить маме", "task", "high")
    normal_new = add("Купить молоко", "task", "normal")
    note_old = add("Идея подарка", "note")
    note_new = add("Рецепт борща", "note")
    walk = add("Пойдём гулять", "note")

    tasks = store.list(kind="task")
    assert [item["id"] for item in tasks] == [
        high_new["id"], high_old["id"], normal_new["id"], normal_old["id"], low["id"],
    ]

    everything = store.list()
    assert [item["id"] for item in everything] == [
        high_new["id"], high_old["id"], normal_new["id"], normal_old["id"], low["id"],
        walk["id"], note_new["id"], note_old["id"],
    ]

    notes_only = store.list(kind="note")
    assert [item["id"] for item in notes_only] == [walk["id"], note_new["id"], note_old["id"]]

    assert [item["id"] for item in store.list(limit=2)] == [high_new["id"], high_old["id"]]
    assert store.list(limit=0) == []
    assert store.list(kind="unknown") == []
    assert len(store.list(query="  ")) == 8

    # Поиск: регистр, подстрока и порядок слов не важны, «ё» равна «е».
    assert [item["text"] for item in store.list(query="купить")] == ["Купить молоко", "Купить хлеб"]
    assert [item["text"] for item in store.list(query="МОЛОКО")] == ["Купить молоко"]
    assert [item["text"] for item in store.list(query="молоко купить")] == ["Купить молоко"]
    assert [item["text"] for item in store.list(query="пойдем")] == ["Пойдём гулять"]
    assert [item["text"] for item in store.list(query="цвет")] == ["Полить цветы"]
    assert [item["text"] for item in store.list(query="борщ", kind="note")] == ["Рецепт борща"]
    assert store.list(query="борщ", kind="task") == []
    assert store.list(query="нет такого") == []

    # list тоже возвращает копии.
    tasks[0]["text"] = "испорчено"
    assert store.list(kind="task")[0]["text"] == "Позвонить маме"


def test_list_include_done_orders_done_after_active(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    store = _store(tmp_path, clock)
    task_a, _ = store.add("Дело A", "task")
    clock.tick(10)
    task_b, _ = store.add("Дело B", "task")
    clock.tick(10)
    note, _ = store.add("Заметка", "note")
    clock.tick(10)
    assert store.complete(task_a["id"]) is not None  # 1030
    clock.tick(10)
    assert store.complete(task_b["id"]) is not None  # 1040
    clock.tick(10)
    task_c, _ = store.add("Дело C", "task")  # 1050
    clock.tick(10)
    task_d, _ = store.add("Дело D", "task", "high")  # 1060

    assert [item["id"] for item in store.list(kind="task")] == [task_d["id"], task_c["id"]]
    with_done = store.list(kind="task", include_done=True)
    assert [item["id"] for item in with_done] == [
        task_d["id"], task_c["id"], task_b["id"], task_a["id"],
    ]
    everything = store.list(include_done=True)
    assert [item["id"] for item in everything] == [
        task_d["id"], task_c["id"], note["id"], task_b["id"], task_a["id"],
    ]
    assert [item["id"] for item in store.list()] == [task_d["id"], task_c["id"], note["id"]]
    assert store.count() == 5 and store.count(include_done=False) == 3


def test_pending_tasks_and_recent_notes(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    store = _store(tmp_path, clock)
    task_old, _ = store.add("Обычное старое", "task", "normal")
    clock.tick(10)
    task_urgent, _ = store.add("Срочное новое", "task", "high")
    clock.tick(10)
    task_new, _ = store.add("Обычное новое", "task", "normal")
    clock.tick(10)
    task_low, _ = store.add("Низкое", "task", "low")
    note1 = store.add("Заметка 1", "note")[0]
    clock.tick(10)
    note2 = store.add("Заметка 2", "note")[0]
    clock.tick(10)
    note3 = store.add("Заметка 3", "note")[0]
    clock.tick(10)
    assert store.complete(task_urgent["id"]) is not None

    pending = store.pending_tasks()
    assert [item["id"] for item in pending] == [task_new["id"], task_old["id"], task_low["id"]]
    assert [item["id"] for item in store.pending_tasks(limit=2)] == [task_new["id"], task_old["id"]]
    assert store.pending_tasks(limit=0) == []

    recent = store.recent_notes()
    assert [item["id"] for item in recent] == [note3["id"], note2["id"], note1["id"]]
    assert [item["id"] for item in store.recent_notes(limit=2)] == [note3["id"], note2["id"]]
    assert store.recent_notes(limit=0) == []


# ----------------------------------------------------------------- limits
def test_default_limit_evicts_oldest_over_200(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    clock = Clock(1000.0)
    store = NotesStore(path, clock)
    assert notes.MAX_NOTES == 200
    for index in range(205):
        entry, created = store.add(f"Заметка номер {index}", "note")
        assert entry is not None and created is True
        clock.tick(1)

    loaded = store.load()
    assert len(loaded) == 200 == store.count()
    texts = [item["text"] for item in loaded]
    assert texts[0] == "Заметка номер 5"
    assert texts[-1] == "Заметка номер 204"
    assert "Заметка номер 4" not in texts
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert len(raw["notes"]) == 200 and raw["notes"][0]["text"] == "Заметка номер 5"
    assert len(NotesStore(path).load()) == 200


def test_small_limit_evicts_done_first_then_oldest(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    path = tmp_path / "notes.json"
    store = NotesStore(path, clock, max_notes=3)
    task_a, _ = store.add("Дело A", "task")
    clock.tick(10)
    task_b, _ = store.add("Дело B", "task")
    clock.tick(10)
    task_c, _ = store.add("Дело C", "task")
    clock.tick(10)
    assert store.complete(task_a["id"]) is not None
    clock.tick(10)
    task_d, _ = store.add("Дело D", "task")
    kept = store.load()
    assert [item["id"] for item in kept] == [task_b["id"], task_c["id"], task_d["id"]]

    clock.tick(10)
    task_e, _ = store.add("Дело E", "task")
    kept = store.load()
    assert [item["id"] for item in kept] == [task_c["id"], task_d["id"], task_e["id"]]
    assert len(kept) == 3 == store.count()


# ------------------------------------------------------- tolerant JSON/file
@pytest.mark.parametrize(
    "content",
    [
        "",
        "   \n",
        "{битый json",
        "null",
        "42",
        '"строка"',
        "{}",
        '{"notes": 5}',
        '{"notes": [null, 3, "x"]}',
    ],
)
def test_bad_or_empty_file_reads_as_empty(tmp_path: Path, content: str) -> None:
    path = tmp_path / "notes.json"
    path.write_text(content, encoding="utf-8")
    store = NotesStore(path)
    assert store.load() == []
    assert store.count() == 0
    assert store.list() == []
    assert store.pending_tasks() == []
    assert store.recent_notes() == []
    assert store.complete("что угодно") is None
    assert store.remove("что угодно") == 0
    assert store.clear() == 0
    assert "Заметок пока нет" in store.format_list()


def test_corrupt_json_logs_warning(tmp_path: Path, caplog) -> None:
    path = tmp_path / "notes.json"
    path.write_text("{битый json", encoding="utf-8")
    with caplog.at_level("WARNING", logger="notes"):
        assert NotesStore(path).load() == []
    assert any("not valid JSON" in record.message for record in caplog.records)


def test_add_recovers_after_corrupt_json(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    path.write_text("{битый json", encoding="utf-8")
    store = NotesStore(path, Clock(1000.0))
    assert store.load() == []
    entry, created = store.add("Восстановленная заметка", "note")
    assert created and entry is not None
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert [item["text"] for item in raw["notes"]] == ["Восстановленная заметка"]
    assert NotesStore(path).count() == 1


def test_load_normalizes_entries_and_accepts_plain_list_or_items(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    payload = [
        1,
        "строка",
        None,
        {"text": "   "},
        {
            "id": "note-1",
            "text": "  Первая\nзаметка ",
            "kind": "заметка",
            "priority": "высокий",
            "created": 10,
            "updated": 12,
            "due": "25.12.2026",
        },
        {
            "id": "dup",
            "text": "Одинаковый id 1",
            "kind": "task",
            "done": True,
            "done_at": 50,
            "created": 10,
            "updated": 50,
            "priority": "high",
        },
        {"id": "dup", "text": "Одинаковый id 2", "kind": "task", "done": True, "created": 20},
        {
            "text": "Без id и типа",
            "done": "true",
            "done_at": 70,
            "ts": 30,
            "due": "не дата",
        },
        {
            "text": "С task-строкой",
            "kind": "task",
            "done": "false",
            "priority": "??",
            "due": "2026-02-30",
        },
    ]
    path.write_text(json.dumps({"items": payload}, ensure_ascii=False), encoding="utf-8")
    store = NotesStore(path)
    loaded = store.load()
    assert [item["text"] for item in loaded] == [
        "Первая заметка",
        "Одинаковый id 1",
        "Одинаковый id 2",
        "Без id и типа",
        "С task-строкой",
    ]
    first = loaded[0]
    assert first["id"] == "note-1" and first["kind"] == "note" and first["priority"] == "high"
    assert first["created"] == 10.0 and first["updated"] == 12.0
    assert first["done"] is False and first["done_at"] is None and first["due"] == "2026-12-25"
    assert loaded[1]["id"] == "dup" and loaded[1]["done"] is True and loaded[1]["done_at"] == 50.0
    assert loaded[2]["id"] != "dup" and loaded[2]["id"] and loaded[2]["created"] == 20.0
    assert loaded[3]["text"] == "Без id и типа" and loaded[3]["done"] is True
    assert loaded[3]["done_at"] == 70.0 and loaded[3]["created"] == 30.0
    assert loaded[3]["updated"] == 30.0 and loaded[3]["kind"] == "note" and loaded[3]["due"] is None
    assert loaded[4]["done"] is False and loaded[4]["done_at"] is None
    assert loaded[4]["priority"] == "normal" and loaded[4]["kind"] == "task"
    fields = {"id", "text", "kind", "done", "priority", "created", "updated", "done_at", "due"}
    assert all(set(item) == fields for item in loaded)

    path.write_text(
        json.dumps([{"text": "Из голого списка", "kind": "task"}], ensure_ascii=False),
        encoding="utf-8",
    )
    plain = NotesStore(path).load()
    assert len(plain) == 1 and plain[0]["text"] == "Из голого списка"
    assert plain[0]["kind"] == "task" and plain[0]["done"] is False


# ----------------------------------------------------------- format_list
def test_format_list_empty_states(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.format_list() == "Заметок пока нет. Открытых дел нет."
    assert store.format_list(kind="note") == "Заметок пока нет"
    assert store.format_list(kind="task") == "Открытых дел нет"
    assert "ничего не найдено" in store.format_list(query="покупки").casefold()

    task, _ = store.add("Единственное дело", "task")
    assert store.format_list(kind="note") == "Заметок пока нет"
    assert store.complete(task["id"]) is not None
    assert store.format_list(kind="task") == "Открытых дел нет"
    both = store.format_list()
    assert "Заметок пока нет" in both and "Открытых дел нет" in both

    store.add("Одна заметка", "note")
    only_note = store.format_list()
    assert "Одна заметка" in only_note and "Дела:" not in only_note
    assert "Заметки:" in only_note
    assert store.format_list(kind="task") == "Открытых дел нет"


def test_format_list_tasks_notes_priority_and_due(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    store = _store(tmp_path, clock)
    clock.tick(10)
    store.add("Позвонить маме", "task", "high", "2026-12-25")
    clock.tick(10)
    bread, _ = store.add("Купить хлеб", "task", "normal")
    clock.tick(10)
    store.add("Полить цветы", "task", "low")
    clock.tick(10)
    store.add("Сдать отчёт", "task", "high")
    clock.tick(10)
    store.add("Идея подарка", "note")
    clock.tick(10)
    store.add("Рецепт борща", "note")
    clock.tick(10)
    assert store.complete(bread["id"]) is not None

    open_tasks = store.format_list(kind="task")
    assert open_tasks.splitlines() == [
        "Дела:",
        "☐ Сдать отчёт (высокий приоритет)",
        "☐ Позвонить маме (высокий приоритет, срок 2026-12-25)",
        "☐ Полить цветы (низкий приоритет)",
    ]
    assert "Купить хлеб" not in open_tasks

    with_done = store.format_list(kind="task", include_done=True)
    lines = with_done.splitlines()
    assert lines == [
        "Дела:",
        "☐ Сдать отчёт (высокий приоритет)",
        "☐ Позвонить маме (высокий приоритет, срок 2026-12-25)",
        "☐ Полить цветы (низкий приоритет)",
        "☑ Купить хлеб",
    ]

    everything = store.format_list()
    assert everything.splitlines() == [
        "Дела:",
        "☐ Сдать отчёт (высокий приоритет)",
        "☐ Позвонить маме (высокий приоритет, срок 2026-12-25)",
        "☐ Полить цветы (низкий приоритет)",
        "Заметки:",
        "• Рецепт борща",
        "• Идея подарка",
    ]

    notes_only = store.format_list(kind="note")
    assert notes_only.splitlines() == ["Заметки:", "• Рецепт борща", "• Идея подарка"]

    searched = store.format_list(query="борщ")
    assert searched == "Заметки:\n• Рецепт борща"
    assert "Дела:" not in searched
    assert store.format_list(query="маме") == (
        "Дела:\n☐ Позвонить маме (высокий приоритет, срок 2026-12-25)"
    )
    # «хлеб» есть только среди выполненных: по умолчанию они скрыты.
    assert store.format_list(kind="task", query="хлеб") == "По запросу «хлеб» ничего не найдено."
    assert store.format_list(kind="task", query="хлеб", include_done=True) == (
        "Дела:\n☑ Купить хлеб"
    )


def test_format_list_due_without_priority_suffix(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.add("Записаться к врачу", "task", "normal", "2027-01-15")
    assert store.format_list(kind="task") == "Дела:\n☐ Записаться к врачу (срок 2027-01-15)"


def test_format_list_limit_and_remaining_footer(tmp_path: Path) -> None:
    clock = Clock(1000.0)
    store = _store(tmp_path, clock)
    for index in range(5):
        clock.tick(10)
        entry, created = store.add(
            f"Дело номер {index}", "task", "normal" if index % 2 == 0 else "high"
        )
        assert created and entry is not None

    text = store.format_list(kind="task", limit=2)
    assert text.splitlines() == [
        "Дела:",
        "☐ Дело номер 3 (высокий приоритет)",
        "☐ Дело номер 1 (высокий приоритет)",
        "…и ещё 3.",
    ]
    assert store.format_list(kind="task", limit=10).splitlines() == [
        "Дела:",
        "☐ Дело номер 3 (высокий приоритет)",
        "☐ Дело номер 1 (высокий приоритет)",
        "☐ Дело номер 4",
        "☐ Дело номер 2",
        "☐ Дело номер 0",
    ]

    clock.tick(10)
    store.add("Первая заметка", "note")
    clock.tick(10)
    store.add("Вторая заметка", "note")
    combined = store.format_list(limit=6).splitlines()
    assert combined[0] == "Дела:"
    assert sum(1 for line in combined if line.startswith("☐")) == 5
    assert "Заметки:" in combined
    assert combined[-2] == "• Вторая заметка"
    assert combined[-1] == "…и ещё 1."
    assert store.format_list(limit=0) == ""


# ----------------------------------------------------- concurrency / writes
def test_concurrent_adds_are_not_lost(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    store = NotesStore(path, Clock(1000.0))
    total = 48
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda index: store.add(f"Дело номер {index}", "task"), range(total))
        )
    assert all(entry is not None and created for entry, created in results)
    assert len({entry["id"] for entry, _ in results}) == total
    assert store.count() == total == len(store.load())
    assert {entry["text"] for entry, _ in results} == {f"Дело номер {index}" for index in range(total)}
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert len(raw["notes"]) == total
    assert [item.name for item in tmp_path.iterdir()] == ["notes.json"]

    # Один и тот же текст из разных потоков создаёт ровно одну запись.
    with ThreadPoolExecutor(max_workers=8) as pool:
        duplicates = list(
            pool.map(lambda _: store.add("Одинаковая задача", "task"), range(16))
        )
    assert sum(1 for _, created in duplicates if created) == 1
    assert len({entry["id"] for entry, _ in duplicates}) == 1
    assert store.count() == total + 1


def test_concurrent_writes_from_separate_store_instances(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    workers = 4
    per_worker = 10

    def worker(worker_id: int) -> list[tuple[dict | None, bool]]:
        store = NotesStore(path, Clock(1000.0 + worker_id))
        return [store.add(f"Задача {worker_id}-{index}", "task") for index in range(per_worker)]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        batches = list(pool.map(worker, range(workers)))
    entries = [
        entry for batch in batches for entry, created in batch if created and entry is not None
    ]
    assert len(entries) == workers * per_worker
    final = NotesStore(path)
    assert final.count() == workers * per_worker
    texts = {item["text"] for item in final.load()}
    assert texts == {
        f"Задача {worker_id}-{index}"
        for worker_id in range(workers)
        for index in range(per_worker)
    }
    assert len({item["id"] for item in final.load()}) == workers * per_worker
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert len(raw["notes"]) == workers * per_worker


def test_repeated_write_cycles_keep_file_consistent(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    clock = Clock(1000.0)
    store = NotesStore(path, clock)
    for round_no in range(12):
        clock.tick(5)
        task, created = store.add(
            f"Круг {round_no}", "task", "high" if round_no % 3 == 0 else "normal"
        )
        assert created and task is not None
        clock.tick(5)
        note, created_note = store.add(f"Заметка круга {round_no}", "note")
        assert created_note and note is not None
        if round_no % 2 == 0:
            clock.tick(5)
            assert store.complete(task["id"]) is not None
        if round_no % 4 == 3:
            clock.tick(5)
            assert store.remove(note["id"]) == 1
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(raw, dict) and isinstance(raw["notes"], list)
        assert raw["notes"] == store.load()
        assert NotesStore(path).count() == store.count()
    assert [item.name for item in tmp_path.iterdir()] == ["notes.json"]

    final, created = store.add("Финальная запись", "note")
    assert created and final is not None
    assert NotesStore(path).load()[-1]["text"] == "Финальная запись"
