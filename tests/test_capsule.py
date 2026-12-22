"""Мия 3.2: капсула времени — хранилище, сроки, открытие. Только tmp_path."""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.brain import capsule
from app.brain.capsule import (
    DAYS_PER_MONTH,
    DAYS_PER_WEEK,
    DAYS_PER_YEAR,
    MAX_DAYS,
    MAX_TEXT,
    MIN_DAYS,
    CapsuleError,
    CapsuleStore,
    handle,
    parse_capsule_request,
    parse_duration,
)

NOW = datetime(2026, 12, 21, 14, 0)


@pytest.fixture(autouse=True)
def capsule_file(tmp_path, monkeypatch):
    path = tmp_path / "capsules.json"
    monkeypatch.setattr(capsule, "CAPSULE_PATH", path)
    return path


def _entries(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def _seed(text_bank: list[tuple[str, int]]) -> CapsuleStore:
    store = CapsuleStore(now_fn=lambda: NOW)
    for text, days in text_bank:
        store.add(text, days)
    return store


# ------------------------------------------------------------- разбор срока
@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("через 7 дней", 7), ("на 1 месяц", 30), ("на 2 недели", 14),
        ("через год", 365), ("через 2 года", 730), ("через полгода", 180),
        ("на 30 дней", 30), ("через 3 месяца", 90), ("через один день", 1),
        ("через одну неделю", 7), ("спустя 10 дней", 10), ("через 0 дней", 0),
        ("на -5 дней", -5), ("через 4000 дней", 4000), ("через 1 год", 365),
        ("на 12 месяцев", 360), ("через 4 недели", 28), ("ПРИВЕТ", None),
        ("через несколько дней", None), ("", None), (None, None),
    ],
)
def test_parse_duration_variants(phrase, expected):
    assert parse_duration(phrase) == expected
    assert DAYS_PER_WEEK == 7 and DAYS_PER_MONTH == 30 and DAYS_PER_YEAR == 365
    assert MIN_DAYS == 1 and MAX_DAYS == 3650 and MAX_TEXT == 2000


@pytest.mark.parametrize(
    ("phrase", "days", "text"),
    [
        ("запечатай капсулу времени на 1 месяц: Привет из прошлого!", 30, "Привет из прошлого!"),
        ("Запечатай капсулу времени на 1 месяц — Привет из прошлого!", 30, "Привет из прошлого!"),
        ("капсула времени через 7 дней: Не забыть про мечту", 7, "Не забыть про мечту"),
        ("письмо себе в будущее через год: Я всё смогу", 365, "Я всё смогу"),
        ("напиши письмо в будущее через 30 дней — Я всё смогу", 30, "Я всё смогу"),
        ("создай капсулу времени на 2 недели: Тёплый привет", 14, "Тёплый привет"),
        ("запечатай капсулу времени на 3650 дней: Долгий путь", 3650, "Долгий путь"),
        ("письмо в будущее через 3 месяца:\nПервая строка\nВторая строка", 90,
         "Первая строка\nВторая строка"),
        ("Запечатай капсулу времени на один день: Один день", 1, "Один день"),
    ],
)
def test_parse_capsule_request_variants(phrase, days, text):
    assert parse_capsule_request(phrase) == (days, text)


@pytest.mark.parametrize(
    "phrase",
    [
        "запечатай капсулу времени: текст", "запечатай капсулу времени на 1 месяц",
        "запечатай капсулу времени на 1 месяц:   ", "запечатай капсулу времени на 0 дней: текст",
        "капсула времени через -5 дней: текст", "капсула времени через 3651 день: текст",
        "напиши письмо в будущее через 4000 дней — текст",
        "запечатай капсулу времени через 1.5 года: текст",
        "запечатай письмо в будущее: текст",
        "капсула времени через сто лет: текст",
        "капсула времени на непонятный срок: текст",
    ],
)
def test_parse_capsule_request_invalid_raises(phrase):
    with pytest.raises(CapsuleError):
        parse_capsule_request(phrase)
    assert issubclass(CapsuleError, ValueError)


def test_parse_capsule_request_text_length_bounds():
    exact = "а" * MAX_TEXT
    assert parse_capsule_request(f"запечатай капсулу времени на 7 дней: {exact}") == (7, exact)
    with pytest.raises(CapsuleError):
        parse_capsule_request(f"запечатай капсулу времени на 7 дней: {exact}я")


