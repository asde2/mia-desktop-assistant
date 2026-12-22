"""Мия 3.1: быстрая самодиагностика — «проверь себя».

Показывает версию, готовность ключа/модели, включённые возможности и
размеры личных хранилищ.  Не раскрывает секреты, не делает сетевых запросов
и не меняет данные.
"""
from __future__ import annotations

import logging
from typing import Any

from .. import APP_VERSION

log = logging.getLogger("diagnostics")

_TRIGGERS = {
    "проверь себя", "проверь мию", "диагностика", "диагностика мии",
    "диагностика системы", "проверь систему", "проверь систему мии",
    "статус мии", "покажи статус мии", "покажи статус", "как состояние системы",
    "как ты себя чувствуешь система", "проверка системы", "проверка мии",
    "проверка связи мии", "ты в порядке мия", "всё ли с тобой в порядке",
}


def _cfg_get(cfg: Any, key: str, default: Any = None) -> Any:
    if cfg is None:
        try:
            from ..config import Config

            cfg = Config.load()
        except Exception:  # noqa: BLE001
            return default
    if isinstance(cfg, dict):
        return cfg.get(key, default)
    return getattr(cfg, key, default)


def collect_counts() -> dict[str, int]:
    """Посчитать записи в личных хранилищах; ошибки не ломают диагностику."""
    counts = {"lessons": 0, "notes": 0, "tasks": 0, "diary": 0, "music": 0}
    try:
        from .learning import LessonStore

        counts["lessons"] = LessonStore().count()
    except Exception as exc:  # noqa: BLE001
        log.debug("diagnostics: lessons unavailable: %s", type(exc).__name__)
    try:
        from .notes import NotesStore

        store = NotesStore()
        counts["tasks"] = sum(
            1 for item in store.list(kind="task", limit=200) if not item.get("done")
        )
        counts["notes"] = store.count(include_done=False) - counts["tasks"]
    except Exception as exc:  # noqa: BLE001
        log.debug("diagnostics: notes unavailable: %s", type(exc).__name__)
    try:
        from .diary import DiaryStore

        counts["diary"] = len(DiaryStore().load())
    except Exception as exc:  # noqa: BLE001
        log.debug("diagnostics: diary unavailable: %s", type(exc).__name__)
    try:
        from ..music import list_compositions

        counts["music"] = len(list_compositions(limit=100))
    except Exception as exc:  # noqa: BLE001
        log.debug("diagnostics: music unavailable: %s", type(exc).__name__)
    return counts


def _key_present(cfg: Any) -> bool:
    try:
        from ..config import api_key

        return bool(api_key(cfg))
    except Exception:  # noqa: BLE001
        return False


def _flag(cfg: Any, key: str) -> str:
    return "включено" if bool(_cfg_get(cfg, key, True)) else "выключено"


def diagnose(
    cfg: Any = None,
    *,
    counts: dict[str, int] | None = None,
    key_present: bool | None = None,
) -> str:
    """Собрать короткий отчёт о состоянии Мии."""
    if cfg is None:
        try:
            from ..config import Config

            cfg = Config.load()
        except Exception:  # noqa: BLE001
            cfg = None
    if counts is None:
        counts = collect_counts()
    if key_present is None:
        key_present = _key_present(cfg)
    model = str(_cfg_get(cfg, "model", "deepseek-chat") or "deepseek-chat")
    city = str(_cfg_get(cfg, "city", "Москва") or "Москва")
    key_line = (
        f"ключ DeepSeek на месте, модель {model}"
        if key_present
        else "ключ DeepSeek не найден — чат и перевод работать не будут"
    )
    memory = (
        f"уроков {counts.get('lessons', 0)}, "
        f"заметок {counts.get('notes', 0)}, "
        f"открытых дел {counts.get('tasks', 0)}, "
        f"записей дневника {counts.get('diary', 0)}"
    )
    music = f"пьес в библиотеке {counts.get('music', 0)}"
    flags = (
        f"погода ({city}) — {_flag(cfg, 'weather_enabled')}, "
        f"перевод — {_flag(cfg, 'translate_enabled')}, "
        f"самообучение — {_flag(cfg, 'self_learning_enabled')}, "
        f"дневник — {_flag(cfg, 'diary_enabled')}"
    )
    return (
        f"Диагностика Мии {APP_VERSION}: система дышит и готова помогать.\n"
        f"Ядро: {key_line}.\n"
        f"Память: {memory}.\n"
        f"Музыка: {music}.\n"
        f"Возможности: {flags}."
    )


def handle(text: str, *, now: Any = None, cfg: Any = None) -> str | None:
    """Локальный ответ на «проверь себя»/«диагностика»."""
    try:
        raw = " ".join(str(text or "").casefold().replace("ё", "е").split())
        cleaned = raw.strip(" ?!.,;:—-")
        if cleaned not in _TRIGGERS:
            return None
        return diagnose(cfg)
    except Exception as exc:  # noqa: BLE001
        log.debug("diagnostics handle failed: %s", type(exc).__name__)
        return "Диагностика сейчас недоступна, но я на связи."


__all__ = ["collect_counts", "diagnose", "handle"]
