"""Мия 3.0: заметки и дела — лёгкое хранилище ``config/notes.json``.

Заметка (``kind="note"``) — короткая мысль, идея или список покупок;
дело (``kind="task"``) — то, что можно выполнить и отметить галочкой.
Оба вида живут в одном JSON-файле и переживают перезапуск приложения.

Хранилище устойчиво к повреждённому файлу (битый JSON читается как пустой
список и заменяется при следующей записи), пишет файл атомарно (временный
файл в той же папке + ``os.replace``), ограничивает размер (по умолчанию
200 записей) и не плодит дубли активных записей с одинаковым текстом.

Формат файла::

    {"version": 1, "notes": [
        {"id": "...", "text": "...", "kind": "note|task", "done": false,
         "priority": "low|normal|high", "created": 1700000000.0,
         "updated": 1700000000.0, "done_at": null, "due": "2026-12-31"}
    ]}

Для чтения принимается также голый список записей или ключ ``items``.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from ..config import ROOT

log = logging.getLogger("notes")

NOTES_PATH = ROOT / "config" / "notes.json"
MAX_NOTES = 200
MAX_NOTE_TEXT = 300

KINDS = ("note", "task")
PRIORITIES = ("low", "normal", "high")

PathLike = str | os.PathLike | None
NowFn = Callable[[], float] | None

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)

_KIND_ALIASES = {
    "note": "note", "notes": "note", "заметка": "note", "заметки": "note",
    "заметку": "note", "заметок": "note", "заметочка": "note",
    "task": "task", "tasks": "task", "todo": "task", "reminder": "task",
    "дело": "task", "дела": "task", "дел": "task", "задача": "task",
    "задачи": "task", "задачу": "task", "задач": "task", "напоминание": "task",
}
_PRIORITY_ALIASES = {
    "low": "low", "низкий": "low", "низкая": "low", "низкое": "low",
    "неважный": "low", "неважно": "low", "потом": "low",
    "normal": "normal", "medium": "normal", "обычный": "normal",
    "обычная": "normal", "обычное": "normal", "средний": "normal",
    "средняя": "normal", "нормальный": "normal", "нормально": "normal",
    "high": "high", "высокий": "high", "высокая": "high", "высокое": "high",
    "важный": "high", "важно": "high", "срочный": "high", "срочно": "high",
}
_PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}
_ALL_KIND_LABELS = frozenset({"all", "any", "все", "любые", "любой", "*"})


# ------------------------------------------------------------------- helpers
def _clean_text(value: Any, limit: int = MAX_NOTE_TEXT) -> str:
    """Однострочный текст без управляющих символов, не длиннее ``limit``."""
    text = str(value or "").replace("\x00", " ")
    text = _CTRL_RE.sub(" ", text)
    text = _SPACE_RE.sub(" ", text).strip()
    return text[:limit].strip()


def _label(value: Any) -> str:
    """Нормализованная метка (kind/priority) для сравнения и алиасов."""
    return str(value or "").strip().strip(".,!?:;").strip().casefold().replace("ё", "е")


def _norm(value: Any) -> str:
    """Нормализованный текст для поиска/дедупликации: слова через пробел."""
    text = str(value or "").casefold().replace("ё", "е")
    return " ".join(_WORD_RE.findall(text))


def _dedupe_key(text: Any) -> str:
    cleaned = _clean_text(text)
    return _norm(cleaned) or cleaned.casefold()


def _clean_kind(kind: Any, default: str = "note") -> str:
    return _KIND_ALIASES.get(_label(kind), default)


def _clean_priority(priority: Any, default: str = "normal") -> str:
    return _PRIORITY_ALIASES.get(_label(priority), default)


def _clean_due(due: Any) -> str | None:
    """Вернуть срок в формате ``YYYY-MM-DD`` или ``None``, если он не задан/неверен."""
    if due is None:
        return None
    if isinstance(due, datetime):
        return due.date().isoformat()
    if isinstance(due, date):
        return due.isoformat()
    raw = str(due).strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "да", "done", "готово", "выполнено"}
    return bool(value)


def _maybe_float(value: Any) -> float:
    try:
        number = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _clean_limit(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, number)


def _new_id(seen: set[str] | None = None) -> str:
    for _ in range(64):
        candidate = uuid.uuid4().hex[:12]
        if seen is None or candidate not in seen:
            return candidate
    return uuid.uuid4().hex[:20]


def _filter_kind(kind: Any) -> str | None:
    """Фильтр по типу: ``None`` — все, ``""`` — неизвестный тип (ничего не найдётся)."""
    if kind is None:
        return None
    raw = _label(kind)
    if not raw or raw in _ALL_KIND_LABELS:
        return None
    return _KIND_ALIASES.get(raw, "")


def _make_matcher(query: Any) -> Callable[[str], bool] | None:
    """Вернуть функцию проверки текста по запросу (``None`` — запрос пустой).

    Совпадение — подстрока нормализованного текста (регистр, «ё/е» и знаки
    препинания не важны).  Для запроса из нескольких слов достаточно, чтобы
    каждое слово встретилось в тексте в любом порядке.
    """
    raw = str(query or "").strip()
    if not raw:
        return None
    q_norm = _norm(raw)
    if q_norm:
        q_tokens = q_norm.split()

        def match_norm(text: str) -> bool:
            value = _norm(text)
            if not value:
                return False
            if q_norm in value:
                return True
            if len(q_tokens) > 1:
                return all(token in value for token in q_tokens)
            return False

        return match_norm
    needle = _clean_text(raw, 200).casefold()
    if not needle:
        return None

    def match_raw(text: str) -> bool:
        return needle in str(text or "").casefold()

    return match_raw


def _sort_key(pair: tuple[int, dict]) -> tuple[int, int, float, float, int]:
    """Порядок выдачи: открытые дела по приоритету, затем заметки, затем выполненные."""
    index, item = pair
    done = bool(item.get("done"))
    created = _maybe_float(item.get("created"))
    updated = _maybe_float(item.get("updated"))
    if done:
        done_at = _maybe_float(item.get("done_at"))
        return (2, 0, -done_at, -created, -index)
    if item.get("kind") == "task":
        rank = _PRIORITY_RANK.get(str(item.get("priority") or "normal"), 1)
        return (0, rank, -created, -updated, -index)
    return (1, 0, -created, -updated, -index)


def _filter_sort_items(
    items: list[dict],
    *,
    kind: Any = None,
    include_done: bool = False,
    query: Any = "",
) -> list[dict]:
    kind_filter = _filter_kind(kind)
    if kind_filter == "":
        return []
    matcher = _make_matcher(query)
    picked: list[tuple[int, dict]] = []
    for index, item in enumerate(items):
        if kind_filter is not None and item.get("kind") != kind_filter:
            continue
        if not include_done and item.get("done"):
            continue
        if matcher is not None and not matcher(str(item.get("text") or "")):
            continue
        picked.append((index, item))
    picked.sort(key=_sort_key)
    return [dict(item) for _, item in picked]


def _trim_items(items: list[dict], limit: int) -> list[dict]:
    """Оставить не больше ``limit`` записей: сначала вытесняются выполненные, затем старые."""
    overflow = len(items) - limit
    if overflow <= 0:
        return list(items)
    ranked = sorted(
        range(len(items)),
        key=lambda i: (
            0 if items[i].get("done") else 1,
            _maybe_float(items[i].get("created")),
            i,
        ),
    )
    drop = set(ranked[:overflow])
    return [item for index, item in enumerate(items) if index not in drop]


def _mark_done(items: list[dict], index: int, now: float) -> dict:
    updated = dict(items[index])
    updated["done"] = True
    updated["done_at"] = now
    updated["updated"] = now
    items[index] = updated
    return updated


def _clean_items(items: list[Any]) -> list[dict]:
    """Привести прочитанные из файла записи к каноническому виду."""
    out: list[dict] = []
    seen_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        text = _clean_text(item.get("text"))
        if not text:
            continue
        raw_id = _clean_text(item.get("id"), 40)
        entry_id = raw_id if raw_id and raw_id not in seen_ids else _new_id(seen_ids)
        seen_ids.add(entry_id)
        done = _as_bool(item.get("done"))
        created = _maybe_float(item.get("created"))
        if created <= 0:
            created = _maybe_float(item.get("updated"))
        if created <= 0:
            created = _maybe_float(item.get("ts"))
        updated = _maybe_float(item.get("updated"))
        if updated <= 0:
            updated = created
        done_at: float | None = None
        if done:
            done_at = _maybe_float(item.get("done_at"))
            if done_at <= 0:
                done_at = updated or created
        out.append(
            {
                "id": entry_id,
                "text": text,
                "kind": _clean_kind(item.get("kind")),
                "done": done,
                "priority": _clean_priority(item.get("priority")),
                "created": created,
                "updated": updated,
                "done_at": done_at,
                "due": _clean_due(item.get("due")),
            }
        )
    return out


def _details(item: dict) -> str:
    parts: list[str] = []
    priority = item.get("priority")
    if priority == "high":
        parts.append("высокий приоритет")
    elif priority == "low":
        parts.append("низкий приоритет")
    due = item.get("due")
    if due:
        parts.append(f"срок {due}")
    return f" ({', '.join(parts)})" if parts else ""


def _empty_message(kind: Any, query: Any) -> str:
    query_text = _clean_text(query, 80)
    if query_text:
        return f"По запросу «{query_text}» ничего не найдено."
    kind_filter = _filter_kind(kind)
    if kind_filter == "note":
        return "Заметок пока нет"
    if kind_filter == "task":
        return "Открытых дел нет"
    if kind_filter == "":
        return "Ничего не найдено."
    return "Заметок пока нет. Открытых дел нет."


# --------------------------------------------------------------- path locks
# Один RLock на файл: даже разные экземпляры NotesStore на одном пути не
# потеряют обновления при одновременной записи из нескольких потоков.
_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}


def _lock_for(target: Path) -> threading.RLock:
    try:
        key = os.path.normcase(os.path.abspath(str(target)))
    except OSError:
        key = str(target)
    with _LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


# --------------------------------------------------------------------- store
class NotesStore:
    """Потокобезопасное хранилище заметок и дел (атомарная запись JSON)."""

    def __init__(
        self,
        path: PathLike = None,
        now_fn: NowFn = None,
        *,
        max_notes: int = MAX_NOTES,
    ) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now = now_fn or time.time
        try:
            self.max_notes = max(1, int(max_notes))
        except (TypeError, ValueError):
            self.max_notes = MAX_NOTES

    @property
    def path(self) -> Path:
        """Путь к файлу: явный ``path`` или актуальный ``notes.NOTES_PATH``."""
        if self._explicit_path is not None:
            return self._explicit_path
        return Path(NOTES_PATH)

    # -- низкоуровневый ввод/вывод (вызывать под _lock_for(path)) -----------
    def _read_locked(self, target: Path) -> list[dict]:
        try:
            raw = target.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.warning("cannot read notes file: %s", exc.__class__.__name__)
            return []
        if not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            log.warning("notes file is not valid JSON; ignoring it")
            return []
        if isinstance(data, dict):
            items = data.get("notes")
            if items is None:
                items = data.get("items")
        elif isinstance(data, list):
            items = data
        else:
            items = None
        if not isinstance(items, list):
            return []
        return _clean_items(items)

    def _write_locked(self, target: Path, items: list[dict]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "notes": items}, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    # -- публичный API ------------------------------------------------------
    def load(self) -> list[dict]:
        """Все записи в порядке добавления (копии словарей)."""
        target = self.path
        with _lock_for(target):
            return [dict(item) for item in self._read_locked(target)]

    def count(self, include_done: bool = True) -> int:
        """Число записей; при ``include_done=False`` выполненные не считаются."""
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
        if include_done:
            return len(items)
        return sum(1 for item in items if not item.get("done"))

    def add(
        self,
        text: Any,
        kind: Any = "note",
        priority: Any = "normal",
        due: Any = None,
    ) -> tuple[dict | None, bool]:
        """Добавить заметку или дело.  Возвращает ``(entry, created)``.

        Пустой текст после очистки → ``(None, False)``.  Если среди активных
        (``done=False``) уже есть запись с тем же нормализованным текстом,
        возвращается она же и ``created=False`` (без записи на диск).
        """
        cleaned = _clean_text(text)
        if not cleaned:
            return None, False
        entry_kind = _clean_kind(kind)
        entry_priority = _clean_priority(priority)
        entry_due = _clean_due(due)
        key = _dedupe_key(cleaned)
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            for existing in items:
                if existing.get("done"):
                    continue
                if _dedupe_key(existing.get("text", "")) == key:
                    return dict(existing), False
            now = _maybe_float(self._now())
            ids = {item.get("id") for item in items}
            entry = {
                "id": _new_id(ids),
                "text": cleaned,
                "kind": entry_kind,
                "done": False,
                "priority": entry_priority,
                "created": now,
                "updated": now,
                "done_at": None,
                "due": entry_due,
            }
            items.append(entry)
            if len(items) > self.max_notes:
                items = _trim_items(items, self.max_notes)
            self._write_locked(target, items)
            return dict(entry), True

    def list(
        self,
        kind: Any = None,
        include_done: bool = False,
        query: Any = "",
        limit: Any = 20,
    ) -> list[dict]:
        """Отфильтрованный и отсортированный список записей.

        Сортировка: открытые дела high→normal→low (внутри приоритета новые
        выше), затем заметки (новые выше), затем выполненные (недавно
        выполненные выше).  ``kind``: ``"task"``, ``"note"`` или ``None`` (все).
        """
        limit_int = _clean_limit(limit, 20)
        if limit_int <= 0:
            return []
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
        chosen = _filter_sort_items(
            items, kind=kind, include_done=include_done, query=query
        )
        return chosen[:limit_int]

    def complete(self, id_or_query: Any) -> dict | None:
        """Отметить запись выполненной по id или по тексту.

        Сначала ищется точное совпадение id (повторный вызов для уже
        выполненной записи идемпотентен — возвращает её без изменений).
        Затем среди открытых записей: точное совпадение текста, иначе
        единственное вхождение подстроки.  Неоднозначный или пустой запрос
        → ``None`` (ничего не меняется).
        """
        query = _clean_text(id_or_query, MAX_NOTE_TEXT)
        if not query:
            return None
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            index: int | None = None
            for idx, item in enumerate(items):
                if item.get("id") == query:
                    index = idx
                    break
            if index is not None:
                current = items[index]
                if current.get("done"):
                    return dict(current)
                now = _maybe_float(self._now())
                updated = _mark_done(items, index, now)
                self._write_locked(target, items)
                return dict(updated)
            active = [(idx, item) for idx, item in enumerate(items) if not item.get("done")]
            q_norm = _norm(query)
            if q_norm:
                exact = [(idx, item) for idx, item in active if _norm(item.get("text", "")) == q_norm]
                if len(exact) > 1:
                    return None
                if len(exact) == 1:
                    index = exact[0][0]
                else:
                    matcher = _make_matcher(query)
                    matches = [
                        (idx, item)
                        for idx, item in active
                        if matcher is not None and matcher(str(item.get("text") or ""))
                    ]
                    if len(matches) != 1:
                        return None
                    index = matches[0][0]
            else:
                matcher = _make_matcher(query)
                matches = [
                    (idx, item)
                    for idx, item in active
                    if matcher is not None and matcher(str(item.get("text") or ""))
                ]
                if len(matches) != 1:
                    return None
                index = matches[0][0]
            now = _maybe_float(self._now())
            updated = _mark_done(items, index, now)
            self._write_locked(target, items)
            return dict(updated)

    def remove(self, id_or_query: Any) -> int:
        """Удалить записи по точному id или по подстроке текста.  Вернуть число удалённых."""
        query = _clean_text(id_or_query, MAX_NOTE_TEXT)
        if not query:
            return 0
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            if any(item.get("id") == query for item in items):
                kept = [item for item in items if item.get("id") != query]
            else:
                matcher = _make_matcher(query)
                if matcher is None:
                    return 0
                kept = [
                    item
                    for item in items
                    if not matcher(str(item.get("text") or ""))
                ]
            removed = len(items) - len(kept)
            if removed:
                self._write_locked(target, kept)
            return removed

    def clear(self, include_done: bool = True) -> int:
        """Очистить всё (``include_done=True``) или только выполненные записи."""
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            if include_done:
                kept: list[dict] = []
            else:
                kept = [item for item in items if not item.get("done")]
            removed = len(items) - len(kept)
            if removed:
                self._write_locked(target, kept)
            return removed

    def pending_tasks(self, limit: Any = 10) -> list[dict]:
        """Открытые дела: приоритет high→normal→low, внутри — новые выше."""
        return self.list(kind="task", include_done=False, limit=limit)

    def recent_notes(self, limit: Any = 5) -> list[dict]:
        """Последние заметки (новые выше)."""
        return self.list(kind="note", include_done=False, limit=limit)

    def format_list(
        self,
        kind: Any = None,
        include_done: bool = False,
        query: Any = "",
        limit: Any = 12,
    ) -> str:
        """Готовый русский текст для пользователя: дела с ☐/☑ и заметки блоком."""
        limit_int = _clean_limit(limit, 12)
        if limit_int <= 0:
            return ""
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
        matched = _filter_sort_items(
            items, kind=kind, include_done=include_done, query=query
        )
        if not matched:
            return _empty_message(kind, query)
        shown = matched[:limit_int]
        tasks = [item for item in shown if item.get("kind") == "task"]
        notes = [item for item in shown if item.get("kind") != "task"]
        lines: list[str] = []
        if tasks:
            lines.append("Дела:")
            for item in tasks:
                box = "☑" if item.get("done") else "☐"
                lines.append(f"{box} {item.get('text', '')}{_details(item)}")
        if notes:
            lines.append("Заметки:")
            for item in notes:
                mark = "✓" if item.get("done") else "•"
                lines.append(f"{mark} {item.get('text', '')}{_details(item)}")
        remaining = len(matched) - len(shown)
        if remaining > 0:
            lines.append(f"…и ещё {remaining}.")
        return "\n".join(lines)


__all__ = [
    "KINDS",
    "MAX_NOTES",
    "MAX_NOTE_TEXT",
    "NOTES_PATH",
    "NotesStore",
    "PRIORITIES",
]