@pytest.mark.parametrize(
    "phrase",
    [
        "открой капсулу времени", "покажи все капсулы", "сколько дней до капсулы",
        "когда откроется капсула", "проверь капсулы", "что в капсуле?",
        "привет", "расскажи сказку", "", None, 42,
        "когда откроется капсула через 7 дней",
    ],
)
def test_parse_capsule_request_returns_none_for_other_phrases(phrase):
    assert parse_capsule_request(phrase) is None


# --------------------------------------------------------------------- store
def test_store_add_shape_and_persist(capsule_file):
    store = CapsuleStore(now_fn=lambda: NOW)
    entry = store.add("Привет из прошлого", 7)
    assert set(entry) == {"id", "text", "created", "open_at", "opened", "opened_at"}
    assert entry["text"] == "Привет из прошлого"
    assert entry["created"] == "2026-12-21T14:00:00"
    assert entry["open_at"] == "2026-12-28T14:00:00"
    assert entry["opened"] is False and entry["opened_at"] is None
    assert isinstance(entry["id"], str) and len(entry["id"]) == 12
    data = json.loads(capsule_file.read_text(encoding="utf-8"))
    assert set(data) == {"entries"} and data["entries"] == [entry]
    other = CapsuleStore(now_fn=lambda: NOW)
    assert other.load() == [entry]
    assert other.get(entry["id"]) == entry
    assert other.count() == 1


def test_store_add_validates_text_and_days(capsule_file):
    store = CapsuleStore(now_fn=lambda: NOW)
    for bad_text in ("", "   ", None):
        with pytest.raises(CapsuleError):
            store.add(bad_text, 7)
    with pytest.raises(CapsuleError):
        store.add("а" * (MAX_TEXT + 1), 7)
    for bad_days in (0, -1, 3651, "ерунда", None):
        with pytest.raises(CapsuleError):
            store.add("текст", bad_days)
    assert not capsule_file.exists()
    assert store.count() == 0
    assert store.add("ок", 3650)["open_at"].startswith("2036-")
    assert store.add("числом", "7")["open_at"] == "2026-12-28T14:00:00"


def test_store_generates_unique_ids_and_keeps_multiline_text(capsule_file):
    store = _seed([
        ("Первый текст", 1), ("Второй текст", 2), ("Третий текст", 3),
        ("Четвёртый текст", 4), ("Пятый текст", 5),
    ])
    ids = [e["id"] for e in store.load()]
    assert len(ids) == 5 and len(set(ids)) == 5
    store.add("Строка один\n\nСтрока два", 10)
    saved = [e for e in store.load() if e["text"].startswith("Строка один")][0]
    assert saved["text"] == "Строка один\n\nСтрока два"


def test_store_ids_unique_even_if_uuid_returns_same(monkeypatch):
    class FakeUuid:
        hex = "a" * 32

    monkeypatch.setattr(capsule.uuid, "uuid4", lambda: FakeUuid())
    store = CapsuleStore(now_fn=lambda: NOW)
    first = store.add("раз", 1)
    second = store.add("два", 2)
    assert first["id"] != second["id"]


def test_store_ready_and_open_next_timing(capsule_file):
    store = CapsuleStore(now_fn=lambda: NOW)
    entry = store.add("Письмо в будущее", 7)
    assert store.ready(NOW) == []
    assert store.open_next(NOW + timedelta(days=6, hours=23)) is None
    assert store.get(entry["id"])["opened"] is False
    early = NOW + timedelta(days=7) - timedelta(seconds=1)
    assert store.ready(early) == [] and store.open_next(early) is None
    due_time = NOW + timedelta(days=7)
    ready = store.ready(due_time)
    assert [e["id"] for e in ready] == [entry["id"]]
    opened = store.open_next(due_time)
    assert opened is not None and opened["id"] == entry["id"]
    assert opened["opened"] is True
    assert opened["opened_at"] == "2026-12-28T14:00:00"
    assert opened["text"] == "Письмо в будущее"
    assert store.ready(due_time) == [] and store.open_next(due_time + timedelta(days=1)) is None
    reloaded = CapsuleStore(now_fn=lambda: NOW).get(entry["id"])
    assert reloaded["opened"] is True and reloaded["opened_at"] == "2026-12-28T14:00:00"
    # повторное открытие не меняет opened_at
    assert store.open_next(due_time + timedelta(days=5)) is None
    assert CapsuleStore().get(entry["id"])["opened_at"] == "2026-12-28T14:00:00"


