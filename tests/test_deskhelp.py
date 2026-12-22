"""Мия 3.2: рабочие помощники — матрица Эйзенхауэра, буфер → заметка, бэкап."""
from __future__ import annotations

import json
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.brain import deskhelp
from app.brain import notes as notes_mod
from app.brain import tools as tools_mod
from app.brain.deskhelp import (
    BACKUP_DIR,
    CONFIG_DIR,
    MUSIC_LIBRARY_PATH,
    QUADRANTS,
    create_backup,
    eisenhower_matrix,
    handle,
    matrix_quadrants,
    save_clipboard_note,
)
from app.brain.notes import NotesStore

NOW = datetime(2026, 12, 21, 14, 30)
TODAY = NOW.date()


def _wire(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    paths = {
        "config": tmp_path / "config",
        "notes": tmp_path / "config" / "notes.json",
        "music_library": tmp_path / "music" / "library.json",
        "backups": tmp_path / "backups",
        "exports": tmp_path / "exports",
    }
    monkeypatch.setattr(notes_mod, "NOTES_PATH", paths["notes"])
    monkeypatch.setattr(deskhelp, "CONFIG_DIR", paths["config"])
    monkeypatch.setattr(deskhelp, "MUSIC_LIBRARY_PATH", paths["music_library"])
    monkeypatch.setattr(deskhelp, "BACKUP_DIR", paths["backups"])
    return paths


def _due(delta: int) -> str:
    return (TODAY + timedelta(days=delta)).isoformat()


def _add_task(
    path: Path,
    text: str,
    *,
    priority: str = "normal",
    due: str | None = None,
    done: bool = False,
) -> dict:
    store = NotesStore(path, now_fn=lambda: (NOW - timedelta(days=1)).timestamp())
    entry, created = store.add(text, "task", priority, due)
    assert created and entry is not None
    if done:
        NotesStore(path, now_fn=lambda: NOW.timestamp()).complete(entry["id"])
    return entry


def _add_note(path: Path, text: str, **kwargs) -> dict:
    store = NotesStore(path, now_fn=lambda: (NOW - timedelta(days=1)).timestamp())
    entry, created = store.add(text, "note", **kwargs)
    assert created and entry is not None
    return entry


class FakeTools:
    def __init__(self, reply=None, error: Exception | None = None) -> None:
        self.reply = reply
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, name: str, args: dict) -> object:
        self.calls.append((name, dict(args)))
        if self.error is not None:
            raise self.error
        return self.reply


