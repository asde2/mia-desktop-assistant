"""Мия 3.1: самодиагностика «проверь себя»."""
from __future__ import annotations

from types import SimpleNamespace

from app.brain import diagnostics


def _cfg(**overrides):
    values = dict(
        model="deepseek-chat", city="Казань", weather_enabled=True,
        translate_enabled=True, self_learning_enabled=True, diary_enabled=True,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def test_diagnose_healthy_and_counts() -> None:
    text = diagnostics.diagnose(
        _cfg(),
        counts={"lessons": 2, "notes": 3, "tasks": 4, "diary": 5, "music": 6},
        key_present=True,
    )
    assert text.startswith("Диагностика Мии 4.4:")
    assert "ключ DeepSeek на месте, модель deepseek-chat" in text
    assert "уроков 2" in text and "заметок 3" in text
    assert "открытых дел 4" in text and "записей дневника 5" in text
    assert "пьес в библиотеке 6" in text
    assert "погода (Казань) — включено" in text
    assert "перевод — включено" in text
    assert "самообучение — включено" in text
    assert "дневник — включено" in text


def test_diagnose_missing_key_and_disabled_features() -> None:
    text = diagnostics.diagnose(
        _cfg(weather_enabled=False, translate_enabled=False, self_learning_enabled=False,
             diary_enabled=False, city="Сочи"),
        counts={}, key_present=False,
    )
    assert "ключ DeepSeek не найден" in text and "чат и перевод работать не будут" in text
    assert "погода (Сочи) — выключено" in text
    assert "перевод — выключено" in text
    assert "самообучение — выключено" in text
    assert "дневник — выключено" in text
    assert "уроков 0" in text and "пьес в библиотеке 0" in text


def test_handle_triggers_and_ignores_other_phrases(monkeypatch) -> None:
    monkeypatch.setattr(diagnostics, "collect_counts", lambda: {
        "lessons": 1, "notes": 0, "tasks": 0, "diary": 1, "music": 1,
    })
    monkeypatch.setattr(diagnostics, "_key_present", lambda cfg: True)
    cfg = _cfg()
    for phrase in ("Проверь себя!", "диагностика", "Диагностика Мии", "проверь систему", "статус Мии"):
        reply = diagnostics.handle(phrase, cfg=cfg)
        assert reply and "Диагностика Мии 4.4" in reply
    assert diagnostics.handle("расскажи шутку", cfg=cfg) is None
    assert diagnostics.handle("как дела", cfg=cfg) is None


def test_handle_failure_is_graceful(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(diagnostics, "diagnose", boom)
    assert "на связи" in diagnostics.handle("проверь себя", cfg=_cfg())


def test_collect_counts_never_raises_on_broken_stores(monkeypatch) -> None:
    from app.brain import learning, notes, diary as diary_mod

    class Broken:
        def __init__(self, *a, **k):
            raise RuntimeError("broken")

    monkeypatch.setattr(learning, "LessonStore", Broken)
    monkeypatch.setattr(notes, "NotesStore", Broken)
    monkeypatch.setattr(diary_mod, "DiaryStore", Broken)
    counts = diagnostics.collect_counts()
    assert set(counts) == {"lessons", "notes", "tasks", "diary", "music"}
    assert all(isinstance(v, int) for v in counts.values())