def test_store_opens_due_capsules_in_open_at_order(capsule_file):
    store = _seed([("десять дней", 10), ("три дня", 3), ("семь дней", 7)])
    by_text = {e["text"]: e for e in store.load()}
    later = NOW + timedelta(days=12)
    order = [e["text"] for e in store.ready(later)]
    assert order == ["три дня", "семь дней", "десять дней"]
    first = store.open_next(later)
    second = store.open_next(later)
    third = store.open_next(later)
    assert [e["text"] for e in (first, second, third)] == ["три дня", "семь дней", "десять дней"]
    assert first["opened_at"] == second["opened_at"] == third["opened_at"] == "2027-01-02T14:00:00"
    assert store.open_next(later) is None
    assert store.next_unopened() is None
    assert all(store.get(by_text[t]["id"])["opened"] for t in ("три дня", "семь дней", "десять дней"))


def test_store_next_unopened_and_days_until(capsule_file):
    store = _seed([("долгая", 10), ("короткая", 3), ("средняя", 7)])
    nearest = store.next_unopened()
    assert nearest["text"] == "короткая"
    assert store.days_until(nearest, NOW) == 3
    assert store.days_until(nearest, NOW + timedelta(days=1)) == 2
    assert store.days_until(nearest, NOW + timedelta(days=2, hours=12)) == 1
    assert store.days_until(nearest, NOW + timedelta(days=3)) == 0
    assert store.days_until(None, NOW) == 0


def test_store_tolerates_broken_json_and_invalid_entries(capsule_file):
    path = capsule_file
    for garbage in ("{не json", "", "null", "42", '{"entries": "oops"}', "[1, 2]"):
        path.write_text(garbage, encoding="utf-8")
        store = CapsuleStore(now_fn=lambda: NOW)
        assert store.load() == [] and store.count() == 0
        assert store.ready(NOW + timedelta(days=9999)) == []
    raw = {
        "entries": [
            "мусор", None,
            {"id": "good-a", "text": "Первая", "created": "2026-12-01T10:00:00",
             "open_at": "2026-12-08T10:00:00", "opened": False, "opened_at": None},
            {"id": "good-a", "text": "Дубль", "created": "2026-12-02T10:00:00",
             "open_at": "2026-12-09T10:00:00", "opened": False, "opened_at": None},
            {"id": "", "text": "Без id", "created": "2026-12-01T10:00:00",
             "open_at": "2026-12-08T10:00:00", "opened": False, "opened_at": None},
            {"id": "bad-dates", "text": "Плохие даты", "created": "вчера",
             "open_at": "2026-12-08T10:00:00", "opened": False, "opened_at": None},
            {"id": "backwards", "text": "Срок раньше создания", "created": "2026-12-10T10:00:00",
             "open_at": "2026-12-01T10:00:00", "opened": False, "opened_at": None},
            {"id": "empty-text", "text": "   ", "created": "2026-12-01T10:00:00",
             "open_at": "2026-12-08T10:00:00", "opened": False, "opened_at": None},
            {"id": "good-b", "text": "Вторая", "created": "2026-12-03T10:00:00",
             "open_at": "2026-12-05T10:00:00", "opened": True, "opened_at": "2026-12-05T10:00:00"},
            {"id": "no-opened-at", "text": "Открыта без даты", "created": "2026-12-04T10:00:00",
             "open_at": "2026-12-06T10:00:00", "opened": True, "opened_at": "не дата"},
        ]
    }
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    entries = CapsuleStore(now_fn=lambda: NOW).load()
    assert [e["id"] for e in entries] == ["good-a", "good-b", "no-opened-at"]
    assert entries[0]["text"] == "Первая" and entries[0]["opened"] is False
    assert entries[1]["opened"] is True and entries[1]["opened_at"] == "2026-12-05T10:00:00"
    assert entries[2]["opened"] is True and entries[2]["opened_at"] is None
    # после битого файла запись снова валидна
    store = CapsuleStore(now_fn=lambda: NOW)
    path.write_text("{битый", encoding="utf-8")
    added = store.add("новая", 1)
    assert _entries(path) == [added]