# ============================================================ Eisenhower
def test_matrix_quadrants_classification_and_boundaries(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    _add_task(path, "Просрочено важное", priority="high", due=_due(-2))
    _add_task(path, "Сегодня важное", priority="high", due=_due(0))
    _add_task(path, "Завтра важное", priority="high", due=_due(1))  # срочно: +1
    _add_task(path, "Послезавтра важное", priority="high", due=_due(2))  # уже не срочно
    _add_task(path, "Важное без срока", priority="high")
    _add_task(path, "Просрочено обычное", priority="normal", due=_due(-3))
    _add_task(path, "Завтра неважное", priority="low", due=_due(1))
    _add_task(path, "Позже низкое", priority="low", due=_due(5))
    _add_task(path, "Позже обычное", priority="normal", due=_due(10))
    _add_task(path, "Потом низкое", priority="low")
    _add_task(path, "Сделанное важное", priority="high", due=_due(-1), done=True)
    _add_note(path, "Заметка со сроком", priority="high", due=_due(0))
    raw_before = path.read_bytes()
    entries_before = NotesStore(path).load()

    groups = matrix_quadrants(path, now=NOW)
    assert tuple(groups) == QUADRANTS
    texts = {title: [item["text"] for item in items] for title, items in groups.items()}
    assert texts["Важно и срочно"] == [
        "Просрочено важное", "Сегодня важное", "Завтра важное",
    ]
    assert texts["Важно, но не срочно"] == ["Послезавтра важное", "Важное без срока"]
    assert texts["Срочно, но не важно"] == ["Просрочено обычное", "Завтра неважное"]
    assert texts["Не важно и не срочно"] == [
        "Позже низкое", "Позже обычное", "Потом низкое",
    ]
    assert all("Сделанное важное" not in values for values in texts.values())
    assert all("Заметка со сроком" not in values for values in texts.values())

    assert matrix_quadrants(store=NotesStore(path), now=NOW) == groups
    assert path.read_bytes() == raw_before
    assert NotesStore(path).load() == entries_before


def test_eisenhower_matrix_text_limit_and_priority(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    for index in range(7):
        _add_task(paths["notes"], f"Срочное {index + 1}", priority="high", due=_due(-6 + index))
    _add_task(paths["notes"], "Несрочное важное", priority="high", due=_due(10))
    _add_task(paths["notes"], "Сегодня неважное", priority="low", due=_due(0))
    _add_task(paths["notes"], "Позже обычное", priority="normal", due=_due(20))
    raw_before = paths["notes"].read_bytes()

    text = handle("матрица дел", now=NOW)
    assert isinstance(text, str)
    lines = text.splitlines()
    assert lines[0] == "Матрица Эйзенхауэра:"
    assert len(lines) == 5
    urgent_line = next(line for line in lines if line.startswith("Важно и срочно: "))
    assert "Срочное 1" in urgent_line and "Срочное 5" in urgent_line
    assert "Срочное 6" not in urgent_line and "Срочное 7" not in urgent_line
    assert "…и ещё 2." in urgent_line
    assert "высокий приоритет" in urgent_line and _due(-6) in urgent_line
    important_line = next(line for line in lines if line.startswith("Важно, но не срочно: "))
    assert "Несрочное важное" in important_line and "высокий приоритет" in important_line
    urgent_only = next(line for line in lines if line.startswith("Срочно, но не важно: "))
    assert "Сегодня неважное" in urgent_only and "низкий приоритет" in urgent_only
    assert _due(0) in urgent_only
    neither = next(line for line in lines if line.startswith("Не важно и не срочно: "))
    assert "Позже обычное" in neither and "приоритет" not in neither and _due(20) in neither
    assert all("Матрица Эйзенхауэра" not in line for line in lines[1:])
    assert paths["notes"].read_bytes() == raw_before

    # Пустые квадранты не выводятся.
    only_path = tmp_path / "only.json"
    _add_task(only_path, "Одно срочное", priority="high", due=_due(0))
    one = eisenhower_matrix(only_path, now=NOW)
    assert one == (
        "Матрица Эйзенхауэра:\n"
        f"Важно и срочно: Одно срочное (срок {_due(0)}, высокий приоритет)."
    )


def test_matrix_empty_states_and_phrases(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    empty_reply = "Открытых дел нет — матрица пустая, можно отдыхать."
    assert handle("матрица дел", now=NOW) == empty_reply
    assert handle("матрица эйзенхауэра", now=NOW) == empty_reply
    assert eisenhower_matrix(paths["notes"], now=NOW) == empty_reply

    _add_note(paths["notes"], "Просто заметка", priority="high", due=_due(0))
    _add_task(paths["notes"], "Уже сделано", priority="high", due=_due(0), done=True)
    assert handle("что делать в первую очередь?", now=NOW) == empty_reply

    _add_task(paths["notes"], "Сдать отчёт", priority="high", due=_due(0))
    for phrase in (
        "матрица дел",
        "разложи дела по важности и срочности",
        "матрица эйзенхауэра",
        "что делать в первую очередь?",
        "Эйзенхауэр",
        "разложи задачи по важности и срочности",
        "с чего начать дела",
        "Мия, матрица дел, пожалуйста",
    ):
        reply = handle(phrase, now=NOW)
        assert isinstance(reply, str), phrase
        assert reply.startswith("Матрица Эйзенхауэра:"), phrase
        assert "Важно и срочно: Сдать отчёт" in reply, phrase


# ============================================================ clipboard note
def test_clipboard_note_phrases_save_full_text(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    fake = FakeTools()
    monkeypatch.setattr(tools_mod, "call", fake)
    cases = [
        ("сохрани буфер в заметки", "Купить молоко и позвонить маме"),
        ("сделай заметку из буфера", "Идея для подарка: книга"),
        ("запиши буфер как заметку", "Пароль не здесь, а рецепт борща"),
        ("заметка из буфера обмена", "Позвонить врачу в пятницу"),
    ]
    for phrase, text in cases:
        fake.reply = "в буфере обмена:\n" + text
        reply = handle(phrase, now=NOW)
        assert reply == f"Сохранила в заметки: «{text}».", phrase
        assert fake.calls[-1] == ("clipboard", {"action": "get"})
    assert len(fake.calls) == 4
    store = NotesStore(paths["notes"])
    loaded = store.load()
    assert [item["text"] for item in loaded] == [text for _, text in cases]
    assert all(item["kind"] == "note" for item in loaded)
    assert store.count() == 4


def test_clipboard_note_duplicate_and_preview_limit(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    fake = FakeTools()
    monkeypatch.setattr(tools_mod, "call", fake)
    long_text = "я" * 120
    fake.reply = "в буфере обмена:\n" + long_text
    reply = handle("сохрани буфер в заметки", now=NOW)
    assert reply.startswith("Сохранила в заметки: «")
    preview = reply.split("«", 1)[1].split("»", 1)[0]
    assert len(preview) <= 80 and preview.endswith("…")
    assert long_text not in reply
    assert NotesStore(paths["notes"]).count() == 1

    again = handle("сделай заметку из буфера", now=NOW)
    assert again.startswith("Такая заметка уже есть: «")
    assert NotesStore(paths["notes"]).count() == 1

    exact = "ю" * 80
    fake.reply = exact
    reply = handle("сохрани буфер в заметки", now=NOW)
    assert reply == f"Сохранила в заметки: «{exact}»."
    assert NotesStore(paths["notes"]).count() == 2


def test_clipboard_note_long_text_truncated_at_300(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    fake = FakeTools()
    monkeypatch.setattr(tools_mod, "call", fake)

    fake.reply = "в буфере обмена:\n" + "а" * 400
    reply = handle("сохрани буфер в заметки", now=NOW)
    assert reply.startswith("Сохранила в заметки: «")
    assert "обрезана" in reply and "300" in reply
    assert "а" * 301 not in reply
    stored = NotesStore(paths["notes"]).load()[-1]
    assert stored["text"] == "а" * 300 and len(stored["text"]) == 300

    fake.reply = "в буфере обмена:\n" + "б" * 301
    reply = handle("сделай заметку из буфера", now=NOW)
    assert "обрезана" in reply
    assert NotesStore(paths["notes"]).load()[-1]["text"] == "б" * 300

    fake.reply = "в буфере обмена:\n" + "в" * 300
    reply = handle("запиши буфер как заметку", now=NOW)
    assert "обрезана" not in reply
    assert NotesStore(paths["notes"]).load()[-1]["text"] == "в" * 300
    assert NotesStore(paths["notes"]).count() == 3


def test_clipboard_note_cleans_whitespace_and_raw_tool_reply(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    fake = FakeTools("  Купить молоко\nи   хлеб  ")
    monkeypatch.setattr(tools_mod, "call", fake)
    reply = handle("сохрани буфер в заметки", now=NOW)
    assert reply == "Сохранила в заметки: «Купить молоко и хлеб»."
    assert NotesStore(paths["notes"]).load()[0]["text"] == "Купить молоко и хлеб"


@pytest.mark.parametrize(
    "reply",
    ["в буфере обмена:\n(пусто)", "(пусто)", "", "   ", "в буфере обмена:\n"],
)
def test_clipboard_empty_variants(tmp_path: Path, monkeypatch, reply: str) -> None:
    paths = _wire(tmp_path, monkeypatch)
    monkeypatch.setattr(tools_mod, "call", FakeTools(reply))
    answer = handle("сохрани буфер в заметки", now=NOW)
    assert answer == "Буфер обмена пуст — нечего сохранять в заметки."
    assert NotesStore(paths["notes"]).count() == 0


@pytest.mark.parametrize(
    "reply",
    [
        "буфер обмена недоступен: boom",
        "прямое управление отключено в настройках (desktop_enabled = false)",
        "не смогла обратиться к буферу обмена: err",
        "инструмента clipboard нет",
        "ошибка выполнения: x",
        "не удалось прочитать",
        None,
        123,
    ],
)
def test_clipboard_error_variants(tmp_path: Path, monkeypatch, reply) -> None:
    paths = _wire(tmp_path, monkeypatch)
    monkeypatch.setattr(tools_mod, "call", FakeTools(reply))
    answer = handle("сохрани буфер в заметки", now=NOW)
    assert isinstance(answer, str) and answer.startswith("Не получилось прочитать буфер обмена")
    assert NotesStore(paths["notes"]).count() == 0


def test_clipboard_exception_is_friendly_and_not_logged(tmp_path: Path, monkeypatch, caplog) -> None:
    _wire(tmp_path, monkeypatch)
    secret = "очень секретный текст буфера"
    monkeypatch.setattr(tools_mod, "call", FakeTools(error=RuntimeError(secret)))
    with caplog.at_level("WARNING", logger="deskhelp"):
        answer = handle("сделай заметку из буфера", now=NOW)
    assert answer == "Не получилось прочитать буфер обмена — попробуй ещё раз."
    assert all(secret not in record.getMessage() for record in caplog.records)


def test_clipboard_note_write_failure_friendly(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    paths["notes"].mkdir(parents=True)
    monkeypatch.setattr(tools_mod, "call", FakeTools("Текст для заметки"))
    answer = handle("сохрани буфер в заметки", now=NOW)
    assert answer == (
        "Не получилось сохранить заметку из буфера — проверь доступ к файлу заметок."
    )


def test_clipboard_note_foreign_phrases_return_none(tmp_path: Path, monkeypatch) -> None:
    _wire(tmp_path, monkeypatch)
    fake = FakeTools("Текст")
    monkeypatch.setattr(tools_mod, "call", fake)
    for phrase in (
        "буфер обмена",
        "что в буфере обмена?",
        "покажи заметки",
        "сохрани буфер",
        "буфер в заметки покажи",
        "расскажи про буфер",
        "сделай заметку",
        "запиши заметку купить хлеб",
    ):
        assert handle(phrase, now=NOW) is None, phrase
    assert fake.calls == []


def test_clipboard_note_store_argument_and_created_false(tmp_path: Path, monkeypatch) -> None:
    store_path = tmp_path / "manual-notes.json"
    store = NotesStore(store_path)
    monkeypatch.setattr(tools_mod, "call", FakeTools("в буфере обмена:\nЗаметка из буфера"))
    first = save_clipboard_note(store=store)
    assert first == "Сохранила в заметки: «Заметка из буфера»."
    second = save_clipboard_note(store=store, fetch=lambda: "Заметка из буфера")
    assert second.startswith("Такая заметка уже есть:")
    assert store.count() == 1
    assert store.load()[0]["kind"] == "note"


# ================================================================== backup
def test_backup_zip_contents_manifest_and_no_secrets(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    config = paths["config"]
    config.mkdir(parents=True)
    (config / "config.json").write_text('{"name": "Мия"}', encoding="utf-8")
    (config / "notes.json").write_text('{"version": 1, "notes": []}', encoding="utf-8")
    (config / "lessons.json").write_text('{"lessons": []}', encoding="utf-8")
    (config / "secret.json").write_text(
        '{"deepseek_api_key": "SUPER_SECRET_VALUE"}', encoding="utf-8"
    )
    (config / "history.jsonl").write_text("user: привет\n", encoding="utf-8")
    (config / "readme.txt").write_text("не json", encoding="utf-8")
    paths["music_library"].parent.mkdir(parents=True)
    paths["music_library"].write_text('[{"title": "Вальс"}]', encoding="utf-8")
    sources_before = {
        path: path.read_bytes() for path in config.iterdir() if path.is_file()
    }

    reply = handle("сделай бэкап", now=NOW)
    target = paths["backups"] / "mia-backup-20261221-143000.zip"
    assert target.exists()
    assert str(target) in reply
    assert "Файлов: 4" in reply and "всего 5" in reply
    assert "секреты не включены" in reply

    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        assert names == [
            "config/config.json",
            "config/lessons.json",
            "config/notes.json",
            "music/library.json",
            "manifest.txt",
        ]
        assert not any("secret" in name.casefold() for name in names)
        assert not any("history" in name.casefold() for name in names)
        assert not any("readme" in name.casefold() for name in names)
        assert archive.read("config/config.json") == b'{"name": "\xd0\x9c\xd0\xb8\xd1\x8f"}'
        assert archive.read("music/library.json") == '[{"title": "Вальс"}]'.encode("utf-8")
        manifest = archive.read("manifest.txt").decode("utf-8")
    assert "Резервная копия Мии" in manifest
    assert "Дата: 2026-12-21 14:30" in manifest
    assert "Файлов данных: 4" in manifest
    for name in ("config/config.json", "config/lessons.json", "config/notes.json", "music/library.json"):
        assert name in manifest
    assert "secret.json" in manifest and "секреты" in manifest.casefold()
    assert "history.jsonl" in manifest

    raw_zip = target.read_bytes()
    assert b"SUPER_SECRET_VALUE" not in raw_zip
    assert all(path.read_bytes() == data for path, data in sources_before.items())
    assert [item.name for item in paths["backups"].iterdir()] == [target.name]


def test_backup_secret_excluded_case_insensitively(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    config = paths["config"]
    config.mkdir(parents=True)
    (config / "Config.json").write_text('{"ok": true}', encoding="utf-8")
    (config / "ok.json").write_text('{"ok": 1}', encoding="utf-8")
    for name in ("Secret.json", "SECRET.JSON", "secret.json", "sEcReT.jSoN"):
        (config / name).write_text('{"deepseek_api_key": "TOP_SECRET"}', encoding="utf-8")

    reply = handle("бэкап настроек", now=NOW)
    assert "Файлов: 2" in reply and "секреты не включены" in reply
    target = paths["backups"] / "mia-backup-20261221-143000.zip"
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        assert names == ["config/Config.json", "config/ok.json", "manifest.txt"]
        manifest = archive.read("manifest.txt").decode("utf-8")
    assert "secret.json" in manifest.casefold()
    assert b"TOP_SECRET" not in target.read_bytes()


def test_backup_unique_names_never_overwrite(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    config = paths["config"]
    config.mkdir(parents=True)
    (config / "a.json").write_text('{"a": 1}', encoding="utf-8")

    first_reply = handle("сделай бэкап", now=NOW)
    first = paths["backups"] / "mia-backup-20261221-143000.zip"
    assert str(first) in first_reply and first.exists()
    first_bytes = first.read_bytes()
    (config / "b.json").write_text('{"b": 2}', encoding="utf-8")

    second_reply = handle("сохрани резервную копию", now=NOW)
    second = paths["backups"] / "mia-backup-20261221-143000-2.zip"
    assert str(second) in second_reply and second.exists()
    third_reply = handle("сделай резервную копию данных", now=NOW)
    third = paths["backups"] / "mia-backup-20261221-143000-3.zip"
    assert str(third) in third_reply and third.exists()

    assert first.read_bytes() == first_bytes
    with zipfile.ZipFile(first) as archive:
        assert archive.namelist() == ["config/a.json", "manifest.txt"]
    with zipfile.ZipFile(second) as archive:
        assert archive.namelist() == ["config/a.json", "config/b.json", "manifest.txt"]
    with zipfile.ZipFile(third) as archive:
        assert archive.namelist() == ["config/a.json", "config/b.json", "manifest.txt"]
    assert sorted(item.name for item in paths["backups"].iterdir()) == [
        "mia-backup-20261221-143000-2.zip",
        "mia-backup-20261221-143000-3.zip",
        "mia-backup-20261221-143000.zip",
    ]


def test_backup_empty_and_missing_sources(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    reply = handle("сделай бэкап", now=NOW)
    target = paths["backups"] / "mia-backup-20261221-143000.zip"
    assert target.exists()
    assert "Файлов: 0" in reply and "всего 1" in reply
    with zipfile.ZipFile(target) as archive:
        assert archive.namelist() == ["manifest.txt"]
        manifest = archive.read("manifest.txt").decode("utf-8")
    assert "файлов данных нет" in manifest.casefold()

    paths["config"].mkdir()
    reply = handle("бэкап настроек", now=NOW)
    second = paths["backups"] / "mia-backup-20261221-143000-2.zip"
    assert second.exists() and "Файлов: 0" in reply


def test_backup_music_library_optional_and_subdirs_ignored(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    config = paths["config"]
    (config / "subdir").mkdir(parents=True)
    (config / "notes.json").write_text('{"notes": []}', encoding="utf-8")
    (config / "subdir" / "inner.json").write_text('{"inner": true}', encoding="utf-8")
    (paths["music_library"].parent).mkdir(parents=True)
    # Библиотеки музыки ещё нет — её просто нет в архиве.
    handle("сделай бэкап", now=NOW)
    first = paths["backups"] / "mia-backup-20261221-143000.zip"
    with zipfile.ZipFile(first) as archive:
        assert archive.namelist() == ["config/notes.json", "manifest.txt"]

    paths["music_library"].write_text('[]', encoding="utf-8")
    reply = handle("бэкап настроек", now=NOW)
    second = paths["backups"] / "mia-backup-20261221-143000-2.zip"
    assert "Файлов: 2" in reply
    with zipfile.ZipFile(second) as archive:
        assert archive.namelist() == [
            "config/notes.json", "music/library.json", "manifest.txt",
        ]


def test_backup_explicit_paths_and_result_dict(tmp_path: Path) -> None:
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "notes.json").write_text('{"notes": []}', encoding="utf-8")
    (cfg / "secret.json").write_text('{"key": "x"}', encoding="utf-8")
    lib = tmp_path / "music" / "library.json"
    lib.parent.mkdir()
    lib.write_text("[]", encoding="utf-8")
    result = create_backup(
        backup_dir=tmp_path / "backups",
        config_dir=cfg,
        music_library=lib,
        now=NOW,
    )
    assert result["count"] == 2
    assert result["files"] == ["config/notes.json", "music/library.json"]
    assert any("secret.json" in item for item in result["skipped"])
    target = Path(result["path"])
    assert target.name == "mia-backup-20261221-143000.zip" and target.exists()
    with zipfile.ZipFile(target) as archive:
        assert "manifest.txt" in archive.namelist()


def test_backup_write_failure_friendly(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    (paths["config"]).mkdir(parents=True)
    (paths["config"] / "notes.json").write_text('{"notes": []}', encoding="utf-8")

    # Путь бэкапов занят обычным файлом — папку не создать.
    blocked = tmp_path / "backups-blocked"
    blocked.write_text("я не папка", encoding="utf-8")
    monkeypatch.setattr(deskhelp, "BACKUP_DIR", blocked)
    reply = handle("сделай бэкап", now=NOW)
    assert isinstance(reply, str) and reply.startswith("Не получилось создать резервную копию")
    assert blocked.read_text(encoding="utf-8") == "я не папка"

    # Сбой zip-записи (monkeypatch) тоже даёт понятное сообщение.
    monkeypatch.setattr(deskhelp, "BACKUP_DIR", paths["backups"])
    original_zip = zipfile.ZipFile

    def broken_zip(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(deskhelp.zipfile, "ZipFile", broken_zip)
    reply = handle("сохрани резервную копию", now=NOW)
    assert reply.startswith("Не получилось создать резервную копию")
    assert not list(paths["backups"].glob("*.zip"))
    assert not list(paths["backups"].glob("*.tmp"))
    monkeypatch.setattr(deskhelp.zipfile, "ZipFile", original_zip)


def test_backup_phrases_variants_and_foreign(tmp_path: Path, monkeypatch) -> None:
    paths = _wire(tmp_path, monkeypatch)
    paths["config"].mkdir(parents=True)
    (paths["config"] / "notes.json").write_text('{"notes": []}', encoding="utf-8")
    for index, phrase in enumerate(
        (
            "сделай бэкап",
            "сохрани резервную копию",
            "бэкап настроек",
            "сделай резервную копию данных",
            "Мия, сделай бэкап, пожалуйста",
        ),
        start=1,
    ):
        reply = handle(phrase, now=NOW)
        assert isinstance(reply, str), phrase
        assert reply.startswith("Бэкап готов: ") and "секреты не включены" in reply, phrase
        expected = (
            paths["backups"] / "mia-backup-20261221-143000.zip"
            if index == 1
            else paths["backups"] / f"mia-backup-20261221-143000-{index}.zip"
        )
        assert str(expected) in reply and expected.exists(), phrase
    assert len(list(paths["backups"].glob("*.zip"))) == 5

    # Чужие фразы не создают архивов.
    count_before = len(list(paths["backups"].glob("*.zip")))
    for phrase in ("сохрани файл", "сделай копию файла", "резервный план", "какая погода"):
        assert handle(phrase, now=NOW) is None, phrase
    assert len(list(paths["backups"].glob("*.zip"))) == count_before


# ============================================================ deskhelp handle
def test_deskhelp_handle_foreign_phrases_return_none(tmp_path: Path, monkeypatch) -> None:
    _wire(tmp_path, monkeypatch)
    fake = FakeTools("Текст буфера")
    monkeypatch.setattr(tools_mod, "call", fake)
    foreign = [
        "",
        "   ",
        "привет",
        "какая погода в Москве",
        "открой блокнот",
        "что делать?",
        "расскажи про матрицу",
        "покажи заметки",
        "покажи дела",
        "сохрани файл",
        "сделай копию файла",
        "резервный план",
        "что в буфере обмена?",
        "сделай заметку из головы",
        "удали заметку про книгу",
        "посчитай два плюс два",
    ]
    for phrase in foreign:
        assert handle(phrase, now=NOW) is None, phrase
    assert handle(None, now=NOW) is None  # type: ignore[arg-type]
    assert fake.calls == []


def test_deskhelp_constants_point_into_project_root() -> None:
    from app import config as app_config

    assert BACKUP_DIR == app_config.ROOT / "backups"
    assert CONFIG_DIR == app_config.ROOT / "config"
    assert MUSIC_LIBRARY_PATH == app_config.ROOT / "music" / "library.json"
    assert QUADRANTS == (
        "Важно и срочно",
        "Важно, но не срочно",
        "Срочно, но не важно",
        "Не важно и не срочно",
    )
