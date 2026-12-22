"""Мия 3.2: капсула времени — письма себе в будущее в ``config/capsules.json``.

Запись: ``{"id", "text", "created", "open_at", "opened", "opened_at"}``.
``created`` / ``open_at`` / ``opened_at`` — ISO-даты-время без часового пояса.
Срок считается в календарных днях: неделя = 7 дней, месяц = 30 дней,
год = 365 дней (от 1 до 3650 дней).  Хранилище атомарное, потокобезопасное
и терпимое к битому JSON; ``handle`` не бросает наружу и не логирует текст.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from ..config import ROOT

log = logging.getLogger("capsule")

CAPSULE_PATH = ROOT / "config" / "capsules.json"
MIN_DAYS = 1
MAX_DAYS = 3650
MAX_TEXT = 2000
DAYS_PER_WEEK = 7
DAYS_PER_MONTH = 30
DAYS_PER_YEAR = 365

PathLike = str | os.PathLike | None
NowFn = Callable[[], Any] | None

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_HSPACE_RE = re.compile(r"[ \t]+")
_POLITE_RE = re.compile(r"\b(?:пожалуйста|пожалуй|плиз)\b")
_HANDLE_LOCK = threading.RLock()

_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)

_NUMBER_WORDS = {
    "один": 1, "одну": 1, "одна": 1, "два": 2, "две": 2, "три": 3,
    "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10,
}
_DURATION_RE = re.compile(
    r"(?:через|на|спустя)\s+"
    r"(?:(?P<num>-?\d+|один|одну|одна|два|две|три|четыре|пять|шесть|семь|"
    r"восемь|девять|десять|полгода)\s*)?"
    r"(?P<unit>полгода|год\w*|лет|месяц\w*|недел\w*|день|дня|дней|дни|дню|днем)\b",
    re.IGNORECASE,
)
_CREATE_VERBS = (
    "запечата", "созда", "сдела", "оставь", "оставить", "напиши", "написать",
    "положи", "положить", "запиши", "записать", "сохрани", "сохранить", "отправь",
    "отправить", "хочу", "закинь", "закинуть",
)
_QUESTION_WORDS = frozenset({"когда", "сколько", "открой", "открыть", "покажи", "проверь"})


class CapsuleError(ValueError):
    """Понятная пользователю ошибка капсулы времени."""


# ------------------------------------------------------------------ helpers
def _clean_cmd(text: Any) -> str:
    raw = str(text or "").casefold().replace("ё", "е")
    raw = re.sub(r"[^a-zа-я0-9]+", " ", raw)
    raw = _POLITE_RE.sub(" ", raw)
    return " ".join(raw.split())


def _clean_capsule_text(value: Any) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _CTRL_RE.sub(" ", text)
    lines = [_HSPACE_RE.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def _coerce_moment(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
        try:
            return datetime.fromtimestamp(float(value))
        except (OverflowError, OSError, ValueError):
            pass
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip())
        except ValueError:
            pass
    return datetime.now()


def _now_with(now_fn: NowFn) -> datetime:
    if now_fn is None:
        return datetime.now()
    try:
        return _coerce_moment(now_fn())
    except Exception:  # noqa: BLE001
        return datetime.now()


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = date.fromisoformat(text[:10])
                return datetime(parsed.year, parsed.month, parsed.day)
            except ValueError:
                return None
    return None


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _date_ru_full(value: Any) -> str:
    dt = _parse_dt(value)
    if dt is None:
        return str(value or "")
    return f"{dt.day} {_MONTHS_GEN[dt.month - 1]} {dt.year}"


def _days_label(n: int) -> str:
    number = abs(int(n))
    if number % 10 == 1 and number % 100 != 11:
        return f"{number} день"
    if number % 10 in (2, 3, 4) and number % 100 not in (12, 13, 14):
        return f"{number} дня"
    return f"{number} дней"


def _ceil_days(delta: timedelta) -> int:
    seconds = delta.total_seconds()
    if seconds <= 0:
        return 0
    return int(math.ceil(seconds / 86400.0))


def _read_json_entries(path: Path) -> list[Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError:
        return []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return []
    items = data.get("entries") if isinstance(data, dict) else data
    return items if isinstance(items, list) else []


def _write_json(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"entries": entries}, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _new_id(existing: set[str]) -> str:
    for _ in range(64):
        candidate = uuid.uuid4().hex[:12]
        if candidate not in existing:
            return candidate
    candidate = uuid.uuid4().hex
    index = 1
    while candidate in existing:
        candidate = f"{uuid.uuid4().hex}-{index}"
        index += 1
    return candidate


# -------------------------------------------------------------- длительность
def _find_duration(text: Any) -> tuple[int, int] | None:
    """Найти срок в тексте → (дней, позиция конца) или ``None``."""
    raw = str(text or "")
    probe = raw.casefold().replace("ё", "е")
    match = _DURATION_RE.search(probe)
    if not match:
        return None
    num_raw = match.group("num")
    unit = match.group("unit").casefold()
    if num_raw is None:
        number = 1
    elif num_raw.lstrip("-").isdigit():
        number = int(num_raw)
    else:
        number = _NUMBER_WORDS.get(num_raw, 1)
    if unit == "полгода":
        days = 180 * number
    elif unit.startswith("недел"):
        days = DAYS_PER_WEEK * number
    elif unit.startswith("месяц"):
        days = DAYS_PER_MONTH * number
    elif unit.startswith("год") or unit == "лет":
        days = DAYS_PER_YEAR * number
    else:
        days = number
    return days, match.end()


def parse_duration(text: Any) -> int | None:
    """Вернуть срок в днях из фразы («через 7 дней», «на 1 месяц», «через год»)."""
    found = _find_duration(text)
    return None if found is None else found[0]


def parse_capsule_request(text: Any) -> tuple[int, str] | None:
    """Разобрать команду создания капсулы → ``(дней, текст)``.

    ``None`` — это не создание капсулы.  Для команды создания с неверным
    сроком или пустым/слишком длинным текстом поднимает :class:`CapsuleError`.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    cmd = _clean_cmd(text)
    if not cmd:
        return None
    is_capsule = "капсул" in cmd
    is_letter = ("письм" in cmd and "будущ" in cmd)
    if not (is_capsule or is_letter):
        return None
    tokens = cmd.split()
    has_create = any(token.startswith(_CREATE_VERBS) for token in tokens)
    duration = _find_duration(text)
    if not has_create and any(token in _QUESTION_WORDS for token in tokens):
        return None
    if not has_create and duration is None:
        # «капсула времени через сто лет: текст» или «…на непонятный срок: …» —
        # это попытка создать капсулу с непонятным сроком, а не вопрос.
        raw_text = str(text)
        has_time_hint = "через" in tokens or "спустя" in tokens
        has_separator = any(mark in raw_text for mark in (":", "—", "–", " - "))
        if has_time_hint or has_separator:
            raise CapsuleError(
                "Не поняла срок капсулы. Напиши, например: «запечатай капсулу времени "
                "на 1 месяц: …» — от 1 дня до 3650 дней."
            )
        return None
    if duration is None:
        raise CapsuleError(
            "Не поняла срок капсулы. Напиши, например: «запечатай капсулу времени "
            "на 1 месяц: …» — от 1 дня до 3650 дней."
        )
    days, end = duration
    if not (MIN_DAYS <= days <= MAX_DAYS):
        raise CapsuleError("Срок капсулы должен быть от 1 до 3650 дней — проверь, пожалуйста.")
    raw = str(text)
    tail = raw[end:].lstrip()
    while tail[:1] and tail[:1] in ":—–-\n\r\t ":
        tail = tail[1:]
    body = _clean_capsule_text(tail)
    if not body:
        raise CapsuleError(
            "Что написать в капсулу? Например: «запечатай капсулу времени на 1 месяц: …»."
        )
    if len(body) > MAX_TEXT:
        raise CapsuleError("Текст капсулы слишком длинный: максимум 2000 символов.")
    return days, body