def test_store_delete_clear_concurrency_and_paths(capsule_file, tmp_path, monkeypatch):
    store = _seed([("один", 1), ("два", 2)])
    first_id = store.load()[0]["id"]
    assert store.delete(first_id) is True
    assert store.delete(first_id) is False
    assert store.count() == 1
    assert store.clear() == 1 and store.load() == []

    def add_one(i):
        return CapsuleStore(now_fn=lambda: NOW).add(f"капсула {i}", 1 + i % 5)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(add_one, range(16)))
    assert len({r["id"] for r in results}) == 16
    assert store.count() == 16

    store.clear()
    new_path = tmp_path / "other.json"
    monkeypatch.setattr(capsule, "CAPSULE_PATH", new_path)
    store.add("после смены пути", 2)
    assert _entries(new_path)[0]["text"] == "после смены пути"
    assert _entries(capsule_file) == []
    explicit = tmp_path / "explicit.json"
    CapsuleStore(path=explicit, now_fn=lambda: NOW).add("явный", 1)
    assert explicit.exists() and _entries(capsule_file) == []


def test_store_paths_use_tmp_not_real_config(capsule_file, tmp_path):
    assert Path(capsule.CAPSULE_PATH) == capsule_file
    assert capsule_file.parent == tmp_path


# ------------------------------------------------------------- handle: создание
@pytest.mark.parametrize(
    ("phrase", "text", "days", "open_at", "label"),
    [
        ("запечатай капсулу времени на 1 месяц: Привет из прошлого!", "Привет из прошлого!",
         30, "2027-01-20T14:00:00", "через 30 дней"),
        ("капсула времени через 7 дней: Не забыть про мечту", "Не забыть про мечту",
         7, "2026-12-28T14:00:00", "через 7 дней"),
        ("письмо себе в будущее через год: Я всё смогу", "Я всё смогу",
         365, "2027-12-21T14:00:00", "через 365 дней"),
        ("напиши письмо в будущее через 30 дней — Я всё смогу", "Я всё смогу",
         30, "2027-01-20T14:00:00", "через 30 дней"),
    ],
)
def test_handle_creates_capsules(capsule_file, phrase, text, days, open_at, label):
    reply = handle(phrase, now=NOW, cfg=object())
    assert reply and "Капсула времени запечатана" in reply
    assert "откроется" in reply and label in reply
    entries = _entries(capsule_file)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["text"] == text
    assert entry["created"] == "2026-12-21T14:00:00"
    assert entry["open_at"] == open_at
    assert entry["opened"] is False and entry["opened_at"] is None
    assert re.fullmatch(r"[0-9a-f]{12}", entry["id"])


def test_handle_creation_preserves_multiline_text_but_not_reveals_it(capsule_file):
    marker = "Секретная строка один\nСекретная строка два"
    reply = handle(f"запечатай капсулу времени на 2 недели: {marker}", now=NOW)
    assert reply and "через 14 дней" in reply
    assert marker not in reply
    assert _entries(capsule_file)[0]["text"] == marker


@pytest.mark.parametrize(
    ("phrase", "needle"),
    [
        ("запечатай капсулу времени на 0 дней: текст", "от 1 до 3650"),
        ("капсула времени через -5 дней: текст", "от 1 до 3650"),
        ("капсула времени через 5000 дней: текст", "от 1 до 3650"),
        ("запечатай капсулу времени: текст", "Не поняла срок"),
        ("запечатай капсулу времени на 1 месяц", "Что написать"),
        ("запечатай капсулу времени на 1 месяц:   ", "Что написать"),
    ],
)
def test_handle_creation_validation_messages(capsule_file, phrase, needle):
    reply = handle(phrase, now=NOW)
    assert reply and needle in reply
    assert not capsule_file.exists()


def test_handle_creation_too_long_text_message(capsule_file):
    reply = handle("запечатай капсулу времени на 7 дней: " + "а" * (MAX_TEXT + 1), now=NOW)
    assert reply and "слишком длинный" in reply and "2000" in reply
    assert not capsule_file.exists()


# --------------------------------------------------------------- handle: открытие
def test_handle_open_early_reports_dates_without_revealing_text(capsule_file):
    secret = "Этот текст рано видеть нельзя"
    handle(f"запечатай капсулу времени на 7 дней: {secret}", now=NOW)
    reply = handle("открой капсулу времени", now=NOW + timedelta(days=3))
    assert reply == (
        "Капсула от 21 декабря 2026 откроется 28 декабря 2026 (через 4 дня)."
    )
    assert secret not in reply
    entry = _entries(capsule_file)[0]
    assert entry["opened"] is False and entry["opened_at"] is None
    # За час до срока — всё ещё «через 1 день».
    almost = handle("проверь капсулы", now=NOW + timedelta(days=7) - timedelta(hours=1))
    assert almost and "через 1 день" in almost and secret not in almost
    # В момент создания — через 7 дней.
    fresh = handle("что в капсуле?", now=NOW)
    assert fresh and "через 7 дней" in fresh and secret not in fresh


