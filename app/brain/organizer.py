"""Мия 3.1: органайзер — покупки, пятничная разборка, недельный штаб и экспорт.

Четыре бытовых навыка, которые работают локально и детерминированно:

* **Список покупок** (``ShoppingStore``, ``config/shopping.json``) — добавить
  перечисление («молоко и хлеб»), показать, отметить купленное, убрать
  купленное или отдельную позицию.
* **Пятничная разборка** — открытые дела из заметок старше N дней (по
  умолчанию 14): возраст, приоритет/срок и вопрос «оставить, разбить на шаги
  или отпустить?».  Ничего не изменяет и не удаляет.
* **Недельный штаб** — открытые дела из заметок, разложенные по сроку:
  «Просрочено», «Сегодня», «Завтра», «На этой неделе», «Позже», «Без срока».
* **Экспорт в Markdown** — заметки/дела, дневник, уроки или всё вместе в
  уникальные файлы ``exports/*.md`` (атомарная запись, без перезаписи).

Публичная точка входа для fastpath/инструментов — ``handle(text, *, now=None,
cfg=None) -> str | None``: короткий русский ответ или ``None``, если фраза не
наша.  Пользовательский текст не логируется, наружу исключения не выходят.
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
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from ..config import ROOT

log = logging.getLogger("organizer")

SHOPPING_PATH = ROOT / "config" / "shopping.json"
EXPORT_DIR = ROOT / "exports"

MAX_SHOPPING = 100
MAX_ITEM_TEXT = 200
STALE_DAYS = 14
STALE_LIMIT = 8
WEEK_GROUPS = (
    "Просрочено",
    "Сегодня",
    "Завтра",
    "На этой неделе",
    "Позже",
    "Без срока",
)
EXPORT_KINDS = ("notes", "diary", "lessons", "all")

PathLike = str | os.PathLike | None

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}
_PRIORITY_LABEL = {"high": "высокий", "normal": "обычный", "low": "низкий"}
_RU_ENDINGS = tuple(
    sorted(
        {
            "иями", "ями", "ами", "его", "ого", "ому", "ему", "ыми", "ими",
            "ешь", "ишь", "ете", "ите", "ется", "ются", "ая", "яя", "ое", "ее",
            "ые", "ие", "ый", "ий", "ой", "ей", "ую", "юю", "ов", "ев",
            "ам", "ям", "ах", "ях", "ом", "ем", "ут", "ют", "ат", "ят", "ет",
            "ит", "ла", "ло", "ли", "ть", "ся", "сь", "а", "я", "о", "е", "у",
            "ю", "ы", "и", "ь", "й",
        },
        key=len,
        reverse=True,
    )
)
_LESSON_KIND_LABEL = {
    "preference": "предпочтение",
    "workflow": "приём",
    "feedback": "исправление",
    "fact": "факт",
}
_LESSON_SOURCE_LABEL = {"user": "пользователь", "auto": "сама"}


# ------------------------------------------------------------------- helpers
def _clean_text(value: Any, limit: int = 300) -> str:
    """Однострочный текст без управляющих символов, не длиннее ``limit``."""
    text = str(value or "").replace("\x00", " ")
    text = _CTRL_RE.sub(" ", text)
    text = _SPACE_RE.sub(" ", text).strip()
    return text[:limit].strip()


def _norm(value: Any) -> str:
    """Нормализованный текст (регистр, «ё/е», пунктуация, пробелы)."""
    text = str(value or "").casefold().replace("ё", "е")
    return " ".join(_WORD_RE.findall(text))


def _dedupe_key(text: Any) -> str:
    cleaned = _clean_text(text)
    return _norm(cleaned) or cleaned.casefold()


def _maybe_float(value: Any) -> float:
    try:
        number = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "да", "done", "готово", "куплено"}
    return bool(value)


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


def _as_now(now: Any = None) -> datetime:
    """Naive local datetime из аргумента ``now`` (для детерминированных тестов)."""
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        dt = now
    elif isinstance(now, date):
        dt = datetime(now.year, now.month, now.day)
    elif isinstance(now, (int, float)):
        try:
            dt = datetime.fromtimestamp(float(now))
        except (OverflowError, OSError, ValueError):
            return datetime.now()
    else:
        try:
            dt = datetime.fromisoformat(str(now).strip())
        except (TypeError, ValueError):
            return datetime.now()
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt


def _plural(number: int, one: str, few: str, many: str) -> str:
    n = abs(int(number))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _priority_rank(priority: Any) -> int:
    return _PRIORITY_RANK.get(str(priority or "normal").strip().casefold(), 1)


def _make_matcher(query: Any) -> Callable[[str], bool] | None:
    """Функция проверки текста по запросу; ``None`` — пустой запрос.

    Совпадение — подстрока нормализованного текста; для запроса из нескольких
    слов достаточно, чтобы каждое слово встречалось в тексте.
    """
    raw = str(query or "").strip()
    if not raw:
        return None
    q_norm = _norm(raw)
    if not q_norm:
        needle = _clean_text(raw, MAX_ITEM_TEXT).casefold()
        if not needle:
            return None

        def match_raw(text: str) -> bool:
            return needle in str(text or "").casefold()

        return match_raw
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


def _shopping_match(query: Any, text: Any) -> bool:
    """Совпадение для покупок: подстрока/слова + лёгкий учёт русских окончаний.

    «молоко» находит и «молоко», и «2 литра молока»; «яблоки» — «яблоко».
    """
    matcher = _make_matcher(query)
    if matcher is None:
        return False
    value = str(text or "")
    if matcher(value):
        return True
    tokens = _norm(query).split()
    if len(tokens) != 1 or len(tokens[0]) < 5:
        return False
    token = tokens[0]
    norm_value = _norm(value)
    if not norm_value:
        return False
    for ending in _RU_ENDINGS:
        if token.endswith(ending) and len(token) - len(ending) >= 4:
            return token[: -len(ending)] in norm_value
    return False


def _lock_for(target: Path) -> threading.RLock:
    """Один RLock на путь файла: сериализует даже разные экземпляры хранилища."""
    with _LOCKS_GUARD:
        try:
            key = os.path.normcase(os.path.abspath(str(target)))
        except OSError:
            key = str(target)
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}


# ------------------------------------------------------------- shopping store
def _trim_shopping(items: list[dict], limit: int) -> list[dict]:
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


def _clean_shopping_items(raw_items: list[Any]) -> list[dict]:
    out: list[dict] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        text = _clean_text(item.get("text"), MAX_ITEM_TEXT)
        if not text:
            continue
        raw_id = _clean_text(item.get("id"), 40)
        entry_id = raw_id if raw_id and raw_id not in seen_ids else _new_id(seen_ids)
        seen_ids.add(entry_id)
        done = _as_bool(item.get("done"))
        created = _maybe_float(item.get("created") or item.get("ts"))
        done_at: float | None = None
        if done:
            done_at = _maybe_float(item.get("done_at"))
            if done_at <= 0:
                done_at = created
        out.append(
            {
                "id": entry_id,
                "text": text,
                "done": done,
                "created": created,
                "done_at": done_at,
            }
        )
    return out


class ShoppingStore:
    """Потокобезопасный список покупок: атомарная запись JSON, tolerant-чтение."""

    def __init__(
        self,
        path: PathLike = None,
        now_fn: Callable[[], float] | None = None,
        *,
        max_items: int = MAX_SHOPPING,
    ) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now = now_fn or time.time
        try:
            self.max_items = max(1, int(max_items))
        except (TypeError, ValueError):
            self.max_items = MAX_SHOPPING

    @property
    def path(self) -> Path:
        """Явный путь или актуальный ``organizer.SHOPPING_PATH``."""
        if self._explicit_path is not None:
            return self._explicit_path
        return Path(SHOPPING_PATH)

    def _read_locked(self, target: Path) -> list[dict]:
        try:
            raw = target.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.warning("cannot read shopping file: %s", exc.__class__.__name__)
            return []
        if not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            log.warning("shopping file is not valid JSON; ignoring it")
            return []
        if isinstance(data, dict):
            items = data.get("items")
            if items is None:
                items = data.get("shopping")
            if items is None:
                items = data.get("notes")
        elif isinstance(data, list):
            items = data
        else:
            items = None
        if not isinstance(items, list):
            return []
        return _clean_shopping_items(items)

    def _write_locked(self, target: Path, items: list[dict]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "items": items}, ensure_ascii=False, indent=2)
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

    def load(self) -> list[dict]:
        """Все покупки в порядке добавления (копии словарей)."""
        target = self.path
        with _lock_for(target):
            return [dict(item) for item in self._read_locked(target)]

    def count(self, include_done: bool = True) -> int:
        """Число позиций; ``include_done=False`` считает только активные."""
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
        if include_done:
            return len(items)
        return sum(1 for item in items if not item.get("done"))

    def add(self, text: Any) -> tuple[dict | None, bool]:
        """Добавить позицию.  Активный дубль возвращается с ``created=False``."""
        cleaned = _clean_text(text, MAX_ITEM_TEXT)
        if not cleaned:
            return None, False
        key = _dedupe_key(cleaned)
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            for existing in items:
                if existing.get("done"):
                    continue
                if _dedupe_key(existing.get("text", "")) == key:
                    return dict(existing), False
            entry = {
                "id": _new_id({item.get("id") for item in items}),
                "text": cleaned,
                "done": False,
                "created": _maybe_float(self._now()),
                "done_at": None,
            }
            items.append(entry)
            if len(items) > self.max_items:
                items = _trim_shopping(items, self.max_items)
            self._write_locked(target, items)
            return dict(entry), True

    def list(
        self,
        include_done: bool = False,
        query: Any = "",
        limit: Any = None,
    ) -> list[dict]:
        """Активные (и при желании купленные) позиции; активные всегда выше."""
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
        raw_query = str(query or "").strip()
        active: list[dict] = []
        done: list[dict] = []
        for item in items:
            if not include_done and item.get("done"):
                continue
            if raw_query and not _shopping_match(raw_query, item.get("text")):
                continue
            (done if item.get("done") else active).append(dict(item))
        result = active + done if include_done else active
        if limit is not None:
            result = result[: _clean_limit(limit, 0)]
        return result

    def mark_done(self, query: Any) -> list[dict]:
        """Пометить купленными все активные позиции по подстроке (или id)."""
        raw = _clean_text(query, MAX_ITEM_TEXT)
        if not raw:
            return []
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            id_hits = [
                index
                for index, item in enumerate(items)
                if not item.get("done") and item.get("id") == raw
            ]
            if id_hits:
                indices = id_hits
            else:
                indices = [
                    index
                    for index, item in enumerate(items)
                    if not item.get("done") and _shopping_match(raw, item.get("text"))
                ]
            if not indices:
                return []
            now = _maybe_float(self._now())
            updated: list[dict] = []
            for index in indices:
                changed = dict(items[index])
                changed["done"] = True
                changed["done_at"] = now
                items[index] = changed
                updated.append(dict(changed))
            self._write_locked(target, items)
            return updated

    def remove_done(self) -> int:
        """Убрать купленные позиции; вернуть число удалённых."""
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            kept = [item for item in items if not item.get("done")]
            removed = len(items) - len(kept)
            if removed:
                self._write_locked(target, kept)
            return removed

    def remove(self, query: Any) -> list[dict]:
        """Удалить позиции по точному id или по подстроке; вернуть удалённые."""
        raw = _clean_text(query, MAX_ITEM_TEXT)
        if not raw:
            return []
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            if any(item.get("id") == raw for item in items):
                removed = [item for item in items if item.get("id") == raw]
                kept = [item for item in items if item.get("id") != raw]
            else:
                removed = [
                    item for item in items if _shopping_match(raw, item.get("text"))
                ]
                kept = [
                    item for item in items if not _shopping_match(raw, item.get("text"))
                ]
            if removed:
                self._write_locked(target, kept)
            return [dict(item) for item in removed]

    def clear(self) -> int:
        """Очистить список покупок целиком; вернуть число удалённых."""
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            if items:
                self._write_locked(target, [])
            return len(items)

    def format_list(self, include_done: bool = False) -> str:
        """Русский список: «В списке покупок:\\n☐ молоко…» или «Список покупок пуст.»."""
        items = self.list(include_done=include_done)
        if not items:
            return "Список покупок пуст."
        lines = ["В списке покупок:"]
        for item in items:
            box = "☑" if item.get("done") else "☐"
            lines.append(f"{box} {item.get('text', '')}")
        return "\n".join(lines)


# ---------------------------------------------------- shopping text commands
_POLITE_PREFIX_RE = re.compile(
    r"^\s*(?:пожалуйста|будь\s+добр[а]?|спасибо)[\s,:-]+", re.IGNORECASE
)
_POLITE_SUFFIX_RE = re.compile(
    r"[\s,:-]+(?:пожалуйста|будь\s+добр[а]?|спасибо)[\s.!?…]*$", re.IGNORECASE
)
_WAKE_PREFIX_RE = re.compile(r"^(?:мия|миа|кити|deepseek)[\s,!.:;—–-]+", re.IGNORECASE)
_STANDALONE_AND_RE = re.compile(r"(?<!\S)и(?!\S)", re.IGNORECASE)
_LIST_SPLIT_RE = re.compile(r"\s*[,;]\s*")
_ITEM_LEAD_RE = re.compile(
    r"^(?:(?:из\s+списка\s+покупок|из\s+покупок|в\s+списке\s+покупок|в\s+покупках|"
    r"позицию|пункт|товар)\s+)+",
    re.IGNORECASE,
)
_ITEM_TAIL_RE = re.compile(
    r"\s+(?:из\s+списка\s+покупок|из\s+покупок)$", re.IGNORECASE
)
_LEAD_ECHE_RE = re.compile(r"^ещ[её]\s+", re.IGNORECASE)

_SHOPPING_ADD_RE = re.compile(
    r"^(?:добавь|добавьте|добавить|запиши|запишите|записать|внеси|внесите|внести|"
    r"положи|положите|положить)\s+"
    r"(?:(?:мне|пожалуйста)\s+)?"
    r"(?:(?:в|во|к)\s+)?"
    r"(?:мой\s+)?(?:список\s+покупок|покупки|покупок|покупку)\b"
    r"[\s:,—–-]*(?P<rest>.*)$",
    re.IGNORECASE,
)

_SHOPPING_SHOW_RES = (
    re.compile(
        r"^(?:покажи|покажите|показать|выведи|выведите|дай|дайте|напомни)\s+"
        r"(?:мне\s+)?(?:мой\s+)?(?:список\s+покупок|покупки|что\s+купить|"
        r"что\s+надо\s+купить|что\s+нужно\s+купить)$"
    ),
    re.compile(r"^(?:мой\s+)?список\s+покупок$"),
    re.compile(
        r"^что\s+(?:мне\s+)?(?:ещё\s+|еще\s+|нужно\s+|надо\s+|осталось\s+)*"
        r"(?:купить|покупать)(?:\s+в\s+магазине)?$"
    ),
    re.compile(r"^что\s+(?:у\s+меня\s+)?в\s+(?:списке\s+покупок|покупках)$"),
    re.compile(r"^(?:покупки|список\s+покупок)$"),
)

_SHOPPING_BOUGHT_RE = re.compile(
    r"^(?:(?:я|мы)\s+)?(?:уже\s+)?"
    r"(?:купил|купила|купили|приобр[её]л|приобр[её]ла|приобрели)\b"
    r"(?:\s+(?:уже|в\s+магазине|все|всё))?"
    r"[\s:,—–-]*(?P<rest>.*)$",
    re.IGNORECASE,
)
_SHOPPING_MARK_RE = re.compile(
    r"^(?:отметь|отметьте|отметить|пометь|пометьте|пометить|зачеркни|зачеркните|"
    r"зачеркнуть|вычеркни|вычеркните|вычеркнуть)\s+"
    r"(?:(?:как|же|уже)\s+)*"
    r"(?:купленн\w*|выполненн\w*|готов\w*|сделанн\w*|приобретенн\w*)?"
    r"[\s:,—–-]*(?P<rest>.*)$",
    re.IGNORECASE,
)

_SHOPPING_REMOVE_DONE_RES = (
    re.compile(
        r"^(?:убери|уберите|убрать|удали|удалите|удалить|очисти|очистите|очистить)\s+"
        r"(?:(?:из\s+)?(?:списка\s+покупок|покупок)\s+)?"
        r"(?:все\s+|всё\s+)?купленн\w*"
        r"(?:\s+(?:покупки|товары|позиции|пункты))?"
        r"(?:\s+из\s+(?:списка\s+покупок|покупок))?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:очисти|очистите|очистить|убери|уберите|убрать|удали|удалите|удалить)\s+"
        r"(?:список(?:\s+покупок)?|покупки)\s+от\s+(?:всего\s+)?купленн\w*$",
        re.IGNORECASE,
    ),
)

_SHOPPING_REMOVE_ITEM_RES = (
    re.compile(
        r"^(?:удали|удалите|удалить|убери|уберите|убрать)\s+"
        r"(?P<rest>.+?)\s+из\s+(?:списка\s+покупок|покупок)\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:удали|удалите|удалить|убери|уберите|убрать)\s+"
        r"(?:(?:позицию|пункт|товар)\s+)?"
        r"(?:из\s+)?(?:списка\s+покупок|покупок)\s+(?P<rest>.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:удали|удалите|удалить|убери|уберите|убрать)\s+"
        r"(?:покупку|позицию|пункт|товар)\s+(?P<rest>.+)$",
        re.IGNORECASE,
    ),
)


def _strip_polite(value: Any) -> str:
    text = str(value or "").strip()
    for _ in range(2):
        updated = _POLITE_PREFIX_RE.sub("", text)
        updated = _POLITE_SUFFIX_RE.sub("", updated).strip()
        if updated == text:
            break
        text = updated
    return text.strip()


def _norm_phrase(text: Any) -> str:
    value = _strip_polite(_clean_text(text, 500)).casefold().replace("ё", "е")
    return _SPACE_RE.sub(" ", value).strip().strip(" .,!?…;:—-")


def split_shopping_items(raw: Any) -> list[str]:
    """Разбить перечисление покупок по запятым и отдельному слову «и».

    «молоко и хлеб», «молоко, хлеб», «2 литра молока и батон» → отдельные
    позиции; слова вроде «ирис» или «сушки» не разрезаются.  Дубли внутри
    одной фразы схлопываются, порядок сохраняется.
    """
    text = _strip_polite(_clean_text(raw, 500))
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for chunk in _LIST_SPLIT_RE.split(text):
        for part in _STANDALONE_AND_RE.split(chunk):
            item = _LEAD_ECHE_RE.sub("", _clean_text(part, MAX_ITEM_TEXT))
            item = item.strip(" .,;:!?—–-").strip()
            if not item:
                continue
            key = _dedupe_key(item)
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out


def _strip_item_affixes(value: Any) -> str:
    text = _strip_polite(_clean_text(value, MAX_ITEM_TEXT))
    text = _ITEM_LEAD_RE.sub("", text)
    text = _ITEM_TAIL_RE.sub("", text)
    return _clean_text(text, MAX_ITEM_TEXT).strip(" .,;:!?—–-")


def _is_shopping_show(norm: str) -> bool:
    return any(regex.match(norm) for regex in _SHOPPING_SHOW_RES)


# ------------------------------------------------------------- notes helpers
def _notes_store(path: PathLike = None, store: Any = None) -> Any:
    if store is not None:
        return store
    from .notes import NotesStore

    return NotesStore(path=path) if path not in (None, "") else NotesStore()


def _open_tasks(store: Any) -> list[dict]:
    """Открытые дела (kind="task", done=False) из NotesStore-совместимого хранилища."""
    items: list[Any] = []
    try:
        items = store.list(kind="task", include_done=False, limit=10000)
    except Exception:
        loaded = store.load()
        items = [
            item
            for item in loaded
            if isinstance(item, dict)
            and item.get("kind") == "task"
            and not item.get("done")
        ]
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "task" and not item.get("done"):
            out.append(dict(item))
    return out


# ----------------------------------------------------------- friday review
_WORD_DAYS = {
    "один": 1, "одну": 1, "одна": 1, "два": 2, "две": 2, "три": 3,
    "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15,
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90,
}
_REVIEW_NUM_RE = re.compile(
    r"(?:за|старше|более|больше)?\s*(\d+)\s*(дн\w*|ден\w*|недел\w*|мес\w*)"
)
_REVIEW_WORD_RE = re.compile(
    r"(?<![а-яa-z0-9])(" + "|".join(sorted(_WORD_DAYS, key=len, reverse=True)) + r")\s+"
    r"(дн\w*|ден\w*|недел\w*|мес\w*)"
)


def parse_review_days(text: Any) -> int:
    """Сколько дней считать «зависшими» по фразе: «за 30 дней», «за месяц» → 30."""
    value = _norm_phrase(text)
    match = _REVIEW_NUM_RE.search(value)
    if match:
        number = int(match.group(1))
        unit = match.group(2)
        if unit.startswith(("дн", "ден")):
            days = number
        elif unit.startswith("недел"):
            days = number * 7
        else:
            days = number * 30
        return max(1, min(days, 3650))
    match = _REVIEW_WORD_RE.search(value)
    if match:
        number = _WORD_DAYS.get(match.group(1), 0)
        unit = match.group(2)
        if unit.startswith(("дн", "ден")):
            days = number
        elif unit.startswith("недел"):
            days = number * 7
        else:
            days = number * 30
        if days:
            return max(1, min(days, 3650))
    if re.search(r"\bза\s+месяц\b", value):
        return 30
    if re.search(r"\bза\s+неделю\b", value):
        return 7
    if re.search(r"\bза\s+полмесяца\b", value):
        return 15
    return STALE_DAYS


def _collect_stale(store: Any, *, now: Any = None, days: Any = STALE_DAYS) -> list[dict]:
    dt = _as_now(now)
    try:
        threshold = max(1, int(days))
    except (TypeError, ValueError):
        threshold = STALE_DAYS
    threshold_seconds = threshold * 86400.0
    found: list[tuple[float, int, int, dict]] = []
    for index, task in enumerate(_open_tasks(store)):
        created = _maybe_float(task.get("created"))
        if created <= 0:
            continue
        try:
            created_dt = datetime.fromtimestamp(created)
        except (OverflowError, OSError, ValueError):
            continue
        age_seconds = (dt - created_dt).total_seconds()
        if age_seconds < threshold_seconds:
            continue
        enriched = dict(task)
        enriched["age_days"] = int(age_seconds // 86400)
        found.append((created, _priority_rank(task.get("priority")), index, enriched))
    found.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
    return [entry[3] for entry in found]


def stale_tasks(
    path: PathLike = None,
    *,
    now: Any = None,
    days: Any = STALE_DAYS,
    limit: Any = STALE_LIMIT,
    store: Any = None,
) -> list[dict]:
    """Открытые дела старше ``days`` дней (по умолчанию 14), старые сверху.

    Возвращаются копии с добавленным полем ``age_days``; хранилище не меняется.
    """
    items = _collect_stale(_notes_store(path, store), now=now, days=days)
    limit_int = _clean_limit(limit, STALE_LIMIT)
    return items[:limit_int]


def friday_review(
    path: PathLike = None,
    *,
    now: Any = None,
    days: Any = STALE_DAYS,
    limit: Any = STALE_LIMIT,
    store: Any = None,
) -> str:
    """«Пятничная разборка»: список зависших дел с вопросом по каждому."""
    all_stale = _collect_stale(_notes_store(path, store), now=now, days=days)
    if not all_stale:
        return "Зависших дел нет — можно гордиться."
    limit_int = _clean_limit(limit, STALE_LIMIT)
    if limit_int <= 0:
        limit_int = STALE_LIMIT
    shown = all_stale[:limit_int]
    lines = [f"Пятничная разборка — зависшие дела (всего {len(all_stale)}):"]
    for number, item in enumerate(shown, start=1):
        text = _clean_text(item.get("text"), 300)
        if not text:
            continue
        extras: list[str] = []
        priority = str(item.get("priority") or "normal")
        if priority == "high":
            extras.append("высокий приоритет")
        elif priority == "low":
            extras.append("низкий приоритет")
        due = _clean_text(item.get("due"), 40)
        if due:
            extras.append(f"срок {due}")
        suffix = f" ({', '.join(extras)})" if extras else ""
        age = int(item.get("age_days") or 0)
        lines.append(
            f"{number}. {text} — {age} {_plural(age, 'день', 'дня', 'дней')}{suffix}: "
            "оставить, разбить на шаги или отпустить?"
        )
    remaining = len(all_stale) - len(shown)
    if remaining > 0:
        lines.append(f"…и ещё {remaining}.")
    return "\n".join(lines)


def _is_review_phrase(norm: str) -> bool:
    if not norm:
        return False
    patterns = (
        r"\bпятничн\w*\s+разборк\w*\b",
        r"\bразбор\w*\s+зависш\w*\s+дел\w*\b",
        r"\bразбери\w*\s+(?:мне\s+)?(?:зависш\w*|стар\w*)\s+дел\w*\b",
        r"\bразбери\w*\s+(?:мне\s+)?зависш\w*\b",
        r"\bчто\s+(?:у\s+меня\s+|там\s+|сейчас\s+)?зависло\b",
        r"\bкакие\s+дел\w*\s+зависл\w*\b",
        r"\bпокажи\w*\s+(?:мне\s+)?(?:зависш\w*|стар\w*)\s+дел\w*\b",
        r"^(?:зависш\w*|стар\w*)\s+дел\w*$",
    )
    return any(re.search(pattern, norm) for pattern in patterns)


# ------------------------------------------------------------ weekly HQ
def _parse_due(value: Any) -> date | None:
    raw = str(value or "").strip()
    if len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def week_plan(path: PathLike = None, *, now: Any = None, store: Any = None) -> dict[str, list[dict]]:
    """Разложить открытые дела по группам срока относительно ``now``.

    «На этой неделе» — следующие 7 дней после сегодня и завтра, то есть
    due от «сегодня + 2» до «сегодня + 7» включительно; дальше — «Позже».
    """
    dt = _as_now(now)
    today = dt.date()
    groups: dict[str, list[tuple[tuple, dict]]] = {title: [] for title in WEEK_GROUPS}
    for index, task in enumerate(_open_tasks(_notes_store(path, store))):
        due = _parse_due(task.get("due"))
        priority = _priority_rank(task.get("priority"))
        created = _maybe_float(task.get("created"))
        if due is None:
            title = "Без срока"
            key: tuple = (priority, -created, index)
        else:
            delta_days = (due - today).days
            if delta_days < 0:
                title = "Просрочено"
            elif delta_days == 0:
                title = "Сегодня"
            elif delta_days == 1:
                title = "Завтра"
            elif delta_days <= 7:
                title = "На этой неделе"
            else:
                title = "Позже"
            if title == "Просрочено":
                key = (due.toordinal(), priority, created, index)
            elif title == "Без срока":
                key = (priority, -created, index)
            else:
                key = (due.toordinal(), priority, -created, index)
        groups[title].append((key, dict(task)))
    result: dict[str, list[dict]] = {}
    for title in WEEK_GROUPS:
        entries = sorted(groups[title], key=lambda pair: pair[0])
        result[title] = [dict(task) for _, task in entries]
    return result


def weekly_hq(path: PathLike = None, *, now: Any = None, store: Any = None) -> str:
    """Короткий план недели по группам срока, пригодный для озвучки."""
    groups = week_plan(path, now=now, store=store)
    if not any(groups.values()):
        return "На неделю планов нет — свободная неделя!"
    lines = ["Недельный штаб:"]
    for title in WEEK_GROUPS:
        tasks = groups.get(title) or []
        if not tasks:
            continue
        rendered: list[str] = []
        for task in tasks:
            text = _clean_text(task.get("text"), 300)
            if not text:
                continue
            if str(task.get("priority") or "normal") == "high":
                rendered.append(f"{text} (важно, высокий приоритет)")
            else:
                rendered.append(text)
        if rendered:
            lines.append(f"{title}: {'; '.join(rendered)}.")
    if len(lines) == 1:
        return "На неделю планов нет — свободная неделя!"
    return "\n".join(lines)


def _is_weekly_phrase(norm: str) -> bool:
    if not norm:
        return False
    patterns = (
        r"\bнедельн\w*\s+штаб\w*\b",
        r"\bштаб\w*\s+на\s+(?:эту\s+|следующую\s+)?неделю\b",
        r"\bпланы?\s+на\s+(?:эту\s+|следующую\s+)?неделю\b",
        r"\bпокажи\w*\s+(?:мне\s+)?(?:план\s+на\s+)?(?:эту\s+|следующую\s+)?неделю\b",
        r"\bпокажи\w*\s+(?:мне\s+)?план\w*\s+(?:на\s+)?(?:эту\s+|следующую\s+)?недел\w*\b",
        r"^план\w*\s+недел\w*$",
        r"\bчто\s+(?:у\s+меня\s+)?на\s+(?:этой\s+|следующей\s+)?неделе\b",
        r"\bрасписани\w*\s+на\s+(?:эту\s+|следующую\s+)?неделю\b",
    )
    return any(re.search(pattern, norm) for pattern in patterns)


# -------------------------------------------------------------- markdown export
def _md_cell(value: Any, limit: int = 400) -> str:
    text = _clean_text(value, limit)
    if not text:
        return "—"
    return text.replace("|", "\\|")


def _fmt_day(value: Any) -> str:
    number = _maybe_float(value)
    if number <= 0:
        return "—"
    try:
        return datetime.fromtimestamp(number).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "—"


def _export_date_line(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M")


def _export_stamp(dt: datetime) -> str:
    return dt.strftime("%Y%m%d-%H%M%S")


def _notes_entries(store: Any) -> list[dict]:
    loaded = store.load()
    return [dict(item) for item in loaded if isinstance(item, dict)]


def _diary_entries(store: Any) -> list[dict]:
    loaded = store.load()
    entries = [dict(item) for item in (loaded or []) if isinstance(item, dict)]
    entries.sort(key=lambda item: str(item.get("date") or ""), reverse=True)
    return entries


def _lessons_entries(store: Any) -> list[dict]:
    loaded = store.load()
    entries = [dict(item) for item in (loaded or []) if isinstance(item, dict)]
    entries.sort(
        key=lambda item: (_maybe_float(item.get("created")), _maybe_float(item.get("ts"))),
        reverse=True,
    )
    return entries


def _notes_block_lines(entries: list[dict], level: int) -> list[str]:
    h = "#" * level
    tasks = [
        item for item in entries
        if item.get("kind") == "task" and _clean_text(item.get("text"), 300)
    ]
    notes = [
        item for item in entries
        if item.get("kind") != "task" and _clean_text(item.get("text"), 300)
    ]
    open_tasks = sorted(
        (item for item in tasks if not item.get("done")),
        key=lambda item: (
            _priority_rank(item.get("priority")),
            -_maybe_float(item.get("created")),
        ),
    )
    done_tasks = sorted(
        (item for item in tasks if item.get("done")),
        key=lambda item: (
            -_maybe_float(item.get("done_at")),
            -_maybe_float(item.get("created")),
        ),
    )
    ordered_tasks = open_tasks + done_tasks
    notes.sort(key=lambda item: -_maybe_float(item.get("created")))

    lines: list[str] = [f"{h} Дела", ""]
    if ordered_tasks:
        lines.append("| Статус | Дело | Приоритет | Срок | Создано | Выполнено |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for item in ordered_tasks:
            status = "☑" if item.get("done") else "☐"
            priority = _PRIORITY_LABEL.get(str(item.get("priority") or "normal"), "обычный")
            lines.append(
                f"| {status} | {_md_cell(item.get('text'))} | {priority} | "
                f"{_md_cell(item.get('due'))} | {_fmt_day(item.get('created'))} | "
                f"{_fmt_day(item.get('done_at')) if item.get('done') else '—'} |"
            )
    else:
        lines.append("Дел пока нет.")
    lines.append("")
    lines.append(f"{h} Заметки")
    lines.append("")
    if notes:
        for item in notes:
            text = _md_cell(item.get("text"))
            meta: list[str] = []
            if _maybe_float(item.get("created")) > 0:
                meta.append(f"создано {_fmt_day(item.get('created'))}")
            due = _clean_text(item.get("due"), 40)
            if due:
                meta.append(f"срок {due}")
            priority = str(item.get("priority") or "normal")
            if priority != "normal":
                meta.append(f"{_PRIORITY_LABEL.get(priority, priority)} приоритет")
            if item.get("done"):
                meta.append("выполнено")
            suffix = f" — {', '.join(meta)}" if meta else ""
            lines.append(f"- {text}{suffix}")
    else:
        lines.append("Заметок пока нет.")
    return lines


def _diary_content_lines(entries: list[dict]) -> list[str]:
    if not entries:
        return ["Дневник пока пуст."]
    lines = ["| Дата | Запись |", "| --- | --- |"]
    for item in entries:
        day = _md_cell(item.get("date"), 40)
        lines.append(f"| {day} | {_md_cell(item.get('text'), 500)} |")
    return lines


def _lessons_content_lines(entries: list[dict]) -> list[str]:
    if not entries:
        return ["Уроков пока нет."]
    lines = ["| Тип | Урок | Источник | Создано |", "| --- | --- | --- | --- |"]
    for item in entries:
        kind = str(item.get("kind") or "workflow")
        kind_label = _LESSON_KIND_LABEL.get(kind, kind)
        source = str(item.get("source") or "")
        source_label = _LESSON_SOURCE_LABEL.get(source, source) or "—"
        created = item.get("created") or item.get("ts")
        lines.append(
            f"| {_md_cell(kind_label, 40)} | {_md_cell(item.get('text'), 500)} | "
            f"{_md_cell(source_label, 40)} | {_fmt_day(created)} |"
        )
    return lines


def _default_notes_store_for_export() -> Any:
    from .notes import NotesStore

    return NotesStore()


def _default_diary_store_for_export() -> Any:
    from .diary import DiaryStore

    return DiaryStore()


def _default_lessons_store_for_export() -> Any:
    from .learning import LessonStore

    return LessonStore()


def render_notes_markdown(store: Any = None, *, now: Any = None) -> str:
    """Markdown-документ с делами и заметками (только чтение)."""
    dt = _as_now(now)
    entries = _notes_entries(store if store is not None else _default_notes_store_for_export())
    lines = [
        "# Заметки и дела Мии",
        "",
        f"Дата экспорта: {_export_date_line(dt)}",
        "",
    ]
    lines.extend(_notes_block_lines(entries, 2))
    return "\n".join(lines).rstrip() + "\n"


def render_diary_markdown(store: Any = None, *, now: Any = None) -> str:
    """Markdown-документ дневника (только чтение)."""
    dt = _as_now(now)
    entries = _diary_entries(store if store is not None else _default_diary_store_for_export())
    lines = [
        "# Дневник Мии",
        "",
        f"Дата экспорта: {_export_date_line(dt)}",
        "",
    ]
    lines.extend(_diary_content_lines(entries))
    return "\n".join(lines).rstrip() + "\n"


def render_lessons_markdown(store: Any = None, *, now: Any = None) -> str:
    """Markdown-документ выученных уроков (только чтение)."""
    dt = _as_now(now)
    entries = _lessons_entries(
        store if store is not None else _default_lessons_store_for_export()
    )
    lines = [
        "# Уроки Мии",
        "",
        f"Дата экспорта: {_export_date_line(dt)}",
        "",
    ]
    lines.extend(_lessons_content_lines(entries))
    return "\n".join(lines).rstrip() + "\n"


def render_all_markdown(
    *,
    now: Any = None,
    notes_store: Any = None,
    diary_store: Any = None,
    lesson_store: Any = None,
) -> str:
    """Один общий Markdown-файл: заметки и дела, дневник, уроки (только чтение)."""
    dt = _as_now(now)
    notes_entries = _notes_entries(
        notes_store if notes_store is not None else _default_notes_store_for_export()
    )
    diary_entries = _diary_entries(
        diary_store if diary_store is not None else _default_diary_store_for_export()
    )
    lesson_entries = _lessons_entries(
        lesson_store if lesson_store is not None else _default_lessons_store_for_export()
    )
    lines = [
        "# Экспорт Мии",
        "",
        f"Дата экспорта: {_export_date_line(dt)}",
        "",
        "## Заметки и дела",
        "",
    ]
    lines.extend(_notes_block_lines(notes_entries, 3))
    lines.extend(["", "## Дневник", ""])
    lines.extend(_diary_content_lines(diary_entries))
    lines.extend(["", "## Уроки", ""])
    lines.extend(_lessons_content_lines(lesson_entries))
    return "\n".join(lines).rstrip() + "\n"


_EXPORT_LOCK = threading.RLock()


def _resolve_export_dir(directory: PathLike = None) -> Path:
    if directory not in (None, ""):
        return Path(directory)
    return Path(EXPORT_DIR)


def _write_unique_markdown(directory: Path, prefix: str, stamp: str, content: str) -> Path:
    """Атомарно записать ``<prefix>-<stamp>.md``; при совпадении добавить ``-2`` и т.д."""
    with _EXPORT_LOCK:
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{prefix}.", suffix=".tmp", dir=str(directory)
        )
        tmp = Path(tmp_name)
        reserved: Path | None = None
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            for index in range(1, 1000):
                name = (
                    f"{prefix}-{stamp}.md"
                    if index == 1
                    else f"{prefix}-{stamp}-{index}.md"
                )
                candidate = directory / name
                try:
                    reserve_fd = os.open(
                        candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY
                    )
                except FileExistsError:
                    continue
                os.close(reserve_fd)
                reserved = candidate
                os.replace(tmp, candidate)
                reserved = None
                return candidate
            raise OSError("cannot pick a unique export file name")
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            if reserved is not None:
                try:
                    reserved.unlink(missing_ok=True)
                except OSError:
                    pass
            raise


def export_notes(
    directory: PathLike = None, *, now: Any = None, store: Any = None
) -> Path:
    """Сохранить заметки и дела в уникальный Markdown-файл; вернуть путь."""
    dt = _as_now(now)
    entries = _notes_entries(store if store is not None else _default_notes_store_for_export())
    lines = ["# Заметки и дела Мии", "", f"Дата экспорта: {_export_date_line(dt)}", ""]
    lines.extend(_notes_block_lines(entries, 2))
    content = "\n".join(lines).rstrip() + "\n"
    return _write_unique_markdown(
        _resolve_export_dir(directory), "notes", _export_stamp(dt), content
    )


def export_diary(
    directory: PathLike = None, *, now: Any = None, store: Any = None
) -> Path:
    """Сохранить дневник в уникальный Markdown-файл; вернуть путь."""
    dt = _as_now(now)
    entries = _diary_entries(store if store is not None else _default_diary_store_for_export())
    lines = ["# Дневник Мии", "", f"Дата экспорта: {_export_date_line(dt)}", ""]
    lines.extend(_diary_content_lines(entries))
    content = "\n".join(lines).rstrip() + "\n"
    return _write_unique_markdown(
        _resolve_export_dir(directory), "diary", _export_stamp(dt), content
    )


def export_lessons(
    directory: PathLike = None, *, now: Any = None, store: Any = None
) -> Path:
    """Сохранить уроки в уникальный Markdown-файл; вернуть путь."""
    dt = _as_now(now)
    entries = _lessons_entries(
        store if store is not None else _default_lessons_store_for_export()
    )
    lines = ["# Уроки Мии", "", f"Дата экспорта: {_export_date_line(dt)}", ""]
    lines.extend(_lessons_content_lines(entries))
    content = "\n".join(lines).rstrip() + "\n"
    return _write_unique_markdown(
        _resolve_export_dir(directory), "lessons", _export_stamp(dt), content
    )


def export_all(
    directory: PathLike = None,
    *,
    now: Any = None,
    notes_store: Any = None,
    diary_store: Any = None,
    lesson_store: Any = None,
) -> Path:
    """Сохранить общий Markdown-файл (заметки, дневник, уроки); вернуть путь."""
    dt = _as_now(now)
    content = render_all_markdown(
        now=dt,
        notes_store=notes_store,
        diary_store=diary_store,
        lesson_store=lesson_store,
    )
    return _write_unique_markdown(
        _resolve_export_dir(directory), "all", _export_stamp(dt), content
    )


_EXPORT_STRONG_VERB_RE = re.compile(r"\b(?:экспорт\w*|выгрузи\w*)\b")
_EXPORT_SAVE_VERB_RE = re.compile(r"\bсохрани\w*\b")
_EXPORT_INTO_STORAGE_RE = re.compile(
    r"\b(?:в|во)\s+(?:заметк\w*|покупк\w*|дел[ао]?|список|дневник\w*|урок\w*)"
)
_EXPORT_DIARY_RE = re.compile(r"\bдневник\w*\b")
_EXPORT_LESSONS_RE = re.compile(r"\bурок\w*\b")
_EXPORT_NOTES_RE = re.compile(r"\bзаметк(?:и|ок|ам|ами|ах)\b")
_EXPORT_ALL_RE = re.compile(r"\b(?:все|всего|всех|данные|данных)\b")


def _export_request(norm: str) -> tuple[bool, str | None]:
    """Вернуть ``(это_запрос_экспорта, вид)``; вид ``None`` — не уточнено."""
    if not norm:
        return False, None
    strong = bool(_EXPORT_STRONG_VERB_RE.search(norm))
    save = bool(_EXPORT_SAVE_VERB_RE.search(norm))
    if not strong and not save:
        return False, None
    # «сохрани это в заметки» — это не экспорт, а добавление записи.
    if _EXPORT_INTO_STORAGE_RE.search(norm):
        return False, None
    kinds: list[str] = []
    if _EXPORT_DIARY_RE.search(norm):
        kinds.append("diary")
    if _EXPORT_LESSONS_RE.search(norm):
        kinds.append("lessons")
    if _EXPORT_NOTES_RE.search(norm):
        kinds.append("notes")
    if len(kinds) > 1:
        return True, "all"
    if kinds:
        return True, kinds[0]
    if _EXPORT_ALL_RE.search(norm):
        return True, "all"
    # Простое «сохрани файл» — не наш экспорт; «экспортируй» без объекта — уточняем.
    return (True, None) if strong else (False, None)


# ------------------------------------------------------------ shopping handler
def _shopping_store_for(dt: datetime, explicit_now: bool) -> ShoppingStore:
    if explicit_now:
        stamp = dt.timestamp()
        return ShoppingStore(now_fn=lambda: stamp)
    return ShoppingStore()


def _mark_shopping_items(store: ShoppingStore, raw: Any) -> list[dict]:
    parts = split_shopping_items(_strip_item_affixes(raw))
    marked: list[dict] = []
    seen: set[str] = set()
    for part in parts:
        for entry in store.mark_done(part):
            key = str(entry.get("id") or entry.get("text") or "")
            if key in seen:
                continue
            seen.add(key)
            marked.append(entry)
    return marked


def _remove_shopping_items(store: ShoppingStore, raw: Any) -> list[dict]:
    parts = split_shopping_items(_strip_item_affixes(raw))
    removed: list[dict] = []
    seen: set[str] = set()
    for part in parts:
        for entry in store.remove(part):
            key = str(entry.get("id") or entry.get("text") or "")
            if key in seen:
                continue
            seen.add(key)
            removed.append(entry)
    return removed


def _handle_shopping(
    clean: str, norm: str, dt: datetime, *, explicit_now: bool
) -> str | None:
    # Мия 3.2: «отметь привычку …» — это не покупка, а трекер привычек из
    # personal.py. Иначе общий глагол «отметь» перехватывал бы её раньше.
    if "привычк" in norm:
        return None
    match = _SHOPPING_ADD_RE.match(clean)
    if match:
        items = split_shopping_items(match.group("rest") or "")
        if not items:
            return "Что добавить в список покупок?"
        try:
            store = _shopping_store_for(dt, explicit_now)
            added: list[str] = []
            existed: list[str] = []
            for item in items:
                entry, created = store.add(item)
                if entry is None:
                    continue
                text = str(entry.get("text") or item)
                (added if created else existed).append(text)
            if added and existed:
                return (
                    f"Добавила в список покупок: {', '.join(added)}. "
                    f"Уже в списке: {', '.join(existed)}."
                )
            if added:
                return f"Добавила в список покупок: {', '.join(added)}."
            if existed:
                return f"Уже в списке покупок: {', '.join(existed)}."
            return "Что добавить в список покупок?"
        except Exception as exc:  # noqa: BLE001
            log.warning("organizer: shopping add failed: %s", type(exc).__name__)
            return "Не получилось обновить список покупок — проверь доступ к файлу."

    if _is_shopping_show(norm):
        try:
            return _shopping_store_for(dt, explicit_now).format_list()
        except Exception as exc:  # noqa: BLE001
            log.warning("organizer: shopping show failed: %s", type(exc).__name__)
            return "Не получилось открыть список покупок — проверь доступ к файлу."

    if any(regex.match(clean) for regex in _SHOPPING_REMOVE_DONE_RES):
        try:
            store = _shopping_store_for(dt, explicit_now)
            removed = store.remove_done()
            if removed:
                return "Убрала купленное из списка покупок."
            if store.count(include_done=True) == 0:
                return "Список покупок пуст."
            return "Купленного в списке покупок пока нет."
        except Exception as exc:  # noqa: BLE001
            log.warning("organizer: shopping remove done failed: %s", type(exc).__name__)
            return "Не получилось обновить список покупок — проверь доступ к файлу."

    bought = _SHOPPING_BOUGHT_RE.match(clean) or _SHOPPING_MARK_RE.match(clean)
    if bought:
        query = _strip_item_affixes(bought.group("rest") or "")
        if not query:
            try:
                store = _shopping_store_for(dt, explicit_now)
                if store.count(include_done=False) == 0:
                    return "Список покупок пуст."
            except Exception as exc:  # noqa: BLE001
                log.warning("organizer: shopping read failed: %s", type(exc).__name__)
                return "Не получилось открыть список покупок — проверь доступ к файлу."
            return "Что отметить купленным?"
        try:
            store = _shopping_store_for(dt, explicit_now)
            marked = _mark_shopping_items(store, query)
            if marked:
                return f"Отметила купленным: {', '.join(str(e.get('text', '')) for e in marked)}."
            if store.count(include_done=False) == 0:
                return "Список покупок пуст."
            return f"Не нашла в списке покупок: {query}."
        except Exception as exc:  # noqa: BLE001
            log.warning("organizer: shopping mark done failed: %s", type(exc).__name__)
            return "Не получилось обновить список покупок — проверь доступ к файлу."

    for regex in _SHOPPING_REMOVE_ITEM_RES:
        match = regex.match(clean)
        if not match:
            continue
        query = _strip_item_affixes(match.group("rest") or "")
        if not query:
            return "Что удалить из списка покупок?"
        try:
            store = _shopping_store_for(dt, explicit_now)
            removed = _remove_shopping_items(store, query)
            if removed:
                return f"Удалила из списка покупок: {', '.join(str(e.get('text', '')) for e in removed)}."
            if store.count(include_done=True) == 0:
                return "Список покупок пуст."
            return f"Не нашла в списке покупок: {query}."
        except Exception as exc:  # noqa: BLE001
            log.warning("organizer: shopping remove failed: %s", type(exc).__name__)
            return "Не получилось обновить список покупок — проверь доступ к файлу."
    return None


# -------------------------------------------------------------------- export
def _handle_export(norm: str, dt: datetime) -> str | None:
    is_export, kind = _export_request(norm)
    if not is_export:
        return None
    if kind is None:
        return "Что экспортировать: заметки, дневник, уроки или всё?"
    subjects = {"notes": "заметки", "diary": "дневник", "lessons": "уроки", "all": "всё"}
    try:
        if kind == "notes":
            target = export_notes(now=dt)
        elif kind == "diary":
            target = export_diary(now=dt)
        elif kind == "lessons":
            target = export_lessons(now=dt)
        else:
            target = export_all(now=dt)
        return f"Экспортировала {subjects[kind]} в файл: {target}."
    except Exception as exc:  # noqa: BLE001
        log.warning("organizer: export failed: %s", type(exc).__name__)
        return (
            f"Не получилось сохранить {subjects[kind]} в файл — "
            "проверь доступ к папке exports."
        )


# ---------------------------------------------------------------- entry point
def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Обработать фразу органайзера; вернуть ответ или ``None`` (фраза не наша).

    ``text`` — фраза после снятия обращения; ``now`` — naive local datetime для
    детерминизма; ``cfg`` принимается для единого контракта fastpath и не
    требуется.  Наружу исключения не выходят, пользовательский текст не
    логируется.
    """
    try:
        if not isinstance(text, str):
            return None
        clean = _strip_polite(_clean_text(text, 500))
        clean = _strip_polite(_WAKE_PREFIX_RE.sub("", clean))
        if not clean:
            return None
        norm = _norm_phrase(clean)
        dt = _as_now(now)
        explicit_now = now is not None

        reply = _handle_shopping(clean, norm, dt, explicit_now=explicit_now)
        if reply is not None:
            return reply

        reply = _handle_export(norm, dt)
        if reply is not None:
            return reply

        if _is_weekly_phrase(norm):
            try:
                return weekly_hq(now=dt)
            except Exception as exc:  # noqa: BLE001
                log.warning("organizer: weekly hq failed: %s", type(exc).__name__)
                return "Не получилось собрать план недели — проверь доступ к заметкам."

        if _is_review_phrase(norm):
            try:
                return friday_review(now=dt, days=parse_review_days(norm))
            except Exception as exc:  # noqa: BLE001
                log.warning("organizer: friday review failed: %s", type(exc).__name__)
                return "Не получилось собрать разборку — проверь доступ к заметкам."

        return None
    except Exception as exc:  # noqa: BLE001
        log.warning("organizer.handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "EXPORT_DIR",
    "EXPORT_KINDS",
    "MAX_ITEM_TEXT",
    "MAX_SHOPPING",
    "SHOPPING_PATH",
    "STALE_DAYS",
    "STALE_LIMIT",
    "WEEK_GROUPS",
    "ShoppingStore",
    "export_all",
    "export_diary",
    "export_lessons",
    "export_notes",
    "friday_review",
    "handle",
    "parse_review_days",
    "render_all_markdown",
    "render_diary_markdown",
    "render_lessons_markdown",
    "render_notes_markdown",
    "split_shopping_items",
    "stale_tasks",
    "week_plan",
    "weekly_hq",
]