# -------------------------------------------------------------------- store
class CapsuleStore:
    """Хранилище капсул времени: атомарное, потокобезопасное, tolerant JSON.

    ``path=None`` → текущее значение модульной константы ``CAPSULE_PATH``.
    ``now_fn`` (необязательно) возвращает ``datetime``/``date``/timestamp.
    """

    def __init__(self, path: PathLike = None, now_fn: NowFn = None) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now_fn = now_fn
        # Общий RLock модуля: на Windows одновременный os.replace из разных
        # экземпляров может получить PermissionError, поэтому записи сериализуем.
        self._lock = _HANDLE_LOCK

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else Path(CAPSULE_PATH)

    def _now(self) -> datetime:
        return _now_with(self._now_fn)

    def _read_locked(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in _read_json_entries(self.path):
            if not isinstance(item, dict):
                continue
            cid = item.get("id")
            if not isinstance(cid, str) or not cid.strip():
                continue
            cid = cid.strip()[:64]
            if cid in seen:
                continue
            text = _clean_capsule_text(item.get("text"))
            if not text or len(text) > MAX_TEXT:
                continue
            created = _parse_dt(item.get("created"))
            open_at = _parse_dt(item.get("open_at"))
            if created is None or open_at is None or open_at < created:
                continue
            opened = bool(item.get("opened"))
            opened_at = _parse_dt(item.get("opened_at")) if opened else None
            seen.add(cid)
            out.append({
                "id": cid,
                "text": text,
                "created": _iso(created),
                "open_at": _iso(open_at),
                "opened": opened,
                "opened_at": _iso(opened_at) if opened_at is not None else None,
            })
        out.sort(key=lambda e: (e["created"], e["id"]))
        return out

    def _write_locked(self, entries: list[dict[str, Any]]) -> None:
        _write_json(self.path, entries)

    # --------------------------------------------------------------- reads
    def load(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._read_locked()]

    def all(self) -> list[dict[str, Any]]:
        return self.load()

    def count(self) -> int:
        with self._lock:
            return len(self._read_locked())

    def get(self, capsule_id: Any) -> dict[str, Any] | None:
        if not isinstance(capsule_id, str):
            return None
        with self._lock:
            for entry in self._read_locked():
                if entry["id"] == capsule_id.strip():
                    return dict(entry)
            return None

    def ready(self, now: Any = None) -> list[dict[str, Any]]:
        """Созревшие неоткрытые капсулы (сначала самые ранние по сроку)."""
        with self._lock:
            current = _parse_dt(now) if now is not None else self._now()
            if current is None:
                current = self._now()
            items = [
                dict(e) for e in self._read_locked()
                if not e["opened"] and _parse_dt(e["open_at"]) is not None
                and _parse_dt(e["open_at"]) <= current
            ]
            items.sort(key=lambda e: (e["open_at"], e["created"], e["id"]))
            return items

    def next_unopened(self) -> dict[str, Any] | None:
        """Ближайшая по сроку неоткрытая капсула (даже если срок ещё не настал)."""
        with self._lock:
            items = [e for e in self._read_locked() if not e["opened"]]
            if not items:
                return None
            items.sort(key=lambda e: (e["open_at"], e["created"], e["id"]))
            return dict(items[0])

    def days_until(self, entry: dict[str, Any] | None, now: Any = None) -> int:
        if not entry:
            return 0
        current = _parse_dt(now) if now is not None else self._now()
        if current is None:
            current = self._now()
        open_at = _parse_dt(entry.get("open_at"))
        if open_at is None:
            return 0
        return max(0, _ceil_days(open_at - current))

    # -------------------------------------------------------------- writes
    def add(self, text: Any, days: int = 1) -> dict[str, Any]:
        """Создать капсулу со сроком ``days`` (1..3650) и вернуть запись."""
        body = _clean_capsule_text(text)
        if not body:
            raise CapsuleError("Текст капсулы не должен быть пустым.")
        if len(body) > MAX_TEXT:
            raise CapsuleError("Текст капсулы слишком длинный: максимум 2000 символов.")
        if isinstance(days, bool) or not isinstance(days, int):
            try:
                days = int(days)
            except (TypeError, ValueError):
                raise CapsuleError("Срок капсулы должен быть от 1 до 3650 дней.") from None
        if not (MIN_DAYS <= days <= MAX_DAYS):
            raise CapsuleError("Срок капсулы должен быть от 1 до 3650 дней — проверь, пожалуйста.")
        with self._lock:
            now = self._now()
            entries = self._read_locked()
            existing = {e["id"] for e in entries}
            entry = {
                "id": _new_id(existing),
                "text": body,
                "created": _iso(now),
                "open_at": _iso(now + timedelta(days=days)),
                "opened": False,
                "opened_at": None,
            }
            entries.append(entry)
            entries.sort(key=lambda e: (e["created"], e["id"]))
            self._write_locked(entries)
            return dict(entry)

    def create(self, text: Any, days: int = 1) -> dict[str, Any]:
        return self.add(text, days)

    def open_next(self, now: Any = None) -> dict[str, Any] | None:
        """Открыть первую созревшую неоткрытую капсулу; ``None`` — если рано."""
        with self._lock:
            current = _parse_dt(now) if now is not None else self._now()
            if current is None:
                current = self._now()
            entries = self._read_locked()
            due = [
                e for e in entries
                if not e["opened"] and _parse_dt(e["open_at"]) is not None
                and _parse_dt(e["open_at"]) <= current
            ]
            if not due:
                return None
            due.sort(key=lambda e: (e["open_at"], e["created"], e["id"]))
            target_id = due[0]["id"]
            opened_entry: dict[str, Any] | None = None
            for entry in entries:
                if entry["id"] == target_id:
                    entry["opened"] = True
                    entry["opened_at"] = _iso(current)
                    opened_entry = dict(entry)
                    break
            if opened_entry is None:
                return None
            self._write_locked(entries)
            return opened_entry

    open_due = open_next

    def delete(self, capsule_id: Any) -> bool:
        if not isinstance(capsule_id, str):
            return False
        with self._lock:
            entries = self._read_locked()
            kept = [e for e in entries if e["id"] != capsule_id.strip()]
            if len(kept) == len(entries):
                return False
            self._write_locked(kept)
            return True

    def clear(self) -> int:
        with self._lock:
            removed = len(self._read_locked())
            self._write_locked([])
            return removed


# ------------------------------------------------------------------- handle
_LIST_TRIGGERS = frozenset({
    "покажи все капсулы", "покажи капсулы", "покажи капсулы времени",
    "покажи все капсулы времени", "покажи мои капсулы", "список капсул",
    "список капсул времени", "мои капсулы", "все капсулы", "какие у меня капсулы",
    "покажи список капсул",
})
_OPEN_TRIGGERS = frozenset({
    "открой капсулу времени", "открой капсулу", "открой капсулы", "открой капсулы времени",
    "проверь капсулы", "проверь капсулу", "проверь капсулы времени",
    "что в капсуле", "что в капсуле времени", "что там в капсуле", "что в письме в будущее",
    "открой письмо в будущее", "открой письма в будущее", "проверь письма в будущее",
    "пора открывать капсулу", "можно открывать капсулу",
})
_EMPTY_HINT = "Капсул времени пока нет. Создай первую: «запечатай капсулу времени на 1 месяц: …»."
_ALL_OPENED = "Все капсулы уже открыты. Новую можно запечатать, например: «запечатай капсулу времени на 1 месяц: …»."


def _is_list_command(cmd: str) -> bool:
    if cmd in _LIST_TRIGGERS:
        return True
    if "капсул" in cmd and any(w in cmd for w in ("покажи", "список", "перечисли", "какие")):
        return not any(w in cmd for w in ("открой", "сколько", "когда"))
    return False


def _is_days_command(cmd: str) -> bool:
    if "капсул" not in cmd:
        return False
    return any(
        phrase in cmd
        for phrase in ("сколько дней", "сколько осталось", "через сколько", "когда откроется",
                       "когда наступит", "сколько ждать", "сколько до ")
    )


def _is_open_command(cmd: str) -> bool:
    if cmd in _OPEN_TRIGGERS:
        return True
    if "капсул" in cmd or ("письм" in cmd and "будущ" in cmd):
        return any(w in cmd for w in ("открой", "открыть", "проверь", "что в", "что там", "загляни"))
    return False


def handle(text: str, *, now=None, cfg=None) -> str | None:
    """Обработать команду капсулы времени; ``None`` — фраза не наша."""
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        cmd = _clean_cmd(text)
        if not cmd:
            return None
        now_value = _coerce_moment(now) if now is not None else None
        store = CapsuleStore(now_fn=(lambda: now_value) if now_value is not None else None)
        current = now_value if now_value is not None else datetime.now()

        with _HANDLE_LOCK:
            # 1) Создание капсулы / письма в будущее.
            request = parse_capsule_request(text)
            if request is not None:
                days, body = request
                entry = store.add(body, days)
                open_at = _parse_dt(entry["open_at"])
                return (
                    f"Капсула времени запечатана! Она откроется {_date_ru_full(open_at)} "
                    f"(через {_days_label(days)})."
                )

            # 2) Список капсул — без раскрытия текстов.
            if _is_list_command(cmd):
                entries = store.load()
                if not entries:
                    return _EMPTY_HINT
                entries.sort(key=lambda e: (e["open_at"], e["created"], e["id"]))
                lines = ["Твои капсулы времени:"]
                for index, entry in enumerate(entries, 1):
                    created = _parse_dt(entry["created"])
                    open_at = _parse_dt(entry["open_at"])
                    if entry["opened"]:
                        opened_at = _parse_dt(entry["opened_at"]) or open_at
                        lines.append(
                            f"{index}. Создана {_date_ru_full(created)}, "
                            f"открыта {_date_ru_full(opened_at)} — открыта."
                        )
                    elif open_at <= current:
                        lines.append(
                            f"{index}. Создана {_date_ru_full(created)}, "
                            f"срок {_date_ru_full(open_at)} — готова к открытию."
                        )
                    else:
                        left = _ceil_days(open_at - current)
                        lines.append(
                            f"{index}. Создана {_date_ru_full(created)}, "
                            f"откроется {_date_ru_full(open_at)} — ждёт "
                            f"(через {_days_label(left)})."
                        )
                return "\n".join(lines)

            # 3) Сколько ждать ближайшую неоткрытую капсулу.
            if _is_days_command(cmd):
                entries = [e for e in store.load() if not e["opened"]]
                if not entries:
                    return "Неоткрытых капсул времени нет."
                nearest = min(entries, key=lambda e: (e["open_at"], e["created"], e["id"]))
                open_at = _parse_dt(nearest["open_at"])
                if open_at <= current:
                    return "Срок капсулы уже наступил — она откроется, когда скажешь: «открой капсулу времени»."
                left = _ceil_days(open_at - current)
                return (
                    f"До ближайшей капсулы осталось {_days_label(left)} — "
                    f"она откроется {_date_ru_full(open_at)}."
                )

            # 4) Открыть первую созревшую капсулу (или сказать, когда откроется).
            if _is_open_command(cmd):
                opened = store.open_next(current)
                if opened is not None:
                    created = _parse_dt(opened["created"])
                    opened_at = _parse_dt(opened["opened_at"]) or current
                    return (
                        f"Капсула времени открыта! Ты создал(а) её {_date_ru_full(created)}, "
                        f"а {_date_ru_full(opened_at)} она дошла до тебя. Вот что ты писал(а):\n\n"
                        f"{opened['text']}"
                    )
                unopened = store.next_unopened()
                if unopened is not None:
                    created = _parse_dt(unopened["created"])
                    open_at = _parse_dt(unopened["open_at"])
                    left = _ceil_days(open_at - current)
                    return (
                        f"Капсула от {_date_ru_full(created)} откроется "
                        f"{_date_ru_full(open_at)} (через {_days_label(left)})."
                    )
                if store.count() > 0:
                    return _ALL_OPENED
                return _EMPTY_HINT
        return None
    except CapsuleError as exc:
        return str(exc) or "Не получилось разобрать капсулу."
    except OSError:
        return "Не получилось сохранить капсулу. Попробуй ещё раз чуть позже."
    except Exception as exc:  # noqa: BLE001 — handle никогда не бросает наружу
        log.debug("capsule handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "CapsuleError", "CAPSULE_PATH", "MIN_DAYS", "MAX_DAYS", "MAX_TEXT",
    "DAYS_PER_WEEK", "DAYS_PER_MONTH", "DAYS_PER_YEAR", "CapsuleStore",
    "parse_duration", "parse_capsule_request", "handle",
]