def test_handle_open_due_marks_opened_and_repeat_safe(capsule_file):
    secret = "Привет, будущий я! Ты справился."
    handle(f"запечатай капсулу времени на 7 дней: {secret}", now=NOW)
    open_time = NOW + timedelta(days=7)
    reply = handle("открой капсулу времени", now=open_time)
    assert reply and "Капсула времени открыта" in reply
    assert secret in reply
    assert "21 декабря 2026" in reply and "28 декабря 2026" in reply
    entry = _entries(capsule_file)[0]
    assert entry["opened"] is True
    assert entry["opened_at"] == "2026-12-28T14:00:00"
    # Повторное открытие не показывает текст снова и не меняет opened_at.
    again = handle("открой капсулу времени", now=open_time + timedelta(days=5))
    assert again and secret not in again
    assert "уже открыты" in again.lower()
    assert _entries(capsule_file)[0]["opened_at"] == "2026-12-28T14:00:00"
    # Другой триггер тоже не открывает повторно.
    again2 = handle("что в капсуле?", now=open_time + timedelta(days=6))
    assert again2 and secret not in again2


def test_handle_opens_due_capsules_one_by_one_in_order(capsule_file):
    handle("запечатай капсулу времени на 10 дней: Письмо A", now=NOW)
    handle("запечатай капсулу времени на 3 дня: Письмо B", now=NOW)
    handle("запечатай капсулу времени на 7 дней: Письмо C", now=NOW)
    later = NOW + timedelta(days=12)
    first = handle("открой капсулу времени", now=later)
    second = handle("открой капсулу времени", now=later)
    third = handle("открой капсулу времени", now=later)
    fourth = handle("открой капсулу времени", now=later)
    assert first and "Письмо B" in first and "Письмо A" not in first
    assert second and "Письмо C" in second
    assert third and "Письмо A" in third
    assert fourth and "Письмо A" not in fourth and "уже открыты" in fourth.lower()
    entries = _entries(capsule_file)
    assert all(e["opened"] is True for e in entries)
    assert [e["opened_at"] for e in entries] == ["2027-01-02T14:00:00"] * 3


def test_handle_early_message_uses_nearest_future_capsule(capsule_file):
    handle("запечатай капсулу времени на 10 дней: Долгая", now=NOW)
    handle("запечатай капсулу времени на 3 дня: Близкая", now=NOW)
    reply = handle("открой капсулу времени", now=NOW + timedelta(days=1))
    assert reply and "откроется 24 декабря 2026 (через 2 дня)" in reply
    assert "Долгая" not in reply and "Близкая" not in reply


def test_handle_list_all_capsules_without_texts(capsule_file):
    empty = handle("покажи все капсулы", now=NOW)
    assert empty and "пока нет" in empty.lower()
    secret_open = "Текст уже открытой капсулы"
    secret_wait = "Текст ожидающей капсулы"
    secret_ready = "Текст созревшей капсулы"
    handle("запечатай капсулу времени на 2 дня: Текст уже открытой капсулы", now=NOW)
    handle("запечатай капсулу времени на 10 дней: Текст ожидающей капсулы", now=NOW)
    handle("запечатай капсулу времени на 5 дней: Текст созревшей капсулы", now=NOW)
    opened_at = NOW + timedelta(days=2)
    handle("открой капсулу времени", now=opened_at)
    reply = handle("покажи все капсулы", now=NOW + timedelta(days=6))
    assert reply is not None and reply.startswith("Твои капсулы времени:")
    lines = reply.split("\n")
    assert len(lines) == 4
    for secret in (secret_open, secret_wait, secret_ready):
        assert secret not in reply
    joined = "\n".join(lines)
    assert "открыта 23 декабря 2026" in joined and "— открыта." in joined
    assert "срок 26 декабря 2026 — готова к открытию." in joined
    assert "откроется 31 декабря 2026 — ждёт (через 4 дня)." in joined
    # Другие фразы списка тоже работают.
    for phrase in ("покажи капсулы", "список капсул", "мои капсулы", "покажи, какие у меня капсулы"):
        listed = handle(phrase, now=NOW + timedelta(days=6))
        assert listed and listed.startswith("Твои капсулы времени:")


def test_handle_days_until_queries(capsule_file):
    empty = handle("сколько дней до капсулы", now=NOW)
    assert empty == "Неоткрытых капсул времени нет."
    handle("запечатай капсулу времени на 7 дней: Секрет", now=NOW)
    reply = handle("сколько дней до капсулы", now=NOW)
    assert reply and "осталось 7 дней" in reply and "28 декабря 2026" in reply
    mid = handle("сколько осталось до капсулы", now=NOW + timedelta(days=3))
    assert mid and "осталось 4 дня" in mid
    when = handle("когда откроется капсула", now=NOW + timedelta(days=3))
    assert when == mid
    due = handle("сколько дней до капсулы", now=NOW + timedelta(days=8))
    assert due and "уже наступил" in due
    # После открытия неоткрытых не остаётся.
    handle("открой капсулу времени", now=NOW + timedelta(days=8))
    assert handle("сколько дней до капсулы", now=NOW + timedelta(days=8)) == (
        "Неоткрытых капсул времени нет."
    )


def test_handle_corrupt_file_then_create_and_open(capsule_file):
    capsule_file.write_text("{это не json", encoding="utf-8")
    listed = handle("покажи все капсулы", now=NOW)
    assert listed and "пока нет" in listed.lower()
    empty_open = handle("открой капсулу времени", now=NOW)
    assert empty_open and "пока нет" in empty_open.lower()
    created = handle("запечатай капсулу времени на 1 день: Проверка", now=NOW)
    assert created and "через 1 день" in created
    data = json.loads(capsule_file.read_text(encoding="utf-8"))
    assert len(data["entries"]) == 1 and data["entries"][0]["text"] == "Проверка"
    opened = handle("открой капсулу времени", now=NOW + timedelta(days=1))
    assert opened and "Проверка" in opened


def test_handle_persistence_between_calls_and_deterministic_dates(capsule_file):
    handle("письмо себе в будущее через год: Мечта", now=NOW)
    handle("письмо себе в будущее через год: Вторая мечта", now=NOW)
    entries = _entries(capsule_file)
    assert len(entries) == 2 and entries[0]["id"] != entries[1]["id"]
    first = CapsuleStore(now_fn=lambda: NOW).load()[0]
    assert first["created"] == "2026-12-21T14:00:00" and first["open_at"] == "2027-12-21T14:00:00"


# ------------------------------------------------------------------ границы
@pytest.mark.parametrize(
    "text",
    ["", "   ", None, 42, ["капсула"], "привет", "расскажи сказку", "мне грустно",
     "как моё настроение", "покажи счёт", "открой дверь", "что хорошего случилось сегодня?"],
)
def test_handle_foreign_phrases_return_none(text):
    assert handle(text) is None


def test_handle_accepts_now_date_and_never_raises_with_bad_storage(capsule_file, tmp_path, monkeypatch):
    from datetime import date as date_cls

    reply = handle("запечатай капсулу времени на 5 дней: Текст", now=date_cls(2026, 12, 21), cfg={})
    assert reply and _entries(capsule_file)[0]["open_at"] == "2026-12-26T00:00:00"
    bad_dir = tmp_path / "bad_dir"
    bad_dir.mkdir()
    monkeypatch.setattr(capsule, "CAPSULE_PATH", bad_dir)
    failed = handle("запечатай капсулу времени на 5 дней: Текст", now=NOW)
    assert failed and "Не получилось сохранить капсулу" in failed
    # Открытие/список на повреждённом пути не бросают исключений.
    assert handle("открой капсулу времени", now=NOW) == (
        "Капсул времени пока нет. Создай первую: «запечатай капсулу времени на 1 месяц: …»."
    )
    assert handle("покажи все капсулы", now=NOW) == "Капсул времени пока нет. Создай первую: «запечатай капсулу времени на 1 месяц: …»."
    assert handle(None) is None


def test_handle_never_logs_user_text(capsule_file, caplog):
    marker = "секретный-текст-капсулы-54321"
    with caplog.at_level(logging.DEBUG):
        assert handle(f"запечатай капсулу времени на 1 день: {marker}", now=NOW) is not None
        early = handle(f"открой капсулу времени {marker}", now=NOW)
        assert early is not None and marker not in early
        opened = handle("открой капсулу времени", now=NOW + timedelta(days=1))
        assert opened and marker in opened
        assert handle(f"мне грустно {marker}", now=NOW) is None
    assert marker not in caplog.text
    assert marker not in repr(caplog.records)
